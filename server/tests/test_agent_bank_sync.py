"""Тезис на карточке, в контексте синтеза и в шаблонном разборе."""

import pytest

from app import agent, config, db, profile, ranking, tools


REF_ID = "bank:drinks:t1"
NOTE = "Снижение спроса на напитки важно для планирования закупок сырья."
CHUNK = {
    "id": REF_ID,
    "doc_id": "drinks",
    "doc_title": "Потребительский спрос",
    "doc_date": "2026-08-01",
    "kind": "thesis",
    "page": 2,
    "text": "Спрос на безалкогольные напитки снижается.",
    "quote": "Спрос снижается",
    "quote_verified": True,
    "factors": [],
    "sectors": [],
    "stale": False,
    "url": "/api/kb/pdf/drinks#page=2",
}


def set_triage(nid, ref_id):
    data = {"headline": "Спрос на напитки", "bank_ref_id": ref_id, "bank_note": NOTE}
    db.ex("INSERT INTO triage(key,news_id,data_json,created) VALUES(?,?,?,?)",
          (ranking.pkey("AAA", "cfo"), nid, db.j(data), agent.now_iso()))


@pytest.fixture
def search_noise(monkeypatch):
    items = [{
        "id": f"bank:unrelated:t{index}",
        "kind": "bank",
        "chunk_kind": "thesis",
        "doc_date": "2026-09-01",
        "title": "Отраслевой обзор",
        "text": "Экспорт стали вырос.",
    } for index in range(7)]
    monkeypatch.setitem(tools.IMPL, "search_bank_analytics", lambda *_: {"summary": "Поиск", "items": items})
    monkeypatch.setattr(agent.llm, "budget_state", lambda: {"deep_allowed": True})
    return items


@pytest.mark.parametrize("available", [True, False], ids=["fresh", "discarded"])
def test_run_insight_pins_only_validated_card_source(article, monkeypatch, search_noise, available):
    nid = article("beverages")
    set_triage(nid, REF_ID)
    monkeypatch.setattr(config, "INSIGHT_MODE", "fast")
    monkeypatch.setattr(config, "INSIGHT_DEMO", "0")
    checked = []
    prompts = []

    def lookup(ref_id, uid, role):
        checked.append((ref_id, uid, role))
        return CHUNK if available else None

    def synth(messages, **kwargs):
        prompts.append(messages[1]["content"])
        result = {
            "headline": "Спрос на напитки",
            "why_it_matters": {"text": "Отрасль и регион компании.", "sources": ["feat:sector", "feat:region"]},
            "actions": [{"title": "Проверить контракты", "sources": [f"news:{nid}"]}],
        }
        return result, {"model": "test", "usage": {}, "cost": 0, "ms": 1}

    monkeypatch.setattr(ranking, "fresh_bank_chunk", lookup)
    monkeypatch.setattr(agent.llm, "chat_json_stream", synth)
    run = agent.Run("insight", "AAA", "cfo", nid)
    agent.run_insight(run, force=True)

    assert checked == [(REF_ID, "AAA", "cfo")]
    context, = prompts
    card_line = next(line for line in context.splitlines() if "ОЦЕНКА НА КАРТОЧКЕ ЛЕНТЫ" in line)
    sources = agent.run_state(run.id, "AAA", "cfo")["result"]["sources"]
    assert search_noise[0]["id"] in sources
    if available:
        assert REF_ID in card_line and NOTE in card_line
        assert f"[{REF_ID}]" in context and CHUNK["text"] in context
        assert sources[REF_ID]["kind"] == "bank" and sources[REF_ID]["chunk_kind"] == CHUNK["kind"]
        assert sources[REF_ID]["quote"] == CHUNK["quote"] and sources[REF_ID]["verified"]
        assert sources[REF_ID]["url"] == CHUNK["url"]
    else:
        assert REF_ID not in context and NOTE not in context and REF_ID not in sources
        assert "bank_note" not in card_line and "bank_ref_id" not in card_line


def test_deep_context_reserves_room_for_card_source(monkeypatch, search_noise):
    pool = agent.Pool()
    pool.add(search_noise)
    monkeypatch.setattr(ranking, "fresh_bank_chunk", lambda *_: CHUNK)
    pool.add([agent._card_bank_item({"bank_ref_id": REF_ID}, "AAA", "cfo")])
    monkeypatch.setattr(config, "MAX_BANK_CHUNKS", 1)
    context = agent.fmt_ctx(pool, profile.build("AAA"), None, [], card={"bank_ref_id": REF_ID})
    assert f"[{REF_ID}]" in context and CHUNK["text"] in context
    assert search_noise[0]["id"] not in context


@pytest.mark.parametrize(("ref_id", "chunk"), [("", None), (REF_ID, None), (REF_ID, CHUNK)],
                         ids=["not-selected", "discarded", "confirmed"])
def test_demo_bank_view_never_publishes_raw_search(article, monkeypatch, search_noise, ref_id, chunk):
    nid = article("demo-beverages")
    set_triage(nid, ref_id)
    monkeypatch.setattr(config, "INSIGHT_DEMO", "1")
    monkeypatch.setattr(agent.time, "sleep", lambda *_: None)
    checked = []

    def lookup(ref_id, uid, role):
        checked.append((ref_id, uid, role))
        return chunk

    monkeypatch.setattr(ranking, "fresh_bank_chunk", lookup)
    run = agent.Run("insight", "AAA", "cfo", nid)
    agent.run_insight(run, force=True)
    result = agent.run_state(run.id, "AAA", "cfo")["result"]

    assert checked == ([(ref_id, "AAA", "cfo")] if ref_id else [])
    assert all(item["id"] not in result["sources"] for item in search_noise)
    if chunk:
        assert result["bank_view"] == {
            "summary": NOTE,
            "points": [{"text": CHUNK["text"], "sources": [REF_ID]}],
            "coverage": "partial",
        }
        assert result["sources"][REF_ID]["cited"] is True
    else:
        assert result["bank_view"] == {"summary": "", "points": [], "coverage": "none"}
        assert REF_ID not in result["sources"]
