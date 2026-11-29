import hashlib
import json
import threading
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from app import agent, config, db, nlp, profile, ranking, search, taxonomy, tools
from scripts.bench_fast_cases import BENCH_NOW, E2E_COMPANIES, E2E_EVENTS, E2E_EXTRA_NEWS, seed_e2e_db


def test_corpus_contract():
    companies = {company['uid']: company for company in E2E_COMPANIES}
    roles = {'owner', 'ceo', 'cfo', 'treasurer', 'accountant'}
    assert len(companies) == len(E2E_COMPANIES)
    assert {event['role'] for event in E2E_EVENTS} == roles <= agent.ROLES.keys()
    assert len(E2E_EVENTS) == 44
    prefix = json.dumps(E2E_EVENTS[:40], ensure_ascii=False, sort_keys=True).encode()
    assert hashlib.sha256(prefix).hexdigest() == 'd61282285cea46cb20fd8411bd5361f147e0b616504a4370260547ccbab12ace'
    news = E2E_EVENTS + E2E_EXTRA_NEWS
    for field in ('id', 'title', 'url', 'text'):
        assert len({event[field] for event in news}) == len(news)
    for company in companies.values():
        assert company['sector'] == taxonomy.sector_of(company['okved'])
    for event in news:
        extract = ranking.ExtractItem.model_validate(event['extract'])
        assert extract.sectors and set(extract.sectors) <= taxonomy.SECTORS.keys()
        assert extract.factors and all(factor.id in taxonomy.FACTORS for factor in extract.factors)
    for event in E2E_EVENTS:
        assert companies[event['uid']]['sector'] in event['extract']['sectors']
        expected = event['expectation']
        assert expected['must_include'] and expected['must_not'] and expected['bank_subject']
        assert expected['bank_coverage'] == ('partial' if expected['bank_examples'] else 'none')
    assert len({companies[event['uid']]['sector'] for event in E2E_EVENTS}) >= 12
    assert sum(bool(event['expectation']['bank_examples']) for event in E2E_EVENTS) >= 8
    assert sum(bool(event['expectation'].get('impact_basis')) for event in E2E_EVENTS) >= 2
    assert {event['expectation']['deadline']['kind'] for event in E2E_EVENTS} == {'explicit', 'action_guidance'}

    screen = E2E_EVENTS[:6]
    assert {event['role'] for event in screen[:5]} == roles
    assert len({companies[event['uid']]['sector'] for event in screen}) == 6
    assert any(event.get('triage', {}).get('bank_note') for event in screen)
    assert any(event.get('clarification') and event['expectation'].get('impact_basis') for event in screen)
    assert any(event['expectation']['deadline']['date'] for event in screen)
    assert any(event['expectation'].get('superseded_or_stale') for event in screen)


@pytest.fixture
def seeded(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return BENCH_NOW.astimezone(tz) if tz else BENCH_NOW.replace(tzinfo=None)

    with TemporaryDirectory() as directory, monkeypatch.context() as patch:
        target = Path(directory) / 'fast.sqlite'
        patch.setattr(config, 'DB_PATH', target)
        patch.setattr(config, 'KB_DIR', config.SERVER_DIR / 'data' / 'kb')
        patch.setattr(db, '_local', threading.local())
        patch.setattr(ranking, 'now', lambda: BENCH_NOW)
        patch.setattr(search, 'datetime', Clock)
        try:
            seed_e2e_db()
            assert Path(db.q1('PRAGMA database_list')['file']).resolve() == target.resolve()
            yield
        finally:
            db.conn().close()
            profile.invalidate_cache()
            search.invalidate()


def test_seed_isolated_and_scoped(seeded):
    assert db.q1('SELECT count(*) AS n FROM companies')['n'] == len(E2E_COMPANIES)
    assert db.q1('SELECT count(*) AS n FROM news')['n'] == len(E2E_EVENTS + E2E_EXTRA_NEWS)
    agro = profile.build('E2E_AGRO')
    assert agro['suppliers']['intra_group'] == 4.2e9
    assert {member['uid'] for member in agro['group']['members']} == {'E2E_AGRO', 'E2E_LOG_P'}
    assert agro['group']['revenue'] == 65.9e9
    assert profile.build('E2E_BEV')['customers']['top'][0]['uid'] == 'E2E_RET_P'
    assert profile.build('E2E_FUEL')['customers']['top'][0]['uid'] == 'E2E_AZS_P'
    assert profile.build('E2E_DEMO')['customers']['n'] == 0
    for event in E2E_EVENTS:
        uid, role, nid = event['uid'], event['role'], event['id']
        clarifications = agent.clar_items(agent.list_clarifications(uid, role, nid))
        assert [item['id'] for item in clarifications] == event['expectation']['user_sources']
        assert [item['text'] for item in clarifications] == ([event['clarification']] if 'clarification' in event else [])
        row = db.q1('SELECT data_json FROM triage WHERE key=? AND news_id=?', (ranking.pkey(uid, role), nid))
        if 'triage' not in event:
            assert row is None
            continue
        card = db.unj(row['data_json'])
        assert card == event['triage']
        assert ranking.TriageItem.model_validate(card).relevant
        if card['bank_ref_id']:
            assert card['bank_note'] and agent._card_bank_item(card, uid, role)['id'] == card['bank_ref_id']
    with pytest.raises(ValueError, match='пустую БД'):
        seed_e2e_db()


def test_second_snapshot_boundary_cases(seeded):
    berth, acceptance, sparse, pump = E2E_EVENTS[40:]
    for event in (berth, acceptance):
        assert 800 <= len(event['text']) <= 1500
    assert 25 <= len(sparse['text']) <= 65
    assert not any(char.isdigit() for char in sparse['title'] + sparse['text'])
    assert sparse['expectation']['deadline']['kind'] == 'action_guidance'

    uid = pump['uid']
    assert db.q1('SELECT revenue,group_id FROM companies WHERE uid=?', (uid,)) == {'revenue': None, 'group_id': None}
    company = profile.build(uid)
    assert company['revenue'] is None
    assert company['group']['n'] == 1 and not company['group']['members']
    assert company['suppliers']['n'] == company['customers']['n'] == 0
    card = db.q1('SELECT data_json FROM triage WHERE key=? AND news_id=?', (ranking.pkey(uid, pump['role']), pump['id']))
    assert ranking.TriageItem.model_validate_json(card['data_json']).due_date == '2026-11-02'
    assert pump['expectation']['deadline']['date'] == '2026-11-09'
    assert '2,4 млн' in pump['clarification'] and '5%' in pump['text']
    assert '120 тыс.' in pump['expectation']['must_include'][0]


def test_bank_retrieval(seeded):
    # Используем входы базового шага fast (включая факторы из реального ранжирования).
    for event in E2E_EVENTS:
        uid, role, nid = event['uid'], event['role'], event['id']
        context = {'uid': uid, 'role': role}
        score = ranking.reasons_for(uid, role, nid)
        args = {'query': event['title'][:180], 'factors': (score or {}).get('factors', [])[:3],
                'sectors': [profile.build(uid)['sector']]}
        hits = tools.call('search_bank_analytics', args, context)['items']
        expected = event['expectation']
        fresh = {hit['id']: hit for hit in hits if not hit['stale']}
        if expected['bank_coverage'] != 'none':
            matches = fresh.keys() & set(expected['bank_examples'])
            assert matches, (nid, list(fresh))
            assert all(fresh[key]['doc_date'] <= BENCH_NOW.date().isoformat() for key in matches)
        elif expected.get('superseded_or_stale') == 'steel-1q21':
            assert any(hit['doc_id'] == 'steel-1q21' and hit['stale'] for hit in hits), nid
            assert not any('прокат' in hit['text'].lower() for hit in fresh.values()), nid
        elif nid == 'e2e_const_cbr':
            outdated = fresh['bank:rate-11sep:t14']  # stale=False в БД, но сценарий уже не сбылся
            assert outdated['doc_date'] == '2026-09-11' and 'пауз' in outdated['text']
            assert 'до 15,0%' in event['text']
            assert not any(hit['doc_date'] >= '2026-10-23' for hit in hits)
        else:
            # В no-bank могут прийти совпадения фактора. Проверяем предмет события,
            # а не придумываем требование hits == []; это лексический smoke, не LLM-судья.
            topic = set(nlp.stems(expected['bank_subject']))
            assert topic
            assert not any(topic <= set(nlp.stems(hit['text'])) for hit in fresh.values()), nid


def test_search_news_finds_companions(seeded):
    for main_id, companion in [('e2e_auto_demand', 'e2e_extra_auto'), ('e2e_pharma_registry', 'e2e_extra_pharma'),
                               ('e2e_agro_algeria', 'e2e_extra_grain')]:
        event = next(event for event in E2E_EVENTS if event['id'] == main_id)
        context = {'uid': event['uid'], 'role': event['role'], 'fast_background': True, 'exclude_news': {main_id}}
        hits = tools.call('search_news', {'query': event['title'], 'days': 14}, context)['items']
        assert 'news:' + companion in {hit['id'] for hit in hits}


def test_seed_refuses_project_path_before_connect(monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(config, 'DB_PATH', config.SERVER_DIR / 'data' / 'alfi.db')
        patch.setattr(db, 'conn', lambda: pytest.fail('Попытка открыть рабочую БД'))
        with pytest.raises(ValueError, match='TemporaryDirectory'):
            seed_e2e_db()
