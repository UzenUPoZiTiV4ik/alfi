"""Короткий разбор за ~10 секунд, оценка влияния в деньгах, срок и иконки карточек."""
from __future__ import annotations

from datetime import datetime, timezone

from app import agent, config, db, profile, ranking
from app.taxonomy import icon_for


def _fast_llm(monkeypatch, synth_result: dict, calls: list):
    monkeypatch.setattr(config, "LLM_API_KEY", "test")
    monkeypatch.setattr(config, "INSIGHT_DEMO", "0")
    monkeypatch.setattr(config, "INSIGHT_MODE", "fast")
    monkeypatch.setattr(agent.llm, "reachable", lambda *a, **k: True)
    monkeypatch.setattr(agent.llm, "budget_state", lambda: {"spent_rub": 0, "soft_rub": 120, "hard_rub": 450, "reserved_rub": 0, "deep_allowed": True})

    def fake_chat_json(msgs, **kw):
        calls.append(kw)
        if kw.get("purpose") == "synth":
            return synth_result, {"model": "m", "cost": 0.02, "ms": 100, "usage": {}}
        raise AssertionError(f"быстрый разбор не должен вызывать {kw.get('purpose')}")

    monkeypatch.setattr(agent.llm, "chat_json_stream", fake_chat_json)


def test_fast_insight_is_one_compact_llm_call_with_impact_and_deadline(article, monkeypatch):
    # A hard-coded model here invalidates A/B and env overrides.
    candidate = 'qwen/qwen3.6-35b-a3b'
    monkeypatch.setitem(config.MODELS, 'fast', candidate)
    monkeypatch.setattr(config, 'FAST_REASONING_EFFORT', 'off')
    nid = article("snt-tariff", title="Новые правила тарифов на электроэнергию для СНТ с 1 января")
    db.ex("UPDATE news SET text=? WHERE id=?", ("Правительство с 01.01.2027 вводит новые тарифы на электроэнергию для СНТ.", nid))
    calls: list = []
    synth = {
        "headline": "Тарифы для СНТ меняются с 1 января",
        "kind": "risk",
        "what_happened": {"summary": "Правительство меняет тарифы для СНТ.",
                          "facts": [{"text": "Новые тарифы с 01.01.2027.", "status": "confirmed", "sources": [f"news:{nid}"]}]},
        "why_it_matters": {"text": "Компания продаёт энергию в регионе.", "sources": ["feat:sector", "feat:region", f"news:{nid}"]},
        # Цифры оценки AI в источниках нет: это расчёт «в теории», он не должен валить проверку цифр
        "impact": {"estimate": "≈ −35–50 млн ₽ в год к выручке", "direction": "negative",
                   "basis": "Около 0,2% выручки при доле СНТ 5%.", "sources": ["feat:revenue", f"news:{nid}"]},
        "deadline": {"date": "2027-01-01", "text": "Новые тарифы вступают в силу [news:x]"},
        "actions": [{"title": "Пересчитать тарифную выручку", "text": "Сверить договоры с СНТ.", "urgency": "now",
                     "sources": [f"news:{nid}"]}],
        "bank_view": {"summary": "", "points": [], "coverage": "none"},
        "confidence": 0.8,
    }
    _fast_llm(monkeypatch, synth, calls)

    run = agent.Run("insight", "AAA", "cfo", nid)
    agent.run_insight(run, force=True)

    assert [c["purpose"] for c in calls] == ["synth"]
    assert calls[0]['role'] == 'fast' and (calls[0].get('model') or config.MODELS[calls[0]['role']]) == candidate
    assert calls[0]['reasoning'] is False
    assert calls[0]["max_tokens"] <= 1800
    saved = agent.cached("AAA", "cfo", nid)
    assert saved["readiness"] == "ready"
    assert saved["impact"]["estimate"] == "≈ −35–50 млн ₽ в год к выручке"
    assert saved["impact"]["direction"] == "negative"
    assert saved["impact"]["basis"] == "Около 0,2% выручки при доле СНТ 5%."
    assert saved["deadline"] == {"date": "2027-01-01", "text": "Новые тарифы вступают в силу"}
    assert not any(rule["id"] == "channels" for rule in saved["rules"])
    step_types = [s["type"] for s in db.q("SELECT type FROM run_steps WHERE run_id=? ORDER BY seq", (run.id,))]
    assert "critic" not in step_types and "draft" not in step_types
    warm = agent.Run('insight', 'AAA', 'cfo', nid)
    agent.run_insight(warm, force=False)
    assert [c['purpose'] for c in calls] == ['synth']
    assert db.q1('SELECT status FROM runs WHERE id=?', (warm.id,))['status'] == 'cached'


def test_fast_repair_is_sequential_and_only_patches_failed_fields(article, monkeypatch):
    nid = article('rates', title='Ставка и инфляция')
    db.exmany('INSERT INTO persons(fid,uid) VALUES(?,?)', [('p', 'AAA'), ('p', 'BBB')])
    calls = []
    synth = {'headline': 'Изменились ставки', 'why_it_matters': {'text': 'Влияет на расходы.',
             'sources': ['feat:sector', 'feat:region']}}
    _fast_llm(monkeypatch, synth, calls)

    def repair(messages, **kw):
        assert [call['purpose'] for call in calls] == ['synth']
        assert kw['purpose'] == 'fast_repair' and kw['max_tokens'] == 700 and kw['single_attempt']
        assert kw['role'] == 'fast' and not kw['reasoning']
        assert agent.trace(kw['run_id'])['steps'][-1]['type'] == 'draft'
        calls.append(kw)
        return {'patch': {'actions': [{'title': 'Сверить договор', 'sources': ['news:rates']}], 'headline': 'Не менять'}}, {}

    monkeypatch.setattr(agent.llm, 'chat_json', repair)
    run = agent.Run('insight', 'AAA', 'owner', nid)
    agent.run_insight(run, force=True)
    trace = agent.trace(run.id)
    assert {'get_bank_forecasts', 'get_linked_companies', 'search_news'} <= {step['tool'] for step in trace['tools'] if step['ok']}
    result = agent.cached('AAA', 'owner', nid)
    assert [call['purpose'] for call in calls] == ['synth', 'fast_repair']
    assert result['headline'] == synth['headline'] and result['readiness'] == 'ready'


def test_partial_cleanup():
    pool = agent.Pool()
    pool.add([{'kind': 'news', 'id': 'news:rate', 'title': 'Ставка'}])
    doc = agent._partial_doc({'headline': 'Ставка [news:rate] снизилась [feat:r'}, 'AAA', set(), pool, 'news:rate')
    assert doc['headline'] == 'Ставка снизилась'
    assert doc['streaming'] and doc['preliminary']


def test_hints_and_bank_freshness_in_stable_context():
    company = profile.build('AAA')
    hints = profile.calc_hints({**company, 'revenue': 12000000, 'suppliers': {'total': 50000, 'top': [{'amount': 32000}]}})
    assert '120 000 ₽/год (10 000 ₽/мес)' in hints and '1% = 500 ₽' in hints and '32 000 ₽' in hints
    pool = agent.Pool()
    pool.add(agent.feat_items(company))
    pool.add([{'id': 'news:x', 'kind': 'news', 'title': 'Ставка', 'published': '2026-11-12'},
              {'id': 'bank:old', 'kind': 'bank', 'title': 'Архив', 'stale': True, 'doc_date': '2024-01-01'},
              {'id': 'bank:a', 'kind': 'bank', 'title': 'Прогноз', 'doc_date': '2026-10-01'},
              {'id': 'bank:b', 'kind': 'bank', 'title': 'Обзор', 'doc_date': '2026-11-13'}])
    ctx = agent.fmt_ctx(pool, company, 'news:x', [], fast=True, card={'impact': '−3 млн ₽'})
    assert 'старше новости на 42 дн.' in ctx and 'свежее новости' in ctx and 'bank:old' not in ctx
    assert ctx.index('ПРОФИЛЬ') < ctx.index('ОРИЕНТИРЫ') < ctx.index('ДАННЫЕ БАНКА') < ctx.index('−3 млн ₽') < ctx.index('НОВОСТИ')


def test_rounding_and_second_feature_need_evidence():
    pool = agent.Pool()
    pool.add([{'id': 'news:a', 'kind': 'news', 'text': 'Рентабельность 9,8%, себестоимость выросла на 18,42%.'},
              {'id': 'feat:region', 'kind': 'feat', 'title': 'Регион', 'text': 'Москва'},
              {'id': 'feat:products', 'kind': 'feat', 'title': 'Продукты', 'text': 'Кредиты'}])
    doc = agent.normalize({'headline': 'Рентабельность около 10%, себестоимость выросла на 18,4%.',
                           'why_it_matters': {'text': 'Кредиты приходится обслуживать.', 'sources': ['feat:region']}})
    def check():
        return {r['id']: r for r in agent.verify(doc, pool, pool.items['news:a']['text'], reasons=[{'feat': 'feat:products'}])}

    rules = check()
    assert rules['numbers']['ok'] and rules['features']['ok']
    doc['headline'] = 'Стоимость 10 млн ₽, рентабельность 11%.'
    assert set(check()['numbers']['unconfirmed']) == {'10', '11'}


def test_card_overlay_requires_current_article_and_clarifications(article, monkeypatch):
    nid = article('sync')
    tri = {'i': 1, 'impact': '−2 млн ₽', 'kind': 'risk', 'due_date': '2027-01-01', 'why': 'Риск',
           'headline': 'Предварительный риск', 'urgency': 2, 'relevant': True}
    db.ex('INSERT INTO triage(key,news_id,data_json,created) VALUES(?,?,?,?)', ('AAA|cfo', nid, db.j(tri), agent.now_iso()))
    db.ex('UPDATE news SET content_hash=? WHERE id=?', ('v1', nid))
    def card():
        return ranking.feed('AAA', 'cfo', triage_on=False)['items'][0]

    assert card()['impact'] == '−2 млн ₽'
    calls = []
    synth = {'headline': 'Условия стали выгоднее', 'kind': 'chance', 'impact': {'estimate': '+3 млн ₽'},
             'deadline': {'date': '2027-02-01', 'text': 'Пересмотр условий'}, 'actions': [{'title': 'Пересчитать', 'sources': ['news:sync']}],
             'why_it_matters': {'text': 'Регион и отрасль.', 'sources': ['feat:region', 'feat:sector']}}
    _fast_llm(monkeypatch, synth, calls)
    fake = agent.llm.chat_json_stream

    def inspect_context(msgs, **kw):
        assert '−2 млн ₽' in msgs[1]['content'] and profile.calc_hints(profile.build('AAA')) in msgs[1]['content']
        return fake(msgs, **kw)

    monkeypatch.setattr(agent.llm, 'chat_json_stream', inspect_context)
    agent.run_insight(agent.Run('insight', 'AAA', 'cfo', nid), force=True)
    current = card()
    assert (current['impact'], current['kind'], current['due_date'], current['due_note']) == ('+3 млн ₽', 'chance', '2027-02-01', 'Пересмотр условий')
    db.ex('UPDATE insights SET clarification_hash=?', ('stale',))
    assert not card()['has_insight'] and card()['impact'] == '−2 млн ₽'
    db.ex("UPDATE insights SET clarification_hash='' ")
    db.ex('UPDATE news SET content_hash=? WHERE id=?', ('v2', nid))
    assert not card()['has_insight'] and card()['kind'] == 'risk'


def test_normalize_accepts_impact_and_deadline_as_plain_strings():
    res = agent.normalize({"kind": "chance", "impact": "+2–3% к выручке", "deadline": "до конца квартала"})
    assert res["impact"]["estimate"] == "+2–3% к выручке"
    assert res["impact"]["direction"] == "positive"
    assert res["deadline"] == {"date": None, "text": "до конца квартала"}
    empty = agent.normalize({"impact": {"estimate": ""}, "deadline": {}})
    assert "impact" not in empty and "deadline" not in empty


def test_icon_follows_the_news_subject_not_only_the_main_factor():
    assert icon_for("Минфин ввёл заградительные пошлины на ввоз стали", "", "metals") == "customs"
    assert icon_for("США расширили санкции против банков", "", "trade") == "sanctions"
    assert icon_for("РЖД поднимет тарифы на перевозку угля", "", "logistics") == "rail"
    assert icon_for("ЦБ сохранил ключевую ставку", "Решение совета директоров", "rate") == "rate"
    # одно случайное слово в лиде не меняет иконку главного фактора
    assert icon_for("ЦБ сохранил ключевую ставку", "Аналитики ждут штрафов", "rate") == "rate"


def test_card_shows_ai_impact_icon_and_requeues_outdated_triage(article, monkeypatch):
    monkeypatch.setattr(config, 'LLM_API_KEY', 'test')
    fresh = article("fresh", title="Минфин поднимет пошлины на ввоз зерна")
    old = article("old", title="Рынок зерна растёт")
    key = "AAA|cfo"
    now_iso = datetime.now(timezone.utc).isoformat()
    base = {"why": "Отрасль", "kind": "risk", "urgency": 2, "relevant": True}
    db.ex("INSERT INTO triage(key,news_id,data_json,created) VALUES(?,?,?,?)",
          (key, fresh, db.j({**base, "i": 1, "headline": "Пошлины", "impact": "≈ −10 млн ₽ в год", "icon": "customs",
                             "bank_ref_id": "", "bank_note": ""}), now_iso))
    db.ex("INSERT INTO triage(key,news_id,data_json,created) VALUES(?,?,?,?)",
          (key, old, db.j({**base, "i": 2, "headline": "Рост рынка", "icon": "unknown-icon"}), now_iso))
    queued: list = []
    monkeypatch.setattr(ranking, "start_triage", lambda uid, role, ids: queued.extend(ids))

    items = {it["id"]: it for it in ranking.feed("AAA", "cfo")["items"]}

    assert items[fresh]["impact"] == "≈ −10 млн ₽ в год"
    assert items[fresh]["icon"] == "customs"
    assert items[fresh]["icon_label"] == "Пошлины и таможня"
    assert items[old]["impact"] == ""
    assert items[old]["icon"] != "unknown-icon"
    assert old in queued and fresh not in queued
