from datetime import datetime

import pytest

from app import config, db, exa, metrics, news, nlp, ranking, search, team


def test_shared_url_and_company_cluster_boundaries(article, client, auth):
    url = "https://news.test/shared"
    ids = [news.submit("Новая цена на зерно", "Контекст " + owner, url, owner) for owner in ("AAA", "BBB")]
    news.upsert([dict(url=url, title="Новая цена на зерно", text="Общее", source="Вестник", source_id="rss", origin="rss")])
    news.tag_new()
    public = db.q1("SELECT id FROM news WHERE user_uid IS NULL")["id"]
    news.cluster()
    assert len({*ids, public}) == 3
    assert news.submit("Другой заголовок", "", url, "AAA") == ids[0]
    for nid in (public, *ids):
        assert db.q1("SELECT cluster_id FROM news WHERE id=?", (nid,))["cluster_id"] == nid
    assert news.get(ids[0]) is None
    assert news.get(public)["user_uid"] is None
    assert client.get(f"/api/news/{ids[1]}", headers=auth()).status_code == 404
    assert client.get(f"/api/insight/{ids[1]}/stream", headers=auth()).status_code == 404
    assert client.post("/api/chat", headers=auth(), json={"message": "поясни", "news_id": ids[1]}).status_code == 404
    assert ranking.reasons_for("AAA", "cfo", ids[1]) is None
    # Simulate old inconsistent cluster data. Source counts and results stay scoped.
    article("foreign", "BBB", cluster=public)
    article("matching", cluster=public)
    public_card = next(r for r in ranking.candidates("AAA") if r["id"] == public)
    assert public_card["n_sources"] == 2
    assert {r["id"] for r in news.get(public)["cluster"]} == {"matching"}
    assert {r["id"] for r in ranking.candidates("AAA")} == {ids[0], public}
    assert ranking.corpus_stats("AAA")["scanned"] == 3


def test_search_scopes_corpus_before_bm25(article, monkeypatch):
    article("own", "AAA", title="Зерно доступно")
    article("old", "AAA", title="Зерно вчера", days=30)
    article("other", "BBB", title="Зерно чужое")
    article("public", title="Зерно новое")
    captured = []
    original = nlp.BM25

    def capture(docs):
        captured.append(len(docs))
        return original(docs)

    monkeypatch.setattr(nlp, "BM25", capture)
    assert {r["news_id"] for r in search.search_news("зерно", days=5, uid="AAA")} == {"own", "public"}
    assert captured == [2]
    assert [r["news_id"] for r in search.search_news("зерно")] == ["public"]


def test_feedback_idempotence_and_undo(client, auth, article):
    nid = article("feedback", "AAA")

    def post(kind):
        return client.post("/api/feedback", headers=auth(), json={"news_id": nid, "kind": kind}).json()

    useful = post("useful")
    assert useful["state"] == "useful"
    assert useful["weights"]["sector:agro"] == 1.15
    assert post("useful") == useful
    assert post("undo") == useful
    assert post("undo_useful")["weights"]["sector:agro"] == 1
    hidden = post("not_relevant")
    assert hidden["weights"]["sector:agro"] == 0.8
    assert post("not_relevant") == hidden
    assert not client.get("/api/feed", headers=auth()).json()["items"]
    assert post("undo")["state"] == "neutral"
    assert client.get("/api/feed", headers=auth()).json()["items"][0]["feedback_state"] == "neutral"
    assert post("neutral")["weights"]["sector:agro"] == 1
    assert client.post("/api/feedback", headers=auth("BBB"), json={"news_id": nid, "kind": "useful"}).status_code == 404


def test_feed_search_pagination_status_etag(client, auth, article, monkeypatch):
    for i in range(8):
        article(str(i), title=f"Зерно обзор {i}")
    article("other", title="Урожай пшеницы")
    article("invisible", "BBB", title="Зерно обзор компании")
    url = "/api/feed?q=ОБЗОР&limit=3&offset=2"
    page = client.get(url, headers=auth())
    assert page.status_code == 200
    data = page.json()
    assert (data["total"], data["offset"], data["limit"], len(data["items"]), data["has_more"]) == (8, 2, 3, 3, True)
    assert len(client.get("/api/feed?q=обзор&limit=3&offset=7", headers=auth()).json()["items"]) == 1
    with monkeypatch.context() as m:
        m.setattr(ranking, "feed", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("ranked twice")))
        empty = client.get(url, headers={**auth(), "If-None-Match": page.headers["etag"]})
        assert empty.status_code == 304 and empty.content == b""
        assert not client.get("/api/feed/status", headers=auth()).json()["ingest_running"]
    article("extra", title="Обзор цен на зерно")
    changed = client.get(url, headers={**auth(), "If-None-Match": page.headers["etag"]})
    assert changed.status_code == 200 and changed.json()["total"] == 9
    assert len(client.get("/api/feed", headers=auth()).json()["items"]) <= config.FEED_SIZE


def test_bank_ref_cache_reuse_and_invalidation(article, monkeypatch):
    article("a-cache")
    calls = []

    def refs(*args, **kwargs):
        calls.append(args)
        return []

    monkeypatch.setattr(search, "bank_refs_for", refs)
    for _ in range(2):
        ranking.feed("AAA", "cfo", triage_on=False)
    assert len(calls) == 1
    db.ex("INSERT INTO kb_docs(id) VALUES('fresh')")
    ranking.feed("AAA", "cfo", triage_on=False)
    assert len(calls) == 2
    search.invalidate()
    ranking.feed("AAA", "cfo", triage_on=False)
    assert len(calls) == 3


def test_zero_score_own_news_remains_visible(article):
    article("zero", "AAA", title="Новая заметка")
    db.ex("UPDATE news SET tags_json='{}' WHERE id='zero'")
    item, = ranking.feed("AAA", "cfo", triage_on=False)["items"]
    assert item["id"] == "zero" and item["score"] == 0


def test_validates_each_llm_entry_separately(article, monkeypatch):
    ids = [article(str(i), "AAA", extract={"effective_date": 42}) for i in range(3)]
    template = {"i": 1, "headline": "Проверить поставки", "why": "Спрос", "kind": "risk", "urgency": 2, "relevant": True}
    rows = [[], {**template, "i": 0}, {**template, "i": 1, "effective_date": 123},
            {**template, "i": 2, "urgency": "много"}, {**template, "i": 3, "effective_date": "2027-03-01T01:00:00Z"}]
    monkeypatch.setattr(ranking.llm, "chat_json", lambda *_, **__: ({"items": rows}, {}))
    assert ranking.triage("AAA", "cfo", ids) == 2
    cards = {it["id"]: it for it in ranking.feed("AAA", "cfo", triage_on=False)["items"]}
    assert cards["0"]["effective_date"] is None and cards["0"]["triaged"]
    assert cards["1"]["headline"] == "Рынок зерна" and not cards["1"]["triaged"]
    assert cards["2"]["effective_date"] == "2027-03-01"


def test_schedules_and_atomic_rejection(client, auth):
    member = client.get("/api/team", headers=auth()).json()["members"][0]["id"]
    body = {"ids": [member], "schedules": {member: {"frequency": "day", "timezone": "Europe/Moscow"}}}
    saved = client.put("/api/team", json=body, headers=auth()).json()["members"][0]
    assert saved["frequency"] == "day" and saved["timezone"] == "Europe/Moscow"
    assert datetime.fromisoformat(saved["next_run_at"]).hour == 6
    url = f"/api/team/{member}/schedule"
    changed = client.put(url, headers=auth(), json={"frequency": "week", "timezone": "America/New_York"}).json()
    assert datetime.fromisoformat(changed["next_run_at"]).weekday() == 0
    body["schedules"] = {member: {"frequency": "day", "timezone": "Bad/Zone"}}
    assert client.post("/api/team", json=body, headers=auth()).status_code == 422
    assert client.get("/api/team", headers=auth()).json()["members"][0]["frequency"] == "week"
    assert client.put(url, headers=auth(), json={"frequency": "off"}).json()["next_run_at"] is None
    assert team.next_run_at("week", "America/New_York", datetime.fromisoformat("2026-03-06T18:00:00+00:00")) == "2026-03-09T13:00:00+00:00"


def test_smart_feed_search_stems_order_synonyms_and_body(client, auth, article):
    article(
        "rate-cb",
        title="Банк России сохранил ключевую ставку на уровне 18%",
        extract={"summary": "Регулятор оставил ставку без изменений", "entities": ["Банк России"], "key_facts": ["ставка 18%"]},
    )
    article(
        "tax-fns",
        title="Налоговая служба обновила порядок проверок бизнеса",
        extract={"summary": "Новые правила камеральных проверок", "entities": ["ФНС", "Северсталь"], "key_facts": ["НДС 20%"]},
    )
    db.ex("UPDATE news SET text=? WHERE id=?", ("Крупный производитель зерна Агропромхолдинг расширил экспорт в Турцию.", "tax-fns"))

    # Разные падежи и обратный порядок слов + синоним «ЦБ» -> «Банк России»
    res_cb = client.get("/api/feed?q=ставке+ЦБ", headers=auth()).json()
    assert [it["id"] for it in res_cb["items"]] == ["rate-cb"]

    # Поиск по сущности из LLM-разметки (нет в заголовке)
    res_ent = client.get("/api/feed?q=Северстали", headers=auth()).json()
    assert [it["id"] for it in res_ent["items"]] == ["tax-fns"]

    # Поиск по полному тексту новости + синоним ВЭД -> экспорт
    res_body = client.get("/api/feed?q=Агропромхолдинг+ВЭД", headers=auth()).json()
    assert [it["id"] for it in res_body["items"]] == ["tax-fns"]


def test_search_news_uses_extract_entities_and_synonyms(article):
    article(
        "n-rate",
        title="Регулятор оценил инфляционные ожидания",
        extract={"summary": "Банк России прокомментировал ДКП", "entities": ["Банк России"], "key_facts": ["ключевая ставка 18%"]},
    )
    article("n-other", title="Экспорт пшеницы вырос на 10%")
    hits = search.search_news("ЦБ ставка", days=5)
    assert hits and hits[0]["news_id"] == "n-rate"


def test_exa_filters_tenders_and_recognizes_new_sources(monkeypatch):
    captured_kwargs = {}

    def fake_search(q, **kwargs):
        captured_kwargs.update(kwargs)
        return [
            {"url": "https://tendik.ru/tender/eis223/123", "title": "КО №233 Поставка металлопроката", "text": "тендер", "published": None},
            {"url": "https://example.ru/catalog/price/1", "title": "Цены на дизельное топливо в городе", "text": "прайс", "published": None},
            {"url": "https://buh.ru/articles/nalogooblozhenie/", "title": "Налогообложение | БУХ.1С", "text": "раздел", "published": None},
            {"url": "https://www.dp.ru/a/2026/11/28/grain", "title": "Экспорт зерна из портов вырос на 15%", "text": "Полный текст новости", "published": None},
            {"url": "https://www.consultant.ru/law/hotdocs/1", "title": "ФНС утвердила новую форму декларации", "text": "Текст документа", "published": None},
        ]

    monkeypatch.setattr(exa, "search", fake_search)
    items, err = news.fetch_exa("экспорт зерна")
    assert err is None
    assert captured_kwargs["category"] == "news"
    assert "tendik.ru" in captured_kwargs["exclude_domains"]
    assert [(it["source_id"], it["source"]) for it in items] == [
        ("dp", "Деловой Петербург"),
        ("consultant", "КонсультантПлюс"),
    ]


def test_submitted_news_never_enters_shared_pool(client, auth, article, monkeypatch):
    article("pub-1", title="Общая новость рынка зерна")
    before_counts = db.counts()["news"]
    before_state = news.state()["total"]
    before_metrics = metrics.content()

    # Пустой или пробельный владелец не допускается
    with pytest.raises(ValueError):
        news.submit("Заголовок без владельца", "Текст новости", None, "   ")

    r = client.post("/api/news/submit", headers=auth("AAA"), json={
        "title": "Приватное событие только для клиента AAA",
        "text": "Внутреннее сообщение о поставках пшеницы и ставке для AAA.",
    })
    assert r.status_code == 200
    sub_id = r.json()["id"]

    # В общих счётчиках, метриках, состоянии сборщика и публичном поиске новости нет
    assert db.counts()["news"] == before_counts
    assert news.state()["total"] == before_state
    after_metrics = metrics.content()
    assert after_metrics["news_5d"] == before_metrics["news_5d"]
    assert after_metrics["sources"] == before_metrics["sources"]
    assert all(x["news_id"] != sub_id for x in search.search_news("Приватное событие"))
    assert all(x["news_id"] != sub_id for x in search.search_news("Приватное событие", uid="BBB"))
    assert client.get(f"/api/news/{sub_id}", headers=auth("BBB")).status_code == 404
    assert all(it["id"] != sub_id for it in client.get("/api/feed", headers=auth("BBB")).json()["items"])

    # Общий сбор (tag_new, cluster, ingest) не трогает и не считает приватную новость
    monkeypatch.setattr(news, "FEEDS", [])
    monkeypatch.setattr(news, "EXA_QUERIES", [])
    ing = news.ingest(use_exa=False, extract=False)
    assert ing["total"] == before_counts
    assert ing["sources"] == 1  # только источник pub-1, без «Добавлено вами»
    assert db.q1("SELECT cluster_id, user_uid FROM news WHERE id=?", (sub_id,)) == {"cluster_id": sub_id, "user_uid": "AAA"}

    # При этом самому владельцу AAA новость видна в ленте и поиске
    assert any(it["id"] == sub_id for it in client.get("/api/feed", headers=auth("AAA")).json()["items"])
    assert any(x["news_id"] == sub_id for x in search.search_news("Приватное событие", uid="AAA"))


def test_due_date_sources():
    from datetime import date

    today = date(2026, 11, 28)
    # Модель назвала срок раньше даты закона: берём её оценку, причину сохраняем
    ai = ranking.due_for({"due_date": "2026-12-20", "due_note": "подготовиться к закону"}, "2027-01-01", None, 2, today)
    assert (ai["due_date"], ai["due_source"], ai["due_note"], ai["due_days"]) == ("2026-12-20", "ai", "подготовиться к закону", 22)
    # Срок модели совпал с датой из новости: это срок из новости
    assert ranking.due_for({"due_date": "2027-01-01"}, "2027-01-01", None, 2, today)["due_source"] == "news"
    # Модели нет, но в новости будущая дата
    assert ranking.due_for(None, "2027-01-01", None, 1, today)["due_source"] == "news"
    # Дата события в прошлом и срока нет: оценка по срочности от даты публикации
    rule = ranking.due_for(None, "2026-10-01", "2026-11-27T10:00:00+00:00", 2, today)
    assert (rule["due_date"], rule["due_source"]) == ("2026-12-11", "rule")
    # Старая новость со срочностью 3 не уходит в прошлое, а встаёт на сегодня
    assert ranking.due_for(None, None, "2026-10-01T10:00:00+00:00", 3, today)["due_date"] == "2026-11-28"
    # Прошедший срок модели и срок дальше трёх лет отбрасываются
    assert ranking.due_for({"due_date": "2026-11-01"}, None, None, 1, today)["due_source"] == "rule"
    assert ranking.due_for({"due_date": "2035-01-01"}, None, None, 1, today)["due_source"] == "rule"
    assert ranking.TriageItem.model_validate({"i": 1, "headline": "x", "why": "y", "kind": "risk", "urgency": 2,
                                              "relevant": True, "due_date": "2026-13-40"}).due_date is None
