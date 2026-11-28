"""необязательный вход на сайт: своя форма вместо basic auth.

пароль задаётся в SITE_PASSWORD, если он нужен. после входа браузер получает
подписанную куку, без неё все страницы уводят на форму, а api отвечает 401.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import time
from collections import defaultdict, deque
from threading import Lock

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from starlette._utils import get_route_path

from . import config, security

COOKIE = "alfi_gate"
OPEN_PATHS = {"/gate", "/gate.css", "/api/gate", "/gate-cat.png"}

_hits: dict[str, deque] = defaultdict(deque)
_lock = Lock()
_ops = 0


def _gate_limits() -> tuple[int, int, int]:
    limit, window = security.get_limit("gate")
    return limit, window, config.RATE_LIMIT_GATE_BLOCK_SEC


def _sign(body: str) -> str:
    return hmac.new(security.gate_signing_key(), body.encode(), hashlib.sha256).hexdigest()[:40]


def issue() -> str:
    body = base64.urlsafe_b64encode(str(int(time.time()) + config.SITE_COOKIE_TTL_H * 3600).encode()).decode().rstrip("=")
    return f"{body}.{_sign(body)}"


def check(token: str | None) -> bool:
    if not token or "." not in token:
        return False
    body, sig = token.rsplit(".", 1)
    if not sig.isascii() or not hmac.compare_digest(sig, _sign(body)):
        return False
    try:
        exp = int(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except ValueError:
        return False
    return exp > time.time()


class SiteGate:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            base = config.SITE_BASE
            path = scope["path"]
            if base and path == base:
                await RedirectResponse(base + "/")(scope, receive, send)
                return
            if base and path.startswith(base + "/"):
                scope = dict(scope, root_path=base)
            if config.SITE_PASSWORD:
                response = guard(Request(scope))
                if response is not None:
                    await response(scope, receive, send)
                    return
        await self.app(scope, receive, send)


def api_only(request: Request) -> bool:
    path = get_route_path(request.scope)
    return path.startswith("/api/") or path == "/openapi.json"


def may_pass(request: Request) -> bool:
    path = get_route_path(request.scope)
    if path in OPEN_PATHS:
        return True
    if check(request.cookies.get(COOKIE)):
        return True
    if api_only(request) and security.is_service_admin(token=request.headers.get("x-admin-token")):
        return True
    # healthcheck контейнера и systemd ходит напрямую с loopback без прокси-заголовков
    return security.is_local_direct(request) and path == "/api/health"


def _prune(now: float, keep_sec: int) -> None:
    cutoff = now - max(keep_sec, 60)
    stale = [k for k, q in _hits.items() if not q or q[-1] < cutoff]
    for k in stale:
        _hits.pop(k, None)
    overflow = len(_hits) - config.RATE_LIMIT_MAX_KEYS
    if overflow > 0:
        for k, _ in sorted(_hits.items(), key=lambda kv: kv[1][-1] if kv[1] else 0.0)[:overflow]:
            _hits.pop(k, None)


def wrong_password(ip: str) -> bool:
    global _ops
    limit, window, block = _gate_limits()
    if not config.RATE_LIMIT_ENABLED or limit <= 0 or window <= 0:
        return False
    now = time.time()
    with _lock:
        _ops += 1
        if _ops >= 128 or len(_hits) > config.RATE_LIMIT_MAX_KEYS:
            _ops = 0
            _prune(now, max(window, block))
        q = _hits[ip]
        while q and q[0] < now - window:
            q.popleft()
        if len(q) >= limit:
            return True
        q.append(now)
        return len(q) >= limit


def blocked(ip: str) -> float:
    limit, _, block = _gate_limits()
    if not config.RATE_LIMIT_ENABLED or limit <= 0 or block <= 0:
        return 0
    with _lock:
        q = _hits.get(ip)
        if q and len(q) >= limit and time.time() - q[-1] < block:
            return round(block - (time.time() - q[-1]))
    return 0


def guard(request: Request):
    """None - пускаем, иначе готовый ответ."""
    if may_pass(request):
        return None
    if api_only(request):
        return JSONResponse({"detail": "нужен вход на сайт"}, status_code=401)
    to_alfi = get_route_path(request.scope) in {"/alfi", "/alfi/", "/news.html"}
    target = "/gate?view=alfi" if to_alfi else "/gate"
    return RedirectResponse(config.SITE_BASE + target, status_code=302)


def login(request: Request, password: str, *, to_alfi: bool = False) -> JSONResponse | RedirectResponse:
    ip = security.client_ip(request)
    left = blocked(ip)
    if left:
        security.log_event(None, "gate_blocked", f"ip={ip} retry={int(left)}s")
        return JSONResponse(
            {"detail": f"слишком много попыток, подождите {int(left) // 60 + 1} мин"},
            status_code=429,
            headers={"Retry-After": str(max(1, int(left)))},
        )
    ok = bool(config.SITE_PASSWORD) and hmac.compare_digest(password.encode(), config.SITE_PASSWORD.encode())
    if not ok:
        now_blocked = wrong_password(ip)
        security.log_event(None, "gate_blocked" if now_blocked else "gate_fail", f"ip={ip}")
        retry = "/gate?e=1&view=alfi" if to_alfi else "/gate?e=1"
        resp = RedirectResponse(config.SITE_BASE + retry, status_code=303)
        resp.headers["Cache-Control"] = "no-store"
        return resp
    resp = RedirectResponse(config.SITE_BASE + ("/alfi" if to_alfi else "/"), status_code=303)
    resp.headers["Cache-Control"] = "no-store"
    resp.set_cookie(
        COOKIE, issue(), max_age=config.SITE_COOKIE_TTL_H * 3600, path=config.SITE_BASE or "/",
        httponly=True, samesite="lax", secure=security.cookie_secure(request),
    )
    return resp


def page(error: bool = False, *, to_alfi: bool = False) -> HTMLResponse:
    err = '<div class="err">Неверный пароль. Попробуйте ещё раз.</div>' if error else ""
    action = "api/gate?view=alfi" if to_alfi else "api/gate"
    html = GATE_HTML.replace("__ACTION__", action).replace("__ERR__", err)
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


GATE_HTML = """<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex,nofollow">
<title>Вход · Альфи</title>
<link rel="stylesheet" href="gate.css">
</head>
<body>
<div class="wrap">
  <div class="art">
    <span class="k">Альфа Хак · новостная аналитика</span>
    <img src="gate-cat.png" alt="Альфи" width="320" height="320">
  </div>
  <div class="form">
    <div class="brand"><i>А</i>Альфа-Бизнес</div>
    <h1>Альфи ждёт вас</h1>
    <p>демо для жюри</p>
    <form method="post" action="__ACTION__">
      <label for="p">Пароль</label>
      <input id="p" name="password" type="password" autocomplete="current-password" required autofocus placeholder="пароль">
      <button type="submit">Войти</button>
    </form>
    __ERR__
    <p class="note">После входа пароль спрашивать не будем неделю.</p>
  </div>
</div>
</body>
</html>"""
