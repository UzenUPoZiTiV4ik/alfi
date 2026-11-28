"""Персональная лента: калиброванная формула значимости, причины попадания, вид (риск/возможность), тема, триаж.

score = base * materiality * event_type * scope * recency * trust * cluster * feedback
base  = 0.62 * sector + 0.58 * factor + subsector + geo
Каждая причина хранит id признака компании (feat:*), чтобы интерфейс показывал «почему в ленте».
"""
from __future__ import annotations

import math
import re
import threading
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from typing import Literal

from pydantic import BaseModel, Field, ValidationError, field_validator

from . import config, dates, db, feedback, llm, news, nlp, profile, search
from .security import wrap_untrusted
from .taxonomy import (
    AREAS, EVENT_TYPE_WEIGHT, FACTOR_AREAS, FACTORS, ICON_IDS, ICONS, MACRO_FACTORS, MARKET_DIGEST_WORDS,
    MEGA_REGIONS, ROLES, SECTORS, SELLER_OF, SOURCE_TRUST, TOPICS, count_hits, icon_for, icon_label, sector_label,
)

CHANCE_WORDS = ["снижени ставк", "снизил ставк", "снизит ставк", "субсид", "льгот", "господдержк", "поддержк бизнес", "рост спрос",
                "рекордн урож", "рост экспорт", "отмен пошлин", "снижени пошлин", "упрощени", "снизил пошлин", "открыл рын", "новые рынк",
                "смягчени", "снижени налог", "компенсац", "рост продаж", "госзаказ", "нацпроект"]
RISK_WORDS = ["повышени ставк", "повысил ставк", "санкц", "запрет", "штраф", "дефолт", "банкрот", "паден", "снижени спрос", "рост налог",
              "повышени налог", "ужесточ", "огранич", "дефицит", "убыт", "подорожа", "рост издерж", "просрочк", "ослаблени рубл", "укреплени рубл"]

# Калиброванная шкала значимости события (1=мелкая заметка .. 5=решение ЦБ/закон/шок отрасли)
MAT_WEIGHT: dict[int, float] = {1: 0.45, 2: 0.68, 3: 1.00, 4: 1.32, 5: 1.60}
_YEAR_RX = re.compile(r"\b(20\d{2})\b")


def now() -> datetime:
    return datetime.now(timezone.utc)


def pkey(uid: str, role: str) -> str:
    return feedback.pkey(uid, role)


# ---------- Фидбек (делегируется в модуль feedback) ----------
def prefs(uid: str, role: str) -> dict[str, float]:
    return feedback.get_weights(uid, role)


def set_feedback(uid: str, role: str, news_id: str, kind: str) -> dict:
    scored = reasons_for(uid, role, news_id) or {}
    keys = [f"factor:{scored['main']}"] if scored.get("main") else []
    keys.extend(f"sector:{sector}" for sector in scored.get("sectors", [])[:2])
    return feedback.apply_state(uid, role, news_id, kind, keys)


class DatedItem(BaseModel):
    effective_date: str | None = None

    @field_validator("effective_date", mode="before")
    @classmethod
    def normalize_date(cls, value):
        return dates.normalize_effective_date(value)


class TriageArea(BaseModel):
    id: str
    effect: str = ""
    impact: Literal["negative", "positive", "mixed"] | None = None


class TriageItem(DatedItem):
    i: int = Field(ge=1)
    headline: str = Field(min_length=1)
    why: str = Field(min_length=1)
    kind: Literal["risk", "chance", "mixed"]
    urgency: int = Field(ge=1, le=3)
    relevant: bool
    topic: str = ""
    action: str = ""
    areas: list[TriageArea] = Field(default_factory=list)
    deadline_label: str = ""
    # До какого дня компании стоит сделать первое действие (action) и почему именно тогда
    due_date: str | None = None
    due_note: str = ""
    # Оценка AI «в теории»: сколько событие может стоить или принести компании (₽, % выручки, люди, дни)
    impact: str = ""
    icon: str = ""

    @field_validator("impact", mode="before")
    @classmethod
    def short_impact(cls, value):
        return str(value or "").strip()[:90]

    @field_validator("icon", mode="before")
    @classmethod
    def known_icon(cls, value):
        icon_id = str(value or "").strip().lower()
        return icon_id if icon_id in ICON_IDS else ""

    @field_validator("due_date", mode="before")
    @classmethod
    def normalize_due(cls, value):
        return dates.normalize_effective_date(value)

    @field_validator("due_note", mode="before")
    @classmethod
    def short_due_note(cls, value):
        return str(value or "").strip()[:80]


class ExtractFactor(BaseModel):
    id: str
    strength: int = Field(default=1, ge=0, le=5)


class ExtractItem(DatedItem):
    summary: str = ""
    business: bool | None = None
    event_type: str = ""
    scope: str = ""
    sectors: list[str] = Field(default_factory=list)
    factors: list[ExtractFactor] = Field(default_factory=list)
    materiality: int = Field(default=2, ge=1, le=5)
    key_facts: list[str] = Field(default_factory=list)
    deadline_label: str = ""


def validated(model, raw) -> dict:
    if not raw:
        return {}
    try:
        return model.model_validate(raw).model_dump()
    except ValidationError:
        return {}


# ---------- Срок действия по событию ----------
# Сколько дней даём на первое действие, если ни новость, ни модель не назвали срок
DUE_DAYS_BY_URGENCY = {3: 3, 2: 14, 1: 30}
# Сроки дальше трёх лет в календаре бесполезны: скорее всего, это дата из прошлого контекста или ошибка модели
DUE_MAX_DAYS = 3 * 365


def _published_day(published: str | None) -> date | None:
    try:
        return datetime.fromisoformat(str(published)).date() if published else None
    except ValueError:
        return None


def due_for(t: dict | None, effective_date: str | None, published: str | None, urgency: int, today: date) -> dict:
    """Дата, до которой компании стоит сделать первое действие, и откуда она взялась.

    source: news - срок прямо из новости, ai - оценка модели при триаже, rule - оценка по срочности события.
    Прошедшие даты события сроком не считаются: это уже случилось, а не дедлайн.
    """
    latest = today + timedelta(days=DUE_MAX_DAYS)
    event_day = date.fromisoformat(effective_date) if effective_date else None
    ai_value = (t or {}).get("due_date")
    ai_day = date.fromisoformat(ai_value) if ai_value else None
    note = (t or {}).get("due_note") or ""

    if ai_day and today <= ai_day <= latest:
        source = "news" if ai_day == event_day else "ai"
        day = ai_day
    elif event_day and today <= event_day <= latest:
        source = "news"
        day = event_day
        note = ""
    else:
        # Отсчитываем от даты новости, а не от сегодня: иначе срок «через 3 дня» уезжал бы вперёд каждый день
        start = _published_day(published) or today
        day = max(today, start + timedelta(days=DUE_DAYS_BY_URGENCY.get(urgency, 14)))
        source = "rule"
        note = ""

    return {
        "due_date": day.isoformat(),
        "due_days": (day - today).days,
        "due_source": source,
        "due_note": note,
    }


# ---------- Скоринг одной новости ----------
def _news_signals(n: dict) -> tuple[dict[str, int], dict[str, int], dict]:
    tags, ext = n["tags"], n.get("extract") or {}
    secs = dict(tags.get("sectors") or {})
    for s in ext.get("sectors") or []:
        secs[s] = secs.get(s, 0) + 2
    facs = dict(tags.get("factors") or {})
    for f in ext.get("factors") or []:
        facs[f["id"]] = facs.get(f["id"], 0) + int(f.get("strength") or 1) + 1
    return secs, facs, ext


def _is_retro_title(title: str, ref_year: int) -> bool:
    years = [int(y) for y in _YEAR_RX.findall(title or "")]
    return bool(years) and max(years) < ref_year


def score(n: dict, p: dict, role: str, w: dict[str, float]) -> dict | None:
    secs, facs, ext = _news_signals(n)
    if ext and ext.get("business") is False and not n.get("user_uid"):
        return None
    boost = ROLES.get(role, ROLES["cfo"])["boost"]
    reasons: list[dict] = []

    sector, best_sec = 0.0, None
    for s, hits in secs.items():
        v = p["sector_weights"].get(s, 0) * min(1.0, 0.45 + 0.2 * hits)
        if v > sector:
            sector, best_sec = v, s
    if best_sec:
        if best_sec == p["sector"]:
            reasons.append({"text": f"ваша отрасль: {sector_label(best_sec)}", "feat": "feat:sector", "w": round(sector, 2)})
        else:
            src = next((g for g in p["group"]["sectors"] if g["sector"] == best_sec), None)
            reasons.append({"text": f"{'в группе' if src else 'у контрагентов'} есть «{sector_label(best_sec)}»",
                            "feat": "feat:group" if src else "feat:suppliers", "w": round(sector, 2)})

    # Узкая специализация по ОКВЭД: зернотрейдеру события про зерно/пшеницу важнее общих сельхоз-заметок про картофель
    subsector = 0.0
    ok_stems = p.get("okved_stems") or []
    if ok_stems and sector >= 0.4:
        head_stems = set(nlp.stems(f"{n.get('title', '')} {(ext.get('summary') or '')[:220]}"))
        if any(any(hs.startswith(os_) or os_.startswith(hs) for hs in head_stems) for os_ in ok_stems):
            subsector = 0.28
            reasons.append({"text": f"ваш профиль ОКВЭД: {profile.short_okved(p.get('okved_name'))}", "feat": "feat:okved", "w": 0.28})

    contrib: dict[str, float] = {}
    for f, hits in facs.items():
        sens = p["sensitivities"].get(f)
        if not sens:
            continue
        strength = min(1.0, 0.28 + 0.17 * hits)
        contrib[f] = strength * sens["value"] * boost.get(f, 1.0)
    ranked_f = sorted(contrib.values(), reverse=True)
    # Убывающий вклад факторов: 3 общих слова в биржевой сводке больше не насыщают factor до 0,95
    w_sum = (ranked_f[0] if len(ranked_f) > 0 else 0.0) + 0.35 * (ranked_f[1] if len(ranked_f) > 1 else 0.0) + 0.15 * (ranked_f[2] if len(ranked_f) > 2 else 0.0)
    factor = 1 - math.exp(-1.05 * w_sum)
    main = max(contrib, key=contrib.get) if contrib else None
    for f in sorted(contrib, key=contrib.get, reverse=True)[:2]:
        if contrib[f] < 0.08:
            continue
        why = p["sensitivities"][f]["why"]
        spec = [x for x in why if x["feat"] != "feat:sector"] or why
        w0 = spec[0] if spec else None
        text = FACTORS[f]["label"] if not w0 or (w0["feat"] == "feat:sector" and best_sec == p["sector"]) else f"{FACTORS[f]['label']}: {w0['text']}"
        reasons.append({"text": text, "feat": w0["feat"] if w0 else "feat:sector", "w": round(contrib[f], 2), "factor": f})

    mat = max(1, min(5, int(ext.get("materiality") or (3 if not ext else 2))))
    ev_type = (ext.get("event_type") or "").strip().lower()
    ev_scope = (ext.get("scope") or "").strip().lower()
    ev_mult = EVENT_TYPE_WEIGHT.get(ev_type, 0.92) if ev_type else 1.0

    # Оценка релевантности масштаба: частные и чужие отраслевые события не должны обгонять макро и свою отрасль
    scope_mult = 1.0
    ext_secs = [s for s in (ext.get("sectors") or []) if s in SECTORS]
    is_macro_event = (
        (ev_scope == "macro" and not ext_secs)
        or (not ev_scope and not ext_secs and main in MACRO_FACTORS and (ev_type in ("решение регулятора", "закон") or mat >= 4))
    )
    if ev_scope == "lifestyle":
        scope_mult *= 0.30
    elif sector < 0.20 and (ext_secs or secs) and not is_macro_event:
        # Новость про чужую отрасль (например, акциз на напитки для топливщика или ипотека для зернотрейдера)
        scope_mult *= 0.20 if ev_scope == "company_specific" else 0.25
    elif sector < 0.20 and not is_macro_event and mat <= 2:
        scope_mult *= 0.55

    if p["sector"] != "finance" and count_hits(n.get("title", ""), MARKET_DIGEST_WORDS) > 0 and mat <= 4:
        scope_mult *= 0.52

    ref_now = now()
    if _is_retro_title(n.get("title", ""), ref_now.year) and ev_type not in ("решение регулятора", "закон") and mat <= 3:
        scope_mult *= 0.78

    # Гео-бонус: для столичных регионов мягче, и срабатывает только при наличии отраслевой/факторной связи
    geo = 0.0
    if p["region_stem"] and p["region_stem"] in (n["tags"].get("regions") or []):
        if sector >= 0.35 or (factor >= 0.42 and scope_mult >= 0.8):
            reg_w = 0.06 if p["region_stem"] in MEGA_REGIONS else 0.20
            geo += reg_w
            reasons.append({"text": f"ваш регион: {p['region']}", "feat": "feat:region", "w": reg_w})
    hit_c = [c for c in p["countries"] if c in (n["tags"].get("countries") or [])]
    if hit_c and scope_mult >= 0.75 and (set(contrib) & {"trade", "fx", "logistics"} or sector >= 0.6):
        geo += 0.30
        reasons.append({"text": f"страна вашей ВЭД: {', '.join(c.title() for c in hit_c[:3])}", "feat": "feat:fts", "w": 0.30})

    base = 0.62 * sector + 0.58 * factor + subsector + geo
    materiality = MAT_WEIGHT.get(mat, 1.0)
    pub_dt = dates.parse_utc_safe(n.get("published"), ref_now - timedelta(hours=48))
    age_h = max(0.0, (ref_now - pub_dt).total_seconds() / 3600)
    recency = 0.55 + 0.45 * math.exp(-age_h / 72)
    trust = 0.78 + 0.22 * SOURCE_TRUST.get(n["source_id"] or "exa", 0.62)
    cluster = 1 + min(0.28, 0.09 * (n.get("n_sources", 1) - 1))
    fb = 1.0
    for k in {f"factor:{main}"} | {f"sector:{s}" for s in secs} | {r["feat"] for r in reasons}:
        fb *= w.get(k, 1.0)
    fb = max(0.3, min(1.6, fb))
    s = base * materiality * ev_mult * scope_mult * recency * trust * cluster * fb
    return {"score": s, "main": main, "reasons": reasons, "sectors": sorted(secs, key=secs.get, reverse=True)[:3],
            "factors": sorted(contrib, key=contrib.get, reverse=True)[:3], "materiality": mat,
            "parts": {"sector": round(sector, 3), "subsector": round(subsector, 2), "factor": round(factor, 3),
                      "geo": round(geo, 2), "materiality": round(materiality, 2), "event_type": round(ev_mult, 2),
                      "scope": round(scope_mult, 2), "recency": round(recency, 2), "trust": round(trust, 2),
                      "cluster": round(cluster, 2), "feedback": round(fb, 2)}}


def guess_kind(n: dict, main: str | None) -> str:
    t = f"{n['title']} {(n.get('extract') or {}).get('summary', '')}"
    c, r = count_hits(t, CHANCE_WORDS), count_hits(t, RISK_WORDS)
    return "chance" if c > r else "risk"


def areas_for(factors: list[str], p: dict, reasons: list[dict]) -> list[dict]:
    """Сферы бизнеса по правилам, если триаж ещё не ответил.
    Цена сырья для продавца этого сырья бьёт по выручке, для покупателя по закупкам."""
    out: list[str] = []
    feats = {r["feat"] for r in reasons}
    for f in factors:
        for a in FACTOR_AREAS.get(f, []):
            if a == "costs" and p["sector"] in SELLER_OF.get(f, set()):
                a = "revenue"
            if a == "debt" and not ({"Кредиты", "Лизинг"} & set(p["products"])) and f != "credit":
                a = "liquidity"
            if a == "fx" and not p["countries"]:
                continue
            if a not in out:
                out.append(a)
    if "feat:suppliers" in feats or "feat:customers" in feats:
        out.append("counterparty")
    return [{"id": a, "label": AREAS[a], "effect": "", "impact": None} for a in dict.fromkeys(out)][:4]


# ---------- Кандидаты ----------
def candidates(uid: str | None, days: int = 5, picks: list[str] | None = None) -> list[dict]:
    since = (now() - timedelta(days=days)).isoformat()
    visible, args = db.news_visibility_clause(uid, "n")
    if picks is not None:
        visible += " AND (n.id IN (SELECT value FROM json_each(?)) OR n.user_uid=?)"
        args = (*args, db.j(picks), uid)
    rows = db.q(f"""SELECT n.id, n.url, n.title, n.text, n.source, n.source_id, n.origin, n.published, n.cluster_id, n.tags_json,
                          n.extract_json, n.user_uid,
                          (SELECT COUNT(DISTINCT m.source) FROM news m WHERE m.cluster_id = n.id
                           AND COALESCE(m.user_uid,'')=COALESCE(n.user_uid,'')) AS n_sources
                   FROM news n
                   WHERE n.published >= ? AND (n.cluster_id = n.id OR n.cluster_id IS NULL)
                     AND {visible}""", (since, *args))
    out = []
    for r in rows:
        r["tags"] = db.unj(r.pop("tags_json"), {}) or {}
        r["extract"] = validated(ExtractItem, db.unj(r.pop("extract_json")))
        r["n_sources"] = max(1, r["n_sources"] or 1)
        if r["tags"].get("business") or r["user_uid"]:
            out.append(r)
    return out


def corpus_stats(uid: str | None = None, days: int = 5) -> dict:
    since = (now() - timedelta(days=days)).isoformat()
    visible, args = db.news_visibility_clause(uid)
    a = db.q1(f"""SELECT COUNT(*) n, COUNT(DISTINCT source) s, COUNT(DISTINCT cluster_id) e
                  FROM news WHERE published >= ? AND {visible}""", (since, *args))
    b = db.q1(f"""SELECT COUNT(*) n FROM news WHERE published >= ? AND {visible} AND cluster_id = id
                  AND tags_json LIKE '%"business":true%'""", (since, *args))
    return {"scanned": a["n"], "sources": a["s"], "events": a["e"], "business": b["n"], "days": days}


def _relevance_pct(score_val: float, top: float) -> int:
    if score_val <= 0 or top <= 0:
        return 0
    abs_part = 1 - math.exp(-score_val / 0.85)
    rel_part = min(1.0, score_val / top)
    return round(100 * min(0.99, 0.65 * abs_part + 0.35 * rel_part))


_KIND_PRIORITY: dict[str, int] = {"risk": 2, "mixed": 1, "chance": 0}


def _feed_sort_key(it: dict) -> tuple:
    """Сначала срочные риски, затем остальные срочные (mixed -> chance), потом обычные по score, нерелевантные внизу."""
    if it["relevant"] is False:
        tier, kind_pri = 0, 0
    elif it["urgency"] >= 3:
        tier = 3 if it["kind"] == "risk" else 2
        kind_pri = _KIND_PRIORITY.get(it["kind"], 0)
    else:
        tier, kind_pri = 1, 0
    return (-tier, -kind_pri, -it["score"])


# ---------- Лента ----------
def _select(uid: str, role: str, p: dict, pool: list[dict], states: dict, size: int, browse: bool) -> tuple[list, float]:
    w = prefs(uid, role)
    key = pkey(uid, role)
    tri = {r["news_id"]: db.unj(r["data_json"], {}) for r in db.q("SELECT news_id, data_json FROM triage WHERE key=?", (key,))}
    scored = []
    for n in pool:
        if states.get(n["id"]) == "not_relevant":
            continue
        s = score(n, p, role, w)
        if s and (s["score"] >= config.FEED_THRESHOLD or n["user_uid"]):
            scored.append((n, s))
    def _cand_key(pair):
        n, s = pair
        t = validated(TriageItem, tri.get(n["id"]))
        if t and t.get("relevant") is False:
            tier = 0
        elif (t and t.get("urgency", 0) >= 3) or (not t and s["materiality"] >= 5 and s["parts"]["scope"] >= 0.75):
            tier = 2
        else:
            tier = 1
        return (-tier, -s["score"])

    scored.sort(key=_cand_key)
    best = max((s["score"] for _, s in scored), default=1.0) or 1.0
    per_main: dict[str, int] = {}
    items = []
    skipped_irrel = []
    for n, s in scored:
        m = s["main"] or "other"
        if n["user_uid"]:
            continue
        t_raw = tri.get(n["id"])
        t_val = validated(TriageItem, t_raw)
        if t_val and t_val.get("relevant") is False:
            skipped_irrel.append((n, s, t_raw))
            continue
        if not browse and per_main.get(m, 0) >= 4:
            continue
        per_main[m] = per_main.get(m, 0) + 1
        items.append((n, s, t_raw))
        if not browse and len(items) >= size:
            break
    # если все публичные новости оказались relevant=False и своих нет, не оставляем ленту пустой
    if not items and skipped_irrel and not any(n["user_uid"] for n, _ in scored):
        items.extend(skipped_irrel[:size])
    # свои новости пользователя видны всегда, даже со слабой связью: так проверяется работа на новых данных
    for n, s in scored:
        if n["user_uid"]:
            items.append((n, s, tri.get(n["id"])))
    return items, best


def prepare_demo_picks() -> None:
    """Публикуем все подборки вместе. До commit читатели видят предыдущий комплект."""
    cases = profile.demo_cases()
    public = candidates(None) if cases else []
    prepared = now().isoformat()
    rows = []
    for company in cases:
        uid = company["uid"]
        company_profile = profile.build(uid)
        for role in ROLES:
            selected, _ = _select(uid, role, company_profile, public, feedback.get_states(uid, role), config.FEED_SIZE, False)
            if selected:
                ids = [article["id"] for article, _, _ in selected]
                rows.append((uid, role, db.j(ids), prepared))
    with db.transaction() as connection:
        connection.execute("DELETE FROM demo_feed_picks")
        connection.executemany("INSERT INTO demo_feed_picks(uid,role,ids_json,prepared) VALUES(?,?,?,?)", rows)
        connection.execute("UPDATE content_revision SET feed=feed+1 WHERE id=1")


def feed(uid: str, role: str, limit: int | None = None, triage_on: bool = True, browse: bool = False,
         use_picks: bool = False) -> dict:
    t0 = now()
    p = profile.build(uid)
    if not p:
        raise KeyError(uid)
    picks = None
    if use_picks:
        row = db.q1("SELECT ids_json FROM demo_feed_picks WHERE uid=? AND role=? AND prepared>=?",
                    (uid, role, (t0 - timedelta(days=1)).isoformat()))
        if row:
            picks = db.unj(row["ids_json"])
    pool = candidates(uid, picks=picks)
    if picks and not any(not article["user_uid"] for article in pool):
        pool = candidates(uid)  # отобранные события уже устарели или сменился представитель кластера
    states = feedback.get_states(uid, role)
    selected, best = _select(uid, role, p, pool, states, limit or config.FEED_SIZE, browse)
    ins_rows = db.q("SELECT news_id, readiness FROM insights WHERE key=?", (pkey(uid, role),))
    ins_map = {r["news_id"]: (r.get("readiness") or "ready") for r in ins_rows}
    generation = search.generation()
    items = [card(n, s, p, best, tri, ins_map.get(n["id"]), role, generation) for n, s, tri in selected]
    from . import team as team_mod
    tm = team_mod.get(uid, role)
    for it in items:
        it["feedback_state"] = states.get(it["id"], "neutral")
        it["helper"] = team_mod.assign(it, tm["members"])
    # триаж уточняет значимость: «не касается» сильно понижает, срочные риски и срочные события поднимаются вверх
    for it in items:
        k = 0.35 if it["relevant"] is False else (1.0 + 0.12 * (it["urgency"] - 2) if it["triaged"] else 1.0)
        it["score"] = round(it["score"] * k, 4)
    items.sort(key=_feed_sort_key)
    top = max((it["score"] for it in items), default=1.0) or 1.0
    for it in items:
        it["relevance"] = _relevance_pct(it["score"], top)
    # Оценки старого формата (без денежного impact) перегоняем после совсем новых новостей
    outdated = {n["id"] for n, _, tri in selected if isinstance(tri, dict) and "impact" not in tri}
    pending = [it["id"] for it in items if not it["triaged"]]
    pending += [it["id"] for it in items if it["id"] in outdated and it["relevant"] is not False]
    pending = pending[:24]
    if triage_on and pending and llm.budget_state()["spent_rub"] < config.BUDGET_HARD_RUB:
        start_triage(uid, role, pending)
    st = corpus_stats(uid)
    st["picked"] = len(items)
    return {"items": items, "stats": st, "triage_pending": bool(pending), "ms": int((now() - t0).total_seconds() * 1000),
            "role": role, "uid": uid, "team": tm}


@lru_cache(maxsize=2048)
def _refs(generation, uid, role, factors, sectors, query):
    return search.bank_refs_for(list(factors), list(sectors), query, {"uid": uid, "role": role}, k=2)


def card(n: dict, s: dict, p: dict, best: float, t: dict | None, insight_readiness: str | bool | None, role: str, generation) -> dict:
    t = validated(TriageItem, t)
    ext = validated(ExtractItem, n.get("extract"))
    main = s["main"]
    kind = (t or {}).get("kind") or guess_kind(n, main)
    topic = (t or {}).get("topic") or (FACTORS[main]["topic"] if main else "sales")
    if topic not in TOPICS:
        topic = FACTORS[main]["topic"] if main else "sales"
    sec_hit = [x for x in s["sectors"] if x == p["sector"]] or s["sectors"][:1]
    refs = _refs(generation, p["uid"], role, tuple(s["factors"][:2]), tuple(sec_hit), n["title"] + " " + (ext.get("summary") or ""))
    why = (t or {}).get("why") or ("Касается вас через: " + "; ".join(r["text"] for r in s["reasons"][:3]) + ".")
    areas = []
    for a in (t or {}).get("areas") or []:
        if isinstance(a, dict) and a.get("id") in AREAS and a["id"] not in {x["id"] for x in areas}:
            areas.append({"id": a["id"], "label": AREAS[a["id"]], "effect": str(a.get("effect") or "")[:120],
                          "impact": a.get("impact") if a.get("impact") in ("positive", "negative", "mixed") else None})
    if not areas:
        areas = areas_for(s["factors"], p, s["reasons"])
    eff = (t or {}).get("effective_date") or ext.get("effective_date") or None
    days = (date.fromisoformat(eff) - now().date()).days if eff else None
    deadline_label = (t or {}).get("deadline_label") or ext.get("deadline_label") or ""
    has_insight = bool(insight_readiness)
    readiness = insight_readiness if isinstance(insight_readiness, str) else ("ready" if insight_readiness else None)
    default_urgency = 3 if (s["materiality"] >= 5 and s["parts"]["scope"] >= 0.75) else (2 if s["materiality"] >= 3 else 1)
    urgency = int((t or {}).get("urgency") or default_urgency)
    due = due_for(t, eff, n.get("published"), urgency, now().date())
    lead = ext.get("summary") or (n.get("text") or "")[:240]
    icon = (t or {}).get("icon") or icon_for(n["title"], lead, main)
    return {
        "id": n["id"], "title": n["title"], "headline": (t or {}).get("headline") or n["title"],
        "lead": lead, "url": n["url"], "source": n["source"], "source_id": n["source_id"],
        "origin": n["origin"], "published": n["published"], "n_sources": n["n_sources"], "user": bool(n["user_uid"]),
        "kind": kind if kind in ("risk", "chance", "mixed") else "risk", "topic": topic, "main_factor": main,
        "main_factor_label": FACTORS[main]["label"] if main else None,
        "icon": icon, "icon_label": icon_label(icon) or (FACTORS[main]["label"] if main else ""),
        "impact": (t or {}).get("impact") or "",
        "factors": [{"id": f, "label": FACTORS[f]["label"]} for f in s["factors"]],
        "sectors": [{"id": x, "label": SECTORS[x]["label"]} for x in s["sectors"] if x in SECTORS],
        "relevance": _relevance_pct(s["score"], best), "score": round(s["score"], 4), "parts": s["parts"],
        "reasons": s["reasons"], "why": why, "urgency": urgency,
        "action": (t or {}).get("action") or "Разобрать влияние на компанию", "effective_date": eff, "days": days,
        "deadline_label": deadline_label, **due, "key_facts": ext.get("key_facts") or [],
        "bank_refs": [{"id": r["id"], "doc_id": r["doc_id"], "doc_title": r["doc_title"], "page": r["page"], "text": r["text"],
                       "quote": r["quote"], "verified": r["quote_verified"], "url": r["url"], "date": r["doc_date"]} for r in refs],
        "areas": areas[:4], "relevant": (t or {}).get("relevant") if isinstance((t or {}).get("relevant"), bool) else None,
        "triaged": bool(t), "has_insight": has_insight, "insight_readiness": readiness,
    }


# ---------- Триаж (топ-12 за вызов) ----------
_tri_running: set[str] = set()
_tri_tries: dict[str, int] = {}  # сколько раз новость уже отправляли в триаж: не больше двух попыток
_tri_lock = threading.Lock()

TRIAGE_PROMPT = """Ты AI-аналитик Альфи для руководителя компании ({role}, фокус: {focus}). Коротко оцени каждую новость.
Не пересказывай новость. Объясни, что она меняет для ЭТОЙ компании, через её конкретный признак (отрасль, кредиты, ВЭД, страны, регион, контрагенты, группа).
Не смешивай компанию клиента с другими компаниями из новости и не переноси общий рост рынка или экспорта страны автоматически на выручку компании: указывай, что это потенциальный эффект при наличии мощностей/контрактов.
Регион: новость о спросе, ценах, рознице или трендах отрасли в другом крупном регионе РФ (например, в Петербурге для компании из Москвы) — это нормальный рыночный индикатор. Не извиняйся за другой регион и не вставляй в заголовок оговорки вроде «но не Москвы» или «не касается компании». А чисто местные события чужого региона без рыночного тренда (локальный тариф ЖКХ, региональная субсидия, частный инцидент) помечай relevant=false.
Событие почти всегда задевает несколько сфер бизнеса, а не только цену: выручку, закупки, долг, остатки, валютные расчёты,
налоги, логистику, покупателей, контрагентов, персонал, требования регулятора, стратегию. Назови 2-4 затронутые сферы этой компании.
Если событие компанию не касается, поставь relevant=false.
Не упоминай внутренние коэффициенты, баллы и чувствительности. Цифры и даты только из новости, не выдумывай. Сегодня {today}.
Сферы (id): {areas}
Профиль компании:
{profile}

Ответ строго JSON: {{"items":[{{"i":номер,"kind":"risk|chance|mixed","topic":"money|tax|sales|law|ved|people",
"headline":"грамотный русский заголовок до 90 символов: суть эффекта или рыночного сигнала для компании, без корявых оговорок и отрицаний","why":"1-2 предложения через конкретный признак компании (если данные по другому региону, спокойно укажи, что это индикатор тренда на рынке)",
"relevant":true|false,"areas":[{{"id":"id сферы","impact":"positive|negative|mixed (хорошо или плохо для компании)","effect":"как именно меняется, до 90 символов"}}],
"urgency":1-3 (3 — срочный риск или решение в ближайшие дни, 2 — важно в горизонте недели-месяца, 1 — к сведению),"action":"первое действие, до 60 символов, глаголом","effective_date":"YYYY-MM-DD если в новости есть точная дата события/срока, иначе пусто",
"deadline_label":"короткая подпись срока, например 'с 1 января' или 'в 2026 году', иначе пусто",
"due_date":"YYYY-MM-DD, до какого дня компании сделать action. Если в новости есть будущий срок, бери его или раньше, если к нему нужно подготовиться. Если срока нет, оцени по urgency: 3 = 1-3 дня, 2 = 1-4 недели, 1 = 1-3 месяца. Не раньше {today}",
"due_note":"почему такой срок, до 60 символов, например 'закон вступает 1 января', иначе пусто",
"impact":"ОЦЕНКА AI в теории, до 60 символов: сколько событие может стоить (со знаком −) или принести (со знаком +) ЭТОЙ компании. Считай от её выручки и признаков из профиля, давай диапазон и период: '≈ −30–50 млн ₽ в год к процентам', '+1–2% к выручке при росте спроса'. Если не в деньгах, то в людях, днях задержки или доле выручки под риском. Пусто, только если relevant=false",
"icon":"один id иконки, которая точнее всего показывает предмет новости: {icons}"}}]}}
Все цифры в полях кроме impact бери только из новости. impact это твоя честная оценка порядка величины, а не факт."""


def start_triage(uid: str, role: str, ids: list[str]) -> None:
    key = pkey(uid, role)
    with _tri_lock:
        ids = [i for i in ids if _tri_tries.get(f"{key}|{i}", 0) < 2]
        if key in _tri_running or not ids:
            return
        _tri_running.add(key)
        for i in ids:
            _tri_tries[f"{key}|{i}"] = _tri_tries.get(f"{key}|{i}", 0) + 1

    def run():
        from concurrent.futures import ThreadPoolExecutor

        def one(chunk):
            try:
                triage(uid, role, chunk)
            except Exception:  # noqa: BLE001 без триажа лента работает на правилах
                pass
        try:
            with ThreadPoolExecutor(max_workers=2) as ex:
                list(ex.map(one, [ids[i:i + 12] for i in range(0, len(ids), 12)]))
        finally:
            with _tri_lock:
                _tri_running.discard(key)

    threading.Thread(target=run, daemon=True).start()


def _triage_snippet(r: dict) -> str:
    ext = validated(ExtractItem, r.get("extract"))
    parts = []
    if ext.get("summary"):
        parts.append(ext["summary"])
    if ext.get("key_facts"):
        parts.append("Факты: " + "; ".join(ext["key_facts"][:4]))
    if ext.get("effective_date"):
        parts.append(f"Дата/срок: {ext['effective_date']}")
    elif ext.get("deadline_label"):
        parts.append(f"Срок: {ext['deadline_label']}")
    text = (r.get("text") or "").strip()
    if not parts:
        return text[:1000]
    joined = " ".join(parts)
    if text and len(joined) < 260:
        joined = f"{joined}\n{text[:600]}"
    return joined


def triage(uid: str, role: str, ids: list[str]) -> int:
    p = profile.build(uid)
    rows = [news.get(i, uid=uid) for i in ids]
    rows = [r for r in rows if r]
    if not rows:
        return 0
    body = "\n\n".join(f"#{i + 1} [{r['source']}, {(r['published'] or '')[:10]}] {r['title']}\n"
                       f"{_triage_snippet(r)}" for i, r in enumerate(rows))
    rl = ROLES.get(role, ROLES["cfo"])
    icon_choices = [f"{k} ({v['label']})" for k, v in ICONS.items()] + [f"{k} ({v['label']})" for k, v in FACTORS.items()]
    sysm = TRIAGE_PROMPT.format(role=rl["label"], focus=rl["focus"], today=now().strftime("%Y-%m-%d"), profile=profile.brief(p, 5),
                                areas=", ".join(f"{k} ({v})" for k, v in AREAS.items()), icons=", ".join(icon_choices))
    data, _ = llm.chat_json([{"role": "system", "content": sysm}, {"role": "user", "content": wrap_untrusted(body)}],
                            role="agent", purpose="triage", max_tokens=4500, temperature=0.2)
    key = pkey(uid, role)
    n = 0
    entries = data.get("items") if isinstance(data, dict) else None
    for raw in entries if isinstance(entries, list) else []:
        x = validated(TriageItem, raw)
        if not x or x["i"] > len(rows):
            continue
        r = rows[x["i"] - 1]
        db.ex("INSERT OR REPLACE INTO triage(key,news_id,data_json,created) VALUES(?,?,?,?)", (key, r["id"], db.j(x), now().isoformat()))
        n += 1
    return n


def triage_running(uid: str, role: str) -> bool:
    return pkey(uid, role) in _tri_running


def reasons_for(uid: str, role: str, news_id: str) -> dict | None:
    """Причины попадания конкретной новости в ленту (для контекста агента)."""
    p = profile.build(uid)
    n = news.get(news_id, uid=uid)
    if not n or not p:
        return None
    n["extract"] = validated(ExtractItem, n.get("extract"))
    n["n_sources"] = max(1, db.q1("""SELECT COUNT(DISTINCT source) c FROM news WHERE cluster_id=?
                                     AND COALESCE(user_uid,'')=?""", (n["cluster_id"] or n["id"], n["user_uid"] or ""))["c"])
    return score(n, p, role, prefs(uid, role))
