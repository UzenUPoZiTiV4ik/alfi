"""Сводки за день и неделю: расписание, разборы событий, повторная сборка, прочитанное, API и чат по сводке."""
from datetime import datetime, timedelta, timezone

from app import agent, db, digest, llm


def items_fixture():
    return [
        {"id": "n1", "title": "ЦБ поднял ставку", "headline": "ЦБ поднял ставку до 18%", "kind": "risk", "source": "Интерфакс",
         "url": "https://example.test/n1", "published": "2026-11-28T10:00:00+00:00",
         "lead": "Банк России повысил ключевую ставку. Решение неожиданное.", "why": "Касается вас через: кредиты",
         "main_factor_label": "Ставка ЦБ", "action": "Проверить плавающие кредиты", "urgency": 3, "impact": "до 12 млн ₽ в год",
         "due_date": "2026-12-12"},
        {"id": "n2", "title": "Экспорт зерна растёт", "headline": "Экспорт зерна вырос на 10%", "kind": "chance", "source": "ТАСС",
         "url": "https://example.test/n2", "published": "2026-11-28T12:00:00+00:00",
         "lead": "Экспорт пшеницы за месяц вырос на десять процентов.", "why": "Компания продаёт зерно на экспорт",
         "main_factor_label": "Экспорт", "urgency": 2},
    ]


def window_fixture(read=0):
    return {"from": "2026-11-27T21:00:00+00:00", "to": "2026-11-28T21:00:00+00:00", "stale": False, "total": 2, "read": read}


def test_schedule_due_and_next():
    settings = {"day": {"on": True, "time": "09:00"}, "week": {"on": True, "time": "10:00", "weekday": 4}}
    sunday_morning = datetime(2026, 11, 29, 8, 0, tzinfo=digest.MSK)
    # Дневная ещё не пора, недельная (пятница) уже прошла на этой неделе: догоняем
    assert digest.due_periods(settings, sunday_morning) == ["week"]
    settings["week"]["last"] = digest._cycle("week", sunday_morning)
    assert digest.due_periods(settings, sunday_morning) == []
    after_nine = datetime(2026, 11, 29, 9, 1, tzinfo=digest.MSK)
    assert digest.due_periods(settings, after_nine) == ["day"]
    upcoming = digest.next_runs(settings, sunday_morning)
    assert upcoming["day"].startswith("2026-11-29T09:00")
    assert upcoming["week"].startswith("2026-12-04T10:00")


def test_settings_are_validated_and_isolated(monkeypatch):
    monkeypatch.setattr(digest, "start_build", lambda *args, **kwargs: True)
    saved = digest.save_settings("AAA", "cfo", {"day": {"on": True, "time": "25:99"}, "week": {"on": True, "weekday": 9}})
    assert saved["day"] == {"on": True, "time": "09:00"}
    assert saved["week"]["weekday"] == 0
    assert digest.get_settings("BBB", "cfo")["day"]["on"] is False


def test_card_template_when_model_is_down():
    analysis = digest._analysis_from_card(items_fixture()[0])
    # Служебное «касается вас через» не попадает в разбор, суть берётся из первой фразы новости
    assert analysis["why"] == ""
    assert analysis["what"].startswith("Банк России повысил")
    assert analysis["impact"] == {"estimate": "до 12 млн ₽ в год", "basis": "", "direction": "negative"}
    assert analysis["deadline"]["date"] == "2026-12-12"
    assert analysis["actions"][0]["urgency"] == "now"


def test_model_item_analysis_is_normalized():
    raw = {
        "what": "Ставка выросла — на 2 п.п. [news:n1]",
        "why": "Дороже кредиты",
        "impact": {"estimate": "минус 8 млн ₽", "basis": "ai", "direction": "weird"},
        "deadline": {"date": "12.12.2026", "text": "заседание ЦБ"},
        "actions": [{"title": "Зафиксировать ставку", "urgency": "never"}, {"title": ""}, {"title": "Третий"}],
    }
    analysis = digest._analysis_from_model(raw, items_fixture()[0], "AAA")
    assert "—" not in analysis["what"] and "[news" not in analysis["what"]
    assert analysis["impact"] == {"estimate": "минус 8 млн ₽", "basis": "", "direction": "negative"}
    assert analysis["deadline"] == {"date": "", "text": "заседание ЦБ"}
    assert [a["title"] for a in analysis["actions"]] == ["Зафиксировать ставку"]
    assert analysis["actions"][0]["urgency"] == "week"


def test_build_with_model_reuse_and_read(monkeypatch):
    items = items_fixture()
    monkeypatch.setattr(digest, "pick_items", lambda uid, role, period, exclude=None: (
        [it for it in items if it["id"] not in (exclude or set())], window_fixture(read=len(exclude or ()))))
    monkeypatch.setattr(digest, "_cached_insight", lambda *args: None)
    calls = []

    def fake_llm(messages, **kwargs):
        user = messages[1]["content"]
        calls.append(user)
        if "СОБЫТИЯ ЗА ПЕРИОД" in user:
            return {"headline": "Главное за день", "summary": "Кратко", "order": ["news:n2", "news:n1"],
                    "actions": [{"title": "Проверить контрагентов перед отгрузкой", "urgency": "now", "news": ["news:n2"]}]}, {}
        ids = [nid for nid in ("n1", "n2") if f"[news:{nid}]" in user]
        return {"items": [{"news": f"news:{nid}", "what": f"Суть {nid}", "why": "Важно",
                           "impact": {"estimate": "плюс 5 млн ₽", "basis": "5% выручки", "direction": "positive"},
                           "actions": [{"title": "Подключить факторинг под экспортные поставки", "urgency": "week"}]} for nid in ids]}, {}

    monkeypatch.setattr(llm, "chat_json", fake_llm)
    doc = digest.build("AAA", "cfo", "week")
    assert doc["demo"] is False
    assert [card["id"] for card in doc["items"]] == ["n2", "n1"]
    assert doc["items"][0]["impact"]["basis"] == "5% выручки"
    # Шагам событий и сводки подобраны сервисы банка
    assert doc["items"][0]["actions"][0]["offer"]["id"]
    assert doc["actions"][0]["offer"]["id"]
    assert digest.get_digest("BBB", "cfo", doc["id"]) is None

    # Сводка за сегодня уже есть: кнопка её открывает
    assert digest.fresh_today("AAA", "cfo", "week")["id"] == doc["id"]

    # Обновление на месте: тот же id, прочитанное убрано, уже разобранное событие повторно не разбирается
    digest.save_read("AAA", "cfo", ["n1"])
    calls.clear()
    updated = digest.build("AAA", "cfo", "week")
    assert updated["id"] == doc["id"] and updated["updated"] is True
    assert [card["id"] for card in updated["items"]] == ["n2"]
    assert updated["stats"]["read"] == 1
    assert not any("ЧТО" in call or "СОБЫТИЯ:" in call for call in calls)
    assert len(digest._stored("AAA", "cfo")) == 1

    text, sources = digest.chat_context("AAA", "cfo", doc["id"])
    assert "[news:n2]" in text and {source["id"] for source in sources} == {"news:n2"}


def test_week_digest_is_reused_only_within_days(monkeypatch):
    old = {"id": "old1", "period": "week", "label": "x", "items": [],
           "created": (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()}
    db.kv_set(digest._list_key("AAA", "cfo"), [old])
    assert digest._reusable("AAA", "cfo", "week") is None
    old["created"] = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    db.kv_set(digest._list_key("AAA", "cfo"), [old])
    assert digest._reusable("AAA", "cfo", "week")["id"] == "old1"
    assert digest.fresh_today("AAA", "cfo", "week") is None


def test_chat_list_shows_digest_chats(monkeypatch):
    monkeypatch.setattr(digest, "pick_items", lambda *args, **kwargs: ([], window_fixture()))
    doc = digest.build("AAA", "cfo", "day")
    assert doc["items"] == [] and doc["mood"] == "calm"
    db.kv_set(agent.chat_key("AAA", "cfo", digest_id=doc["id"]), [
        {"role": "user", "content": "Что срочно?", "ts": "2026-11-28T10:00:00+00:00"},
        {"role": "assistant", "content": "Ставка", "ts": "2026-11-28T10:00:01+00:00"},
    ])
    listed = agent.chat_list("AAA", "cfo")
    assert listed[0]["digest_id"] == doc["id"] and listed[0]["title"].startswith("Ежедневная сводка")
    assert digest.delete_digest("AAA", "cfo", doc["id"]) is True
    assert agent.chat_list("AAA", "cfo") == []


def test_api(client, auth, monkeypatch):
    started = []
    monkeypatch.setattr(digest, "start_build", lambda uid, role, period, reason="manual": started.append((uid, period)) or True)
    response = client.get("/api/digests", headers=auth())
    assert response.status_code == 200 and response.json()["items"] == []
    assert client.post("/api/digests", json={"period": "month"}, headers=auth()).status_code == 422
    first = client.post("/api/digests", json={"period": "week", "read": ["n1", "bad id!"]}, headers=auth()).json()
    assert first["status"] == "building" and started == [("AAA", "week")]
    assert digest.get_read("AAA", "cfo") == {"n1", "badid"}
    assert client.put("/api/digests/read", json={"ids": ["n7"]}, headers=auth()).json() == {"ok": True, "n": 1}
    saved = client.put("/api/digests/settings", json={"day": {"on": True, "time": "07:30"}}, headers=auth()).json()
    assert saved["settings"]["day"] == {"on": True, "time": "07:30"}
    monkeypatch.setattr(digest, "pick_items", lambda *args, **kwargs: ([], window_fixture()))
    doc = digest.build("AAA", "cfo", "day")
    # Повторное нажатие в тот же день открывает готовую сводку, а «Обновить» собирает заново
    again = client.post("/api/digests", json={"period": "day"}, headers=auth()).json()
    assert again == {"status": "exists", "id": doc["id"], "period": "day"}
    forced = client.post("/api/digests", json={"period": "day", "force": True}, headers=auth()).json()
    assert forced["status"] == "building"
    assert client.get(f"/api/digests/{doc['id']}", headers=auth()).json()["id"] == doc["id"]
    assert client.get(f"/api/digests/{doc['id']}", headers=auth("BBB")).status_code == 404
    assert client.get(f"/api/chat?digest_id={doc['id']}", headers=auth()).json() == {"items": []}
    assert client.request("DELETE", f"/api/digests/{doc['id']}", headers=auth()).json() == {"ok": True}


def test_incomplete_cached_analysis_is_filled_by_model(monkeypatch):
    items = items_fixture()[:1]
    monkeypatch.setattr(digest, "pick_items", lambda *args, **kwargs: (items, window_fixture()))
    # В кэше разбор без «почему» и без пояснения оценки
    monkeypatch.setattr(digest, "_cached_insight", lambda *args: {"take": "Ставка выросла", "impact": {"value": "минус 3 млн ₽"}})
    monkeypatch.setattr(digest, "_analysis_from_insight", lambda insight, item, uid: {
        "what": "Ставка выросла", "why": "", "impact": {"estimate": "минус 3 млн ₽", "basis": "", "direction": "negative"},
        "deadline": None, "actions": [], "source": "insight"})

    def fake_llm(messages, **kwargs):
        if "СОБЫТИЯ ЗА ПЕРИОД" in messages[1]["content"]:
            raise llm.LLMError("down")
        return {"items": [{"news": "news:n1", "what": "Другое", "why": "Плавающий кредит 200 млн ₽ подорожает",
                           "impact": {"estimate": "минус 4 млн ₽", "basis": "2 п.п. от долга 200 млн ₽", "direction": "negative"}}]}, {}

    monkeypatch.setattr(llm, "chat_json", fake_llm)
    card = digest.build("AAA", "cfo", "day")["items"][0]
    assert card["what"] == "Ставка выросла"
    assert card["why"] == "Плавающий кредит 200 млн ₽ подорожает"
    assert card["impact"]["basis"] == "2 п.п. от долга 200 млн ₽"


def test_legacy_digest_is_rebuilt_not_reopened():
    legacy = {"id": "leg1", "period": "week", "label": "x", "created": datetime.now(timezone.utc).isoformat(),
              "items": [{"id": "n1", "title": "t", "impact": "минус 5 млн ₽"}]}
    db.kv_set(digest._list_key("AAA", "cfo"), [legacy])
    assert digest.fresh_today("AAA", "cfo", "week") is None
    assert digest._reusable("AAA", "cfo", "week")["id"] == "leg1"
