"""Замер быстрого разбора: холодные запуски по очереди и повторное чтение из кэша.

Запускать на копии базы: DB_PATH=/tmp/alfi-copy.db python -m scripts.bench_stream U_34911 cfo <news_id>...
Скрипт пересобирает разборы принудительно и тратит дневной бюджет LLM.
"""
import argparse
import asyncio
import json
import re
import time

from app import agent, db


def has_inline_tag(document):
    visible = {key: document.get(key) for key in agent.FAST_FIELDS}
    return bool(re.search(r'\[(?:news|bank|feat|data|web|user):', db.j(visible)))


async def measure(uid, role, news_id):
    start = time.monotonic()
    run = agent.start_insight(uid, role, news_id, force=True)
    result = {'news_id': news_id, 'partials': 0, 'inline_tags': False}
    async for event in agent.events(run.id):
        elapsed = round(time.monotonic() - start, 3)
        if event['type'] == 'partial':
            doc = event['data']['result']
            if doc.get('headline'):
                result.setdefault('ttft', elapsed)
            result['partials'] += 1
            result['inline_tags'] |= has_inline_tag(doc)
        elif event['type'] == 'final':
            doc = event['data']['result'] or {}
            result.update(final=elapsed, readiness=doc.get('readiness'), bank=(doc.get('bank_view') or {}).get('coverage'),
                          unconfirmed=doc.get('unconfirmed_numbers'), demo=doc.get('demo', False))
            result['inline_tags'] |= has_inline_tag(doc)
        elif event['type'] == 'failure':
            result['failure'] = event['data']['message']
    start = time.monotonic()
    if agent.cached(uid, role, news_id):
        result['cache_ms'] = round((time.monotonic() - start) * 1000, 1)
    result['calls'] = agent.trace(run.id)['llm_calls']
    return result


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('uid')
    parser.add_argument('role')
    parser.add_argument('news_ids', nargs='+')
    args = parser.parse_args()
    db.init()
    for news_id in args.news_ids:
        result = await measure(args.uid, args.role, news_id)
        print(json.dumps(result, ensure_ascii=False), flush=True)
        if result.get('failure'):
            break


if __name__ == '__main__':
    asyncio.run(main())
