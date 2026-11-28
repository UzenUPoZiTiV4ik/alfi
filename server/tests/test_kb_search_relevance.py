import json
from pathlib import Path

import pytest

from app import config, db, kb, search
from scripts.curate_kb import curate


PACKAGED_KB = Path(__file__).resolve().parents[1] / "data" / "kb"
SESSION = {"uid": "AAA", "role": "cfo"}


@pytest.fixture
def case_kb(monkeypatch):
    if not (PACKAGED_KB / "kb.json").is_file():
        pytest.skip("Закрытые материалы кейса не входят в репозиторий")
    monkeypatch.setattr(config, "KB_DIR", PACKAGED_KB)


def write_source(*docs):
    config.KB_DIR.mkdir(exist_ok=True)
    (config.KB_DIR / "kb.json").write_text(json.dumps({"docs": docs}), encoding="utf-8")


def document(doc_id, *chunks, **overrides):
    return {"id": doc_id, "file": f"{doc_id}.pdf", "title": doc_id, "chunks": chunks, **overrides}


def thesis(chunk_id, text, sectors=(), kind="thesis"):
    return {"id": chunk_id, "kind": kind, "text": text, "sectors": list(sectors), "factors": ["trade"]}


def test_gold_reserves_are_metals_not_foreign_trade(case_kb):
    kb.ensure_loaded()
    for suffix in ("t9", "t12", "f3", "p7-1"):
        chunk = kb.chunk(f"bank:gold-aug26:{suffix}")
        assert chunk["sectors"] == ["metals"]
        assert "trade" not in chunk["factors"]
    assert kb.chunk("bank:gold-aug26:t5")["sectors"] == []  # решение ФРС, а не цена золота


@pytest.mark.parametrize("find", [search.bank_refs_for, search.bank_candidates_for])
def test_buckwheat_export_finds_crop_analysis_not_gold(case_kb, find):
    results = find(["trade", "regulation"], ["agro", "food"], "Запрет экспорта гречихи на полгода", SESSION, k=100)
    assert any(hit["id"] == "bank:infl-sep:t9" for hit in results)
    assert all(hit["doc_id"] != "gold-aug26" for hit in results)


def test_bank_candidates_find_fresh_russian_inflation_analysis(case_kb):
    results = search.bank_candidates_for(
        ["inflation", "rate"], ["beverages"], "ЦБ обеспокоен ускорением устойчивой инфляции в России", SESSION,
    )
    assert 1 <= len(results) <= 3
    assert any(hit["kind"] == "thesis" and "устойчив" in hit["text"].lower() for hit in results)
    assert all(not hit["stale"] and hit["kind"] in {"thesis", "forecast"} for hit in results)
    assert set(results[0]) == {
        "id", "doc_id", "doc_title", "doc_date", "kind", "page", "text", "quote", "quote_verified",
        "factors", "sectors", "stance", "horizon", "stale", "score", "url",
    }


@pytest.mark.parametrize("find", [search.bank_refs_for, search.bank_candidates_for])
def test_news_references_require_query_terms_and_compatible_sectors_before_limit(find):
    query = "Запрет экспорта гречихи"
    docs = [
        document("public", thesis("sector-conflict", query, ["metals"]),
                 thesis("expansion-only", "Изменились пошлины на импорт", ["agro"]),
                 thesis("macro", "Экспорт гречихи сократился"),
                 thesis("forecast", "Прогноз экспорта гречихи", kind="forecast"),
                 thesis("ocr", query, kind="para"), title=query),
        document("private", thesis("secret", query), meta={"company_uids": ["BBB"]}),
        document("archived", thesis("stale", query), stale=True),
    ]
    write_source(*docs)
    results = find(["trade"], ["agro"], query, SESSION, k=100)
    expected = {"macro", "forecast"} if find is search.bank_candidates_for else {"macro"}
    assert {hit["id"] for hit in results} == expected
    assert find(["trade"], ["agro"], query, SESSION, k=1) == results[:1]
    assert find(["trade"], ["agro"], "", SESSION) == []


def test_auto_reload_by_file_content_and_preserve_direct_fixture_changes():
    source = document("test", thesis("test:t1", "Квота на импорт"))
    write_source(source)
    kb.ensure_loaded()
    assert search.bank_candidates_for(["trade"], [], "импорт", SESSION)
    initial_revision = db.kb_revision()
    write_source(source)
    kb.ensure_loaded()
    assert db.kb_revision() == initial_revision

    write_source(document("test", thesis("test:t2", "Запрет на экспорт"), title="Обновлённый обзор"))
    hits = search.bank_candidates_for(["trade"], [], "экспорт", SESSION)
    assert [item["id"] for item in hits] == ["test:t2"]
    assert hits[0]["doc_title"] == "Обновлённый обзор"
    assert kb.chunk("test:t1") is None

    db.ex("UPDATE kb_chunks SET text='Фикстура' WHERE id='test:t2'")
    kb.ensure_loaded()
    assert kb.chunk("test:t2")["text"] == "Фикстура"
    (config.KB_DIR / "kb.json").unlink()
    kb.ensure_loaded()
    assert kb.chunk("test:t2")["text"] == "Фикстура"


def test_first_auto_reload_adopts_old_import_but_not_unrelated_rows():
    write_source(document("bank", thesis("bank:t1", "Изменённый тезис")))
    db.ex("INSERT INTO kb_docs(id,file) VALUES('bank','bank.pdf')")
    db.ex("INSERT INTO kb_chunks(id,doc_id,text) VALUES('fixture','bank','Тестовый тезис')")
    kb.ensure_loaded()
    assert kb.chunk("fixture")["text"] == "Тестовый тезис"
    db.ex("UPDATE kb_chunks SET id='bank:t1'")
    kb.ensure_loaded()
    assert kb.chunk("bank:t1")["text"] == "Изменённый тезис"


def test_readonly_db_serves_last_import_then_catches_up_when_writable():
    write_source(document("bank", thesis("bank:t1", "Прежний тезис")))
    kb.ensure_loaded()
    write_source(document("bank", thesis("bank:t1", "Новый тезис")))
    db.conn().execute("PRAGMA query_only=ON")
    try:
        kb.ensure_loaded()
        assert kb.chunk("bank:t1")["text"] == "Прежний тезис"
    finally:
        db.conn().execute("PRAGMA query_only=OFF")
    kb.ensure_loaded()
    assert kb.chunk("bank:t1")["text"] == "Новый тезис"


def test_overlay_restores_reviewed_tags_and_is_idempotent(case_kb):
    data = json.loads((PACKAGED_KB / "kb.json").read_bytes())
    assert curate(data) == 0
    gold = next(doc for doc in data["docs"] if doc["id"] == "gold-aug26")
    china = next(chunk for chunk in gold["chunks"] if chunk["id"] == "bank:gold-aug26:t9")
    china.update(factors=["fx", "trade"], sectors=[])
    assert curate(data) == 1
    assert china["sectors"] == ["metals"] and "trade" not in china["factors"]


def test_overlay_refuses_regenerated_docs_with_reused_chunk_ids():
    with pytest.raises(ValueError, match="gold-aug26"):
        curate({"docs": [document("gold-aug26", thesis("bank:gold-aug26:t9", "Новый текст"))]})
