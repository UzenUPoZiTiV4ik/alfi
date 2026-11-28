"""Короткий разбор за ~10 секунд, оценка влияния в деньгах, срок и иконки карточек."""
from __future__ import annotations

from datetime import datetime, timezone

from app import agent, config, db, ranking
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

    monkeypatch.setattr(agent.llm, "chat_json", fake_chat_json)


def test_fast_insight_is_one_compact_llm_call_with_impact_and_deadline(article, monkeypatch):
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
    fresh = article("fresh", title="Минфин поднимет пошлины на ввоз зерна")
    old = article("old", title="Рынок зерна растёт")
    key = "AAA|cfo"
    now_iso = datetime.now(timezone.utc).isoformat()
    base = {"why": "Отрасль", "kind": "risk", "urgency": 2, "relevant": True}
    db.ex("INSERT INTO triage(key,news_id,data_json,created) VALUES(?,?,?,?)",
          (key, fresh, db.j({**base, "i": 1, "headline": "Пошлины", "impact": "≈ −10 млн ₽ в год", "icon": "customs"}), now_iso))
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
