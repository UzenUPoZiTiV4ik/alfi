from datetime import datetime, timedelta

import pytest

from app import config, db, exa, metrics, news, nlp, ranking, search


def test_home_deadlines_public_only_and_nearest_first(client, article, monkeypatch):
    url = "/api/home/deadlines"
    assert client.get(url).status_code == 401
    monkeypatch.setattr(config, "DEMO_MODE", True)
    today = ranking.now().date()
    for offset in [8, -1, 7, 0, 1]:
        deadline = (today + timedelta(days=offset)).isoformat()
        article(str(offset), title=f"Подать заявку до {deadline}", days=12)
    article("rate", title="Официальный курс валюты на сегодня", extract={"effective_date": today.isoformat()})
    article("undated")
    article("private", owner="BBB", title=f"Подать заявку до {today}")
    response = client.get(url)
    assert [item["id"] for item in response.json()["items"]] == ["0", "1", "7"]
    assert [item["due_days"] for item in response.json()["items"]] == [0, 1, 7]
    assert all(item["due_source"] == "news" for item in response.json()["items"])
    assert "no-store" in response.headers["cache-control"]


def test_home_deadlines_personal(client, article, auth):
    today = ranking.now().date()
    article("mine", owner="AAA", title=f"Сдать отчёт не позднее {today:%d.%m.%Y}")
    article("theirs", owner="BBB", title=f"Подать заявку до {today}")
    article("not-a-deadline", owner="AAA", extract={"effective_date": today.isoformat()})
    item, = client.get("/api/home/deadlines", headers=auth()).json()["items"]
    assert item["id"] == "mine" and item["due_source"] == "news"
    assert item["due_date"] == today.isoformat()


@pytest.mark.parametrize("text, expected", [
    ("До 1 декабря нужно передать сведения о мигрантах.", "2026-12-01"),
    ("Срок подачи заявок истекает 30 ноября 2026 года.", "2026-11-30"),
    ("Прогноз погоды до 2 декабря.", None),
    ("Форум пройдёт до 3 декабря. Подать заявку можно на сайте.", None),
    ("Оплатить налог до 30 ноября 2030 года.", None),
    ("Подать заявку до 26 ноября. Торги состоятся 1 декабря.", None),
    ("Сбор документов до 1 декабря отменён.", None),
])
def test_home_deadline_is_action_not_event(text, expected):
    from app.deadlines import nearest_action
    today = datetime(2026, 11, 28).date()
    result = nearest_action("Обзор", text, today, today)
    assert (result[0].isoformat() if result else None) == expected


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


def test_untriaged_card_never_uses_bank_search(article, monkeypatch):
    article("a-cache")
    calls = []

    def refs(*args, **kwargs):
        calls.append(args)
        return []

    monkeypatch.setattr(search, "bank_refs_for", refs)
    for _ in range(2):
        ranking.feed("AAA", "cfo", triage_on=False)
    assert not calls
    db.ex("INSERT INTO kb_docs(id) VALUES('fresh')")
    ranking.feed("AAA", "cfo", triage_on=False)
    assert not calls
    search.invalidate()
    ranking.feed("AAA", "cfo", triage_on=False)
    assert not calls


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


def test_helper_chats_merge_into_alfi(client, auth):
    """Миграция «только Альфи»: переписки помощников сливаются в переписку Альфи, данные команды удаляются."""
    db.kv_set("chat:AAA|cfo|ved", [{"role": "user", "content": "про курс", "ts": "2026-01-02"}])
    db.kv_set("chat:AAA|cfo", [{"role": "user", "content": "общий", "ts": "2026-01-01"}])
    db.kv_set("chat:AAA|cfo|money|news:n1", [{"role": "user", "content": "про ставку", "ts": "2026-01-03"}])
    db.kv_set("team:AAA|cfo", {"ids": ["ved"]})
    with db.transaction() as connection:
        db._drop_helpers(connection)
    assert [m["content"] for m in db.kv_get("chat:AAA|cfo")] == ["общий", "про курс"]
    assert db.kv_get("chat:AAA|cfo|news:n1")[0]["content"] == "про ставку"
    assert db.kv_get("chat:AAA|cfo|ved") is None and db.kv_get("team:AAA|cfo") is None
    titles = [item["title"] for item in client.get("/api/chats", headers=auth()).json()["items"]]
    assert "общий" in titles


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


def test_source_of_url_recognizes_known_sites():
    assert news.source_of_url("https://www.dp.ru/a/2026/11/28/grain") == ("dp", "Деловой Петербург")
    assert news.source_of_url("https://www.consultant.ru/law/hotdocs/1") == ("consultant", "КонсультантПлюс")
    assert news.source_of_url("https://unknown-site.ru/news/1") == ("web", "unknown-site.ru")


def test_ingest_uses_only_rss(monkeypatch):
    called = []

    def fake_feed(feed):
        called.append(feed[0])
        return [], None

    def exa_must_not_be_called(*_, **__):
        raise AssertionError("сбор новостей не должен ходить в Exa")

    monkeypatch.setattr(news, "FEEDS", [("rbc", "РБК", "https://rssexport.rbc.ru/rbcnews/news/30/full.rss")])
    monkeypatch.setattr(news, "fetch_feed", fake_feed)
    monkeypatch.setattr(exa, "_call", exa_must_not_be_called)
    result = news.ingest(extract=False)
    assert result["status"] == "ok"
    assert called == ["rbc"]
    assert not hasattr(news, "fetch_exa")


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
    ing = news.ingest(extract=False)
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


@pytest.mark.parametrize('offset,expected_source', [(-1, 'news'), (1500, 'news'), (1, 'news'), (3, 'ai')])
def test_existing_insight_cannot_replace_current_card_deadline_with_expired_date(article, offset, expected_source):
    today = ranking.now().date()
    current = (today + timedelta(days=1)).isoformat()
    insight_day = (today + timedelta(days=offset)).isoformat()
    news_id = article('due', extract={'effective_date': current})
    insight = {'deadline': {'date': insight_day, 'text': 'Пояснение даты из разбора'}}
    db.ex('INSERT INTO insights(key,news_id,result_json) VALUES(?,?,?)', ('AAA|cfo', news_id, db.j(insight)))
    item, = ranking.feed('AAA', 'cfo', triage_on=False)['items']
    valid = 0 <= offset <= ranking.DUE_MAX_DAYS
    assert item['has_insight']
    assert item['due_date'] == (insight_day if valid else current)
    assert item['due_note'] == (insight['deadline']['text'] if valid else '')
    assert item['due_source'] == expected_source
