import httpx
import pytest

from app import exa, webpage

ARTICLE_TEXT = "Банк России сохранил ключевую ставку на прежнем уровне и дал сигнал о дальнейших шагах. " * 8
ARTICLE_HTML = f"""<!doctype html><html><head><title>Ставка - РБК</title>
<meta property="og:title" content="ЦБ сохранил ключевую ставку">
<meta property="article:published_time" content="2026-11-28T10:00:00+03:00"></head>
<body><nav>Главная Новости Экономика Финансы Политика</nav>
<article><h1>ЦБ сохранил ключевую ставку</h1><p>{ARTICLE_TEXT}</p><script>var x = "captcha";</script></article>
<footer>Все права защищены, копирование запрещено без ссылки</footer></body></html>"""
CLOUDFLARE_HTML = """<!doctype html><html><head><title>Just a moment...</title></head>
<body><div id="cf-chl-widget">Checking your browser before accessing the site.</div></body></html>"""


def use_site(monkeypatch, handler):
    real_client = httpx.Client

    def client_factory(**kwargs):
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(webpage.httpx, "Client", client_factory)


def fake_exa(calls):
    def contents(urls, chars=4000, ttl_h=72):
        calls.append(urls[0])
        return [{"url": urls[0], "title": "Текст из Exa", "text": "Полный текст статьи из Exa", "published": None}]

    return contents


def test_reads_article_directly_without_exa(monkeypatch):
    exa_calls = []
    use_site(monkeypatch, lambda request: httpx.Response(200, html=ARTICLE_HTML))
    monkeypatch.setattr(exa, "contents", fake_exa(exa_calls))

    page = webpage.read("https://www.rbc.ru/economics/1")

    assert page["via"] == "direct"
    assert page["title"] == "ЦБ сохранил ключевую ставку"
    assert page["published"] == "2026-11-28T10:00:00+03:00"
    assert "ключевую ставку на прежнем уровне" in page["text"]
    assert "Главная Новости" not in page["text"]
    assert "captcha" not in page["text"]
    assert exa_calls == []


@pytest.mark.parametrize("status", [403, 429, 503])
def test_blocked_status_falls_back_to_exa(monkeypatch, status):
    exa_calls = []
    use_site(monkeypatch, lambda request: httpx.Response(status, html="Forbidden"))
    monkeypatch.setattr(exa, "contents", fake_exa(exa_calls))

    page = webpage.read("https://www.kommersant.ru/doc/1")

    assert page["via"] == "exa"
    assert page["text"] == "Полный текст статьи из Exa"
    assert exa_calls == ["https://www.kommersant.ru/doc/1"]


def test_antibot_stub_falls_back_to_exa(monkeypatch):
    exa_calls = []
    use_site(monkeypatch, lambda request: httpx.Response(200, html=CLOUDFLARE_HTML))
    monkeypatch.setattr(exa, "contents", fake_exa(exa_calls))

    page = webpage.read("https://www.vedomosti.ru/news/1")

    assert page["via"] == "exa"
    assert exa_calls == ["https://www.vedomosti.ru/news/1"]


def test_missing_page_does_not_spend_exa(monkeypatch):
    exa_calls = []
    use_site(monkeypatch, lambda request: httpx.Response(404, html="Not found"))
    monkeypatch.setattr(exa, "contents", fake_exa(exa_calls))

    with pytest.raises(webpage.PageError):
        webpage.read("https://www.rbc.ru/missing")
    assert exa_calls == []


def test_redirect_to_internal_network_is_blocked(monkeypatch):
    def handler(request):
        return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data/"})

    use_site(monkeypatch, handler)
    with pytest.raises(ValueError):
        webpage.read("https://www.rbc.ru/redirect")


def test_short_page_kept_when_exa_unavailable(monkeypatch):
    short_html = "<html><body><article><p>Короткая заметка о решении совета директоров компании.</p></article></body></html>"
    use_site(monkeypatch, lambda request: httpx.Response(200, html=short_html))

    def exa_down(*_, **__):
        raise exa.ExaLimit("EXA_API_KEY не задан")

    monkeypatch.setattr(exa, "contents", exa_down)
    page = webpage.read("https://www.rbc.ru/short")

    assert page["via"] == "direct"
    assert "решении совета директоров" in page["text"]


def test_windows_1251_page_is_decoded(monkeypatch):
    raw = ARTICLE_HTML.encode("cp1251")
    use_site(monkeypatch, lambda request: httpx.Response(200, content=raw, headers={"content-type": "text/html; charset=windows-1251"}))

    page = webpage.read("https://www.interfax.ru/business/1")

    assert page["via"] == "direct"
    assert "Банк России" in page["text"]
