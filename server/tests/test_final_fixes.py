"""Тесты финальных правок по всем 5 замечаниям жюри и критериям устойчивости."""
from __future__ import annotations

import ast
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app import agent, config, dates, db, feedback, ingest, news, nlp, profile, ranking, search, tools


@pytest.fixture(autouse=True)
def deep_insight_mode(monkeypatch):
    """Тесты этого файла проверяют критика и доработку: они есть только в глубоком режиме разбора."""
    monkeypatch.setattr(config, "INSIGHT_MODE", "deep")


def test_dates_validation_and_safe_parsing():
    now_dt = datetime(2026, 10, 26, 12, 0, tzinfo=timezone.utc)
    assert dates.parse_published("2099-01-01T00:00:00Z", now_dt=now_dt) == now_dt.isoformat()
    assert dates.parse_published("1999-05-01T00:00:00Z", now_dt=now_dt) is None
    assert dates.parse_published("25.10.2026", now_dt=now_dt).startswith("2026-10-25T00:00:00+00:00")
    assert dates.normalize_effective_date("2026") is None
    assert dates.normalize_effective_date("2026-10") is None
    assert dates.normalize_effective_date("15.11.2026") == "2026-11-15"
    assert dates.coarse_deadline_label("2026-10") == "в октябре 2026"
    assert dates.coarse_deadline_label("2027") == "в 2027 году"
    # parse_utc_safe не роняет скоринг на битых датах
    assert dates.parse_utc_safe("not-a-date", now_dt) == now_dt
    # Даты в тексте не должны ложно превращаться в дробные числа (23.10.2026 -> 23.1)
    assert nlp.numbers("Решение от 23.10.2026 и отчёт 11.09.2026 (2026-09-11): ставка 14,0%") == ["14"]


def test_consistent_text_tags_and_cache_update(article):
    url = "https://news.test/update-case?utm_source=tg&from=main"
    nid = news.submit("Первичная заметка по зерну", "Короткий текст про зерно.", url, "AAA")
    # Кладём старый кэш триажа и разбора
    db.ex("INSERT INTO triage(key,news_id,data_json,created) VALUES(?,?,?,?)", ("AAA|cfo", nid, '{"i":1}', "2026-10-26"))
    db.ex(
        "INSERT INTO insights(key,news_id,run_id,result_json,confidence,created,content_hash,readiness,clarification_hash) VALUES(?,?,?,?,?,?,?,?,?)",
        ("AAA|cfo", nid, "r1", '{"headline":"старый"}', 0.8, "2026-10-26", "oldhash", "ready", ""),
    )
    # Повторный сабмит того же URL (даже с другими UTM) с обновлённым текстом
    nid2 = news.submit(
        "Обновлённое решение ЦБ по ключевой ставке",
        "ЦБ повысил ключевую ставку до 18%, что усиливает кредитную нагрузку на заёмщиков и меняет условия рефинансирования.",
        "https://news.test/update-case?utm_medium=email",
        "AAA",
    )
    assert nid2 == nid
    row = news.get(nid, uid="AAA")
    assert "rate" in row["tags"]["factors"]
    assert db.q1("SELECT 1 FROM triage WHERE news_id=?", (nid,)) is None
    assert db.q1("SELECT 1 FROM insights WHERE news_id=?", (nid,)) is None


def test_ranking_prioritizes_direct_material_over_noise():
    db.ex(
        "INSERT OR REPLACE INTO companies(uid,sector,okved,okved_name,revenue,region,loa) VALUES(?,?,?,?,?,?,?)",
        ("BEV1", "beverages", "46.34", "Торговля оптовая напитками", 40e9, "г. Москва", 1.0),
    )
    profile.invalidate_cache()
    now_iso = datetime.now(timezone.utc).isoformat()
    # 1) Высокозначимое прямое событие (акциз на напитки)
    db.ex(
        """INSERT INTO news(id,url,title,text,source,source_id,origin,published,fetched,cluster_id,tags_json,extract_json)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
        ("excise", "https://t.test/1", "Введение акцизов на безалкогольные напитки обсудили в Правительстве",
         "Правительство обсуждает новые акцизы на напитки в 2027 году.", "Интерфакс", "interfax", "rss", now_iso, now_iso, "excise",
         db.j({"business": True, "sectors": {"beverages": 2}, "factors": {"tax": 2, "regulation": 1}, "regions": [], "countries": []}),
         db.j({"business": True, "scope": "sector", "event_type": "решение регулятора", "sectors": ["beverages"],
               "factors": [{"id": "tax", "strength": 3}], "materiality": 4})),
    )
    # 2) Мелкий шум чужой отрасли в Москве (банкротство сети АЗС)
    db.ex(
        """INSERT INTO news(id,url,title,text,source,source_id,origin,published,fetched,cluster_id,tags_json,extract_json)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
        ("azs", "https://t.test/2", "Сеть АЗС в Москве потребовали признать банкротом",
         "Кредиторы подали иск о банкротстве сети автозаправок в Москве.", "РБК", "rbc", "rss", now_iso, now_iso, "azs",
         db.j({"business": True, "sectors": {"fuel": 3}, "factors": {"credit": 3}, "regions": ["москв"], "countries": []}),
         db.j({"business": True, "scope": "company_specific", "event_type": "инцидент", "sectors": ["fuel"],
               "factors": [{"id": "credit", "strength": 2}], "materiality": 2})),
    )
    # 3) Лайфстайл-статистика в отрасли напитков (глинтвейн)
    db.ex(
        """INSERT INTO news(id,url,title,text,source,source_id,origin,published,fetched,cluster_id,tags_json,extract_json)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
        ("glint", "https://t.test/3", "В год на одного россиянина приходится до 3 бокалов глинтвейна",
         "Опрос про потребление вина и глинтвейна зимой.", "Retail.ru", "retail", "rss", now_iso, now_iso, "glint",
         db.j({"business": True, "sectors": {"beverages": 1}, "factors": {"demand": 1}, "regions": ["москв"], "countries": []}),
         db.j({"business": True, "scope": "lifestyle", "event_type": "другое", "sectors": ["beverages"],
               "factors": [{"id": "demand", "strength": 1}], "materiality": 1})),
    )
    items = ranking.feed("BEV1", "cfo", triage_on=False)["items"]
    ids = [it["id"] for it in items]
    assert ids[0] == "excise"
    # Шумовые новости либо вообще отсекаются порогом, либо сильно ниже прямого события
    assert "azs" not in ids or ids.index("excise") < ids.index("azs")
    assert "glint" not in ids or ids.index("excise") < ids.index("glint")
    s_exc = ranking.reasons_for("BEV1", "cfo", "excise")["score"]
    s_azs = ranking.reasons_for("BEV1", "cfo", "azs")["score"]
    s_glint = ranking.reasons_for("BEV1", "cfo", "glint")["score"]
    assert s_exc > s_azs * 3 and s_exc > s_glint * 3


def test_verify_opportunity_conditions_and_unconfirmed_numbers():
    pool = agent.Pool()
    pool.add([
        {"id": "feat:sector", "kind": "feat", "title": "Отрасль", "text": "Зерно"},
        {"id": "feat:fts", "kind": "feat", "title": "ВЭД", "text": "Алжир"},
        {"id": "news:n1", "kind": "news", "title": "Экспорт в Алжир вырос на 40%", "text": "Экспорт РФ вырос на 40%."},
    ])
    res = agent.normalize({
        "headline": "Экспорт в Алжир",
        "kind": "chance",
        "what_happened": {"summary": "Экспорт вырос на 40%.", "facts": [{"text": "Рост на 40%", "sources": ["news:n1"]}]},
        "why_it_matters": {"text": "Компания ведёт ВЭД в Алжир и работает с зерном.", "sources": ["feat:sector", "feat:fts", "news:n1"]},
        "impact_channels": [{"factor": "trade", "explanation": "экспорт", "sources": ["news:n1"]}, {"factor": "agro", "explanation": "зерно", "sources": ["news:n1"]}],
        "risks": [{"title": "Риск", "text": "Потери до 999 млн ₽", "sources": ["news:n1"]}],
        "opportunities": [{"title": "Рост", "text": "Выручка компании вырастет на 40%", "conditions": "", "sources": ["news:n1"]}],
        "actions": [{"title": "Проверить квоты", "text": "Сверить экспортные контракты", "sources": ["news:n1"]}],
    })
    rules = {r["id"]: r for r in agent.verify(res, pool, "Экспорт в Алжир вырос на 40%")}
    assert not rules["numbers"]["ok"] and "999" in rules["numbers"]["unconfirmed"]
    assert not rules["opportunity_conditions"]["ok"]
    # Регрессия: пустой why_it_matters={} от модели не должен вызывать KeyError: 'sources'
    empty_res = agent.normalize({"headline": "Тест", "why_it_matters": {}})
    empty_rules = agent.verify(empty_res, pool, "Тест")
    assert any(r["id"] == "features" and not r["ok"] for r in empty_rules)


def test_insight_needs_review_and_preserves_additional_source_urls(article, monkeypatch):
    main_id = article("main1", title="Экспорт зерна и квоты", url="https://news.test/main1")
    extra_id = article("extra1", title="Дополнительная новость про порты", url="https://news.test/extra1")
    # Убеждаемся, что search_news и tools._search_news сохраняют url
    hits = search.search_news("порты", uid="AAA")
    assert hits and hits[0]["url"] == "https://news.test/extra1"
    tool_out = tools.call("search_news", {"query": "порты"}, {"uid": "AAA", "role": "cfo", "run_id": "t1"})
    assert tool_out["items"][0]["url"] == "https://news.test/extra1"

    # Имитируем разбор, в котором после repair всё ещё остались неподтверждённая цифра и противоречие
    monkeypatch.setattr(config, "LLM_API_KEY", "test")
    monkeypatch.setattr(config, "INSIGHT_DEMO", "0")
    monkeypatch.setattr(agent.llm, "reachable", lambda *a, **k: True)
    monkeypatch.setattr(agent.llm, "budget_state", lambda: {"spent_rub": 0, "soft_rub": 120, "hard_rub": 450, "reserved_rub": 0, "deep_allowed": True})

    bad_draft = {
        "headline": "Квоты на зерно", "kind": "risk",
        "what_happened": {"summary": "Обсуждают квоты.", "facts": [{"text": "Потери 777 млрд ₽", "sources": [f"news:{main_id}"]}]},
        "why_it_matters": {"text": "Компания торгует зерном в регионе.", "sources": ["feat:sector", "feat:region", f"news:{main_id}"]},
        "impact_channels": [{"factor": "agro", "explanation": "зерно", "sources": [f"news:{main_id}"]}, {"factor": "trade", "explanation": "экспорт", "sources": [f"news:{main_id}"]}],
        "affected_areas": [{"area": "revenue", "impact": "negative", "effect": "снижение", "sources": [f"news:{main_id}"]}],
        "risks": [{"title": "Квоты", "text": "Убыток 777 млрд ₽", "sources": [f"news:{main_id}"]}],
        "opportunities": [], "bank_view": {"summary": "", "points": [], "coverage": "none"},
        "scenarios": [{"name": "базовый", "text": "Без изменений", "trigger": "решение", "sources": [f"news:{main_id}"]}],
        "actions": [{"title": "Проверить контракты", "text": "Сверить отгрузки", "sources": [f"news:{main_id}"]}],
        "questions": [], "data_gaps": [], "confidence": 0.9,
    }

    def fake_chat_json(msgs, **kw):
        purpose = kw.get("purpose")
        if purpose == "plan":
            return {"goal": "проверить", "hypotheses": [], "steps": [{"tool": "search_news", "args": {"query": "порты"}, "why": "доп источник"}]}, {"model": "m", "cost": 0.01, "usage": {}}
        if purpose == "synth":
            return bad_draft, {"model": "m", "cost": 0.05, "ms": 100, "usage": {}}
        if purpose == "critic":
            return {"verdict": "revise", "scores": {"grounding": 0.3, "personalization": 0.8, "depth": 0.7, "attribution": 0.8, "source_fidelity": 0.5, "no_overclaim": 0.8},
                    "issues": [{"where": "risks", "problem": "неподтверждённая цифра 777", "fix": "убрать"}],
                    "contradictions": ["Источник А говорит о росте квот, источник Б о сокращении"], "missing_data": []}, {"model": "c", "cost": 0.02}
        return {"patch": {}, "changed": []}, {"model": "m", "cost": 0.01}

    monkeypatch.setattr(agent.llm, "chat_json", fake_chat_json)
    run = agent.Run("insight", "AAA", "cfo", main_id)
    agent.run_insight(run, force=True)

    run_row = db.q1("SELECT status FROM runs WHERE id=?", (run.id,))
    assert run_row["status"] == "needs_review"
    saved = agent.cached("AAA", "cfo", main_id)
    assert saved["readiness"] == "needs_review"
    assert saved["confidence"] <= 0.55
    assert "777" in saved["unconfirmed_numbers"]
    assert saved["contradictions"]
    # Дополнительный источник из search_news сохранён вместе со ссылкой URL!
    assert f"news:{extra_id}" in saved["sources"]
    assert saved["sources"][f"news:{extra_id}"]["url"] == "https://news.test/extra1"
    assert saved["sources"][f"news:{extra_id}"]["cited"] is False


def test_chat_scoped_by_event_preserves_refs_and_clarifications(client, auth, article, monkeypatch):
    n1 = article("ev1", title="Ставка ЦБ осталась 14%", url="https://news.test/ev1")
    n2 = article("ev2", title="Пошлины на зерно снижены", url="https://news.test/ev2")
    assert agent.chat_key("AAA", "cfo", n1) != agent.chat_key("AAA", "cfo", n2)
    assert agent.chat_key("AAA", "cfo", n1) != agent.chat_key("BBB", "cfo", n1)

    # Имитируем ответ чата с уточнением пользователя по ev1
    monkeypatch.setattr(agent.llm, "chat", lambda msgs, **kw: {
        "content": f"По оценке Альфи учтено уточнение [user:c1] по событию [news:{n1}].",
        "tool_calls": [], "usage": {}, "cost": 0.01, "model": "m", "ms": 50,
    })
    run = agent.Run("chat", "AAA", "cfo", n1)
    agent.run_chat(run, "Уточню: у нас 80% кредитов по фиксированной ставке")

    h1 = client.get(f"/api/chat?news_id={n1}", headers=auth("AAA")).json()["items"]
    h2 = client.get(f"/api/chat?news_id={n2}", headers=auth("AAA")).json()["items"]
    h_other = client.get(f"/api/chat?news_id={n1}", headers=auth("BBB")).json()["items"]
    assert len(h1) == 2
    assert h2 == [] and h_other == []
    # Ссылки на источники сохранились в истории чата!
    assert f"news:{n1}" in h1[1]["refs"]
    assert h1[1]["refs"][f"news:{n1}"]["url"] == "https://news.test/ev1"
    # Уточнение сохранилось для AAA и недоступно BBB
    clars_a = client.get(f"/api/insight/{n1}/clarifications", headers=auth("AAA")).json()["items"]
    clars_b = client.get(f"/api/insight/{n1}/clarifications", headers=auth("BBB")).json()["items"]
    assert len(clars_a) == 1 and "фиксированной ставке" in clars_a[0]["text"]
    assert clars_b == []

    # Явное добавление уточнения через API сбрасывает старый кэш разбора
    db.ex(
        "INSERT INTO insights(key,news_id,run_id,result_json,confidence,created,content_hash,readiness,clarification_hash) VALUES(?,?,?,?,?,?,?,?,?)",
        ("AAA|cfo", n2, "r2", '{"headline":"старый"}', 0.8, "2026-10-26", "", "ready", ""),
    )
    assert agent.cached("AAA", "cfo", n2) is not None
    resp = client.post(f"/api/insight/{n2}/clarify", headers=auth("AAA"), json={"text": "Наша компания не экспортирует в Азию"})
    assert resp.status_code == 200
    assert agent.cached("AAA", "cfo", n2) is None


def test_http_layer_separated_from_db_ingest_and_feedback_rules():
    """Пункт 5 жюри: в main.py нет сырых SQL-запросов, фоновых потоков загрузки и формул обратной связи."""
    src = Path(__file__).resolve().parents[1] / "app" / "main.py"
    code = src.read_text(encoding="utf-8")
    tree = ast.parse(code)
    forbidden_attrs = {("db", "q"), ("db", "q1"), ("db", "ex"), ("db", "exmany"), ("db", "conn"), ("db", "transaction")}
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            pair = (node.value.id, node.attr)
            if pair in forbidden_attrs:
                found.append(f"{pair[0]}.{pair[1]}:{node.lineno}")
    assert not found, f"Прямые SQL-вызовы в main.py: {found}"
    assert "threading" not in code
    assert "_FEEDBACK_DELTA" not in code
    # Доменные модули реально существуют и работают
    assert feedback.FEEDBACK_DELTA["useful"] > 0
    assert callable(ingest.startup) and callable(ingest.submit_user_news)


def test_feed_places_urgent_risks_and_urgent_items_first(article):
    # Обычная новость с более высоким базовым скором (зерно + ставка + закон, materiality=4 -> urgency=2)
    n_high_normal = article(
        "normal-high",
        title="Обсуждение новых правил рынка зерна и экспорта пшеницы",
        extract={"business": True, "scope": "sector", "event_type": "закон", "sectors": ["agro"],
                 "factors": [{"id": "agro", "strength": 3}, {"id": "trade", "strength": 3}], "materiality": 4},
    )
    # Срочная возможность (urgency=3, kind=chance) с более низким базовым скором
    n_urg_chance = article(
        "urg-chance",
        title="Субсидии на перевозку зерна расширят с завтрашнего дня",
        extract={"business": True, "scope": "sector", "event_type": "прогноз", "sectors": ["agro"],
                 "factors": [{"id": "agro", "strength": 1}], "materiality": 2},
    )
    # Срочный риск (urgency=3, kind=risk) с более низким базовым скором
    n_urg_risk = article(
        "urg-risk",
        title="Введены ограничения на отгрузки зерна через порты",
        extract={"business": True, "scope": "sector", "event_type": "инцидент", "sectors": ["agro"],
                 "factors": [{"id": "agro", "strength": 1}], "materiality": 2},
    )
    # Публичная нерелевантная новость скрывается из ленты, а своя (user_uid) остаётся в самом низу
    n_irrel_pub = article(
        "irrel-pub",
        title="Запрет на вывоз гречихи в соседнем регионе",
        extract={"business": True, "scope": "sector", "event_type": "закон", "sectors": ["agro"],
                 "factors": [{"id": "agro", "strength": 3}], "materiality": 4},
    )
    n_irrel_own = article(
        "irrel-own",
        owner="AAA",
        title="Моя заметка для проверки",
        extract={"business": True, "scope": "sector", "event_type": "другое", "sectors": ["agro"],
                 "factors": [{"id": "agro", "strength": 2}], "materiality": 2},
    )
    key = ranking.pkey("AAA", "cfo")
    now_iso = datetime.now(timezone.utc).isoformat()
    triages = [
        (n_high_normal, {"i": 1, "headline": "Новые правила зерна", "why": "Отрасль", "kind": "risk", "urgency": 2, "relevant": True}),
        (n_urg_chance, {"i": 2, "headline": "Срочные субсидии", "why": "Отрасль", "kind": "chance", "urgency": 3, "relevant": True}),
        (n_urg_risk, {"i": 3, "headline": "Срочные ограничения портов", "why": "Отрасль", "kind": "risk", "urgency": 3, "relevant": True}),
        (n_irrel_pub, {"i": 4, "headline": "Не касается компании", "why": "Другой профиль", "kind": "risk", "urgency": 3, "relevant": False}),
        (n_irrel_own, {"i": 5, "headline": "Своя нерелевантная", "why": "Другой профиль", "kind": "risk", "urgency": 3, "relevant": False}),
    ]
    for nid, data in triages:
        db.ex("INSERT OR REPLACE INTO triage(key,news_id,data_json,created) VALUES(?,?,?,?)", (key, nid, db.j(data), now_iso))

    items = ranking.feed("AAA", "cfo", triage_on=False)["items"]
    ids = [it["id"] for it in items]
    assert n_irrel_pub not in ids
    assert ids == [n_urg_risk, n_urg_chance, n_high_normal, n_irrel_own]
    assert all(0 <= it["relevance"] <= 99 for it in items)


def test_insight_strips_inline_source_tags_and_preserves_sources(article):
    raw = {
        "headline": "Экспорт зерна под риском [feat:sector]",
        "kind": "risk",
        "what_happened": {"summary": "Введён запрет [news:n1].", "facts": [{"text": "Факт по гречихе [news:n1].", "sources": []}]},
        "why_it_matters": {
            "text": "Компания торгует зерном в ОАЭ и Индию [feat:okved][feat:fts], концентрация (82%) [data:customers], а поставщики (14%) [data:suppliers] — риск в сбыте.",
            "sources": [],
        },
        "risks": [{"title": "Сбыт [data:customers]", "text": "Зависимость от покупателя ([data:customers]).", "sources": []}],
        "bank_view": {"summary": "Ставка 14% [bank:b1].", "points": [{"text": "Оценка банка [bank:b1].", "sources": []}]},
    }
    res = agent.normalize(raw)
    assert "[" not in res["headline"]
    assert res["why_it_matters"]["text"] == (
        "Компания торгует зерном в ОАЭ и Индию, концентрация (82%), а поставщики (14%) — риск в сбыте."
    )
    assert set(res["why_it_matters"]["sources"]) == {"feat:okved", "feat:fts", "data:customers", "data:suppliers"}
    assert res["risks"][0]["title"] == "Сбыт"
    assert res["risks"][0]["text"] == "Зависимость от покупателя."
    assert res["risks"][0]["sources"] == ["data:customers"]
    assert res["bank_view"]["summary"] == "Ставка 14%."
    assert res["bank_view"]["points"][0]["text"] == "Оценка банка."
    assert res["bank_view"]["points"][0]["sources"] == ["bank:b1"]

    # Старые закэшированные разборы из БД тоже отдаются без [feat:...]/[data:...]
    nid = article("cached-inline", title="Тест кэша")
    db.ex(
        "INSERT INTO insights(key,news_id,run_id,result_json,confidence,created,content_hash,readiness,clarification_hash) VALUES(?,?,?,?,?,?,?,?,?)",
        ("AAA|cfo", nid, "r_in", db.j({"headline": "Тест", "why_it_matters": {"text": "Выручка [feat:revenue], долг [data:customers].", "sources": ["feat:revenue"]}}), 0.8, "2026-10-26", "", "ready", ""),
    )
    loaded = agent.cached("AAA", "cfo", nid)
    assert loaded["why_it_matters"]["text"] == "Выручка, долг."


def test_critic_sees_full_news_and_full_draft_and_emits_early_draft(article, monkeypatch):
    # Длинная новость (>3000 символов): важный факт в самом конце не должен обрезаться ни для synth, ни для критика
    tail_fact = "Критическая сумма контракта 845 млн ₽ и ставка 16,5% вступают в силу с 18.12."
    long_text = ("Подробный обзор рынка зерна и логистики портов. " * 65) + tail_fact
    nid = article("long-news", title="Экспорт зерна и портовые квоты")
    db.ex("UPDATE news SET text=? WHERE id=?", (long_text, nid))

    # Проверка nlp.numbers: короткая дата «на 18.12» пропускается, а процент «18.12%» остаётся числом
    assert nlp.numbers("Заседание назначено на 18.12, прогноз ставки 14,5%") == ["14.5"]
    assert nlp.numbers("Рост составил на 18.12% за год") == ["18.12"]

    # Проверка _source_body и _src_digest: хвост новости и длинная цитата банка не обрезаются
    pool = agent.Pool()
    pool.add([
        {"id": f"news:{nid}", "kind": "news", "title": "Экспорт", "text": long_text},
        {"id": "bank:b1", "kind": "bank", "title": "Ключевая ставка ЦБ (2026-09-11)",
         "text": ("Анализ ДКП банка. " * 38) + " Цитата: «Ключевая ставка 14,0% до конца года»", "quote": "Ключевая ставка 14,0% до конца года"},
    ])
    digest = agent._src_digest(pool, {f"news:{nid}", "bank:b1"}, main_id=f"news:{nid}")
    assert "845 млн ₽" in digest
    assert "Ключевая ставка 14,0% до конца года" in digest
    assert digest.count("Ключевая ставка 14,0% до конца года") == 1  # цитата не дублируется

    # Проверяем, что run_insight отдаёт событие draft до критика и не вызывает повторного критика при пустом repair
    monkeypatch.setattr(config, "LLM_API_KEY", "test")
    monkeypatch.setattr(config, "INSIGHT_DEMO", "0")
    monkeypatch.setattr(agent.llm, "reachable", lambda *a, **k: True)
    monkeypatch.setattr(agent.llm, "budget_state", lambda: {"spent_rub": 0, "soft_rub": 120, "hard_rub": 450, "reserved_rub": 0, "deep_allowed": True})

    seen_critic_bodies = []
    critic_calls = 0

    def fake_chat_json(msgs, **kw):
        nonlocal critic_calls
        purpose = kw.get("purpose")
        if purpose == "plan":
            return {"goal": "проверить", "steps": []}, {"model": "m", "cost": 0.01, "usage": {}}
        if purpose == "synth":
            return {
                "headline": "Квоты на зерно", "kind": "risk",
                "what_happened": {"summary": "Обзор.", "facts": [{"text": "Контракт 845 млн ₽.", "sources": [f"news:{nid}"]}]},
                "why_it_matters": {"text": "Компания торгует зерном в регионе.", "sources": ["feat:sector", "feat:region", f"news:{nid}"]},
                "affected_areas": [
                    {"area": "revenue", "impact": "negative", "effect": "Снижение выручки", "sources": [f"news:{nid}"]},
                    {"area": "supply", "impact": "negative", "effect": "Задержки отгрузок", "sources": [f"news:{nid}"]},
                ],
                "risks": [{"title": "Риск", "text": "Контракт 845 млн ₽ под риском.", "sources": [f"news:{nid}"]}],
                "opportunities": [], "bank_view": {"summary": "", "points": [], "coverage": "none"},
                "scenarios": [{"name": "базовый", "text": "Умеренно.", "trigger": "решение", "sources": [f"news:{nid}"]}],
                "actions": [{"title": "Проверить отгрузки", "text": "Сверить контракт " + ("детали " * 1200), "urgency": "now", "sources": [f"news:{nid}"]}],
                "questions": ["Вопрос в самом конце JSON?"], "data_gaps": [], "confidence": 0.85,
            }, {"model": "m", "cost": 0.04, "ms": 100, "usage": {}}
        if purpose == "critic":
            critic_calls += 1
            seen_critic_bodies.append(msgs[1]["content"])
            return {"verdict": "ok", "scores": {"grounding": 0.95, "personalization": 0.9, "depth": 0.9, "attribution": 0.9, "source_fidelity": 0.95, "no_overclaim": 0.95},
                    "issues": [], "contradictions": [], "missing_data": []}, {"model": "c", "cost": 0.01}
        return {"patch": {}, "changed": []}, {"model": "m", "cost": 0.01}

    monkeypatch.setattr(agent.llm, "chat_json", fake_chat_json)
    run = agent.Run("insight", "AAA", "cfo", nid)
    agent.run_insight(run, force=True)

    assert critic_calls == 1
    assert "845 млн ₽" in seen_critic_bodies[0]
    assert "Вопрос в самом конце JSON?" in seen_critic_bodies[0]  # длинный JSON (>8500 chars) не обрезался на 7500!
    step_types = [s["type"] for s in db.q("SELECT type FROM run_steps WHERE run_id=? ORDER BY seq", (run.id,))]
    assert "draft" in step_types
    assert step_types.index("draft") < step_types.index("critic") < step_types.index("final")


def test_kb_recency_prefers_newer_bank_forecast_and_verify_allows_skipping_bank():
    db.exmany(
        "INSERT INTO kb_docs(id,file,title,date,kind,pages,summary,stale,meta_json) VALUES(?,?,?,?,?,?,?,?,?)",
        [
            ("consumption", "c.pdf", "Потребление на пике", "2026-08-05", "macro", 3, "", 0, "{}"),
            ("rate-11sep", "r.pdf", "Ключевая ставка ЦБ РФ: пауза на 14,0%", "2026-09-11", "macro", 2, "", 0, "{}"),
            ("gold-aug26", "g.pdf", "Обзор рынка золота", "2026-09-07", "sector", 2, "", 0, "{}"),
        ],
    )
    db.exmany(
        "INSERT INTO kb_chunks VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        [
            ("bank:consumption:f8", "consumption", "forecast", 2,
             "Прогноз Альфа-Банка: Ключевая ставка 13,5% на конец 2026 года", None, 1,
             db.j(["rates"]), db.j([]), "neutral", "2026", "{}"),
            ("bank:rate-11sep:f1", "rate-11sep", "forecast", 1,
             "Прогноз Альфа-Банка: Ключевая ставка 14,0% на конец 2026 года", None, 1,
             db.j(["rates"]), db.j([]), "neutral", "2026", "{}"),
            ("bank:gold-aug26:t1", "gold-aug26", "thesis", 1,
             "Мировые цены на золото выросли на фоне спроса центробанков.", None, 1,
             db.j(["commodities"]), db.j(["metals"]), "neutral", "2026", "{}"),
        ],
    )
    search.invalidate()
    hits = search.search_kb("Прогноз ключевая ставка 2026", k=5, factors=["rates"], session={"uid": "AAA", "role": "cfo"})
    assert len(hits) == 2
    assert hits[0]["doc_id"] == "rate-11sep"
    assert hits[0]["doc_date"] == "2026-09-11"
    assert hits[0]["score"] > hits[1]["score"]

    # В контексте более свежий отчёт банка идёт первым
    pool = agent.Pool()
    pool.add([
        {"id": "news:n1", "kind": "news", "title": "ЦБ взял паузу на 14,0%", "text": "ЦБ сохранил ставку 14,0%."},
        {"id": "bank:consumption:f8", "kind": "bank", "title": "Потребление на пике (2026-08-05), стр. 2",
         "doc_date": "2026-08-05", "chunk_kind": "forecast", "stale": False, "verified": True, "text": "Ставка 13,5%."},
        {"id": "bank:rate-11sep:f1", "kind": "bank", "title": "Ключевая ставка (2026-09-11), стр. 1",
         "doc_date": "2026-09-11", "chunk_kind": "forecast", "stale": False, "verified": True, "text": "Ставка 14,0%."},
    ])
    ctx_txt = agent.fmt_ctx(pool, profile.build("AAA"), "news:n1", [])
    assert ctx_txt.index("bank:rate-11sep:f1") < ctx_txt.index("bank:consumption:f8")

    # Если аналитик осознанно не взял устаревшую аналитику банка (пустой bank_view), правило bank_used не валит проверку
    skipped = agent.normalize({
        "headline": "Пауза ЦБ на 14%",
        "what_happened": {"summary": "ЦБ оставил 14%.", "facts": [{"text": "Ставка 14,0%.", "sources": ["news:n1"]}]},
        "why_it_matters": {"text": "Кредиты компании дорогие.", "sources": ["feat:sector", "feat:region", "news:n1"]},
        "affected_areas": [{"area": "finance", "impact": "negative", "effect": "Ставки не снижаются", "sources": ["news:n1"]},
                           {"area": "revenue", "impact": "mixed", "effect": "Спрос сдержан", "sources": ["news:n1"]}],
        "bank_view": {"summary": "", "points": [], "coverage": "none"},
        "actions": [{"title": "Проверить долг", "text": "Сверить график.", "sources": ["news:n1"]}],
    })
    rules = {r["id"]: r for r in agent.verify(skipped, pool, "ЦБ сохранил ставку 14,0%.")}
    assert rules["bank_used"]["ok"] is True


def test_repair_fetches_fresher_bank_report_on_contradiction(article, monkeypatch):
    nid = article("cb-pause", title="ЦБ РФ 11 сентября сохранил ключевую ставку 14,0%")
    db.ex("UPDATE news SET text=? WHERE id=?", ("ЦБ РФ на заседании 11.09.2026 сохранил ключевую ставку на уровне 14,0%.", nid))
    db.exmany(
        "INSERT INTO kb_docs(id,file,title,date,kind,pages,summary,stale,meta_json) VALUES(?,?,?,?,?,?,?,?,?)",
        [
            ("consumption", "c.pdf", "Потребление на пике", "2026-08-05", "macro", 3, "", 0, "{}"),
            ("rate-11sep", "r.pdf", "Ключевая ставка ЦБ РФ: пауза на 14,0%", "2026-09-11", "macro", 2, "", 0, "{}"),
        ],
    )
    db.exmany(
        "INSERT INTO kb_chunks VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        [
            ("bank:consumption:t11", "consumption", "thesis", 2,
             "Альфа-Банк ожидает два снижения ставки до 13,5% на конец 2026 года.", None, 1,
             db.j(["rates"]), db.j(["agro"]), "neutral", "2026", "{}"),
            ("bank:rate-11sep:t14", "rate-11sep", "thesis", 1,
             "После решения ЦБ 11.09.2026 Альфа-Банк обновил прогноз: ставка 14,0% до конца 2026 вместо прежних 13,5%.", None, 1,
             db.j(["rates"]), db.j([]), "neutral", "2026", "{}"),
        ],
    )
    search.invalidate()
    monkeypatch.setattr(config, "LLM_API_KEY", "test")
    monkeypatch.setattr(config, "INSIGHT_DEMO", "0")
    monkeypatch.setattr(agent.llm, "reachable", lambda *a, **k: True)
    monkeypatch.setattr(agent.llm, "budget_state", lambda: {"spent_rub": 0, "soft_rub": 120, "hard_rub": 450, "reserved_rub": 0, "deep_allowed": True})

    repair_bodies = []
    critic_calls = 0

    def fake_chat_json(msgs, **kw):
        nonlocal critic_calls
        purpose = kw.get("purpose")
        if purpose == "plan":
            return {"goal": "оценить ставку", "steps": []}, {"model": "m", "cost": 0.01, "usage": {}}
        if purpose == "synth":
            return {
                "headline": "Пауза ЦБ на 14,0%", "kind": "risk",
                "what_happened": {"summary": "ЦБ сохранил 14,0%.", "facts": [{"text": "Пауза на 14,0%.", "sources": [f"news:{nid}"]}]},
                "why_it_matters": {"text": "Кредитная нагрузка сохраняется высокой.", "sources": ["feat:sector", "feat:region", f"news:{nid}"]},
                "affected_areas": [
                    {"area": "finance", "impact": "negative", "effect": "Дорогое фондирование", "sources": [f"news:{nid}"]},
                    {"area": "revenue", "impact": "mixed", "effect": "Давление на спрос", "sources": [f"news:{nid}"]},
                ],
                "risks": [{"title": "Стоимость долга", "text": "Ставка 14,0% держит расходы.", "sources": [f"news:{nid}"]}],
                "opportunities": [],
                "bank_view": {
                    "summary": "Альфа-Банк (05.08.2026) ждёт снижения до 13,5%.",
                    "points": [{"text": "Прогноз 13,5% на конец 2026 года.", "sources": ["bank:consumption:t11"]}],
                    "coverage": "partial",
                },
                "scenarios": [{"name": "базовый", "text": "Пауза на 14,0%.", "trigger": "заседание ЦБ", "sources": [f"news:{nid}"]}],
                "actions": [{"title": "Сверить кредиты", "text": "Оценить плавающие ставки.", "sources": [f"news:{nid}"]}],
                "questions": [], "data_gaps": [], "confidence": 0.85,
            }, {"model": "m", "cost": 0.04, "ms": 100, "usage": {}}
        if purpose == "critic":
            critic_calls += 1
            if critic_calls == 1:
                return {
                    "verdict": "revise",
                    "scores": {"grounding": 0.8, "personalization": 0.8, "depth": 0.8, "attribution": 0.7, "source_fidelity": 0.5, "no_overclaim": 0.9},
                    "issues": [{"where": "bank_view", "problem": "устаревший прогноз 05.08.2026", "fix": "заменить или убрать"}],
                    "contradictions": ["Прогноз Альфа-Банка от 05.08.2026 (13,5%) не сверён с решением ЦБ 11.09.2026 (14,0%)"],
                    "missing_data": [],
                }, {"model": "c", "cost": 0.01}
            assert "bank:consumption:t11" not in msgs[1]["content"]
            assert "bank:rate-11sep:t14" in msgs[1]["content"]
            return {
                "verdict": "ok",
                "scores": {"grounding": 0.95, "personalization": 0.9, "depth": 0.9, "attribution": 0.95, "source_fidelity": 0.95, "no_overclaim": 0.95},
                "issues": [], "contradictions": [], "missing_data": [],
            }, {"model": "c", "cost": 0.01}
        if purpose == "repair":
            repair_bodies.append(msgs[1]["content"])
            return {
                "patch": {
                    "bank_view": {
                        "summary": "После паузы ЦБ 11.09.2026 Альфа-Банк обновил прогноз: 14,0% до конца 2026.",
                        "points": [{"text": "Альфа-Банк обновил прогноз ставки до 14,0% до конца 2026 вместо прежних 13,5%.", "sources": ["bank:rate-11sep:t14"]}],
                        "coverage": "full",
                    },
                },
                "changed": ["bank_view"],
            }, {"model": "m", "cost": 0.02}
        return {}, {"model": "m", "cost": 0.0}

    monkeypatch.setattr(agent.llm, "chat_json", fake_chat_json)
    run = agent.Run("insight", "AAA", "cfo", nid)
    agent.run_insight(run, force=True)

    assert repair_bodies and "bank:rate-11sep:t14" in repair_bodies[0]
    saved = agent.cached("AAA", "cfo", nid)
    assert saved["readiness"] == "ready"
    assert saved["contradictions"] == []
    assert saved["bank_view"]["points"][0]["sources"] == ["bank:rate-11sep:t14"]


def test_repair_second_pass_drops_conflicting_outdated_bank_analytics(article, monkeypatch):
    nid = article("cb-oct", title="ЦБ РФ в октябре оставил ставку 14,0%")
    db.ex("UPDATE news SET text=? WHERE id=?", ("На заседании 23.10.2026 ЦБ РФ сохранил ключевую ставку на уровне 14,0%.", nid))
    db.ex(
        "INSERT INTO kb_docs(id,file,title,date,kind,pages,summary,stale,meta_json) VALUES(?,?,?,?,?,?,?,?,?)",
        ("consumption", "c.pdf", "Потребление на пике", "2026-08-05", "macro", 3, "", 0, "{}"),
    )
    db.ex(
        "INSERT INTO kb_chunks VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        ("bank:consumption:t11", "consumption", "thesis", 2,
         "Альфа-Банк ожидает два снижения ставки до 13,5% на конец 2026 года.", None, 1,
         db.j(["rates"]), db.j(["agro"]), "neutral", "2026", "{}"),
    )
    search.invalidate()
    monkeypatch.setattr(config, "LLM_API_KEY", "test")
    monkeypatch.setattr(config, "INSIGHT_DEMO", "0")
    monkeypatch.setattr(agent.llm, "reachable", lambda *a, **k: True)
    monkeypatch.setattr(agent.llm, "budget_state", lambda: {"spent_rub": 0, "soft_rub": 120, "hard_rub": 450, "reserved_rub": 0, "deep_allowed": True})

    repair_calls = 0
    repair_bodies = []

    def fake_chat_json(msgs, **kw):
        nonlocal repair_calls
        purpose = kw.get("purpose")
        if purpose == "plan":
            return {"goal": "оценить ставку", "steps": []}, {"model": "m", "cost": 0.01, "usage": {}}
        if purpose == "synth":
            return {
                "headline": "Ставка ЦБ 14,0%", "kind": "risk",
                "what_happened": {"summary": "ЦБ сохранил 14,0%.", "facts": [{"text": "Ставка 14,0%.", "sources": [f"news:{nid}"]}]},
                "why_it_matters": {"text": "Кредиты компании остаются дорогими.", "sources": ["feat:sector", "feat:region", f"news:{nid}"]},
                "affected_areas": [
                    {"area": "finance", "impact": "negative", "effect": "Ставка 14,0% держит расходы", "sources": [f"news:{nid}"]},
                    {"area": "revenue", "impact": "mixed", "effect": "Охлаждение спроса", "sources": [f"news:{nid}"]},
                ],
                "risks": [{"title": "Долг", "text": "Высокая ставка 14,0%.", "sources": [f"news:{nid}"]}],
                "opportunities": [],
                "bank_view": {
                    "summary": "Альфа-Банк от 05.08.2026 ждёт снижения до 13,5%.",
                    "points": [{"text": "Два снижения до 13,5%.", "sources": ["bank:consumption:t11"]}],
                    "coverage": "partial",
                },
                "scenarios": [{"name": "базовый", "text": "Ставка 14,0%.", "trigger": "ЦБ", "sources": [f"news:{nid}"]}],
                "actions": [{"title": "Проверить график долга", "text": "Сверить платежи.", "sources": [f"news:{nid}"]}],
                "questions": [], "data_gaps": [], "confidence": 0.8,
            }, {"model": "m", "cost": 0.04, "ms": 100, "usage": {}}
        if purpose == "critic":
            if "bank:consumption:t11" in msgs[1]["content"]:
                return {
                    "verdict": "revise",
                    "scores": {"grounding": 0.8, "personalization": 0.8, "depth": 0.8, "attribution": 0.7, "source_fidelity": 0.5, "no_overclaim": 0.9},
                    "issues": [{"where": "bank_view", "problem": "устаревший прогноз банка от 05.08.2026", "fix": "убрать"}],
                    "contradictions": ["Прогноз Альфа-Банка от 05.08.2026 (13,5%) противоречит решению ЦБ 23.10.2026 (14,0%)"],
                    "missing_data": [],
                }, {"model": "c", "cost": 0.01}
            return {
                "verdict": "ok",
                "scores": {"grounding": 0.95, "personalization": 0.9, "depth": 0.9, "attribution": 0.95, "source_fidelity": 0.95, "no_overclaim": 0.95},
                "issues": [], "contradictions": ["не должно попасть при ok"], "missing_data": [],
            }, {"model": "c", "cost": 0.01}
        if purpose == "repair":
            repair_calls += 1
            repair_bodies.append(msgs[1]["content"])
            if repair_calls == 1:
                # Имитируем 1-й проход, который не убрал устаревший прогноз банка
                return {"patch": {"data_gaps": ["Нет нового отчёта банка"]}, "changed": ["data_gaps"]}, {"model": "m", "cost": 0.01}
            # На 2-м проходе устаревший bank:consumption:t11 уже убран из контекста repair
            assert "[bank:consumption:t11]" not in msgs[1]["content"]
            return {
                "patch": {"bank_view": {"summary": "", "points": [], "coverage": "none"}},
                "changed": ["bank_view"],
            }, {"model": "m", "cost": 0.01}
        return {}, {"model": "m", "cost": 0.0}

    monkeypatch.setattr(agent.llm, "chat_json", fake_chat_json)
    run = agent.Run("insight", "AAA", "cfo", nid)
    agent.run_insight(run, force=True)

    assert repair_calls == 2
    assert "УБРАТЬ устаревшую или конфликтующую аналитику банка" in repair_bodies[1]
    saved = agent.cached("AAA", "cfo", nid)
    assert saved["readiness"] == "ready"
    assert saved["contradictions"] == []
    assert saved["bank_view"] == {"summary": "", "points": [], "coverage": "none"}
    assert "bank:consumption:t11" not in saved["sources"]


def test_ranking_prioritizes_important_macro_and_demotes_foreign_or_low_urgency(article):
    db.ex(
        "INSERT OR REPLACE INTO companies(uid,sector,okved,okved_name,revenue,region,loa) VALUES(?,?,?,?,?,?,?)",
        ("FUEL_R", "fuel", "46.71", "Торговля оптовая топливом", 38e9, "г. Москва", 1.0),
    )
    profile.invalidate_cache()
    now_iso = datetime.now(timezone.utc).isoformat()

    def add_news(nid, title, tags, extract):
        db.ex(
            """INSERT INTO news(id,url,title,text,source,source_id,origin,published,fetched,cluster_id,tags_json,extract_json)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (nid, f"https://t.test/{nid}", title, title, "Интерфакс", "interfax", "rss",
             now_iso, now_iso, nid, db.j({"business": True, **tags}), db.j({"business": True, **extract})),
        )

    add_news(
        "ru-ban",
        "Россия продлила запрет на экспорт авиакеросина до весны 2027 года",
        {"sectors": {"fuel": 2}, "factors": {"oil": 2, "trade": 2}, "regions": [], "countries": []},
        {"scope": "macro", "event_type": "другое", "sectors": ["fuel"], "factors": [{"id": "oil", "strength": 3}], "materiality": 5},
    )
    add_news(
        "cb-rate",
        "В ЦБ предупредили, что не будут торопиться со снижением ключевой ставки",
        {"sectors": {"finance": 1}, "factors": {"rate": 2, "inflation": 1}, "regions": [], "countries": []},
        {"scope": "macro", "event_type": "прогноз", "sectors": ["finance"],
         "factors": [{"id": "rate", "strength": 3}, {"id": "inflation", "strength": 2}], "materiality": 5},
    )
    add_news(
        "czech-tax",
        "В Чехии введут чрезвычайный налог на возросшую маржу нефтепереработки",
        {"sectors": {"fuel": 2}, "factors": {"tax": 2, "oil": 2}, "regions": [], "countries": []},
        {"scope": "macro", "event_type": "закон", "sectors": ["fuel"], "factors": [{"id": "tax", "strength": 3}], "materiality": 4},
    )
    add_news(
        "far-plan",
        "К 2030 году в отрасли обещают построить новый терминал хранения топлива",
        {"sectors": {"fuel": 2}, "factors": {"oil": 2}, "regions": [], "countries": []},
        {"scope": "sector", "event_type": "прогноз", "sectors": ["fuel"], "factors": [{"id": "oil", "strength": 2}], "materiality": 3},
    )

    # Проверяем скоринг до триажа: прямое российское событие и макро ЦБ сильно выше внутреннего налога в Чехии
    s_ban = ranking.reasons_for("FUEL_R", "cfo", "ru-ban")["score"]
    s_cb = ranking.reasons_for("FUEL_R", "cfo", "cb-rate")["score"]
    s_cz = ranking.reasons_for("FUEL_R", "cfo", "czech-tax")["score"]
    assert s_ban > s_cb > config.FEED_THRESHOLD
    assert s_cz < s_ban * 0.25

    # Проверяем сортировку после триажа: urgency=2 ("важно") идёт строго выше urgency=1 ("к сведению")
    key = ranking.pkey("FUEL_R", "cfo")
    db.ex("INSERT OR REPLACE INTO triage(key,news_id,data_json,created) VALUES(?,?,?,?)",
          (key, "far-plan", db.j({"i": 1, "headline": "План к 2030", "why": "Отрасль", "kind": "chance", "urgency": 1, "relevant": True}), now_iso))
    db.ex("INSERT OR REPLACE INTO triage(key,news_id,data_json,created) VALUES(?,?,?,?)",
          (key, "cb-rate", db.j({"i": 2, "headline": "Ставка ЦБ остаётся высокой", "why": "Кредиты", "kind": "risk", "urgency": 2, "relevant": True}), now_iso))
    ids = [it["id"] for it in ranking.feed("FUEL_R", "cfo", triage_on=False)["items"]]
    assert ids[0] == "ru-ban"
    assert ids.index("cb-rate") < ids.index("far-plan")
    assert "czech-tax" not in ids or ids.index("cb-rate") < ids.index("czech-tax")
