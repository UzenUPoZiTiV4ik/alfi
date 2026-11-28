"""Ближайшие сроки действий, прямо указанные в тексте новости."""
from __future__ import annotations

import re
from datetime import date, timedelta

HORIZON_DAYS = 7
_MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
_DATE = re.compile(
    r"\b(?:не позднее|не позже|до|истекает|завершается|заканчивается|крайний срок\s*[-:]?)\s+"
    r"(?:(?P<iso>\d{4}-\d{2}-\d{2})|(?P<num>\d{1,2}\.\d{1,2}\.\d{4})|"
    rf"(?P<day>\d{{1,2}})\s+(?P<month>{'|'.join(_MONTHS)})(?:\s+(?P<year>\d{{4}}))?)\b",
    re.IGNORECASE,
)
# Ищем действие в той же части предложения, что и «до ...». Сама дата
# публикации, вступления закона в силу или окончания прогноза не является сроком.
_ACTION = re.compile(
    r"\b(?:уплатить|оплатить|уплаты|оплаты|погасить|погашения|перечислить|"
    r"зарегистрироваться|регистрации участников|"
    r"(?:подать|подайте|подач[иа]|при[её]м[а]?|направить|направьте|представить|предоставить|"
    r"передать|сдать|сдачи|сбора)\s+(?:[а-яё-]+\s+){0,4}"
    r"(?:заяв\w*|документ\w*|отч[её]т\w*|сведени\w*|уведомлени\w*|декларац\w*|данн\w*))\b",
    re.IGNORECASE,
)
_SENTENCE_END = re.compile(r"[;!?\n]|\.(?!\d)")
_CANCELLED = re.compile(r"\b(?:отмен[её]н\w*|не требуется|не нужно|не обязаны)\b", re.IGNORECASE)


def _read_date(match: re.Match, published: date) -> date | None:
    try:
        if match['iso']:
            return date.fromisoformat(match['iso'])
        if match['num']:
            day, month, year = map(int, match['num'].split('.'))
            return date(year, month, day)
        month = _MONTHS.index(match['month'].lower()) + 1
        # На стыке лет у «до 3 января» год часто опускают.
        year = int(match['year']) if match['year'] else published.year + int(published.month == 12 and month == 1)
        return date(year, month, int(match['day']))
    except ValueError:
        return None


def nearest_action(title: str, text: str, published: date, today: date) -> tuple[date, str] | None:
    last_day = today + timedelta(days=HORIZON_DAYS)
    found = []
    for sentence in _SENTENCE_END.split(f"{title}\n{text}"):
        if _CANCELLED.search(sentence):
            continue
        for match in _DATE.finditer(sentence):
            day = _read_date(match, published)
            if day is None or not today <= day <= last_day:
                continue
            before = sentence[max(0, match.start() - 120):match.start()]
            after = sentence[match.end():match.end() + 100]
            # Обычный порядок: «подать заявку до ...». Обратный: «до ... нужно подать заявку».
            if not _ACTION.search(before) and not re.match(
                r"^\s*(?:года?\.?\s+)?(?:(?:включительно|нужно|следует|необходимо|можно|надо)\s+)*"
                + _ACTION.pattern, after, re.IGNORECASE,
            ):
                continue
            excerpt = sentence[max(0, match.start() - 120):match.end() + 100].strip()
            found.append((day, excerpt))
    return min(found, key=lambda item: item[0], default=None)
