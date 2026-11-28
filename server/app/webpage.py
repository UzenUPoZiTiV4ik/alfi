"""Чтение страницы по ссылке: сначала напрямую с сайта, Exa только если сайт не пускает.

Exa нужен для сайтов за антиботом (Cloudflare, DDoS-Guard, Qrator, капча), которые отдают нам
заглушку вместо статьи. Обычные страницы читаются сами и не тратят дневной лимит Exa.
"""
from __future__ import annotations

import html
import re
from html.parser import HTMLParser

import httpx

from . import exa, security

BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/131.0 Safari/537.36 AlfiInsights/1.0",
    "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5",
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.6",
}
MAX_PAGE_BYTES = 3_000_000
MAX_REDIRECTS = 5
TIMEOUT_S = 15

# Такие ответы почти всегда означают антибот или гео-блок, а не отсутствие страницы
BLOCKED_STATUSES = {401, 403, 429, 451, 503}
# Меньше этого текста: заглушка антибота или страница, которая рисуется скриптом
MIN_ARTICLE_CHARS = 300
# Фразы заглушек ищем в видимом тексте и заголовке: в скриптах обычных статей они тоже встречаются
ANTIBOT_TEXT_MARKERS = (
    "just a moment", "attention required", "checking your browser", "captcha", "ddos-guard",
    "проверка браузера", "вы не робот", "доступ ограничен", "access denied",
)
# Следы самих антиботов в разметке заглушки (Cloudflare, DDoS-Guard, Qrator, ServicePipe, Variti)
ANTIBOT_HTML_MARKERS = ("cf-chl", "ddos-guard", "qrator", "servicepipe", "variti")

_SKIP_TAGS = {"script", "style", "noscript", "svg", "template", "iframe", "nav", "header", "footer", "aside",
              "form", "button", "select", "figure"}
_BLOCK_TAGS = {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6", "article", "section", "tr",
               "blockquote", "pre", "dd", "dt"}
_CHARSET_RX = re.compile(rb"""charset=["']?([\w-]+)""", re.IGNORECASE)
_SPACES_RX = re.compile(r"[ \t\r\f\v\u00a0]+")
# Короткие строки это меню, кнопки и подписи, в текст статьи они не идут
_MIN_LINE_CHARS = 25


class PageError(RuntimeError):
    pass


class PageBlocked(PageError):
    """Сайт ответил заглушкой антибота или не пустил запрос."""


class _TextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.skip_depth = 0
        self.article_depth = 0
        self.in_title = False
        self.title = ""
        self.og_title = ""
        self.published = ""
        self.page_parts: list[str] = []
        self.article_parts: list[str] = []

    def _push(self, chunk: str) -> None:
        self.page_parts.append(chunk)
        if self.article_depth:
            self.article_parts.append(chunk)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "meta":
            self._read_meta(dict(attrs))
            return
        if tag == "title":
            self.in_title = True
            return
        if tag in _SKIP_TAGS:
            self.skip_depth += 1
            return
        if tag == "article":
            self.article_depth += 1
        if tag in _BLOCK_TAGS:
            self._push("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self.in_title = False
            return
        if tag in _SKIP_TAGS:
            self.skip_depth = max(0, self.skip_depth - 1)
            return
        if tag == "article":
            self.article_depth = max(0, self.article_depth - 1)
        if tag in _BLOCK_TAGS:
            self._push("\n")

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title += data
            return
        if self.skip_depth:
            return
        self._push(data)

    def _read_meta(self, attrs: dict[str, str | None]) -> None:
        name = (attrs.get("property") or attrs.get("name") or "").lower()
        content = (attrs.get("content") or "").strip()
        if not content:
            return
        if name == "og:title" and not self.og_title:
            self.og_title = content
        if name in ("article:published_time", "pubdate", "date") and not self.published:
            self.published = content


def _tidy(parts: list[str]) -> str:
    lines = []
    for raw_line in "".join(parts).split("\n"):
        line = _SPACES_RX.sub(" ", raw_line).strip()
        if len(line) >= _MIN_LINE_CHARS:
            lines.append(line)
    return "\n".join(lines)


def extract(page_html: str) -> dict:
    """Заголовок, дата и основной текст из HTML. Если есть <article>, берём текст оттуда."""
    parser = _TextParser()
    parser.feed(page_html)
    parser.close()
    article_text = _tidy(parser.article_parts)
    page_text = _tidy(parser.page_parts)
    has_full_article = len(article_text) >= MIN_ARTICLE_CHARS
    return {
        "title": html.unescape(parser.og_title or parser.title).strip(),
        "text": article_text if has_full_article else page_text,
        "published": parser.published or None,
    }


def _decode(raw: bytes, content_type: str) -> str:
    match = _CHARSET_RX.search(content_type.encode()) or _CHARSET_RX.search(raw[:4096])
    encoding = match.group(1).decode() if match else "utf-8"
    try:
        return raw.decode(encoding, errors="replace")
    except LookupError:
        return raw.decode("utf-8", errors="replace")


def _download(url: str) -> tuple[str, str, bytes]:
    """GET со своей проверкой каждого редиректа: редирект во внутреннюю сеть не пройдёт (SSRF)."""
    current = url
    try:
        with httpx.Client(headers=BROWSER_HEADERS, timeout=TIMEOUT_S, follow_redirects=False) as client:
            for _ in range(MAX_REDIRECTS + 1):
                with client.stream("GET", current) as response:
                    if response.is_redirect and response.headers.get("location"):
                        next_url = str(response.url.join(response.headers["location"]))
                        current = security.validate_public_url(next_url, resolve_dns=True)
                        continue
                    if response.status_code in BLOCKED_STATUSES:
                        raise PageBlocked(f"сайт ответил {response.status_code}")
                    if response.status_code >= 400:
                        raise PageError(f"сайт ответил {response.status_code}")
                    chunks = []
                    total = 0
                    for chunk in response.iter_bytes():
                        chunks.append(chunk)
                        total += len(chunk)
                        # Статья всегда в начале страницы, хвост сверх лимита не нужен
                        if total >= MAX_PAGE_BYTES:
                            break
                    return current, response.headers.get("content-type", ""), b"".join(chunks)
    except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as exc:
        # Антиботы часто молча рвут соединение или держат его до таймаута
        raise PageBlocked(type(exc).__name__) from exc
    raise PageError("слишком много редиректов")


def _looks_blocked(page: dict, page_html: str) -> bool:
    if len(page["text"]) < MIN_ARTICLE_CHARS:
        return True
    # У длинной статьи маркеры не смотрим: заглушки антиботов всегда короткие
    if len(page["text"]) >= 1500:
        return False
    visible = (page["title"] + " " + page["text"]).lower()
    if any(marker in visible for marker in ANTIBOT_TEXT_MARKERS):
        return True
    markup = page_html[:20000].lower()
    return any(marker in markup for marker in ANTIBOT_HTML_MARKERS)


def _via_exa(url: str, chars: int) -> dict:
    got = exa.contents([url], chars=chars)
    if not got or not got[0].get("text"):
        raise PageError("Exa не вернул текст страницы")
    first = got[0]
    return {"url": first.get("url") or url, "title": first.get("title") or "", "text": first["text"][:chars],
            "published": first.get("published"), "via": "exa"}


def read(url: str, chars: int = 4000) -> dict:
    """Текст страницы. URL уже проверен security.validate_public_url.

    Возвращает {url, title, text, published, via}, где via: "direct" или "exa".
    """
    try:
        final_url, content_type, raw = _download(url)
    except PageBlocked:
        return _via_exa(url, chars)
    is_html = "html" in content_type.lower() or raw[:200].lstrip().lower().startswith((b"<!doctype html", b"<html"))
    if not is_html:
        # PDF и прочие файлы сами не разбираем, их читает Exa
        return _via_exa(url, chars)
    page_html = _decode(raw, content_type)
    page = extract(page_html)
    direct = {"url": final_url, "title": page["title"], "text": page["text"][:chars],
              "published": page["published"], "via": "direct"}
    if not _looks_blocked(page, page_html):
        return direct
    try:
        return _via_exa(url, chars)
    except Exception:  # noqa: BLE001 Exa недоступен или исчерпан лимит: отдаём то, что прочитали сами
        if direct["text"]:
            return direct
        raise
