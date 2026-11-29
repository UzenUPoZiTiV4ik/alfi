import json
from datetime import datetime

import pytest

from app import digest, llm
from scripts import bench_digest as bench


@pytest.fixture
def meter(tmp_path, monkeypatch):
    path = tmp_path / 'run.json'
    monkeypatch.setattr(bench.guard, 'check_key_budget', lambda stop: {'spent_rub': 100, 'max_rub': 500})
    return bench.Meter(bench.load(path), path)


def test_corpus():
    corpus = list(bench.cases())
    bench.seed(corpus)
    assert len(corpus) == len({c['uid'] for c in corpus}) == 8
    assert {c['period'] for c in corpus} == {'week', 'day'}
    for case in corpus:
        assert 4 <= len(case['items']) == len(case['anchors']) <= 8
        assert case['priority'] in case['anchors']
        assert case['role'] in digest.ROLES
        assert bench.profile.brief(bench.profile.build(case['uid']))
        for item in case['items']:
            assert case['window']['from'] <= item['published'] <= case['window']['to']
            assert case['anchors'][item['id']] in bench.number_literals(item['lead'])
            if item['id'] == case['priority']:
                assert datetime.fromisoformat(item['due_date']).date() > bench.AS_OF.date()


@pytest.mark.parametrize('overview,items,fallback', [
    ({}, {'items': 7}, 'full'),
    ({'headline': 'Тема', 'summary': 'Сводка', 'themes': 1}, {'items': [{'news': 'grain-a', 'what': 'Цена 971%'}]}, 'partial'),
])
def test_real_build_with_bad_model_output(meter, overview, items, fallback):
    case = next(bench.cases())
    bench.seed([case])

    def fake(messages, **opts):
        assert opts['model'] == bench.MODELS[0] and opts['single_attempt'] and opts['reasoning'] is False
        raw = overview if 'ЗА ПЕРИОД' in messages[-1]['content'] else items
        return {'cost': .1, 'content': json.dumps(raw)}

    meter.original = fake
    row = bench.generate(case, bench.MODELS[0], meter)
    assert row['fallback'] == fallback
    assert row['rendered_coverage'] and not row['priority_first']
    assert row['model_items'] == (1 if fallback == 'partial' else 0)
    if fallback == 'partial':
        assert row['unmatched_item_numbers']['grain-a'] == ['971%']
    assert all(c['strict_json'] for c in row['calls']) and len(row['calls']) == 2
    assert all(sec >= 0 for sec in row['seconds'].values())
    assert bench.load(meter.path)['charged_rub'] == pytest.approx(.2)


def test_broken_json_no_retry_and_judge_abstains(meter):
    case = next(bench.cases())
    bench.seed([case])
    meter.original = lambda *args, **kw: {'content': 'not JSON', 'cost': .01}
    row = bench.generate(case, bench.MODELS[1], meter)
    assert len(row['calls']) == 2 and not any(call['strict_json'] for call in row['calls'])
    row['model'] = bench.MODELS[1]
    row['judge'] = bench.judge(case, row, meter)
    summary = bench.summarize({'case': row})[row['model']]
    assert summary['judge_errors'] == 1 and summary['judged'] == 0
    assert summary['judge_mean']['items'] is None


def test_budget_stop_before_payment_and_resume(meter, monkeypatch):
    meter.model = bench.MODELS[0]
    meter.original = lambda *a, **kw: pytest.fail('paid call')
    meter.state['charged_rub'] = 44.99
    with pytest.raises(bench.StopRun):
        meter.call([], max_tokens=1200)
    meter.state['charged_rub'] = 0
    monkeypatch.setattr(bench.guard, 'check_key_budget', lambda cap: {'spent_rub': 340, 'max_rub': 500})
    with pytest.raises(bench.StopRun):
        meter.call([], max_tokens=1200)
    meter.state['fingerprint'] = 'out-of-date'
    bench.guard.atomic_json(meter.path, meter.state)
    with pytest.raises(bench.StopRun):
        bench.load(meter.path)


def test_uncertain_call_keeps_reservation(meter):
    def fail(*args, **kwargs):
        raise llm.LLMError('down')

    meter.original = fail
    meter.model = bench.JUDGE
    with pytest.raises(llm.LLMError):
        meter.call([], max_tokens=350)
    assert bench.load(meter.path)['charged_rub'] > 0


def test_financial_prompt_and_overview_basis():
    assert 'только из подтверждённых исходных величин' in digest.ITEM_PROMPT
    assert 'неизвестный параметр и что проверить' in digest.ITEM_PROMPT
    assert 'Не превращай условный расчёт в состоявшийся факт' in digest.OVERVIEW_PROMPT
    item = next(bench.cases())['items'][0]
    impact = {'estimate': 'Сумма неизвестна', 'basis': 'Нужны тариф и фактический объём. ' + 'x' * 400}
    context = digest._overview_context(item, {'impact': impact})
    assert 'Основание оценки: ' + impact['basis'][:300] in context
    assert 'x' * 300 not in context
    assert 'Основание' not in digest._overview_context(item, {'impact': {'estimate': 'Риск'}})


def test_combined_budget(meter):
    meter.state.update(charged_rub=30, prior_spend_rub=14.9)
    meter.original = lambda *args, **kwargs: pytest.fail('paid call')
    with pytest.raises(bench.StopRun):
        meter.call([], max_tokens=1000)


def test_digest_route_for_both_stages(monkeypatch):
    case = next(bench.cases())
    bench.seed([case])
    calls = []

    def record(messages, **options):
        calls.append((options['role'], options['reasoning'], options['max_tokens']))
        return {}, {}

    monkeypatch.setattr(llm, 'chat_json', record)
    items = case['items']
    digest._ask_items(case['uid'], case['role'], items)
    analyses = {item['id']: digest._analysis_from_card(item) for item in items}
    digest._ask_overview(case['uid'], case['role'], case['period'], items, analyses, case['window'])
    assert calls == [('digest', False, 2600), ('digest', False, 1800)]
