"""Стриминговый smoke шлюза и измерение тех же partial/final, которые получает SSE-клиент.

Запуск из server: python -m scripts.bench_stream --out ../docs/bench/stream.json
Не принимает путь к рабочей БД. Полноценные разборы запускает scripts.bench.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path

if __name__ == '__main__':
    os.environ.setdefault('SESSION_SECRET', secrets.token_hex(32))

from app import agent, config, db, llm
from scripts.bench_guard import atomic_json, check_key_budget, gateway_get, isolated_db


def has_inline_tag(document):
    visible = {key: document.get(key) for key in agent.FAST_FIELDS}
    return bool(re.search(r'\[\s*(?:news|bank|feat|data|web|user):', db.j(visible), re.I))


async def measure(uid, role, news_id):
    start = time.monotonic()
    run = agent.start_insight(uid, role, news_id, force=True)
    result = {'ttft_sec': None, 'sec': None, 'partials': 0, 'inline_tags': False}
    document = {}
    async for event in agent.events(run.id):
        elapsed = round(time.monotonic() - start, 3)
        if event['type'] == 'partial':
            partial = event['data']['result']
            if str(partial.get('headline') or '').strip() and result['ttft_sec'] is None:
                result['ttft_sec'] = elapsed
            result['partials'] += 1
            result['inline_tags'] |= has_inline_tag(partial)
        elif event['type'] == 'final':
            document = event['data'].get('result') or {}
            result['sec'] = elapsed
            result['inline_tags'] |= has_inline_tag(document)
        elif event['type'] in ('failure', 'timeout'):
            result['error'] = event.get('data', {}).get('message', event['type'])
    trace = agent.trace(run.id)
    result['run_id'] = run.id
    result['outcome'] = trace['status']
    result['attempt_sec'] = round(time.monotonic() - start, 3)
    result['calls'] = trace['llm_calls']
    synth = next((step['data'] for step in trace['steps'] if step['type'] == 'llm' and step['data'].get('stage') == 'synth'), {})
    result['stream_fallback'] = synth.get('stream_fallback', False) or any(
        step['data'].get('kind') == 'stream_fallback' for step in trace['steps'] if step['type'] == 'guard')
    result['repair'] = any(step['type'] == 'draft' for step in trace['steps'])
    first_verify = next((step['data'] for step in trace['steps'] if step['type'] == 'verify'), {})
    result['first_failed_rules'] = [rule['id'] for rule in first_verify.get('rules', []) if not rule['ok']]
    return result, document


def smoke(model, effort='off'):
    started = time.monotonic()
    row = {'model': model, 'effort': effort, 'first_headline_sec': None, 'partials': 0}

    def observe(partial):
        row['partials'] += 1
        if str(partial.get('headline') or '').strip() and row['first_headline_sec'] is None:
            row['first_headline_sec'] = round(time.monotonic() - started, 3)

    try:
        doc, meta = llm.chat_json_stream(
            [{'role': 'user', 'content': 'Верни JSON с первым полем headline: короткий заголовок по-русски о сроке сверки. Затем поле steps: три действия бухгалтера.'}],
            model=model, purpose='stream_smoke', temperature=0, max_tokens=240, timeout=25,
            reasoning=effort != 'off', reasoning_effort=effort, stream_only=True, on_partial=observe, throttle_ms=0)
        row.update(ok=bool(doc.get('headline')), stream_options=meta['stream_options'], usage=meta['usage'])
    except (ValueError, llm.LLMError) as exc:
        row.update(ok=False, error=type(exc).__name__)
    row['sec'] = round(time.monotonic() - started, 3)
    row['calls'] = db.q('SELECT prompt_tokens, completion_tokens, cost_rub, ms, ok FROM llm_calls WHERE model=? ORDER BY id', (model,))
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--stop-at', type=float, default=340)
    parser.add_argument('--effort', choices=('off', 'low'), default='off')
    parser.add_argument('--model', action='append', choices=sorted(config.ALLOWED_MODELS), help='Можно повторить')
    args = parser.parse_args()
    models = sorted(config.ALLOWED_MODELS.intersection(m['id'] for m in gateway_get(config.LLM_BASE_URL + '/models')['data']))
    if args.model and set(args.model) - set(models):
        raise SystemExit('Запрошенная модель недоступна')
    if args.out.exists():
        report = json.loads(args.out.read_text(encoding='utf-8'))
        if report.get('schema') != 'alfi-stream-v1' or report.get('models') != models:
            raise SystemExit('Для нового протокола/списка моделей нужен другой --out')
    else:
        report = {'schema': 'alfi-stream-v1', 'at': datetime.now(timezone.utc).isoformat(), 'models': models, 'rows': []}
    completed = {(row['model'], row['effort']) for row in report['rows']}
    with isolated_db():
        for model in args.model or models:
            if (model, args.effort) in completed:
                continue
            check_key_budget(args.stop_at)
            row = smoke(model, args.effort)
            report['rows'].append(row)
            completed.add((model, args.effort))
            atomic_json(args.out, report)
            print(model, row['ok'], row['sec'], 'sec', flush=True)


if __name__ == '__main__':
    main()
