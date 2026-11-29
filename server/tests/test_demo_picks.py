from app import config, db, ingest, profile, ranking
from app.taxonomy import ROLES


def test_prepare_all_login_roles_and_refresh(client, auth, article, monkeypatch):
    monkeypatch.setattr(config, "DEMO_MODE", True)
    monkeypatch.setattr(profile, "demo_cases", lambda: [{"uid": "AAA"}, {"uid": "BBB"}])
    for index in range(7):
        article(str(index))
    # Приоритетное событие попадает в подборку независимо от порядка остальных новостей.
    priority_id = article("priority", extract={"materiality": 5, "sectors": ["agro"]})
    article("private", owner="BBB")
    article("expired", days=10)
    rejected = {"i": 1, "headline": "Не касается", "why": "Другая отрасль", "kind": "risk", "urgency": 1, "relevant": False}
    db.ex("INSERT INTO triage(key, news_id, data_json) VALUES('AAA|cfo', ?, ?)", (priority_id, db.j(rejected)))
    ingest.refresh_demo_picks()
    rows = db.q("SELECT uid, role, ids_json FROM demo_feed_picks")
    picks = {(row["uid"], row["role"]): set(db.unj(row["ids_json"])) for row in rows}
    assert set(picks) == {(uid, role) for uid in ("AAA", "BBB") for role in ROLES}
    assert all(ids and not ids.intersection({"private", "expired"}) for ids in picks.values())
    assert priority_id in picks["AAA", "owner"]
    assert priority_id not in picks["AAA", "cfo"]

    def feed_ids(url, role="cfo", uid="AAA"):
        response = client.get(url, headers=auth(uid, role))
        assert response.status_code == 200
        return {item["id"] for item in response.json()["items"]}

    article("new", title="Свежая новость про зерно", extract={"materiality": 5, "sectors": ["agro"]})
    article("own", owner="AAA")
    for role in ("owner", "cfo"):
        assert feed_ids("/api/feed?limit=24", role) == picks["AAA", role] | {"own"}
    assert feed_ids("/api/feed?q=Свежая") == {"new"}
    assert "private" in feed_ids("/api/feed", uid="BBB")

    monkeypatch.setattr(ingest.news, "ingest", lambda: {"status": "ok"})
    ingest.ingest_and_refresh()
    assert "new" in feed_ids("/api/feed?limit=24")
    assert db.q1("SELECT COUNT(*) AS n FROM demo_feed_picks")["n"] == len(picks)


def test_demo_picks_fail_open_and_respect_visibility(client, auth, article, monkeypatch):
    monkeypatch.setattr(config, "DEMO_MODE", True)
    article("public")
    article("older")
    article("foreign", owner="BBB")
    # Even a stale or inconsistent snapshot cannot grant access to another company's news.
    db.ex("INSERT INTO demo_feed_picks VALUES(?,?,?,?)",
          ("AAA", "cfo", db.j(["public", "foreign"]), ranking.now().isoformat()))

    def feed_ids():
        return {item["id"] for item in client.get("/api/feed?limit=24", headers=auth()).json()["items"]}

    assert feed_ids() == {"public"}
    result = client.post("/api/feedback", headers=auth(), json={"kind": "not_relevant", "news_id": "public"})
    assert result.status_code == 200 and not feed_ids()
    client.post("/api/feedback", headers=auth(), json={"kind": "undo", "news_id": "public"})
    assert feed_ids() == {"public"}
    db.ex("DELETE FROM news WHERE id='public'")
    assert feed_ids() == {"older"}
