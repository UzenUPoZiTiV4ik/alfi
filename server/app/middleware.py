"""HTTP-middleware безопасности: заголовки (CSP, HSTS, X-Frame-Options),
ограничение размера тела запроса (413), защита от CSRF для cookie-запросов
и глобальный rate limit на /api/* с заголовками X-RateLimit-*.
"""
from __future__ import annotations

from urllib.parse import urlparse

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette._utils import get_route_path

from . import config, security

_MUTATING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
_AUTH_COOKIES = ("alfi_session", "alfi_gate")

_CSP_APP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "font-src 'self' data:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'; "
    "form-action 'self'"
)
_CSP_PDF = (
    "default-src 'self'; "
    "object-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'"
)
_CSP_DOCS = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "img-src 'self' data: https://fastapi.tiangolo.com; "
    "frame-ancestors 'none'"
)


class _BodyTooLarge(Exception):
    pass


def _effective_host(request: Request) -> str:
    peer = request.client.host if request.client else ""
    if security.is_trusted_proxy(peer):
        fwd = request.headers.get("x-forwarded-host", "").split(",")[0].strip().lower()
        if fwd:
            return fwd
    return request.headers.get("host", "").strip().lower()


def _origin_matches(origin_or_referer: str, host: str) -> bool:
    if not origin_or_referer:
        return False
    p = urlparse(origin_or_referer)
    if p.scheme not in ("http", "https") or not p.netloc:
        return False
    origin = f"{p.scheme}://{p.netloc}".lower()
    if origin in {o.lower().rstrip("/") for o in config.CORS_ORIGINS if o != "*"}:
        return True
    return p.netloc.lower() == host


def _check_csrf(request: Request) -> JSONResponse | None:
    if not config.CSRF_PROTECT or request.method not in _MUTATING_METHODS:
        return None
    # Программные клиенты с Bearer / X-Admin-Token не подвержены cookie-CSRF
    if request.headers.get("authorization") or request.headers.get("x-admin-token"):
        return None
    if not any(request.cookies.get(name) for name in _AUTH_COOKIES):
        return None

    fetch_site = request.headers.get("sec-fetch-site", "").strip().lower()
    if fetch_site and fetch_site not in {"same-origin", "same-site", "none"}:
        security.log_event(None, "csrf_blocked", f"sec-fetch-site={fetch_site} path={get_route_path(request.scope)}")
        return JSONResponse({"detail": "Кросс-сайтовый запрос отклонён"}, status_code=403)

    origin = request.headers.get("origin", "").strip()
    referer = request.headers.get("referer", "").strip()
    host = _effective_host(request)
    if origin and origin != "null" and not _origin_matches(origin, host):
        security.log_event(None, "csrf_blocked", f"origin={origin[:120]} path={get_route_path(request.scope)}")
        return JSONResponse({"detail": "Кросс-сайтовый запрос отклонён"}, status_code=403)
    if origin == "null":
        security.log_event(None, "csrf_blocked", f"origin=null path={get_route_path(request.scope)}")
        return JSONResponse({"detail": "Кросс-сайтовый запрос отклонён"}, status_code=403)
    if not origin and referer and not _origin_matches(referer, host):
        security.log_event(None, "csrf_blocked", f"referer={referer[:120]} path={get_route_path(request.scope)}")
        return JSONResponse({"detail": "Кросс-сайтовый запрос отклонён"}, status_code=403)
    return None


def _csp_for(path: str) -> str:
    if path.startswith("/api/kb/pdf/"):
        return _CSP_PDF
    if config.ENABLE_DOCS and path in ("/docs", "/docs/oauth2-redirect", "/redoc"):
        return _CSP_DOCS
    return _CSP_APP


def _security_headers(request: Request, path: str, extra: dict[str, str] | None = None) -> list[tuple[bytes, bytes]]:
    headers: dict[str, str] = {
        "x-content-type-options": "nosniff",
        "x-frame-options": "DENY",
        "referrer-policy": "strict-origin-when-cross-origin",
        "permissions-policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
        "x-permitted-cross-domain-policies": "none",
        "content-security-policy": _csp_for(path),
    }
    if security.is_https_request(request):
        headers["strict-transport-security"] = "max-age=31536000; includeSubDomains"
    if extra:
        for k, v in extra.items():
            headers[k.lower()] = v
    return [(k.encode("latin-1"), v.encode("latin-1")) for k, v in headers.items()]


def _route_path(scope) -> str:
    path = get_route_path(scope)
    base = config.SITE_BASE
    if base and path.startswith(base + "/"):
        return path[len(base):]
    return path


class SecurityMiddleware:
    """Единый ASGI-слой веб-безопасности: body limit, CSRF, глобальный rate limit, security headers."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request = Request(scope)
        path = _route_path(scope)
        method = scope.get("method", "GET").upper()
        max_body = config.GATE_MAX_BODY_BYTES if path == "/api/gate" else config.MAX_REQUEST_BODY_BYTES

        async def send_with_headers(message, extra: dict[str, str] | None = None):
            if message["type"] == "http.response.start":
                raw_headers = list(message.get("headers") or [])
                existing = {k.lower() for k, _ in raw_headers}
                for k, v in _security_headers(request, path, extra):
                    if k not in existing:
                        raw_headers.append((k, v))
                        existing.add(k)
                if path.startswith("/api/") and b"cache-control" not in existing:
                    raw_headers.append((b"cache-control", b"no-store"))
                message = {**message, "headers": raw_headers}
            await send(message)

        # 1. Быстрая проверка Content-Length до чтения тела
        if method in _MUTATING_METHODS:
            cl = request.headers.get("content-length")
            if cl is not None:
                try:
                    if int(cl) > max_body:
                        security.log_event(None, "body_too_large", f"{path} bytes={cl}")
                        resp = JSONResponse({"detail": "Слишком большой запрос"}, status_code=413)
                        await resp(scope, receive, send_with_headers)
                        return
                except ValueError:
                    resp = JSONResponse({"detail": "Некорректный заголовок Content-Length"}, status_code=400)
                    await resp(scope, receive, send_with_headers)
                    return

        # 2. Защита от CSRF для cookie-запросов
        csrf_error = _check_csrf(request)
        if csrf_error is not None:
            await csrf_error(scope, receive, send_with_headers)
            return

        # 3. Глобальный лимит запросов по IP на /api/* (кроме /api/gate со своей блокировкой и локального /api/health)
        rl_headers: dict[str, str] = {}
        if path.startswith("/api/") and path != "/api/gate" and not (path == "/api/health" and security.is_local_direct(request)):
            ip = security.client_ip(request)
            decision = security.rate_check(ip, "global")
            rl_headers = decision.headers()
            if not decision.allowed:
                security.log_event(None, "rate_limit", f"global ip={ip} path={path}")
                resp = JSONResponse(
                    {"detail": "Слишком много запросов с вашего адреса, повторите позже"},
                    status_code=429,
                    headers=rl_headers,
                )
                await resp(scope, receive, send_with_headers)
                return

        # 4. Ограничение размера потокового/chunked тела запроса
        seen_bytes = 0
        response_started = False

        async def bounded_receive():
            nonlocal seen_bytes
            msg = await receive()
            if msg["type"] == "http.request":
                seen_bytes += len(msg.get("body") or b"")
                if seen_bytes > max_body:
                    raise _BodyTooLarge()
            return msg

        async def wrapped_send(message):
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send_with_headers(message, rl_headers)

        try:
            await self.app(scope, bounded_receive if method in _MUTATING_METHODS else receive, wrapped_send)
        except _BodyTooLarge:
            security.log_event(None, "body_too_large", f"{path} streamed>{max_body}")
            if not response_started:
                resp = JSONResponse({"detail": "Слишком большой запрос"}, status_code=413)
                await resp(scope, receive, send_with_headers)
