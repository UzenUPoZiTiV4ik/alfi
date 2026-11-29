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
    db.ex("INSERT INTO demo_feed_picks(uid,role,ids_json,prepared) VALUES(?,?,?,?)",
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


def test_prewarm_only_publishes_complete_role_specific_cards(article, monkeypatch):
    monkeypatch.setattr(config, 'DEMO_MODE', True)
    monkeypatch.setattr(config, 'DEMO_PREWARM_CARDS', True)
    monkeypatch.setattr(config, 'LLM_API_KEY', 'test')
    monkeypatch.setattr(profile, 'demo_cases', lambda: [{'uid': 'AAA'}, {'uid': 'BBB'}])
    for news_id in ('ready', 'rejected', 'no-impact', 'no-date', 'past-date'):
        # Все новости с одним фактором: самая старая («ready») требует добора после отсева.
        article(news_id)
    article('private', owner='AAA')
    article('expired', days=10)
    calls = []
    day = ranking.now().date().isoformat()

    def mock_triage(uid, role, ids, *, background):
        assert background
        calls.extend((uid, role, news_id) for news_id in ids)
        for index, news_id in enumerate(ids, 1):
            item = {'i': index, 'headline': 'Цена зерна растёт', 'why': 'Выручка от зерна зависит от цены.',
                    'kind': 'chance', 'urgency': 2, 'relevant': news_id != 'rejected',
                    'impact': '' if news_id == 'no-impact' else f'Изменение выручки {uid}/{role}',
                    'due_date': {'no-date': None, 'past-date': '2020-01-01'}.get(news_id, day),
                    'bank_ref_id': '', 'bank_note': ''}
            db.ex('INSERT OR REPLACE INTO triage(key,news_id,data_json) VALUES(?,?,?)',
                  (ranking.pkey(uid, role), news_id, db.j(item)))
        return len(ids)

    monkeypatch.setattr(ranking, 'triage', mock_triage)
    ingest.refresh_demo_picks()
    pairs = {(uid, role) for uid in ('AAA', 'BBB') for role in ROLES}
    picks = db.q('SELECT * FROM demo_feed_picks')
    assert {(row['uid'], row['role']) for row in picks} == pairs
    assert all(db.unj(row['ids_json']) == ['ready'] for row in picks)
    assert not any(news_id in {'private', 'expired'} for _, _, news_id in calls)
    for uid, role in pairs:
        feed = ranking.feed(uid, role, use_picks=True, triage_on=False)
        public_cards = [card for card in feed['items'] if not card['user']]
        card, = public_cards
        assert card['impact'].endswith(f'{uid}/{role}') and card['due_date'] == day
        assert not card['has_insight']

    calls.clear()
    ingest.refresh_demo_picks()
    assert not any(news_id in {'ready', 'rejected'} for _, _, news_id in calls)
    assert db.q1('SELECT count(*) n FROM runs')['n'] == 0
    assert db.q1('SELECT count(*) n FROM insights')['n'] == 0


def test_prewarm_budget_failure_keeps_previous_snapshot(article, monkeypatch):
    monkeypatch.setattr(config, 'DEMO_MODE', True)
    monkeypatch.setattr(config, 'DEMO_PREWARM_CARDS', True)
    monkeypatch.setattr(config, 'LLM_API_KEY', 'test')
    monkeypatch.setattr(profile, 'demo_cases', lambda: [{'uid': 'AAA'}])
    monkeypatch.setattr(ranking.llm, 'LLM_MAX_CONCURRENCY', 1)
    article('existing')
    db.ex('INSERT INTO demo_feed_picks(uid,role,ids_json,prepared) VALUES(?,?,?,?)', ('AAA', 'cfo', db.j(['existing']), 'previous'))
    calls = []

    def no_budget(uid, role, ids, *, background):
        calls.append((uid, role))
        raise ranking.llm.BudgetExceeded

    monkeypatch.setattr(ranking, 'triage', no_budget)
    ingest.refresh_demo_picks()
    assert len(calls) == 1
    assert db.q1('SELECT prepared FROM demo_feed_picks WHERE uid=? AND role=?', ('AAA', 'cfo'))['prepared'] == 'previous'


def test_published_demo_feed_rechecks_cards_after_rss_update(article, monkeypatch):
    monkeypatch.setattr(config, 'DEMO_PREWARM_CARDS', True)
    monkeypatch.setattr(config, 'LLM_API_KEY', 'test')
    ready = {'i': 1, 'headline': 'Подорожало зерно', 'why': 'Меняются закупочные цены',
             'kind': 'risk', 'urgency': 2, 'relevant': True, 'impact': 'Рост расходов на закупки',
             'due_date': ranking.now().date().isoformat(), 'bank_ref_id': '', 'bank_note': ''}
    for story in ('updated', 'stable', 'alternative', 'other-role'):
        article(story)
        role = 'ceo' if story == 'other-role' else 'cfo'
        db.ex('INSERT INTO triage(key,news_id,data_json) VALUES(?,?,?)', (f'AAA|{role}', story, db.j(ready)))
    article('own', owner='AAA')
    db.ex('INSERT INTO demo_feed_picks(uid,role,ids_json,prepared) VALUES(?,?,?,?)',
          ('AAA', 'cfo', db.j(['updated', 'stable']), ranking.now().isoformat()))

    def visible():
        feed = ranking.feed('AAA', 'cfo', use_picks=True, browse=True, triage_on=False)
        return {card['id'] for card in feed['items']}

    assert visible() == {'updated', 'stable', 'own'}
    db.ex("DELETE FROM triage WHERE news_id='updated'")
    assert visible() == {'stable', 'own'}
    db.ex("DELETE FROM triage WHERE news_id='stable'")
    assert visible() == {'alternative', 'own'}


def test_25th_ready_card_is_inserted_at_its_rank_without_evicting_or_recalculating(client, auth, article, monkeypatch):
    monkeypatch.setattr(config, 'DEMO_MODE', True)
    monkeypatch.setattr(config, 'DEMO_PREWARM_CARDS', True)
    monkeypatch.setattr(config, 'LLM_API_KEY', 'test')
    monkeypatch.setattr(profile, 'demo_cases', lambda: [{'uid': 'AAA'}])
    monkeypatch.setattr(ranking, 'ROLES', {'cfo': ROLES['cfo']})
    due = ranking.now().date().isoformat()

    def ready(nid, urgency, kind):
        item = {'i': 1, 'headline': 'Изменились цены на зерно', 'why': 'Меняется стоимость закупок',
                'kind': kind, 'urgency': urgency, 'relevant': True, 'impact': 'Изменение цены закупки',
                'due_date': due, 'bank_ref_id': '', 'bank_note': ''}
        db.ex('INSERT INTO triage(key,news_id,data_json) VALUES(?,?,?)', ('AAA|cfo', nid, db.j(item)))

    ids = [article(f'old-{i}') for i in range(24)]
    for i, nid in enumerate(ids):
        ready(nid, 3 if i < 2 else 2, 'risk')
    ready(article('previously-unselected'), 3, 'risk')
    db.ex('INSERT INTO demo_feed_picks(uid,role,ids_json,prepared) VALUES(?,?,?,?)',
          ('AAA', 'cfo', db.j(ids), ranking.now().isoformat()))

    def page(limit=200, offset=0):
        response = client.get(f'/api/feed?limit={limit}&offset={offset}', headers=auth())
        assert response.status_code == 200
        return response.json()

    def signature(row):
        return row['id'], row['impact'], row['due_date'], row['score']

    before = [signature(row) for row in page()['items']]
    assert len(before) == 24
    ranking.prepare_demo_picks()
    assert [signature(row) for row in page()['items']] == before
    ready(article('new'), 3, 'chance')
    article('private-other', owner='BBB')
    # Истечение окна кандидатов и сброс кэша старой новости не вытесняют уже опубликованные карточки.
    db.ex("UPDATE news SET published='2025-01-01' WHERE id LIKE 'old-%'")
    db.ex("DELETE FROM triage WHERE news_id='old-0'")
    ranking.prepare_demo_picks()
    ranking.prepare_demo_picks()
    first = page(24)
    second = page(24, 24)
    assert first['total'] == 25 and first['has_more'] and first['accumulating']
    assert len(second['items']) == 1 and not second['has_more']
    combined = first['items'] + second['items']
    assert combined[2]['id'] == 'new'
    assert [signature(row) for row in combined if row['id'] != 'new'] == before
    assert db.q1('SELECT count(*) n FROM insights')['n'] == 0
    assert db.q1('SELECT count(*) n FROM runs')['n'] == 0
    db.ex("UPDATE news SET user_uid='BBB' WHERE id='old-0'")
    assert 'old-0' not in {row['id'] for row in page()['items']}
