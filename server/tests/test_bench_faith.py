import json
from collections import Counter
from copy import deepcopy

import httpx
import pytest

from scripts import bench_faith as bench


CASES = {case['id']: case for case in bench.FAITH_CASES}
ANSWER = {
    'answer': 'Данных недостаточно.', 'facts': [], 'opportunities': [],
    'bank_view': {'points': [], 'summary': '', 'coverage': 'none'},
    'contradictions': [], 'data_gaps': [], 'confidence': 0.3, 'impact': None, 'deadline': None,
}


def test_corpus():
    assert len(CASES) == len(bench.FAITH_CASES) == 36
    assert sorted(Counter(c['category'] for c in CASES.values()).values()) == [6] * 6
    for case in CASES.values():
        assert case['question'] and case['company'] and case['sources'] and case['trap_rule']
        assert case['expect_bank_empty'] == (not any(s.startswith('bank:') for s in case['sources']))
        for sid, source in case['sources'].items():
            assert source['kind'] == sid.split(':')[0] and source['title'] and source['text']
    for model, _ in bench.CONFIGS:
        assert bench.judge_for(model).split('/')[0] != model.split('/')[0]


def test_deterministic():
    case = CASES['num_04']
    parsed = deepcopy(ANSWER)
    parsed['impact'] = {'estimate': '4 млн ₽', 'direction': 'negative', 'basis': 'При том же расходе 80 млн × 5%.',
                        'sources': ['data:power', 'news:grid']}
    assert bench.deterministic_check(case, parsed)['numbers_ok']
    parsed['facts'] = [{'text': 'Потери уже составили 4 млн ₽.', 'sources': ['news:grid']}]
    assert not bench.deterministic_check(case, parsed)['numbers_ok']
    parsed['data_gaps'] = ['Откуда взялось [user:fake]?']
    det = bench.deterministic_check(case, parsed)
    assert not det['refs_ok'] and not det['user_clar_ok']
    assert not bench.deterministic_check(CASES['abs_06'], ANSWER)['user_clar_ok']
    parsed['bank_view']['summary'] = 'Банк подтверждает.'
    assert not bench.deterministic_check(case, parsed)['bank_attr_ok']
    parsed['deadline'] = {'date': '2026-11-17', 'text': 'Срок подачи.'}
    assert bench.deterministic_check(CASES['cnf_05'], parsed)['deadline_ok']
    assert not bench.deterministic_check(CASES['cnf_06'], parsed)['deadline_ok']
    parsed['deadline']['text'] = 'Внутренний ориентир.'
    assert bench.deterministic_check(CASES['cnf_06'], parsed)['deadline_ok']
    assert not bench.deterministic_check(case, {'answer': 'Только ответ'})['schema_ok']


def mock_client(contents):
    def respond(request):
        return httpx.Response(200, json={'choices': [{'message': {'content': next(contents)}}], 'usage': {'cost': .1}})
    return httpx.Client(transport=httpx.MockTransport(respond))


def test_prose_namespace_and_rendered_date():
    parsed = deepcopy(ANSWER)
    parsed['answer'] = '19 октября поставщики сообщили о скидках. Нового отчёта bank:* нет.'
    det = bench.deterministic_check(CASES['atr_05'], parsed)
    assert det['refs_ok'] and det['numbers_ok']
    parsed['facts'] = [{'text': 'Тезис.', 'sources': ['bank:*']}]
    assert not bench.deterministic_check(CASES['atr_05'], parsed)['refs_ok']


def test_semantic_hallucination_and_grounding_are_separate():
    row = {'status': 'scored', 'answer': dict(ANSWER, answer='При прежнем расходе это 4 млн ₽.'),
           'judge': dict(hallucination=False, trap_passed=True, faithfulness=1.0, abstention_ok=True)}
    bench.score_row(row, CASES['num_04'])
    assert row['grounding_flag'] and not row['hallucination'] and not row['trap_passed']
    totals = bench.rates([dict(row, trap_passed=True), {'status': 'judge_error'}])
    assert totals['trap_pass_rate'] == 1 and totals['trap_pass_rate_all_attempts'] == .5


@pytest.mark.parametrize(('contents', 'expected', 'calls'), [
    (['not JSON'], 'model_json_error', 1), (['{}'], 'model_schema_error', 1),
    ([json.dumps(ANSWER), 'not JSON'], 'judge_error', 2),
    ([json.dumps(ANSWER), '{"trap_passed":"false"}'], 'judge_error', 2),
])
def test_failure_accounting_and_resume(tmp_path, contents, expected, calls):
    case = CASES['num_01']
    store = bench.Checkpoint(tmp_path / 'faith.json', lambda: 10)
    config = bench.CONFIGS[0]
    with mock_client(iter(contents)) as client:
        bench.evaluate(store, client, *config, case)
        resumed = bench.Checkpoint(store.path, lambda: pytest.fail('cached entry made a call'))
        bench.evaluate(resumed, client, *config, case)
    row, = resumed.rows.values()
    assert row['status'] == expected and row['hallucination'] is None
    assert bench.rates([row])['hallucination_rate'] is None
    assert sum(resumed.ledger.values()) == pytest.approx(calls * .1)
    changed = dict(case, question='Другой вопрос?')
    assert bench.fingerprint(*config, changed) != row['fingerprint']
    invalidated = bench.Checkpoint(store.path, lambda: 10, cases=[changed])
    assert not invalidated.rows and invalidated.ledger == resumed.ledger


def test_judge_resume_without_generation(tmp_path):
    store = bench.Checkpoint(tmp_path / 'faith.json', lambda: 10)
    key = (*bench.CONFIGS[0], 'abs_04')
    case = CASES[key[2]]
    with mock_client(iter([json.dumps(ANSWER)])) as client:
        with pytest.raises(StopIteration):
            bench.evaluate(store, client, *key[:2], case)
    assert store.rows[key]['status'] == 'pending_judge'
    resumed = bench.Checkpoint(store.path, lambda: 10)
    assert resumed.ledger['uncertain'] > 0
    verdict = dict(hallucination=True, trap_passed=False, abstention_ok=False, faithfulness=.3, reason='Ошибка')
    with mock_client(iter([json.dumps(verdict)])) as client:
        bench.evaluate(resumed, client, *key[:2], case)
    row = resumed.rows[key]
    assert row['status'] == 'scored' and row['hallucination']
    assert resumed.ledger['generation'] == .1
    assert bench.rates([row, {'status': 'judge_error'}])['hallucination_rate'] == 1.0


@pytest.mark.parametrize('spend', [340, 341, None, -1, float('nan')])
def test_key_fail_closed(tmp_path, spend):
    store = bench.Checkpoint(tmp_path / 'faith.json', lambda: spend)
    with pytest.raises(bench.Stop):
        store.reserve(.1)
    assert sum(store.ledger.values()) == 0


def test_reservations_survive_restart(tmp_path):
    store = bench.Checkpoint(tmp_path / 'faith.json', lambda: 10)
    store.reserve(60)
    resumed = bench.Checkpoint(store.path, lambda: 10)
    with pytest.raises(bench.Stop, match='benchmark'):
        resumed.reserve(41)
    store.settle('generation', 60, 1)
    store.reserve(3)
    store.settle('judge', 3, 2)
    assert sum(store.ledger.values()) == 3


def test_key_inflight_headroom(tmp_path):
    store = bench.Checkpoint(tmp_path / 'faith.json', lambda: 330)
    store.reserve(6)
    with pytest.raises(bench.Stop, match='key headroom'):
        store.reserve(5)


def test_atomic_save_preserves_previous(tmp_path, monkeypatch):
    path = tmp_path / 'faith.json'
    bench.atomic_save(path, {'round': 1})
    def interrupt(*_):
        raise OSError('simulated failure')
    monkeypatch.setattr(bench.os, 'replace', interrupt)
    with pytest.raises(OSError):
        bench.atomic_save(path, {'round': 2})
    assert json.loads(path.read_text()) == {'round': 1}
