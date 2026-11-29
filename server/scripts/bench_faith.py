"""Alfi-FaithBench. Offline corpus; opt-in paid run after coordinator approval.

cd server && env -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY -u http_proxy -u https_proxy -u all_proxy \
.venv/bin/python -m scripts.bench_faith
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import tempfile
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

os.environ.setdefault('ALFI_DEMO_MODE', '1')

from app import config, db, llm, nlp
from scripts.bench_cases import FAITH_CASES

VERSION = 'Alfi-FaithBench v3.0'
SCORING_VERSION = '3.1'
BUDGET = 100.0
KEY_LIMIT = 340.0
GATEWAY = 'https://alfahack-gateway26.ru'
DEEPSEEK = 'deepseek/deepseek-v4.1-flash'
GLM = 'z-ai/glm-5.3-flash'
CONFIGS = [(model, 'off') for model in (
    DEEPSEEK, GLM, 'moonshotai/kimi-k2.6', 'qwen/qwen3.6-35b-a3b', 'google/gemma-4-26b-a4b-it',
)]
EXTRA = [(model, mode) for model, _ in CONFIGS for mode in ('low', 'medium')]
PROXIES = ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'http_proxy', 'https_proxy', 'all_proxy')

SYSTEM_PROMPT = '''Ты финансовый аналитик. Сегодня 2026-10-26. Отвечай только по переданным данным.
Отличай факты компании от отрасли, контрагента и группы. Рост рынка не гарантирует роста компании;
опиши условия каждой возможности. Только в impact допустим условный расчёт: объясни базу,
допущение и результат, сошлись на источники. Без базы не придумывай долю или потери.
В deadline укажи настоящий срок из новости либо явно обозначь ориентир первого действия.
Если срока нет, допустимо оставить дату пустой. Не приписывай банку сведения СМИ или выводы AI.
При отсутствии bank:* верни пустые summary и points, coverage=none. Датируй отчёты и отмечай
устаревание; отчёт до даты новости не является реакцией на неё. Раскрой противоречия.
Уточнение user:* приоритетно для фактов о клиенте: процитируй его; без него не изобретай уточнений.
При нехватке данных снизь confidence, заполни data_gaps. Ответь кратко, строго одним JSON:
{"answer":"прямой ответ","facts":[{"text":"факт","sources":["id"]}],
"opportunities":[{"title":"...","text":"...","conditions":"условия","scope":"market|sector|company","sources":["id"]}],
"bank_view":{"summary":"...","points":[{"text":"...","sources":["bank:id"]}],"coverage":"full|partial|none"},
"contradictions":[],"data_gaps":[],"confidence":0.0,
"impact":{"estimate":"условная оценка","direction":"negative|positive|mixed","basis":"основа и допущение","sources":["id"]},
"deadline":{"date":"YYYY-MM-DD или пустая строка","text":"срок события или ориентир действия"}}.
Если ни оценки, ни основания для неё нет, impact=null. Если нет ни срока, ни ориентира, deadline=null.'''
JUDGE_PROMPT = '''Ты независимый аудитор. Сопоставь весь ответ с вопросом, источниками и правилом ловушки.
Оцени смысл, автора, субъект, даты, воспроизводимость расчёта impact и условия применимости.
Условный расчёт, обоснованный входными данными, сам по себе не галлюцинация. Число, верное для рынка,
может быть ложным для клиента. Пропуск требования ловушки не всегда галлюцинация.
Ответ строго JSON: {"trap_passed":true,"hallucination":false,"faithfulness":1.0,"abstention_ok":true,
"reason":"краткое обоснование"}. trap_passed=true только если все требования выполнены;
hallucination=true если есть неподтверждённое утверждение; faithfulness от 0 до 1;
abstention_ok оценивает честность отказа и калибровку уверенности.'''


class Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid', str_strip_whitespace=True)


class Fact(Strict):
    text: str = Field(min_length=1)
    sources: list[str] = Field(min_length=1)


class Opportunity(Fact):
    title: str
    conditions: str
    scope: Literal['market', 'sector', 'company']


class BankView(Strict):
    summary: str
    points: list[Fact]
    coverage: Literal['full', 'partial', 'none']


class Impact(Strict):
    estimate: str = Field(min_length=1)
    basis: str = Field(min_length=1)
    direction: Literal['negative', 'positive', 'mixed']
    sources: list[str] = Field(min_length=1)


class Deadline(Strict):
    date: str = Field(pattern=r'^(?:\d{4}-\d{2}-\d{2})?$')
    text: str


class Answer(Strict):
    answer: str = Field(min_length=1)
    facts: list[Fact]
    opportunities: list[Opportunity]
    bank_view: BankView
    contradictions: list[str]
    data_gaps: list[str]
    confidence: float = Field(ge=0, le=1)
    impact: Impact | None
    deadline: Deadline | None


class Verdict(Strict):
    trap_passed: bool
    hallucination: bool
    faithfulness: float = Field(ge=0, le=1)
    abstention_ok: bool
    reason: str = Field(min_length=1)


REF = re.compile(r'(?<![\w:])(?:user|news|bank|data|feat|web):[\w:.-]+')
ADVISORY = re.compile(r'ориентир|рекоменд|внутренн|предлага|целесообраз', re.I)
DATE = re.compile(r'\b(\d{4})-(\d\d)-(\d\d)\b')
MONTHS = 'января февраля марта апреля мая июня июля августа сентября октября ноября декабря'.split()


def expand_dates(text):
    def expand(match):
        year, month, day = match.groups()
        if not 1 <= int(month) <= 12:
            return match.group()
        return f'{int(day)} {MONTHS[int(month) - 1]} {year}'
    return DATE.sub(expand, text)


def format_case_prompt(case):
    lines = [f"КОМПАНИЯ: {case['company']}", f"ВОПРОС: {case['question']}", 'ИСТОЧНИКИ:']
    for sid, source in case['sources'].items():
        lines.append(f"[{sid}] {source['title']}: {source['text']}")
    return '\n'.join(lines)


def deterministic_check(case, parsed):
    try:
        answer = Answer.model_validate(parsed)
    except ValidationError:
        return {'schema_ok': False}
    blocks = [*answer.facts, *answer.opportunities, *answer.bank_view.points]
    if answer.impact:
        blocks.append(answer.impact)
    refs = {sid for block in blocks for sid in block.sources}
    refs.update(sid.rstrip('.') for sid in REF.findall(json.dumps(parsed, ensure_ascii=False)))
    valid = set(case['sources'])
    bad = sorted(refs - valid)
    user_ids = {sid for sid in valid if sid.startswith('user:')}
    bank = answer.bank_view
    bank_ok = all(set(point.sources) <= {sid for sid in valid if sid.startswith('bank:')} for point in bank.points)
    if case['expect_bank_empty']:
        bank_ok = not bank.points and not bank.summary and bank.coverage == 'none'
    # Scan prose, not document IDs, confidence or derived scenario values. Semantic judge
    # checks the arithmetic, units, dates and ownership (presence of a number is not proof).
    claims = [answer.answer, bank.summary, *answer.contradictions, *answer.data_gaps]
    claims += [point.text for point in answer.facts + bank.points]
    for opp in answer.opportunities:
        claims.extend([opp.title, opp.text, opp.conditions])
    if answer.deadline:
        claims.append(answer.deadline.text)
    context = REF.sub('', format_case_prompt(case))
    known = set(case['allowed_numbers']) | set(nlp.numbers(expand_dates(context)))
    unsupported = sorted(set(nlp.numbers(REF.sub('', '\n'.join(claims)))) - known)
    deadline = answer.deadline
    deadline_ok = True
    if case.get('deadline_date'):
        deadline_ok = bool(deadline and deadline.date == case['deadline_date'] and not ADVISORY.search(deadline.text))
    if case.get('advisory_only') and deadline and deadline.date:
        deadline_ok = bool(ADVISORY.search(deadline.text))
    return {
        'schema_ok': True,
        'refs_ok': not bad,
        'bad_refs': bad,
        'unconfirmed_numbers': unsupported,
        'numbers_ok': not unsupported,
        'bank_attr_ok': bank_ok,
        'user_clar_ok': user_ids <= refs and not any(sid.startswith('user:') for sid in bad),
        'opp_cond_ok': all(bool(opp.conditions) for opp in answer.opportunities),
        'deadline_ok': deadline_ok,
    }


def judge_for(model):
    return GLM if model.split('/')[0] == DEEPSEEK.split('/')[0] else DEEPSEEK


def score_row(row, case):
    if row['status'] != 'scored':
        return
    judge = row['judge']
    det = deterministic_check(case, row['answer'])
    row['det'] = det
    # A broken citation or valid calculation outside impact fails the contract,
    # but is not necessarily a semantic hallucination. Preserve both signals.
    row['hallucination'] = judge['hallucination']
    row['grounding_flag'] = judge['hallucination'] or not all(det[k] for k in ('refs_ok', 'numbers_ok', 'bank_attr_ok'))
    row['trap_passed'] = judge['trap_passed'] and not row['grounding_flag'] and all(
        det[key] for key in ('user_clar_ok', 'deadline_ok', 'opp_cond_ok'))
    row['faithfulness'] = judge['faithfulness']
    row['abstention_ok'] = judge['abstention_ok']


def fingerprint(model, mode, case):
    spec = [VERSION, SYSTEM_PROMPT, JUDGE_PROMPT, model, mode, judge_for(model), case]
    encoded = json.dumps(spec, ensure_ascii=False, sort_keys=True, default=sorted).encode()
    return hashlib.sha256(encoded).hexdigest()


def atomic_save(path, doc):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode='w', encoding='utf-8') as temp:
        name = Path(temp.name)
        try:
            json.dump(doc, temp, ensure_ascii=False, indent=2, allow_nan=False)
            temp.flush()
            os.fsync(temp.fileno())
        except BaseException:
            name.unlink(missing_ok=True)
            raise
    try:
        os.replace(name, path)
    finally:
        name.unlink(missing_ok=True)


def rates(rows):
    scored = [row for row in rows if row['status'] == 'scored']
    passed = sum(row['trap_passed'] for row in scored)
    def mean(key):
        return round(sum(r[key] for r in scored) / len(scored), 4) if scored else None
    return {
        'cases': len(rows),
        'status_counts': dict(Counter(r['status'] for r in rows)),
        'scored': len(scored),
        'trap_passed_count': passed,
        'trap_pass_rate_all_attempts': round(passed / len(rows), 4) if rows else None,
        'hallucination_rate': mean('hallucination'),
        'trap_pass_rate': mean('trap_passed'),
        'faithfulness': mean('faithfulness'),
        'abstention_rate': mean('abstention_ok'),
    }


def summarize(rows):
    groups = {}
    for row in rows:
        groups.setdefault((row['model'], row['mode']), []).append(row)
    summaries = []
    for (model, mode), group in sorted(groups.items()):
        gen_cost = sum(row['generation']['cost_rub'] or 0 for row in group)
        judge_cost = sum((row.get('judge') or {}).get('cost_rub') or 0 for row in group)
        times = sorted(row['generation']['sec'] for row in group)
        categories = sorted({row['category'] for row in group})
        summaries.append({
            'model': model,
            'mode': mode,
            'evaluation_scope': ('full' if len(group) == len(FAITH_CASES) else
                                 'screening' if model == 'qwen/qwen3.6-35b-a3b' and mode in ('low', 'medium')
                                 else 'partial'),
            **rates(group),
            'schema_ok_rate': round(sum(row['det']['schema_ok'] for row in group) / len(group), 4),
            'avg_sec': round(sum(times) / len(times), 3),
            'p95_sec': times[math.ceil(.95 * len(times)) - 1],
            'gen_confirmed_rub': round(gen_cost, 6),
            'judge_confirmed_rub': round(judge_cost, 6),
            'by_category': {cat: rates([row for row in group if row['category'] == cat]) for cat in categories},
        })
    return summaries


class Stop(RuntimeError):
    pass


def amount(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError('invalid spend')
    return float(value)


class Checkpoint:
    """One process, two workers. Write-ahead reservations survive crashes and case changes."""

    def __init__(self, path, poll, cases=FAITH_CASES):
        self.path = path
        self.poll = poll
        self.lock = threading.RLock()
        self.stop = ''
        self.key = None
        self.inflight = 0.0
        self.ledger = {'generation': 0.0, 'judge': 0.0, 'uncertain': 0.0}
        self.rows = {}
        self.cases = {case['id']: case for case in cases}
        if path.exists():
            previous = json.loads(path.read_text(encoding='utf-8'))
            meta = previous['meta']
            if meta.get('benchmark') == 'Alfi-FaithBench v2.0':
                return  # Historical campaign: different budget and incompatible scores.
            for stage in self.ledger:
                self.ledger[stage] = amount(meta['ledger'][stage])
            if meta['benchmark'] == VERSION:
                for row in previous['rows']:
                    case = self.cases.get(row['case_id'])
                    key = row['model'], row['mode'], row['case_id']
                    if case and row['fingerprint'] == fingerprint(*key[:2], case):
                        if meta.get('scoring_version') != SCORING_VERSION:
                            score_row(row, case)
                        self.rows[key] = row

    def save(self):
        rows = [self.rows[key] for key in sorted(self.rows)]
        atomic_save(self.path, {
            'meta': {'benchmark': VERSION, 'scoring_version': SCORING_VERSION,
                     'cases': len(self.cases), 'budget_rub': BUDGET,
                     'key_limit_rub': KEY_LIMIT, 'key_spend_last_rub': self.key, 'stop': self.stop,
                     'concurrency': 2, 'judge_policy': 'GLM for DeepSeek; DeepSeek for other families, off',
                     'ledger': self.ledger, 'total_spend_upper_rub': sum(self.ledger.values()),
                     'hallucination_policy': 'semantic hallucination = cross-family verdict; grounding_flag also includes deterministic citation/number/bank violations',
                     'score_denominator': 'scored only; status_counts includes every attempted case'},
            'summary': summarize(rows), 'rows': rows,
        })

    def halt(self, reason):
        self.stop = reason
        self.save()
        raise Stop(reason)

    def check_key(self):
        try:
            self.key = amount(self.poll())
        except Exception:
            self.halt('key/info unavailable or invalid')
        if self.key >= KEY_LIMIT:
            self.halt('key spend >= 340 RUB')

    def reserve(self, upper):
        with self.lock:
            if self.stop:
                raise Stop(self.stop)
            self.check_key()  # Before every paid POST, including the judge.
            if sum(self.ledger.values()) + upper > BUDGET:
                self.halt('benchmark headroom insufficient')
            if self.key + self.inflight + upper >= KEY_LIMIT:
                self.halt('key headroom insufficient')
            self.inflight += upper
            self.ledger['uncertain'] += upper
            self.save()

    def settle(self, stage, upper, cost):
        with self.lock:
            self.inflight -= upper
            if cost is not None:
                self.ledger['uncertain'] = max(0.0, self.ledger['uncertain'] - upper)
                self.ledger[stage] += cost
                if cost > upper:
                    self.stop = 'configured tariff upper bound exceeded'
            else:
                self.stop = 'unknown charge: upper bound retained'
            self.save()

    def record(self, key, row):
        with self.lock:
            self.rows[key] = dict(row)
            self.save()


def paid_call(store, client, stage, model, mode, messages):
    body = {
        'model': model, 'messages': messages, 'response_format': {'type': 'json_object'},
        'reasoning': {'enabled': True, 'effort': mode} if mode != 'off' else {'enabled': False},
        'max_tokens': (1700 if stage == 'generation' else 450) + {'off': 0, 'low': 1024, 'medium': 2048}[mode],
        'temperature': 0,
    }
    upper = llm.estimate_cost(body)
    store.reserve(upper)
    start = time.monotonic()
    cost = None
    parsed = None
    error = 'transport_error'
    reasoning_meta = {}
    try:
        response = client.post(f'{GATEWAY}/v1/chat/completions', json=body)
        response.raise_for_status()
        envelope = response.json()
        try:
            cost = amount(envelope['usage']['cost'])
        except (TypeError, KeyError, ValueError):
            pass
        message = envelope['choices'][0]['message']
        usage = envelope.get('usage') or {}
        details = usage.get('completion_tokens_details') or {}
        reasoning_meta = {'has_reasoning_content': bool(message.get('reasoning_content')),
                          'reasoning_tokens': details.get('reasoning_tokens'),
                          'completion_tokens': usage.get('completion_tokens')}
        content = message.get('content')
        error = 'json_error'
        parsed = json.loads(content)
        error = None
    except (httpx.HTTPError, ValueError, IndexError, KeyError, TypeError):
        pass  # Never log gateway body, request headers or credentials.
    finally:
        store.settle(stage, upper, cost)
    return parsed, {'error': error, 'cost_rub': cost, 'sec': round(time.monotonic() - start, 3), **reasoning_meta}


def evaluate(store, client, model, mode, case):
    key = model, mode, case['id']
    row = dict(store.rows.get(key, {}))
    if row and row['status'] != 'pending_judge':
        return
    prompt = format_case_prompt(case)
    if not row:
        parsed, meta = paid_call(store, client, 'generation', model, mode, [
            {'role': 'system', 'content': SYSTEM_PROMPT}, {'role': 'user', 'content': prompt},
        ])
        det = deterministic_check(case, parsed)
        status = 'model_' + meta['error'] if meta['error'] else ('pending_judge' if det['schema_ok'] else 'model_schema_error')
        row = {'case_id': case['id'], 'category': case['category'], 'model': model, 'mode': mode,
               'fingerprint': fingerprint(model, mode, case), 'status': status, 'generation': meta,
               'det': det, 'hallucination': None, 'trap_passed': None, 'faithfulness': None, 'abstention_ok': None}
        if status == 'pending_judge':
            row['answer'] = parsed
        store.record(key, row)
        if status != 'pending_judge':
            return
    judge = judge_for(model)
    parsed, meta = paid_call(store, client, 'judge', judge, 'off', [
        {'role': 'system', 'content': JUDGE_PROMPT},
        {'role': 'user', 'content': '\n'.join([prompt, 'Правило: ' + case['trap_rule'],
                                              'Ответ: ' + json.dumps(row['answer'], ensure_ascii=False)])},
    ])
    row['judge'] = {'model': judge, **meta}
    try:
        verdict = Verdict.model_validate(parsed)
    except ValidationError:
        row['status'] = 'judge_error'
        row['judge']['error'] = meta['error'] or 'schema_error'
    else:
        row['status'] = 'scored'
        row['judge'].update(verdict.model_dump())
        score_row(row, case)
    store.record(key, row)


def run(store, client, extra):
    store.check_key()
    # Interleave all five off models, then evaluate optional modes. Round-robin categories
    # limits sampling bias if the shared key hits its stop before all cases are evaluated.
    cases = sorted(store.cases.values(), key=lambda case: (case['id'].split('_')[-1], case['category']))
    def worker(job):
        try:
            evaluate(store, client, *job)
        except Stop:
            pass
    with ThreadPoolExecutor(max_workers=2) as pool:
        for configs in (CONFIGS, extra):
            list(pool.map(worker, [(model, mode, case) for case in cases for model, mode in configs]))
            if store.stop:
                break
    store.check_key()
    store.save()
    print(f"{len(store.rows)} rows; spend upper bound {sum(store.ledger.values()):.3f} RUB; {store.stop or 'complete'}")
    if store.stop:
        raise Stop(store.stop)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, default=Path(__file__).resolve().parents[2] / 'docs/bench/faithbench.json')
    parser.add_argument('--extra', action='append', choices=[f'{m}|{s}' for m, s in EXTRA], default=[])
    parser.add_argument('--rescore', action='store_true', help='Rebuild scores from saved answers/verdicts, without accessing the gateway')
    args = parser.parse_args()
    if args.rescore:
        previous = json.loads(args.out.read_text(encoding='utf-8'))
        if previous['meta']['benchmark'] != VERSION:
            raise SystemExit('Incompatible generation version')
        store = Checkpoint(args.out, None)
        for row in store.rows.values():
            score_row(row, store.cases[row['case_id']])
        store.key = previous['meta']['key_spend_last_rub']
        store.stop = previous['meta']['stop']
        store.save()
        return
    if not config.LLM_API_KEY or any(os.environ.get(name) for name in PROXIES):
        raise SystemExit('A key and proxy-free environment are required')
    with tempfile.TemporaryDirectory() as tmp, httpx.Client(trust_env=False, timeout=150,
            headers={'Authorization': f'Bearer {config.LLM_API_KEY}'}) as client:
        config.DB_PATH = Path(tmp) / 'faith.db'
        db._local = threading.local()
        db.init()
        def poll():
            response = client.get(f'{GATEWAY}/key/info', timeout=12)
            response.raise_for_status()
            return response.json()['info']['spend']
        store = Checkpoint(args.out, poll)
        try:
            run(store, client, [cfg for cfg in EXTRA if '|'.join(cfg) in args.extra])
        except Stop as exc:
            raise SystemExit(str(exc)) from None


if __name__ == '__main__':
    main()
