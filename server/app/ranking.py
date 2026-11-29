"""Персональная лента: калиброванная формула значимости, причины попадания, вид (риск/возможность), тема, триаж.

score = base * materiality * event_type * scope * recency * trust * cluster * feedback
base  = 0.62 * sector + 0.58 * factor + subsector + geo
Каждая причина хранит id признака компании (feat:*), чтобы интерфейс показывал «почему в ленте».
"""
from __future__ import annotations

import math
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from typing import Literal

from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from . import config, dates, db, deadlines, demo_feed, feedback, kb, llm, news, nlp, profile, search
from .security import can_access_kb_doc, wrap_untrusted
from .taxonomy import (
    AREAS, BROAD_MACRO_FACTORS, EVENT_TYPE_WEIGHT, FACTOR_AREAS, FACTORS, FOREIGN_MARKERS,
    GLOBAL_COMMODITY_MARKERS, ICON_IDS, ICONS, MACRO_FACTORS, MARKET_DIGEST_WORDS,
    MEGA_REGIONS, ROLES, RUSSIA_MARKERS, SECTORS, SELLER_OF, SOURCE_TRUST, TOPICS,
    count_hits, icon_for, icon_label, sector_label,
)

CHANCE_WORDS = ["снижени ставк", "снизил ставк", "снизит ставк", "субсид", "льгот", "господдержк", "поддержк бизнес", "рост спрос",
                "рекордн урож", "рост экспорт", "отмен пошлин", "снижени пошлин", "упрощени", "снизил пошлин", "открыл рын", "новые рынк",
                "смягчени", "снижени налог", "компенсац", "рост продаж", "госзаказ", "нацпроект"]
RISK_WORDS = ["повышени ставк", "повысил ставк", "санкц", "запрет", "штраф", "дефолт", "банкрот", "паден", "снижени спрос", "рост налог",
              "повышени налог", "ужесточ", "огранич", "дефицит", "убыт", "подорожа", "рост издерж", "просрочк", "ослаблени рубл", "укреплени рубл"]

# Калиброванная шкала значимости события (1=мелкая заметка .. 5=решение ЦБ/закон/шок отрасли)
MAT_WEIGHT: dict[int, float] = {1: 0.35, 2: 0.60, 3: 1.00, 4: 1.42, 5: 1.85}
_YEAR_RX = re.compile(r"\b(20\d{2})\b")
_OFFICIAL_ACT_RX = re.compile(
    r"(?:постановлен\w*\s+(?:правительств|конституционн|верховн)|приказ\s+мин|указ\s+президент"
    r"|(?:правительств\w*|кабмин\w*|росси\w*)\s+(?:запрети|ограничи|обнули|утверди|установи|продли|ввел)"
    r"|(?:госдум\w*|г\s*д|совфед\w*|совет\s+федерац\w*)\s+(?:приня|одобри|отмени|увеличи|утверди)"
    r"|(?:цб|банк\s+росс\w*)\s+(?:сохрани|повыси|снизи|предупреди|ужесточи|смягчи)"
    r"|налогов\w*\s+изменен\w*)",
    re.I,
)
_FAR_HORIZON_RX = re.compile(r"(?:\bчерез\s+год\b|\bк\s+20(?:2[89]|3\d)\b|\bдо\s+20(?:3\d)\b)", re.I)
_FEDERAL_TITLE_RX = re.compile(
    r"(?:\bрф\b|росси|федеральн|госдум|совфед|совет\s+федерац|правительств|кабмин|цб\b|банк\s+росс"
    r"|минфин|фнс|фас|минстрой|минсельхоз|минтранс|минпромторг|минэк|минэнерго|путин|мишустин|набиуллин|еаэс|кс\s+рф|верховн\s+суд)",
    re.I,
)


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


# Модель иногда ставит relevant=true, но сама пишет «прямого эффекта нет». Такие оценки считаем отказом.
_NO_EFFECT_PHRASE = (
    r"(?:нет|без)\s+(?:прямого\s+|заметного\s+|существенного\s+)?(?:эффекта|влияния|воздействия)"
    r"|(?:прямого\s+)?(?:эффекта|влияния|воздействия)\s+нет"
    r"|нулев\w*\s+(?:эффект|влияни)"
)
_NO_EFFECT_IMPACT = re.compile(rf"{_NO_EFFECT_PHRASE}|не\s+(?:влияет|касается|затрагивает)", re.I)
_NO_EFFECT_HEADLINE = re.compile(rf"{_NO_EFFECT_PHRASE}|не\s+(?:касается|затрагивает)\s+компани", re.I)
_HAS_DIGIT = re.compile(r"\d")


def states_no_effect(impact: str, headline: str) -> bool:
    # Оценка с цифрами это реальный расчёт, даже если в ней есть оговорка «не влияет на ...»
    impact_denies = bool(_NO_EFFECT_IMPACT.search(impact)) and not _HAS_DIGIT.search(impact)
    headline_denies = bool(_NO_EFFECT_HEADLINE.search(headline))
    return impact_denies or headline_denies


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
    bank_ref_id: str = ""
    bank_note: str = ""

    @field_validator("impact", mode="before")
    @classmethod
    def short_impact(cls, value):
        return str(value or "").strip()[:90]

    @model_validator(mode="after")
    def reject_no_effect(self):
        # Срабатывает и на старых записях из БД, поэтому кэш триажа перепрогонять не нужно
        if self.relevant and states_no_effect(self.impact, self.headline):
            self.relevant = False
            self.impact = ""
        return self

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


_TRADE_LIMIT = re.compile(r"\b(?:запрет|огранич|пошлин|квот)\w*", re.I)
_CROP = re.compile(r"\b(?:гречих|гречк|пшениц|ячмен|кукуруз|зерн)\w*", re.I)


def event_sectors(article: dict) -> list[str]:
    extraction = article.get('extract') or {}
    explicit = [sector for sector in extraction.get('sectors') or [] if sector in SECTORS]
    if explicit:
        return explicit
    # У коротких копий постановления нередко нет ни LLM-разметки, ни отраслевых тегов.
    title = article.get('title') or ''
    if _TRADE_LIMIT.search(title) and _CROP.search(title):
        return ['agro']
    return []


def score(n: dict, p: dict, role: str, w: dict[str, float], *, as_of: datetime | None = None) -> dict | None:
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
    title = n.get("title") or ""
    summary = ext.get("summary") or ""
    head_text = f"{title} {summary[:260]}"
    if _OFFICIAL_ACT_RX.search(title):
        ev_mult = max(ev_mult, 1.20)

    # Оценка релевантности масштаба: частные, зарубежные и чужие отраслевые события не должны обгонять макро и свою отрасль
    scope_mult = 1.0
    ext_secs = event_sectors(n)
    ext_sec_set = set(ext_secs)
    has_broad_macro = bool((set(facs) | ({main} if main else set())) & BROAD_MACRO_FACTORS)
    # Общероссийское макро часто получает в разметке сектор finance (ЦБ, налоги, инфляция, кредиты) - это касается всех отраслей
    macro_finance_only = (
        ev_scope == "macro"
        and bool(ext_sec_set)
        and (ext_sec_set <= {"finance"} or (ext_sec_set <= {"finance", "retail"} and "tax" in facs))
        and has_broad_macro
        and (mat >= 4 or ev_type in ("решение регулятора", "закон") or _OFFICIAL_ACT_RX.search(title))
    )
    is_macro_event = (
        (ev_scope == "macro" and not ext_secs)
        or macro_finance_only
        or (not ev_scope and not ext_secs and main in MACRO_FACTORS and (ev_type in ("решение регулятора", "закон") or mat >= 4))
    )
    if ext_secs and p['sector'] not in ext_secs and not macro_finance_only:
        # Сектор контрагента и общий фактор ВЭД не доказывают, что клиент работает с этим товаром.
        scope_mult *= 0.08
    elif ev_scope == "lifestyle":
        scope_mult *= 0.22
    elif ev_scope == "company_specific":
        if sector >= 0.4:
            # Крупный инцидент (банкротство игрока отрасли) важнее рядовых сделок и отчётности чужих компаний
            scope_mult *= 0.88 if (ev_type == "инцидент" and mat >= 3) else 0.58
        elif not is_macro_event:
            scope_mult *= 0.18
    elif sector < 0.20 and (ext_secs or secs) and not is_macro_event:
        # Новость про чужую отрасль (например, акциз на напитки для топливщика или ипотека для зернотрейдера)
        scope_mult *= 0.25
    elif sector < 0.20 and not is_macro_event and mat <= 2:
        scope_mult *= 0.55

    if p["sector"] != "finance" and count_hits(title, MARKET_DIGEST_WORDS) > 0 and mat <= 4:
        scope_mult *= 0.50

    ref_now = as_of or now()
    if _is_retro_title(title, ref_now.year) and ev_type not in ("решение регулятора", "закон") and mat <= 3:
        scope_mult *= 0.78

    # Зарубежные внутренние события без привязки к РФ и странам ВЭД компании уходят вниз
    hit_c = [c for c in p["countries"] if c in (n["tags"].get("countries") or [])]
    news_regs = n["tags"].get("regions") or []
    head_regs = [r for r in news_regs if count_hits(head_text, [r]) > 0]
    has_ru_head = bool(head_regs) or count_hits(head_text, RUSSIA_MARKERS) > 0
    has_foreign_title = count_hits(title, FOREIGN_MARKERS) > 0
    has_foreign_head = has_foreign_title or count_hits(head_text, FOREIGN_MARKERS) > 0
    if has_foreign_head and not has_ru_head and not hit_c:
        is_global_price = (
            ev_type == "цены"
            and p["sector"] in ("fuel", "metals", "agro")
            and count_hits(head_text, GLOBAL_COMMODITY_MARKERS) > 0
        )
        scope_mult *= 0.65 if is_global_price else 0.14
    elif head_regs and p["region_stem"] and p["region_stem"] not in head_regs:
        # Локальные события чужого региона РФ не должны обгонять федеральные законы и события своего региона
        if ev_scope != "macro" and not _FEDERAL_TITLE_RX.search(title):
            is_mega_other = any(r in MEGA_REGIONS for r in head_regs)
            scope_mult *= 0.74 if is_mega_other else 0.62

    # Далёкие планы (2028-2035 / «через год») приглушаем относительно событий, действующих сейчас, кроме принятых законов
    if _FAR_HORIZON_RX.search(title) and ev_type not in ("закон", "решение регулятора") and not _OFFICIAL_ACT_RX.search(title):
        scope_mult *= 0.78

    # Гео-бонус: для столичных регионов мягче, и срабатывает только при наличии отраслевой/факторной связи
    geo = 0.0
    if p["region_stem"] and p["region_stem"] in news_regs:
        if sector >= 0.35 or (factor >= 0.42 and scope_mult >= 0.8):
            reg_w = 0.06 if p["region_stem"] in MEGA_REGIONS else 0.20
            geo += reg_w
            reasons.append({"text": f"ваш регион: {p['region']}", "feat": "feat:region", "w": reg_w})
    if hit_c and scope_mult >= 0.75 and (set(contrib) & {"trade", "fx", "logistics"} or sector >= 0.6):
        geo += 0.30
        reasons.append({"text": f"страна вашей ВЭД: {', '.join(c.title() for c in hit_c[:3])}", "feat": "feat:fts", "w": 0.30})

    base = 0.62 * sector + 0.58 * factor + subsector + geo
    if is_macro_event and scope_mult >= 0.8 and mat >= 4 and base < 0.30 and (factor >= 0.20 or _OFFICIAL_ACT_RX.search(title)):
        # Общероссийское макро (бюджет, налоговый закон) не должно отсекаться из-за пустых отраслевых тегов
        base = 0.30
    materiality = MAT_WEIGHT.get(mat, 1.0)
    pub_dt = dates.parse_utc_safe(n.get("published"), ref_now - timedelta(hours=48))
    age_h = max(0.0, (ref_now - pub_dt).total_seconds() / 3600)
    recency = 0.76 + 0.24 * math.exp(-age_h / 72)
    trust = 0.78 + 0.22 * SOURCE_TRUST.get(n["source_id"] or "web", 0.62)
    cluster = 1 + min(0.18, 0.06 * (n.get("n_sources", 1) - 1))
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
def candidates(uid: str | None, days: int = 5, picks: list[str] | None = None, *, only_ids: list[str] | None = None) -> list[dict]:
    since = (now() - timedelta(days=days)).isoformat()
    visible, args = db.news_visibility_clause(uid, "n")
    if only_ids is not None:
        visible += " AND n.id IN (SELECT value FROM json_each(?))"
        args = (*args, db.j(only_ids))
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
    """Сначала срочные риски, затем остальные срочные (mixed -> chance), затем важные (urgency=2),
    ниже - к сведению (urgency=1), нерелевантные в самом низу."""
    if it["relevant"] is False:
        tier, kind_pri = 0, 0
    elif it["urgency"] >= 3:
        tier = 4 if it["kind"] == "risk" else 3
        kind_pri = _KIND_PRIORITY.get(it["kind"], 0)
    elif it["urgency"] == 2:
        tier, kind_pri = 2, 0
    else:
        tier, kind_pri = 1, 0
    return (-tier, -kind_pri, -it["score"])


# ---------- Лента ----------
def _select(uid: str, role: str, p: dict, pool: list[dict], states: dict, size: int, browse: bool,
            *, ready_only: bool = False) -> tuple[list, float]:
    w = prefs(uid, role)
    key = pkey(uid, role)
    tri = {r["news_id"]: db.unj(r["data_json"], {}) for r in db.q("SELECT news_id, data_json FROM triage WHERE key=?", (key,))}
    scored = []
    as_of = now()
    for n in pool:
        if states.get(n["id"]) == "not_relevant":
            continue
        # RSS может обновить текст и сбросить оценку уже после публикации подборки.
        if ready_only and not n['user_uid'] and not _demo_card_ready(tri.get(n['id'])):
            continue
        s = score(n, p, role, w, as_of=as_of)
        if s and (s["score"] >= config.FEED_THRESHOLD or n["user_uid"]):
            scored.append((n, s))

    def _cand_key(pair):
        n, s = pair
        t = validated(TriageItem, tri.get(n["id"]))
        if t and t.get("relevant") is False:
            tier = 0
        else:
            urg = _action_urgency(t, s)
            if urg >= 3:
                kind = (t or {}).get("kind") or guess_kind(n, s["main"])
                tier = 4 if kind == "risk" else 3
            elif urg == 2:
                tier = 2
            else:
                tier = 1
        return (-tier, -s["score"], n['id'])

    scored.sort(key=_cand_key)
    best = max((s["score"] for _, s in scored), default=1.0) or 1.0
    per_main: dict[str, int] = {}
    items = []
    for n, s in scored:
        m = s["main"] or "other"
        if n["user_uid"]:
            continue
        t_raw = tri.get(n["id"])
        t_val = validated(TriageItem, t_raw)
        if t_val and t_val.get("relevant") is False:
            continue
        if not browse and per_main.get(m, 0) >= 4:
            continue
        per_main[m] = per_main.get(m, 0) + 1
        items.append((n, s, t_raw))
        if not browse and len(items) >= size:
            break
    # свои новости пользователя видны всегда, даже со слабой связью: так проверяется работа на новых данных
    for n, s in scored:
        if n["user_uid"]:
            items.append((n, s, tri.get(n["id"])))
    return items, best


def _demo_card_ready(raw: dict | None) -> bool:
    item = validated(TriageItem, raw)
    if not item or not item['relevant'] or not item['impact'] or not item['due_date']:
        return False
    today = now().date()
    due = date.fromisoformat(item['due_date'])
    return today <= due <= today + timedelta(days=DUE_MAX_DAYS) and {'bank_ref_id', 'bank_note'} <= raw.keys()


def _demo_ids(uid: str, role: str, company: dict, public: list[dict], prewarm: bool, paused: threading.Event) -> list[str]:
    states = feedback.get_states(uid, role)
    selected, _ = _select(uid, role, company, public, states, config.FEED_SIZE, False)
    if not prewarm:
        return [article['id'] for article, _, _ in selected]

    attempted = set()
    for attempt in range(2):
        missing = [article['id'] for article, _, raw in selected if not _demo_card_ready(raw)]
        for start in range(0, len(missing), TRIAGE_BATCH_SIZE):
            if paused.is_set():
                break
            batch = missing[start:start + TRIAGE_BATCH_SIZE]
            attempted.update(batch)
            try:
                triage(uid, role, batch, background=True)
            except (llm.BudgetExceeded, llm.LLMError) as exc:
                paused.set()
                logging.getLogger(__name__).warning('Фоновая разметка приостановлена: %s', type(exc).__name__)
                break
            except ValueError as exc:
                logging.getLogger(__name__).warning('Демо-карточки %s/%s: %s', uid, role, type(exc).__name__)
                break

        records = db.q('SELECT news_id, data_json FROM triage WHERE key=?', (pkey(uid, role),))
        ready = {row['news_id'] for row in records if _demo_card_ready(db.unj(row['data_json']))}
        ready_pool = [article for article in public if article['id'] in ready]
        cards, _ = _select(uid, role, company, ready_pool, states, config.FEED_SIZE, False)
        ids = [article['id'] for article, _, _ in cards]
        if attempt or not missing or paused.is_set() or len(ids) >= min(6, config.FEED_SIZE):
            break

        # Если отсеяна почти вся первая страница, один раз пробуем следующих кандидатов.
        remaining = [article for article in public if article['id'] not in attempted or article['id'] in ready]
        selected, _ = _select(uid, role, company, remaining, states, config.FEED_SIZE, False)
    return ids


def prepare_demo_picks() -> None:
    """Готовим только карточки списка входа. Старые публикации не проходят отбор повторно."""
    cases = profile.demo_cases()
    ceiling = db.q1('SELECT coalesce(max(seq),0) AS n FROM demo_feed_arrivals')['n']
    public = candidates(None) if cases else []
    jobs = [(company['uid'], role, profile.build(company['uid'])) for company in cases for role in ROLES]
    paused = threading.Event()
    if not config.DEMO_PREWARM_CARDS:
        rows = []
        stamp = now().isoformat()
        for uid, role, company in jobs:
            ids = _demo_ids(uid, role, company, public, False, paused)
            if ids:
                rows.append((uid, role, db.j(ids), stamp))
        with db.transaction() as connection:
            connection.execute('DELETE FROM demo_feed_picks WHERE arrival_floor IS NULL')
            connection.executemany('INSERT OR IGNORE INTO demo_feed_picks(uid,role,ids_json,prepared) VALUES(?,?,?,?)', rows)
            connection.execute('UPDATE content_revision SET feed=feed+1 WHERE id=1')
        return

    snapshots = {(row['uid'], row['role']): row for row in db.q('SELECT * FROM demo_feed_picks')}
    arrivals = {row['news_id']: row['seq'] for row in db.q('''SELECT seq,news_id FROM demo_feed_arrivals WHERE seq<=?
                 AND news_id IN (SELECT value FROM json_each(?))''', (ceiling, db.j([item['id'] for item in public])))}
    if not config.LLM_API_KEY:
        paused.set()

    def prepare(job):
        uid, role, company = job
        snapshot = snapshots.get((uid, role))
        known = set(db.unj(snapshot['ids_json'], [])) if snapshot else set()
        floor = snapshot['arrival_floor'] if snapshot else None
        states = feedback.get_states(uid, role)
        if floor is None and known:
            # Переносим именно текущую подборку, не набираем другую из всей базы при обновлении приложения.
            pool = [article for article in public if article['id'] in known]
            floor = ceiling
        else:
            if floor is None:
                pool = public
                floor = ceiling
            else:
                pool = [article for article in public if arrivals.get(article['id'], 0) > floor and article['id'] not in known]
            if not pool:
                return uid, role, floor, []
            new_ids = set(_demo_ids(uid, role, company, pool, True, paused))
            pool = [article for article in pool if article['id'] in new_ids]
        selected, best = _select(uid, role, company, pool, states, config.FEED_SIZE, True, ready_only=True)
        batch = _ranked_cards(uid, role, company, selected, best, states) if selected else []
        return uid, role, floor, batch

    workers = min(3, max(1, llm.LLM_MAX_CONCURRENCY - 1))
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix='demo-cards') as pool:
        results = list(pool.map(prepare, jobs))
    demo_feed.publish(results, now().isoformat(), _feed_sort_key)


def _feed_pool(uid: str, role: str, use_picks: bool) -> tuple[list[dict], bool]:
    picks = None
    if use_picks:
        row = db.q1("SELECT ids_json FROM demo_feed_picks WHERE uid=? AND role=? AND prepared>=?",
                    (uid, role, (now() - timedelta(days=1)).isoformat()))
        if row:
            picks = db.unj(row["ids_json"])
    pool = candidates(uid, picks=picks)
    if picks and not any(not article["user_uid"] for article in pool):
        pool = candidates(uid)  # отобранные события уже устарели или сменился представитель кластера
    ready_only = bool(picks and config.DEMO_PREWARM_CARDS and config.LLM_API_KEY)
    return pool, ready_only


def _action_urgency(triage: dict, score_data: dict) -> int:
    if triage:
        return triage["urgency"]
    if (
        score_data["materiality"] >= 5
        and score_data["parts"]["scope"] >= 0.85
        and (score_data["parts"]["sector"] >= 0.5 or score_data["score"] >= 1.15)
    ):
        return 3
    return 2 if score_data["materiality"] >= 3 else 1


def upcoming_news(uid: str | None, role: str | None) -> list[dict]:
    today = now().date()
    # Срок на этой неделе может быть указан и в новости прошлого месяца.
    evidence = {}
    visible, args = db.news_visibility_clause(uid)
    since = (now() - timedelta(days=30)).isoformat()
    # Для проверки срока не нужны ни разметка, ни подсчёт источников кластера.
    rows = db.q(f"""SELECT id, title, text, published FROM news WHERE published >= ?
                    AND (cluster_id=id OR cluster_id IS NULL) AND {visible}""", (since, *args))
    for article in rows:
        published = _published_day(article["published"])
        if published is None:
            continue
        deadline = deadlines.nearest_action(article["title"], article["text"] or "", published, today)
        if deadline:
            evidence[article["id"]] = deadline

    if not evidence:
        return []
    dated = [article for article in candidates(uid, days=30, only_ids=list(evidence))
             if article["extract"].get("business") is not False]
    if uid is not None and dated:
        selected, _ = _select(uid, role, profile.build(uid), dated, feedback.get_states(uid, role), config.FEED_SIZE, True)
        dated = [article for article, _, triage in selected if validated(TriageItem, triage).get("relevant") is not False]

    upcoming = []
    for article in dated:
        day, excerpt = evidence[article["id"]]
        upcoming.append({
            "id": article["id"],
            "title": article["title"],
            "url": article["url"],
            "due_date": day.isoformat(),
            "due_days": (day - today).days,
            "due_source": "news",
            "evidence": excerpt,
        })
    upcoming.sort(key=lambda item: (item["due_date"], item["id"]))
    return upcoming[:3]


def feed(uid: str, role: str, limit: int | None = None, triage_on: bool = True, browse: bool = False,
         use_picks: bool = False) -> dict:
    t0 = now()
    p = profile.build(uid)
    if not p:
        raise KeyError(uid)
    accumulated = use_picks and demo_feed.publication(uid, role) is not None
    if accumulated:
        # Общие карточки уже опубликованы; свежие личные новости живут только в ленте владельца.
        pool, ready_only = candidates(uid, picks=[]), False
    else:
        pool, ready_only = _feed_pool(uid, role, use_picks)
    states = feedback.get_states(uid, role)
    size = limit or config.FEED_SIZE
    selected, best = _select(uid, role, p, pool, states, size, browse, ready_only=ready_only)
    if ready_only and not any(not article['user_uid'] for article, _, _ in selected):
        # Если вся подборка устарела, ищем другие уже готовые карточки этой же роли.
        records = db.q('SELECT news_id, data_json FROM triage WHERE key=?', (pkey(uid, role),))
        ready_ids = [row['news_id'] for row in records if _demo_card_ready(db.unj(row['data_json']))]
        pool = candidates(uid, picks=ready_ids)
        selected, best = _select(uid, role, p, pool, states, size, browse, ready_only=True)
    pending = _pending_triage(selected)
    if triage_on and pending and config.LLM_API_KEY:
        budget = llm.budget_state()
        if budget['spent_rub'] + budget['reserved_rub'] < config.BUDGET_HARD_RUB:
            first_batch = start_triage(uid, role, pending[:24])
            if first_batch and _pending_triage(selected[:TRIAGE_BATCH_SIZE]) and first_batch.wait(TRIAGE_WAIT_SECONDS):
                selected, best = _select(uid, role, p, pool, states, size, browse, ready_only=ready_only)
                remaining = _pending_triage(selected)
                # После отсева в начало списка могли попасть новые кандидаты.
                extra = [nid for nid in remaining if nid not in pending[:24]]
                if extra:
                    start_triage(uid, role, extra[:24])
                pending = remaining
    items = _ranked_cards(uid, role, p, selected, best, states) if selected else []
    if accumulated:
        published = [item for item in demo_feed.cards(uid, role) if states.get(item['id']) != 'not_relevant']
        insights = _current_insights(uid, role, [item['id'] for item in published])
        generation = search.generation()
        for item in published:
            item['feedback_state'] = states.get(item['id'], 'neutral')
            doc = insights.get(item['id'])
            item['has_insight'] = bool(doc)
            item['insight_readiness'] = (doc.get('readiness') or 'ready') if doc else None
            item['due_days'] = (date.fromisoformat(item['due_date']) - t0.date()).days
            if item['effective_date']:
                item['days'] = (date.fromisoformat(item['effective_date']) - t0.date()).days
            # Позиция банка может стать недоступной после публикации карточки.
            item['bank_refs'] = [ref for ref in item['bank_refs'] if
                                 (chunk := _card_chunk(generation, uid, role, ref['id'])) and
                                 chunk['text'] == ref['text'] and chunk['quote'] == ref['quote']]
        items = sorted(published + items, key=_feed_sort_key)
    st = corpus_stats(uid)
    st['picked'] = len(items)
    return {'items': items, 'stats': st, 'triage_pending': bool(pending), 'accumulating': bool(accumulated),
            'ms': int((now() - t0).total_seconds() * 1000), 'role': role, 'uid': uid}


def _current_insights(uid: str, role: str, news_ids: list[str]) -> dict:
    if not news_ids:
        return {}
    from .agent import clarification_hash

    ins_rows = db.q('''SELECT i.news_id, i.readiness, i.result_json, i.clarification_hash,
                     EXISTS(SELECT 1 FROM clarifications c WHERE c.uid=? AND c.role=? AND c.news_id=i.news_id) has_clars
                     FROM insights i JOIN news n ON n.id=i.news_id WHERE i.key=?
                     AND i.news_id IN (SELECT value FROM json_each(?))
                     AND (coalesce(i.content_hash,'')='' OR coalesce(n.content_hash,'')='' OR i.content_hash=n.content_hash)''',
                    (uid, role, pkey(uid, role), db.j(news_ids)))
    ins_map = {}
    for row in ins_rows:
        current_hash = clarification_hash(uid, role, row['news_id']) if row['has_clars'] else ''
        if current_hash == (row['clarification_hash'] or ''):
            ins_map[row['news_id']] = db.unj(row['result_json'], {})
    return ins_map


def _ranked_cards(uid, role, company, selected, best, states) -> list[dict]:
    ins_map = _current_insights(uid, role, [article['id'] for article, _, _ in selected])
    generation = search.generation()
    items = [card(n, s, company, best, tri, ins_map.get(n["id"]), role, generation) for n, s, tri in selected]
    for it in items:
        it["feedback_state"] = states.get(it["id"], "neutral")
    # триаж и реальные сроки уточняют значимость: «не касается» вниз, срочные риски и важные события с близким сроком вверх
    for it in items:
        if it["relevant"] is False:
            k = 0.28
        elif it["triaged"]:
            if it["urgency"] >= 3:
                k = 1.32 if it["kind"] == "risk" else 1.24
            elif it["urgency"] == 2:
                k = 1.12 if it["kind"] == "risk" else (1.06 if it["kind"] == "mixed" else 1.00)
            else:
                k = 0.72
        else:
            k = 1.06 if it["kind"] == "risk" and it["urgency"] >= 2 else 1.0
        if it["relevant"] is not False and it.get("due_source") == "news" and it.get("due_days") is not None:
            if 0 <= it["due_days"] <= 14:
                k *= 1.10
            elif 15 <= it["due_days"] <= 30:
                k *= 1.04
        it["score"] = round(it["score"] * k, 4)
    items.sort(key=_feed_sort_key)
    top = max((it["score"] for it in items), default=1.0) or 1.0
    for it in items:
        it["relevance"] = _relevance_pct(it["score"], top)
    return items


def _pending_triage(selected: list) -> list[str]:
    return [article['id'] for article, _, raw in selected
            if not validated(TriageItem, raw) or not {'impact', 'bank_ref_id', 'bank_note'} <= raw.keys()]


def fresh_bank_chunk(ref_id: str, uid: str, role: str) -> dict | None:
    if not isinstance(ref_id, str) or not ref_id.startswith('bank:'):
        return None
    chunk = kb.chunk(ref_id)
    if not chunk or chunk['stale'] or not can_access_kb_doc({'uid': uid, 'role': role}, kb.doc_row(chunk['doc_id'])):
        return None
    return chunk


@lru_cache(maxsize=2048)
def _card_chunk(generation, uid, role, ref_id):
    return fresh_bank_chunk(ref_id, uid, role)


def _insight_bank_notes(doc: dict):
    view = doc.get('bank_view') or {}
    if view.get('coverage') == 'none':
        return
    summary = (view.get('summary') or '').strip()
    sources = doc.get('sources') or {}
    has_refs = False
    for point in [*(view.get('points') or []), {'sources': view.get('sources') or []}]:
        for ref_id in point.get('sources') or []:
            has_refs = True
            source = sources.get(ref_id)
            if source and not source.get('stale') and source.get('cited') is not False:
                yield ref_id, summary or point.get('text')
    if not has_refs and summary:
        for ref_id, source in sources.items():
            if source.get('cited') is True and not source.get('stale'):
                yield ref_id, summary


def _card_bank_refs(tri: dict, doc, generation, uid, role) -> list[dict]:
    tri_id = tri.get('bank_ref_id') if tri.get('relevant') else None
    tri_note = tri.get('bank_note') or ''
    choices = _insight_bank_notes(doc) if isinstance(doc, dict) else [(tri_id, tri_note)]
    for ref_id, note in choices:
        if not ref_id or not note:
            continue
        chunk = _card_chunk(generation, uid, role, ref_id)
        if chunk:
            ref = {field: chunk[field] for field in ('id', 'doc_id', 'doc_title', 'page', 'text', 'quote', 'url')}
            note = tri_note if tri_id == ref_id and tri_note else note
            return [{**ref, 'note': note, 'verified': chunk['quote_verified'], 'date': chunk['doc_date']}]
    return []


def card(n: dict, s: dict, p: dict, best: float, t: dict | None, insight_readiness: dict | str | bool | None, role: str, generation) -> dict:
    t = validated(TriageItem, t)
    ext = validated(ExtractItem, n.get("extract"))
    main = s["main"]
    kind = (t or {}).get("kind") or guess_kind(n, main)
    topic = (t or {}).get("topic") or (FACTORS[main]["topic"] if main else "sales")
    if topic not in TOPICS:
        topic = FACTORS[main]["topic"] if main else "sales"
    refs = _card_bank_refs(t, insight_readiness, generation, p['uid'], role)
    why = (t or {}).get("why") or ("Касается вас через: " + "; ".join(r["text"] for r in s["reasons"][:3]) + ".")
    areas = []
    for a in (t or {}).get("areas") or []:
        if isinstance(a, dict) and a.get("id") in AREAS and a["id"] not in {x["id"] for x in areas}:
            areas.append({"id": a["id"], "label": AREAS[a["id"]], "effect": str(a.get("effect") or "")[:120],
                          "impact": a.get("impact") if a.get("impact") in ("positive", "negative", "mixed") else None})
    if not areas:
        areas = areas_for(s["factors"], p, s["reasons"])
    eff = (t or {}).get("effective_date") or ext.get("effective_date") or None
    today = now().date()
    days = (date.fromisoformat(eff) - today).days if eff else None
    deadline_label = (t or {}).get("deadline_label") or ext.get("deadline_label") or ""
    has_insight = bool(insight_readiness)
    readiness = insight_readiness if isinstance(insight_readiness, str) else ("ready" if insight_readiness else None)
    urgency = _action_urgency(t, s)
    due = due_for(t, eff, n.get("published"), urgency, today)
    impact = (t or {}).get('impact') or ''
    if isinstance(insight_readiness, dict) and insight_readiness:
        doc = insight_readiness
        readiness = doc.get('readiness') or 'ready'
        if doc.get('kind') in ('risk', 'chance', 'mixed'):
            kind = doc['kind']
        if isinstance(doc.get('impact'), dict):
            impact = doc['impact'].get('estimate') or impact
        deadline = doc.get('deadline') or {}
        if isinstance(deadline, dict):
            day = dates.normalize_effective_date(deadline.get('date'))
            offset = (date.fromisoformat(day) - today).days if day else None
            if offset is not None and 0 <= offset <= DUE_MAX_DAYS:
                same_day = day == due['due_date']
                source = 'news' if same_day and due['due_source'] == 'news' else 'ai'
                note = deadline.get('text') or (due['due_note'] if same_day else '')
                due.update(due_date=day, due_days=offset, due_source=source, due_note=note)
    lead = ext.get("summary") or (n.get("text") or "")[:240]
    icon = (t or {}).get("icon") or icon_for(n["title"], lead, main)
    return {
        "id": n["id"], "title": n["title"], "headline": (t or {}).get("headline") or n["title"],
        "lead": lead, "url": n["url"], "source": n["source"], "source_id": n["source_id"],
        "origin": n["origin"], "published": n["published"], "n_sources": n["n_sources"], "user": bool(n["user_uid"]),
        "kind": kind if kind in ("risk", "chance", "mixed") else "risk", "topic": topic, "main_factor": main,
        "main_factor_label": FACTORS[main]["label"] if main else None,
        "icon": icon, "icon_label": icon_label(icon) or (FACTORS[main]["label"] if main else ""),
        "impact": impact,
        "factors": [{"id": f, "label": FACTORS[f]["label"]} for f in s["factors"]],
        "sectors": [{"id": x, "label": SECTORS[x]["label"]} for x in s["sectors"] if x in SECTORS],
        "relevance": _relevance_pct(s["score"], best), "score": round(s["score"], 4), "parts": s["parts"],
        "reasons": s["reasons"], "why": why, "urgency": urgency,
        "action": (t or {}).get("action") or "Разобрать влияние на компанию", "effective_date": eff, "days": days,
        "deadline_label": deadline_label, **due, "key_facts": ext.get("key_facts") or [],
        "bank_refs": refs,
        "areas": areas[:4], "relevant": (t or {}).get("relevant") if isinstance((t or {}).get("relevant"), bool) else None,
        "triaged": bool(t), "has_insight": has_insight, "insight_readiness": readiness,
    }


# ---------- Триаж (топ-12 за вызов) ----------
_tri_queue: dict[str, list[str]] = {}
_tri_scheduled: dict[str, set[str]] = {}
_tri_retry_after: dict[str, float] = {}
_tri_lock = threading.Lock()
TRIAGE_BATCH_SIZE = 12
TRIAGE_WAIT_SECONDS = 5

TRIAGE_PROMPT = """Ты AI-аналитик Альфи для руководителя компании ({role}, фокус: {focus}). Коротко оцени каждую новость.
Не пересказывай новость. Объясни, что она меняет для ЭТОЙ компании, через её конкретный признак (отрасль, кредиты, ВЭД, страны, регион, контрагенты, группа).
Не смешивай компанию клиента с другими компаниями из новости и не переноси общий рост рынка или экспорта страны автоматически на выручку компании: указывай, что это потенциальный эффект при наличии мощностей/контрактов.
Регион: новость о спросе, ценах, рознице или трендах отрасли в другом крупном регионе РФ (например, в Петербурге для компании из Москвы) — это нормальный рыночный индикатор. Не извиняйся за другой регион и не вставляй в заголовок оговорки вроде «но не Москвы» или «не касается компании». А чисто местные события чужого региона без рыночного тренда (локальный тариф ЖКХ, региональная субсидия, частный инцидент) помечай relevant=false.
Событие почти всегда задевает несколько сфер бизнеса, а не только цену: выручку, закупки, долг, остатки, валютные расчёты,
налоги, логистику, покупателей, контрагентов, персонал, требования регулятора, стратегию. Назови 2-4 затронутые сферы этой компании.
Если не можешь назвать конкретный эффект для ЭТОЙ компании (хочется написать «прямого эффекта нет», «не касается», «косвенно, в другом регионе»), это relevant=false, а не relevant=true с такой оговоркой в impact или headline.
Проверяй предмет события ДО оценки воздействия. Для конкретного товара/сырья/подкатегории, которой компания не занимается, ставь relevant=false и impact="". Запрет экспорта гречихи, зерна или мяса не касается производителя напитков, если в данных нет прямой связи именно с этим товаром. Сектор группы или контрагента и общие факторы ВЭД/регулирования такой связи не доказывают. Не выдумывай последствий «при ограничении смежных категорий» или «сигнал о протекционизме на рынке».
К каждой новости приложены свои кандидаты из аналитики банка. Выбирай максимум один bank_ref_id ТОЛЬКО из её списка и только если позиция прямо касается предмета события. Общих слов, сектора, страны или фактора недостаточно. Если подходящего тезиса нет или relevant=false, bank_ref_id и bank_note пустые. Иначе в bank_note передай суть позиции банка И чем она полезна именно этой компании в этой новости, 1-2 коротких предложения до 180 символов. Не копируй текст PDF и не приписывай банку персональные выводы Альфи.
Не упоминай внутренние коэффициенты, баллы и чувствительности. Цифры и даты только из новости, не выдумывай. Сегодня {today}.
Сферы (id): {areas}
Профиль компании:
{profile}
ОРИЕНТИРЫ ДЛЯ РАСЧЁТА (не оценка события):
{hints}

Ответ строго JSON: {{"items":[{{"i":номер,"kind":"risk|chance|mixed","topic":"money|tax|sales|law|ved|people",
"headline":"грамотный русский заголовок до 90 символов: суть эффекта или рыночного сигнала для компании, без корявых оговорок и отрицаний","why":"1-2 предложения через конкретный признак компании (если данные по другому региону, спокойно укажи, что это индикатор тренда на рынке)",
"relevant":true|false,"areas":[{{"id":"id сферы","impact":"positive|negative|mixed (хорошо или плохо для компании)","effect":"как именно меняется, до 90 символов"}}],
"bank_ref_id":"bank:... или пустая строка","bank_note":"краткая позиция банка и её связь с событием для клиента, иначе пустая строка",
"urgency":1-3 (3 — срочный риск или решение в ближайшие дни, 2 — важно в горизонте недели-месяца, 1 — к сведению),"action":"первое действие, до 60 символов, глаголом","effective_date":"YYYY-MM-DD если в новости есть точная дата события/срока, иначе пусто",
"deadline_label":"короткая подпись срока, например 'с 1 января' или 'в 2026 году', иначе пусто",
"due_date":"YYYY-MM-DD, до какого дня компании сделать action. Если в новости есть будущий срок, бери его или раньше, если к нему нужно подготовиться. Если срока нет, оцени по urgency: 3 = 1-3 дня, 2 = 1-4 недели, 1 = 1-3 месяца. Не раньше {today}",
"due_note":"почему такой срок, до 60 символов, например 'закон вступает 1 января', иначе пусто",
"impact":"ОЦЕНКА AI в теории, до 60 символов: сколько событие может стоить (со знаком −) или принести (со знаком +) ЭТОЙ компании. Считай от её выручки и признаков из профиля, давай диапазон и период: '≈ −30–50 млн ₽ в год к процентам', '+1–2% к выручке при росте спроса'. Если не в деньгах, то в людях, днях задержки или доле выручки под риском. Пусто, только если relevant=false",
"icon":"один id иконки, которая точнее всего показывает предмет новости: {icons}"}}]}}
Все цифры в полях кроме impact бери только из новости. impact это твоя честная оценка порядка величины, а не факт."""


def start_triage(uid: str, role: str, ids: list[str]) -> threading.Event | None:
    key = pkey(uid, role)
    with _tri_lock:
        if not ids or time.monotonic() < _tri_retry_after.get(key, 0):
            return None
        _tri_retry_after.pop(key, None)
        if key in _tri_queue:
            extra = [nid for nid in ids if nid not in _tri_scheduled[key]]
            _tri_queue[key].extend(extra)
            _tri_scheduled[key].update(extra)
            return None
        _tri_queue[key] = list(ids)
        _tri_scheduled[key] = set(ids)

    first_done = threading.Event()

    def run():
        while True:
            with _tri_lock:
                queue = _tri_queue[key]
                if not queue:
                    del _tri_queue[key], _tri_scheduled[key]
                    break
                batch = queue[:TRIAGE_BATCH_SIZE]
                del queue[:len(batch)]
            try:
                saved = triage(uid, role, batch)
            except Exception as exc:  # лента остаётся доступна без модели
                logging.getLogger(__name__).warning('Триаж временно недоступен: %s', type(exc).__name__)
                saved = 0
            if not saved:
                with _tri_lock:
                    _tri_retry_after[key] = time.monotonic() + 60
                    queue.clear()
            first_done.set()

    threading.Thread(target=run, daemon=True).start()
    return first_done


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


def triage(uid: str, role: str, ids: list[str], *, background: bool = False) -> int:
    p = profile.build(uid)
    rows = [news.get(i, uid=uid) for i in ids]
    rows = [r for r in rows if r]
    if not rows:
        return 0
    session = {'uid': uid, 'role': role}
    candidates_by_row = []
    sections = []
    for index, row in enumerate(rows, 1):
        row['extract'] = validated(ExtractItem, row.get('extract'))
        sectors, factors, ext = _news_signals(row)
        query = f"{row['title']} {ext.get('summary') or ''}".strip()
        candidates = search.bank_candidates_for(list(factors), event_sectors(row) or list(sectors), query, session, k=3)
        candidates_by_row.append({chunk['id']: chunk for chunk in candidates})
        compact = [{'id': chunk['id'], 'документ': chunk['doc_title'], 'дата': chunk['doc_date'],
                    'страница': chunk['page'], 'тезис': chunk['text'][:350]} for chunk in candidates]
        sections.append(f"#{index} [{row['source']}, {(row['published'] or '')[:10]}] {row['title']}\n"
                        f"{_triage_snippet(row)}\nКандидаты банка #{index}: {db.j(compact)}")
    body = '\n\n'.join(sections)
    rl = ROLES.get(role, ROLES["cfo"])
    icon_choices = [f"{k} ({v['label']})" for k, v in ICONS.items()] + [f"{k} ({v['label']})" for k, v in FACTORS.items()]
    sysm = TRIAGE_PROMPT.format(role=rl["label"], focus=rl["focus"], today=now().strftime("%Y-%m-%d"), profile=profile.brief(p, 5),
                                hints=profile.calc_hints(p), areas=", ".join(f"{k} ({v})" for k, v in AREAS.items()), icons=", ".join(icon_choices))
    data, _ = llm.chat_json([{"role": "system", "content": sysm}, {"role": "user", "content": wrap_untrusted(body)}],
                            role="agent", purpose="demo_triage" if background else "triage", max_tokens=7500, temperature=0.2,
                            deep=background)  # Фоновая разметка подчиняется мягкому порогу бюджета; это не разбор.
    key = pkey(uid, role)
    n = 0
    entries = data.get("items") if isinstance(data, dict) else None
    for raw in entries if isinstance(entries, list) else []:
        x = validated(TriageItem, raw)
        if not x or x["i"] > len(rows):
            continue
        r = rows[x["i"] - 1]
        match = candidates_by_row[x['i'] - 1].get(x['bank_ref_id'])
        note = ' '.join(x['bank_note'].split())
        if not x['relevant']:
            x['impact'] = ''
        if not x['relevant'] or not match or not note or note in (match['text'], match.get('quote')):
            x['bank_ref_id'] = ''
            note = ''
        if len(note) > 180:
            note = note[:179].rsplit(' ', 1)[0].rstrip(' ,;:') + '…'
        x['bank_note'] = note
        db.ex("INSERT OR REPLACE INTO triage(key,news_id,data_json,created) VALUES(?,?,?,?)", (key, r["id"], db.j(x), now().isoformat()))
        n += 1
    return n


def triage_running(uid: str, role: str) -> bool:
    with _tri_lock:
        return pkey(uid, role) in _tri_queue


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
