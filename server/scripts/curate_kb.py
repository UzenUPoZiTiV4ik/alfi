"""Офлайн-правка тегов исходного kb.json без публикации банковских текстов.

Применение: python server/scripts/curate_kb.py server/data/kb/kb.json
Правки привязаны к содержимому: другой набор тезисов требует повторной проверки.
"""
import argparse
import hashlib
import json
from pathlib import Path
from tempfile import NamedTemporaryFile


# (суффиксы ID, факторы, отрасли). None сохраняет старые теги, пустая строка удаляет их.
CURATION = {
    "gold-aug26": (
        "04afe345cd232202ecc9534fe5b2b46af356e13ab1093aa71e2a45b3ad6855bd",
        [
            ("t1 t8 t9 t10 t11 f3 f4 f5", "metals", "metals"),
            ("t2 t12", "metals fx", "metals"),
            ("t3", "metals rate fx", "metals"),
            ("t6", "inflation", ""),
            ("t7", "metals budget", "metals"),
            ("t13", "metals budget credit", "metals"),
            ("t14", "metals rate inflation budget", "metals"),
            ("t15", "metals inflation fx rate", "metals"),
            ("f1 f2", "rate", ""),
            ("f6", "budget", ""),
            ("p2-1 p2-2 p2-3 p2-4 p2-5 p2-6 p2-7 p3-1 p3-2 p4-2 p5-2 p5-3 p6-1 p7-1 p7-2", None, "metals"),
        ],
    ),
    "steel-1q21": (
        "0651e4698758f4f686f7fbeca62902bf775823e8a01958d6b4e38e99efbc19bc",
        [
            ("f1 f2 f3 f4 f5 f6 f7 f8 f9 f10 p1-1 p1-2 p1-3 p1-4 p1-5 p1-6 p1-7 p1-8 p2-1 p2-2 p2-3 p3-1 p3-2 p3-3 p3-4", None, "metals"),
        ],
    ),
    "macro-7m26": (
        "e1ef6469fdd7c470bb0a4256176e32a05bd6b39df69854596844f93fbdbfdacc",
        [
            ("f1 f2 f3 f4", "inflation", ""),
            ("f5 f6 f7 f8", "rate", ""),
            ("f9 f10", "fx", ""),
        ],
    ),
    "rate-11sep": (
        "e61c3559ef34318cbadd05cef6e3bb519c6e97123c665f335b3ab18d0a141dd7",
        [
            ("f1 f2 f3 f4", "rate", ""),
            ("f5 f6 f7 f8", "inflation", ""),
            ("f9 f10", "fx", ""),
        ],
    ),
    "consumption": (
        "68c79a009fc2f2b5adbbc3ec20412613df05ca6d8a319b0449422c640a2f7376",
        [
            ("t6", "demand", ""),
            ("f1 f2", "demand", "retail"),
            ("f5 f6", "labor", ""),
            ("f7", "inflation", ""),
            ("f8", "rate", ""),
        ],
    ),
    "macro-1h26": (
        "1df6ec1249be008475c94ee48c16135e5eef97acaef3b40fc89513dc421f5014",
        [
            ("t2 t18", "demand", ""),
            ("t6", "demand trade", ""),
            ("t11", "oil", "fuel"),
            ("t14", "demand", "auto"),
            ("t17", "realty", "construction"),
            ("f3 f4", "inflation", ""),
            ("f5 f6", "rate", ""),
            ("f7", "fx", ""),
            ("f8 f9", "labor", ""),
            ("f10", "demand", "retail"),
            ("f12", "trade", ""),
        ],
    ),
    "fi-3q26": (
        "655846d6f524ee6bb404e528032bdab8574de5d64420051a9e352e7580521b91",
        [
            ("t4", "budget regulation", "finance"),
            ("t11", "credit inflation", "finance"),
            ("t12 f3 f4 f5", "credit", "finance"),
            ("t13", "rate credit", "finance"),
            ("t14", "budget credit", "finance"),
            ("f1 f2", "rate", ""),
        ],
    ),
    "infl-sep": (
        "0ae8c8317779401edb34d42b7486fb55987f42992f9be5bfa24187b7e46118e1",
        [
            ("f1 f2", "inflation", ""),
        ],
    ),
    "bond-14sep": (
        "18decebe7e718a39fb09866251b00c8b85260e6eff8d39ca6d90f3eaeb6345af",
        [
            ("t15 t17", "credit budget", "energy"),
            ("f1", "rate", ""),
            ("f2 f3 f4", "credit", "finance"),
            ("f5", None, "energy"),
        ],
    ),
}


def curate(data: dict) -> int:
    changed = 0
    for doc in data["docs"]:
        doc_id = doc["id"]
        if doc_id not in CURATION:
            continue
        expected_digest, rules = CURATION[doc_id]
        content = [[chunk["id"], chunk["text"], chunk.get("quote") or ""] for chunk in doc["chunks"]]
        raw = json.dumps(content, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if hashlib.sha256(raw).hexdigest() != expected_digest:
            raise ValueError(f"{doc_id}: текст или ID отличаются от проверенной версии. Файл не обновлён.")
        chunks = {chunk["id"]: chunk for chunk in doc["chunks"]}
        for suffixes, factors, sectors in rules:
            for suffix in suffixes.split():
                chunk = chunks[f"bank:{doc_id}:{suffix}"]
                tags = {key: words.split() for key, words in (("factors", factors), ("sectors", sectors)) if words is not None}
                if any(chunk.get(key) != value for key, value in tags.items()):
                    chunk.update(tags)
                    changed += 1
    return changed


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    path = parser.parse_args().path
    data = json.loads(path.read_bytes())
    changed = curate(data)
    if changed:
        with NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as tmp:
            temp_path = Path(tmp.name)
            try:
                json.dump(data, tmp, ensure_ascii=False, indent=1)
                tmp.flush()
                temp_path.chmod(path.stat().st_mode & 0o777)
                temp_path.replace(path)
            finally:
                temp_path.unlink(missing_ok=True)
    print(f"Обновлено фрагментов: {changed}")


if __name__ == "__main__":
    main()
