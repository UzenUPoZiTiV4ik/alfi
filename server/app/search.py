"""Поиск по новостям и базе знаний: BM25 по стемам с бустами.

Индексы строятся лениво в памяти и сбрасываются после сбора новостей (invalidate).
"""
from __future__ import annotations

import math
import threading
from datetime import datetime, timedelta, timezone

from . import dates, db, kb, nlp, security
from .taxonomy import FACTORS, SECTORS, SOURCE_TRUST

QUERY_SYNONYMS: dict[str, list[str]] = {
    "цб": ["банк россии", "центробанк"],
    "центробанк": ["цб", "банк россии"],
    "дкп": ["ключевая ставка", "денежно-кредитная"],
    "ндс": ["налог"],
    "ндфл": ["налог"],
    "фнс": ["налоговая", "налог"],
    "вэд": ["экспорт", "импорт", "таможня"],
    "таможн": ["вэд", "пошлина"],
    "фас": ["антимонопольный"],
    "ржд": ["железнодорожный", "грузоперевозки"],
    "жкх": ["тариф", "электроэнергия"],
    "мсп": ["малый бизнес", "предприниматель"],
    "ип": ["предприниматель"],
    "it": ["айти", "софт", "программный"],
    "айти": ["it", "софт", "программный"],
    "айт": ["it", "софт", "программный"],
    "ритейл": ["розница", "ретейл", "маркетплейс"],
    "ретейл": ["розница", "ритейл", "маркетплейс"],
    "нефт": ["brent", "urals", "топливо"],
    "валют": ["рубль", "доллар", "юань"],
    "курс": ["рубль", "доллар", "юань"],
    "стройк": ["строительство", "застройщик", "жилье"],
    "жил": ["ипотека", "недвижимость", "застройщик"],
    "кадр": ["рынок труда", "зарплата", "персонал"],
}

_lock = threading.Lock()
_generation = 0
_kb: dict | None = None

# Период, направление изменения и подпись прогноза сами по себе не связывают две новости.
_BANK_NOISE = set(nlp.stems(
    "январь февраль март апрель май июнь июль август сентябрь октябрь ноябрь декабрь "
    "год месяц день неделя квартал полугодие рост вырос снизился снижение повышение "
    "уровень показатель данные прогноз альфа банк россия рф российский"
))


def invalidate() -> None:
    global _kb, _generation
    with _lock:
        _generation += 1
        _kb = None


def generation() -> tuple:
    with _lock:
        return (_generation, db.kb_revision())


def _kb_doc_date(raw: str | None) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        try:
            dt = datetime.strptime(s[:10], "%Y-%m-%d")
        except ValueError:
            return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _kb_index() -> dict:
    global _kb
    kb.ensure_loaded()
    with _lock:
        revision = db.kb_revision()
        if _kb is None or _kb["revision"] != revision:
            rows = db.q("""SELECT c.id, c.doc_id, c.kind, c.page, c.text, c.quote, c.quote_verified, c.factors_json, c.sectors_json,
                                  c.stance, c.horizon, d.title doc_title, d.date doc_date, d.stale, d.meta_json
                           FROM kb_chunks c JOIN kb_docs d ON d.id=c.doc_id""")
            chunks = [nlp.stems(f"{r['text']} {r['quote'] or ''}") for r in rows]
            docs = [words + nlp.stems(row['doc_title']) for words, row in zip(chunks, rows)]
            row_dates = [_kb_doc_date(r.get("doc_date")) for r in rows]
            newest_date = max((dt for dt, r in zip(row_dates, rows) if dt is not None and not r["stale"]), default=None)
            _kb = {"revision": revision, "rows": rows, "bm": nlp.BM25(docs), "chunk_bm": nlp.BM25(chunks),
                   "dates": row_dates, "newest_date": newest_date}
        return _kb


def expand(query: str, factors: list[str] | None = None, sectors: list[str] | None = None) -> list[str]:
    """Запрос + названия и ключевые слова факторов и отраслей (лексический поиск без эмбеддингов)."""
    q = nlp.stems(query)
    for f in factors or []:
        if f in FACTORS:
            q += nlp.stems(FACTORS[f]["label"]) + nlp.stems(" ".join(FACTORS[f]["words"][:5]))
    for s in sectors or []:
        if s in SECTORS:
            q += nlp.stems(SECTORS[s]["label"]) + nlp.stems(" ".join(SECTORS[s]["words"][:4]))
    return q


def _query_terms(query: str) -> tuple[list[tuple[str, str, list[list[str]]]], list[str], list[str]]:
    """Разбирает запрос на смысловые термины (сырой токен, стем, фразы-синонимы) + списки стемов."""
    raw_tokens = [t.replace("ё", "е") for t in nlp.tokens(query)]
    content = [t for t in raw_tokens if t not in nlp.STOP and len(t) >= 2] or [t for t in raw_tokens if len(t) >= 2] or raw_tokens
    terms: list[tuple[str, str, list[list[str]]]] = []
    primary: list[str] = []
    expanded: list[str] = []
    seen: set[str] = set()
    for tok in content:
        st = nlp.stem(tok)
        if st in seen:
            continue
        seen.add(st)
        syns = QUERY_SYNONYMS.get(tok) or QUERY_SYNONYMS.get(st) or []
        syn_phrases = [nlp.stems(p) for p in syns if nlp.stems(p)]
        terms.append((tok, st, syn_phrases))
        primary.append(st)
        for phrase in syn_phrases:
            expanded.extend(phrase)
    return terms, primary, expanded


def _extract_fields(row: dict) -> tuple[str, list[str], list[str], list[str]]:
    ext = db.unj(row.get("extract_json"), {}) or {}
    tags = db.unj(row.get("tags_json"), {}) or {}
    summary = str(ext.get("summary") or "")
    entities = [str(e) for e in (ext.get("entities") or []) if e]
    facts = [str(k) for k in (ext.get("key_facts") or []) if k]
    sec_ids = list(ext.get("sectors") or []) + list((tags.get("sectors") or {}).keys())
    fac_ids = [f["id"] for f in (ext.get("factors") or []) if isinstance(f, dict) and f.get("id")] + list((tags.get("factors") or {}).keys())
    labels = [SECTORS[s]["label"] for s in dict.fromkeys(sec_ids) if s in SECTORS] + [FACTORS[f]["label"] for f in dict.fromkeys(fac_ids) if f in FACTORS]
    return summary, entities, facts, labels


def search_news(query: str, k: int = 8, days: int | None = 14, exclude: set[str] | None = None,
                uid: str | None = None, *, headline_first: bool = False) -> list[dict]:
    now_dt = datetime.now(timezone.utc)
    since = (now_dt - timedelta(days=days)).isoformat() if days else ""
    visible, args = db.news_visibility_clause(uid)
    if headline_first:
        # Быстрый фоновый поиск: не строим полный BM25-корпус по тысячам посторонних статей.
        titles = db.q(f"SELECT id,title FROM news WHERE {visible} AND published>=? ORDER BY published DESC",
                      (*args, since))
        words = set(nlp.stems(query))
        scored = [(len(words.intersection(nlp.stems(row['title']))), row['id']) for row in titles
                  if row['id'] not in (exclude or ())]
        shortlist = [nid for score, nid in sorted(scored, key=lambda item: -item[0])[:32] if score]
        if not shortlist:
            return []
        visible += ' AND id IN (' + ','.join('?' for _ in shortlist) + ')'
        args = (*args, *shortlist)
    rows = db.q(f"""SELECT id,url,title,text,source,source_id,published,cluster_id,user_uid,extract_json,tags_json FROM news
                    WHERE {visible} AND COALESCE(published,'') >= ? ORDER BY published DESC""", (*args, since))
    docs: list[list[str]] = []
    summaries: list[str] = []
    haystacks: list[str] = []
    for row in rows:
        summary, entities, facts, labels = _extract_fields(row)
        summaries.append(summary)
        body = (row["text"] or "")[:2000]
        doc = (
            nlp.stems(row["title"]) * 3
            + nlp.stems(summary) * 2
            + nlp.stems(" ".join(entities)) * 2
            + nlp.stems(" ".join(facts)) * 2
            + nlp.stems(body)
            + nlp.stems(row["source"] or "")
            + nlp.stems(" ".join(labels))
        )
        docs.append(doc)
        haystacks.append(f"{row['title']} {summary} {' '.join(entities)} {' '.join(facts)} {body} {row['source'] or ''}".lower().replace("ё", "е"))
    bm = nlp.BM25(docs)
    terms, primary, expanded = _query_terms(query)
    if not terms:
        return []
    # Русский Snowball иногда срезает «-ли» у существительных («Северстали» -> «северста» вместо «северстал»).
    # Если стем не найден точно, подхватываем близкие по префиксу стемы корпуса.
    primary_bm = list(primary)
    for st in primary:
        if st not in bm.idf and len(st) >= 5:
            primary_bm.extend(k for k in bm.idf if (k.startswith(st) or st.startswith(k)) and min(len(k), len(st)) >= 5 and abs(len(k) - len(st)) <= 3)
    q_norm = query.strip().lower().replace("ё", "е")
    base_scores = bm.scores(primary_bm)
    syn_scores = bm.scores(expanded) if expanded else [0.0] * len(rows)
    window_days = max(1.0, float(days or 14))
    ranked: list[tuple[float, int]] = []
    for i, r in enumerate(rows):
        s = base_scores[i] + 0.45 * syn_scores[i]
        if s <= 0 and q_norm and q_norm in haystacks[i]:
            s = 1.0
        if s <= 0:
            continue
        title_sum = f"{r['title']} {summaries[i]}".lower().replace("ё", "е")
        if len(q_norm) >= 3 and q_norm in title_sum:
            s *= 1.25
        age_days = max(0.0, (now_dt - dates.parse_utc_safe(r["published"], now_dt)).total_seconds() / 86400)
        recency = 0.88 + 0.24 * math.exp(-age_days / max(2.0, window_days * 0.5))
        trust = 0.88 + 0.24 * SOURCE_TRUST.get(r.get("source_id") or "web", 0.62)
        ranked.append((s * recency * trust, i))
    ranked.sort(key=lambda x: -x[0])
    excluded = exclude or set()
    seen = set()
    out = []
    for s, i in ranked:
        r = rows[i]
        cluster = (r["user_uid"] or "", r["cluster_id"] or r["id"])
        if cluster in seen or r["id"] in excluded or r["cluster_id"] in excluded:
            continue
        seen.add(cluster)
        out.append({"id": f"news:{r['id']}", "news_id": r["id"], "url": r["url"], "title": r["title"], "source": r["source"],
                    "published": r["published"], "text": (r["text"] or "")[:1000], "score": round(s, 2)})
        if len(out) >= k:
            break
    return out


def filter_feed_items(items: list[dict], query: str, uid: str | None = None) -> list[dict]:
    """Умный поиск по ленте: стемминг, любой порядок слов, синонимы, поиск по полному тексту, сущностям и фактам."""
    q_norm = query.strip().lower().replace("ё", "е")
    if not q_norm or not items:
        return items
    terms, primary, expanded = _query_terms(q_norm)
    if not terms:
        return items
    ids = [str(it["id"]) for it in items if it.get("id")]
    extra_by_id: dict[str, tuple[str, str]] = {}
    if ids:
        visible, v_args = db.news_visibility_clause(uid)
        placeholders = ",".join("?" * len(ids))
        rows = db.q(f"SELECT id, text, extract_json FROM news WHERE id IN ({placeholders}) AND {visible}", (*ids, *v_args))
        for r in rows:
            ext = db.unj(r.get("extract_json"), {}) or {}
            ent_str = " ".join(str(e) for e in (ext.get("entities") or []) if e)
            sum_str = str(ext.get("summary") or "")
            extra_by_id[r["id"]] = ((r.get("text") or "")[:3000], f"{sum_str} {ent_str}".strip())

    min_hits = len(terms) if len(terms) <= 2 else max(2, len(terms) - 1)
    matched: list[tuple[dict, list[str], float, int]] = []
    for it in items:
        body_text, extra_meta = extra_by_id.get(it.get("id"), ("", ""))
        head_text = " ".join(str(it.get(f) or "") for f in ("title", "headline"))
        card_meta = " ".join([
            str(it.get("lead") or ""),
            str(it.get("why") or ""),
            str(it.get("source") or ""),
            " ".join(str(x) for x in (it.get("key_facts") or [])),
            " ".join(str(x.get("label") or "") for x in (it.get("factors") or []) if isinstance(x, dict)),
            " ".join(str(x.get("label") or "") for x in (it.get("sectors") or []) if isinstance(x, dict)),
            " ".join(str(x.get("text") or "") for x in (it.get("reasons") or []) if isinstance(x, dict)),
            extra_meta,
        ])
        full_lower = f"{head_text} {card_meta} {body_text}".lower().replace("ё", "е")
        head_lower = f"{head_text} {extra_meta}".lower().replace("ё", "е")
        doc_stems = nlp.stems(head_text) * 3 + nlp.stems(card_meta) * 2 + nlp.stems(body_text)
        stem_set = set(doc_stems)
        hits = 0
        for tok, st, syn_phrases in terms:
            if (
                st in stem_set
                or tok in full_lower
                or (len(st) >= 5 and any(
                    (ds.startswith(st) or st.startswith(ds)) and min(len(ds), len(st)) >= 5 and abs(len(ds) - len(st)) <= 3
                    for ds in stem_set
                ))
                or any(all(sp in stem_set for sp in phrase) for phrase in syn_phrases)
            ):
                hits += 1
        if hits < min_hits:
            continue
        bonus = 1.0
        if len(q_norm) >= 3 and q_norm in head_lower:
            bonus += 0.45
        elif len(q_norm) >= 3 and q_norm in full_lower:
            bonus += 0.2
        if hits == len(terms) and len(terms) >= 3:
            bonus += 0.25
        matched.append((it, doc_stems, bonus, hits))

    if not matched:
        return []
    bm = nlp.BM25([m[1] for m in matched])
    primary_bm = list(primary)
    for st in primary:
        if st not in bm.idf and len(st) >= 5:
            primary_bm.extend(k for k in bm.idf if (k.startswith(st) or st.startswith(k)) and min(len(k), len(st)) >= 5 and abs(len(k) - len(st)) <= 3)
    prim_sc = bm.scores(primary_bm)
    syn_sc = bm.scores(expanded) if expanded else [0.0] * len(matched)
    raw_sc = [(prim_sc[i] + 0.45 * syn_sc[i] + 0.5) * matched[i][2] for i in range(len(matched))]
    max_search = max(raw_sc) or 1.0
    max_card = max((float(m[0].get("score") or 0) for m in matched), default=1.0) or 1.0
    order = sorted(
        range(len(matched)),
        key=lambda i: -(
            0.7 * (raw_sc[i] / max_search)
            + 0.3 * (float(matched[i][0].get("score") or 0) / max_card)
            + 0.15 * (matched[i][3] / len(terms))
        ),
    )
    return [matched[i][0] for i in order]


def search_kb(query: str, k: int = 8, factors: list[str] | None = None, sectors: list[str] | None = None,
              kinds: tuple[str, ...] = ("thesis", "forecast", "para"), allow_stale: bool = True, session: dict | None = None,
              *, for_news: bool = False) -> list[dict]:
    """Тезисы получают буст 1,25, устаревшие документы коэффициент 0,6,
    совпадение фактора/отрасли тезиса с запросом ещё +30%."""
    if k <= 0:
        return []
    ix = _kb_index()
    if for_news:
        # Название отчёта относится сразу ко всем его тезисам и не доказывает связь с новостью.
        terms = dict.fromkeys(word for word in nlp.stems(query) if word.isalpha() and word not in _BANK_NOISE)
        sc = ix["chunk_bm"].scores(list(terms))
    else:
        sc = ix["bm"].scores(expand(query, factors, sectors))
    fs, ss = set(factors or []), set(sectors or [])
    ranked = []
    for i, s in enumerate(sc):
        if s <= 0:
            continue
        r = ix["rows"][i]
        if not security.can_access_kb_doc(session, r):
            continue
        if r["kind"] not in kinds or (r["stale"] and not allow_stale):
            continue
        rf, rs = set(db.unj(r["factors_json"], [])), set(db.unj(r["sectors_json"], []))
        tag_match = bool(fs & rf or ss & rs)
        if for_news and (not tag_match or (ss and rs and ss.isdisjoint(rs))):
            continue
        s *= 1.25 if r["kind"] == "thesis" else (1.1 if r["kind"] == "forecast" else 1.0)
        s *= 0.6 if r["stale"] else 1.0
        doc_dt = ix["dates"][i]
        newest_dt = ix["newest_date"]
        if not r["stale"] and doc_dt is not None and newest_dt is not None:
            age_days = max(0.0, (newest_dt - doc_dt).total_seconds() / 86400.0)
            s *= 1.0 + 0.25 * math.exp(-age_days / 30.0)
            if r["kind"] == "forecast" and age_days > 25:
                s *= 0.85
        if tag_match:
            s *= 1.3
        ranked.append((s, r, rf, rs))
    ranked.sort(key=lambda x: -x[0])
    out, per_doc = [], {}
    for s, r, rf, rs in ranked:
        if per_doc.get(r["doc_id"], 0) >= 4:  # не больше 4 фрагментов из одного документа
            continue
        per_doc[r["doc_id"]] = per_doc.get(r["doc_id"], 0) + 1
        out.append({"id": r["id"], "doc_id": r["doc_id"], "doc_title": r["doc_title"], "doc_date": r["doc_date"],
                    "kind": r["kind"], "page": r["page"], "text": r["text"][:1200], "quote": r["quote"],
                    "quote_verified": None if r["quote_verified"] is None else bool(r["quote_verified"]),
                    "factors": sorted(rf), "sectors": sorted(rs), "stance": r["stance"], "horizon": r["horizon"],
                    "stale": bool(r["stale"]), "score": round(s, 2), "url": f"/api/kb/pdf/{r['doc_id']}#page={r['page'] or 1}"})
        if len(out) >= k:
            break
    return out


def bank_refs_for(factors: list[str], sectors: list[str], query: str, session: dict, k: int = 2) -> list[dict]:
    """Свежие тезисы для карточки ленты по тегам и тексту самой новости."""
    return search_kb(query, k, factors, sectors, kinds=("thesis",), allow_stale=False, session=session, for_news=True)


def bank_candidates_for(factors: list[str], sectors: list[str], query: str, session: dict, k: int = 3) -> list[dict]:
    """Свежие тезисы и прогнозы, из которых можно выбрать ссылку на аналитику банка."""
    return search_kb(query, k, factors, sectors, kinds=("thesis", "forecast"), allow_stale=False, session=session, for_news=True)
