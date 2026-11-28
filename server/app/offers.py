"""Предложения сервисов Альфа-Бизнеса к шагам разбора и ответам чата.

Альфи не придумывает продукты: кнопка появляется, только если текст шага или ответа
совпал с ключевыми словами сервиса из каталога и профиль компании подходит
(форвард только при ВЭД, процентный своп только при кредитах и т.д.).
API Альфа-Бизнеса пока нет, поэтому на фронте это предзаполненный черновик заявки
без реальной отправки. Подбор детерминированный: работает и для старых разборов из кэша.
"""
from __future__ import annotations

import re
from typing import Any, Callable

from .profile import bn

ProfileCheck = Callable[[dict], bool]


def _has_ved(p: dict) -> bool:
    has_countries = bool(p.get("countries"))
    ved_feature = next((f for f in p.get("features", []) if f["id"] == "feat:fts"), None)
    return has_countries or bool(ved_feature and ved_feature["value"] != "нет")


def _has_product(name: str) -> ProfileCheck:
    return lambda p: name in (p.get("products") or [])


def _has_group(p: dict) -> bool:
    return (p.get("group") or {}).get("n", 0) > 1


def _always(_p: dict) -> bool:
    return True


# Порядок важен: при равном счёте выигрывает сервис выше по списку (более узкий)
CATALOG: dict[str, dict[str, Any]] = {
    "fx_forward": {
        "service": "Валютный форвард",
        "button": "Зафиксировать курс",
        "hint": "Форвард на юань онлайн",
        "icon": "fx",
        "section": "ВЭД · Хеджирование",
        "about": "Форвард на юань онлайн под лимит: без обеспечения, визита в офис и согласования каждой сделки.",
        "keywords": ["курс", "валют", "юан", "хедж", "форвард", "конверт", "девальв"],
        "fits": _has_ved,
    },
    "customs_overdraft": {
        "service": "Овердрафт к таможенной карте",
        "button": "Подключить овердрафт",
        "hint": "Лимит на таможенные платежи",
        "icon": "customs",
        "section": "ВЭД · Таможня",
        "about": "Лимит на таможенные платежи, чтобы груз не стоял на границе из-за кассового разрыва.",
        "keywords": ["таможен", "пошлин", "утильсбор", "ввозн"],
        "fits": _has_ved,
    },
    "ved_consult": {
        "service": "Консультация валютного контроля",
        "button": "Спросить эксперта ВЭД",
        "hint": "Проверка контракта и документов",
        "icon": "trade",
        "section": "ВЭД · Валютный контроль",
        "about": "Эксперт валютного контроля проверит контракт и документы под новые правила.",
        "keywords": ["валютн контрол", "валютного контрол", "внешнеторгов", "вэд", "репатриац", "коды валютн"],
        "fits": _has_ved,
    },
    "rate_hedge": {
        "service": "Процентный своп или опцион",
        "button": "Застраховать ставку",
        "hint": "Своп или потолок ставки",
        "icon": "rate",
        "section": "Хеджирование · Процентный риск",
        "about": "Замена плавающей ставки на фиксированную или потолок ставки по кредиту.",
        "keywords": ["ставк", "плавающ", "своп", "процентн расход", "стоимост долг"],
        "fits": _has_product("Кредиты"),
    },
    "credit": {
        "service": "Кредит или рефинансирование",
        "button": "Запросить кредит",
        "hint": "Линия или рефинансирование",
        "icon": "credit",
        "section": "Кредитование",
        "about": "Кредитная линия, рефинансирование или кредит с господдержкой под задачу из разбора.",
        "keywords": ["рефинанс", "кредит", "займ", "оборотн", "господдерж", "льготн", "субсид", "финансирован", "фондирован", "структур долг", "долгов нагрузк"],
        "fits": _always,
    },
    "guarantee": {
        "service": "Банковская гарантия",
        "button": "Оформить гарантию",
        "hint": "Тендер, исполнение, возврат НДС",
        "icon": "report",
        "section": "Гарантии",
        "about": "Тендерная гарантия, гарантия исполнения контракта или возмещения НДС.",
        "keywords": ["гарант", "тендер", "госзакуп", "госзаказ", "44-фз", "223-фз", "госконтракт", "возмещени ндс"],
        "fits": _always,
    },
    "factoring": {
        "service": "Факторинг",
        "button": "Подключить факторинг",
        "hint": "Деньги за отгрузку сразу",
        "icon": "payments",
        "section": "Финансирование поставок",
        "about": "Деньги за отгрузку сразу, не дожидаясь оплаты от покупателя.",
        "keywords": ["факторинг", "отсрочк", "дебитор", "неплатеж", "задержк", "кассов разрыв", "кассовый разрыв", "оплат покупател"],
        "fits": _always,
    },
    "leasing": {
        "service": "Лизинг",
        "button": "Подобрать лизинг",
        "hint": "Техника, транспорт, оборудование",
        "icon": "auto",
        "section": "Лизинг",
        "about": "Техника, транспорт или оборудование в лизинг, в том числе до подорожания.",
        "keywords": ["лизинг", "оборудован", "спецтехник", "техник", "автопарк"],
        "fits": _always,
    },
    "counterparty_check": {
        "service": "Проверка контрагента",
        "button": "Проверить контрагента",
        "hint": "Суды, долги, санкции",
        "icon": "sanctions",
        "section": "Безопасность",
        "about": "Отчёт по контрагенту: суды, банкротство, санкции, финансы и связи.",
        "keywords": ["контрагент", "поставщик", "покупател", "банкрот", "санкц", "суд", "иск", "надёжн", "надежн"],
        "fits": _always,
    },
    "deposit": {
        "service": "Депозит",
        "button": "Разместить депозит",
        "hint": "Доход на свободные деньги",
        "icon": "subsidy",
        "section": "Управление ликвидностью",
        "about": "Депозит или неснижаемый остаток: зафиксировать доходность на свободные деньги.",
        "keywords": ["депозит", "остатк на счет", "свободн ден", "свободн ликвидн", "доходност", "размест", "неснижаем"],
        "fits": _always,
    },
    "cash_pooling": {
        "service": "Единый остаток",
        "button": "Собрать остатки",
        "hint": "Деньги группы на одном счёте",
        "icon": "chart",
        "section": "Управление ликвидностью",
        "about": "Автоматически собирать деньги компаний группы на одном счёте.",
        "keywords": ["ликвидност", "группы компан", "внутригрупп", "кэш-пул"],
        "fits": _has_group,
    },
}

MANAGER = {
    "service": "Встреча с менеджером",
    "button": "Обсудить с менеджером",
    "hint": "Передадим ему этот разбор",
    "icon": "manager",
    "section": "Персональный менеджер",
    "about": "Менеджер получит разбор и перезвонит, чтобы подобрать решение.",
}

# Слово продукта от модели (actions[].product) весит больше, чем случайное слово в тексте
PRODUCT_WEIGHT = 3
MIN_SCORE_ACTION = 1
# В чате кнопка появляется реже: нужно хотя бы два попадания, иначе каждый ответ про ставку обрастал бы кнопками
MIN_SCORE_CHAT = 2
CHAT_LIMIT = 2


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").lower().replace("ё", "е"))


def _hits(keywords: list[str], text: str) -> int:
    count = 0
    for kw in keywords:
        stems = _norm(kw).split()
        # каждая основа с начала слова («суд» не ловится в «государство»), многословный ключ
        # требует все основы рядом (до 40 символов между ними)
        pattern = r".{0,40}?".join(r"\b" + re.escape(stem) for stem in stems)
        if re.search(pattern, text):
            count += 1
    return count


def rank(text: str, p: dict | None, product: str = "") -> list[tuple[str, int]]:
    """Сервисы по убыванию совпадений, только подходящие компании."""
    body = _norm(text)
    product_text = _norm(product)
    scored = []
    for order, (offer_id, item) in enumerate(CATALOG.items()):
        if p and not item["fits"](p):
            continue
        score = _hits(item["keywords"], body) + PRODUCT_WEIGHT * _hits(item["keywords"], product_text)
        if score:
            scored.append((offer_id, score, order))
    scored.sort(key=lambda row: (-row[1], row[2]))
    return [(offer_id, score) for offer_id, score, _ in scored]


def _top_counterparty(p: dict, side: str) -> str:
    top = ((p.get(side) or {}).get("top") or [])
    if not top:
        return ""
    first = top[0]
    return f"{first['uid']} · {first['sector_label']} · {first['share']:.0%} оборота"


def _fields(offer_id: str, p: dict | None, ctx: dict) -> list[dict]:
    """Поля черновика. value пустой = пользователь заполнит сам, hint подсказывает что вписать."""
    p = p or {}
    fields = [{"label": "Компания", "value": p.get("title", ""), "locked": True}]
    if offer_id == "fx_forward":
        countries = ", ".join(p.get("countries", [])[:3])
        # экспортёр продаёт валютную выручку, импортёр покупает валюту под платежи
        is_export = bool(re.search(r"\b(выручк|экспорт|продаж)", _norm(ctx.get("comment", ""))))
        deal = "Продажа валютной выручки" if is_export else "Покупка валюты под платежи"
        fields += [
            {"label": "Валюта", "value": "CNY, китайский юань"},
            {"label": "Сделка", "value": deal, "hint": "покупка для импорта или продажа экспортной выручки"},
            {"label": "Сумма", "value": "", "hint": "по контрактам" + (f": {countries}" if countries else "")},
            {"label": "Дата исполнения", "value": ctx.get("date", ""), "hint": "дата расчётов по контракту"},
        ]
    elif offer_id == "rate_hedge":
        fields += [
            {"label": "Инструмент", "value": "Процентный своп", "hint": "своп, опцион или коридор"},
            {"label": "Кредит", "value": "Кредиты в Альфа-Банке", "hint": "номер договора"},
            {"label": "Срок защиты", "value": "12 месяцев"},
        ]
    elif offer_id == "credit":
        fields += [
            {"label": "Продукт", "value": "Кредитная линия", "hint": "кредит, кредитная линия, рефинансирование"},
            {"label": "Сумма", "value": "", "hint": "сколько нужно"},
            {"label": "Цель", "value": ctx.get("goal", "")},
        ]
    elif offer_id == "guarantee":
        fields += [
            {"label": "Тип гарантии", "value": "Исполнение контракта", "hint": "тендерная, исполнения, возмещения НДС"},
            {"label": "Сумма", "value": "", "hint": "сумма по контракту или закупке"},
            {"label": "Срок", "value": ctx.get("date", "")},
        ]
    elif offer_id == "factoring":
        fields += [
            {"label": "Покупатель", "value": _top_counterparty(p, "customers"), "hint": "ИНН покупателя"},
            {"label": "Отсрочка", "value": "", "hint": "дней по договору"},
        ]
    elif offer_id == "counterparty_check":
        fields += [
            {"label": "Контрагент", "value": _top_counterparty(p, "suppliers") or _top_counterparty(p, "customers"), "hint": "ИНН или название"},
            {"label": "Отчёт", "value": "Полный: суды, банкротство, санкции, финансы"},
        ]
    elif offer_id == "deposit":
        fields += [
            {"label": "Продукт", "value": "Депозит", "hint": "депозит, неснижаемый остаток, бивалютный"},
            {"label": "Сумма", "value": ""},
            {"label": "Срок", "value": "3 месяца"},
        ]
    elif offer_id == "leasing":
        fields += [
            {"label": "Предмет лизинга", "value": "", "hint": "техника, транспорт, оборудование"},
            {"label": "Стоимость", "value": ""},
            {"label": "Успеть до", "value": ctx.get("date", "")},
        ]
    elif offer_id == "customs_overdraft":
        fields += [
            {"label": "Лимит", "value": "", "hint": "месячные таможенные платежи"},
            {"label": "Таможенная карта", "value": "Нужно выпустить", "hint": "есть или нужно выпустить"},
        ]
    elif offer_id == "ved_consult":
        fields += [
            {"label": "Тема", "value": ctx.get("goal", "")},
            {"label": "Контракт", "value": "", "hint": "номер УНК, если есть"},
        ]
    elif offer_id == "cash_pooling":
        group = p.get("group") or {}
        fields += [{"label": "Компании группы", "value": f"{group.get('n', 0)} компаний, {bn(group.get('revenue'))}"}]
    if ctx.get("impact"):
        fields.append({"label": "Оценка влияния из разбора", "value": ctx["impact"], "locked": True})
    fields.append({"label": "Комментарий менеджеру", "value": ctx.get("comment", ""), "multiline": True})
    return fields


def build(offer_id: str, p: dict | None, ctx: dict) -> dict:
    item = CATALOG.get(offer_id, MANAGER)
    return {
        "id": offer_id,
        "service": item["service"],
        "button": item["button"],
        "hint": item["hint"],
        "icon": item["icon"],
        "section": item["section"],
        "about": item["about"],
        "reason": ctx.get("reason", ""),
        "news_id": ctx.get("news_id"),
        "fields": _fields(offer_id, p, ctx),
        "demo": True,
    }


DISPLAY_KEYS = ("service", "button", "hint", "icon", "section", "about")


def refresh_saved(saved: Any) -> list[dict]:
    """Кнопки из старой истории чата получают текущие подписи и иконки, поля заявки остаются как были."""
    if not isinstance(saved, list):
        return []
    fresh = []
    for offer in saved:
        if not isinstance(offer, dict):
            continue
        item = CATALOG.get(offer.get("id"), MANAGER)
        fresh.append({**offer, **{key: item[key] for key in DISPLAY_KEYS}})
    return fresh


def _clean(text: Any) -> str:
    return re.sub(r"\s*\[(?:news|bank|feat|data|web|user):[^\]]+\]", "", str(text or "")).strip()


def enrich_insight(res: dict, p: dict | None) -> dict:
    """Ставит каждому шагу разбора actions[].offer. Один сервис не повторяется у двух шагов."""
    actions = res.get("actions")
    if not isinstance(actions, list):
        return res
    news_id = (res.get("news") or {}).get("id")
    headline = _clean(res.get("headline") or (res.get("news") or {}).get("title"))
    impact = _clean((res.get("impact") or {}).get("estimate"))
    date = (res.get("deadline") or {}).get("date") or ""
    used: set[str] = set()
    for action in actions:
        if not isinstance(action, dict):
            continue
        title = _clean(action.get("title"))
        text = _clean(action.get("text"))
        ranked = [row for row in rank(f"{title}. {text}", p, action.get("product") or "") if row[1] >= MIN_SCORE_ACTION]
        fresh = [offer_id for offer_id, _ in ranked if offer_id not in used]
        if not fresh:
            action.pop("offer", None)
            continue
        offer_id = fresh[0]
        used.add(offer_id)
        action["offer"] = build(offer_id, p, {
            "news_id": news_id,
            "reason": title or headline,
            "goal": title,
            "impact": impact,
            "date": date,
            "comment": f"По событию «{headline}». Шаг из разбора Альфи: {title}. {text}".strip(),
        })
    # Если ни один шаг не лёг на продукт, а влияние крупное, предлагаем обсудить с менеджером у первого шага
    has_offer = any(isinstance(a, dict) and a.get("offer") for a in actions)
    if not has_offer and actions and isinstance(actions[0], dict) and impact:
        first = actions[0]
        first["offer"] = build("manager", p, {
            "news_id": news_id,
            "reason": _clean(first.get("title")) or headline,
            "impact": impact,
            "date": date,
            "comment": f"Хочу обсудить событие «{headline}» и что делать компании.",
        })
    return res


def for_chat(answer: str, question: str, p: dict | None, news_id: str | None = None) -> list[dict]:
    """До двух кнопок под ответом чата: только если ответ явно про задачу, которую решает сервис."""
    text = f"{_clean(question)}\n{_clean(answer)}"
    ranked = [row for row in rank(text, p) if row[1] >= MIN_SCORE_CHAT][:CHAT_LIMIT]
    short_question = _clean(question).splitlines()[0][:160] if question.strip() else ""
    offers = []
    for offer_id, _ in ranked:
        offers.append(build(offer_id, p, {
            "news_id": news_id,
            "reason": "Из ответа Альфи в чате",
            "goal": short_question,
            "comment": f"Из чата с Альфи, вопрос: {short_question}" if short_question else "",
        }))
    return offers
