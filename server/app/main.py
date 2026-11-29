"""HTTP API (FastAPI) и раздача фронтенда.

Аутентификация: HMAC-токен в Authorization: Bearer. В демо клиент выбирает компанию и роль,
в продуктиве токен выдаёт SSO интернет-банка Альфа-Бизнес (uid и роль приходят из него).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from contextlib import asynccontextmanager
from datetime import date
from functools import lru_cache
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, model_validator

from . import agent, config, db, demo_feed, digest, feedback as feedback_svc, gate, ingest, kb, llm, metrics, middleware, news, profile, ranking, sandbox, search, security
from .taxonomy import FACTORS, ROLES, SECTORS, TOPICS


@asynccontextmanager
async def lifespan(_app: FastAPI):
    ingest.startup()
    yield


app = FastAPI(
    lifespan=lifespan,
    title="Альфи · новостная аналитика для крупного бизнеса",
    version="1.4.0",
    description="Персональные бизнес-инсайты из новостей и аналитики Альфа-Банка. Прототип для Альфа Хак.",
    docs_url="/docs" if config.ENABLE_DOCS else None,
    redoc_url="/redoc" if config.ENABLE_DOCS else None,
    openapi_url="/openapi.json" if config.ENABLE_DOCS else None,
)
_cors_origins = [o for o in config.CORS_ORIGINS if o != "*"]
if _cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Admin-Token", "If-None-Match", "Last-Event-ID"],
        expose_headers=["ETag", "X-Run-Id", "X-RateLimit-Limit", "X-RateLimit-Remaining", "X-RateLimit-Reset", "Retry-After"],
    )

app.add_middleware(gate.SiteGate)
app.add_middleware(middleware.SecurityMiddleware)


@app.get("/gate", include_in_schema=False)
def gate_page(e: int = 0, view: str = ""):
    return gate.page(bool(e), to_alfi=view == "alfi")


@app.post("/api/gate", include_in_schema=False)
async def gate_login(request: Request, view: str = ""):
    from urllib.parse import parse_qs
    body = (await request.body()).decode(errors="ignore")
    password = (parse_qs(body).get("password") or [""])[0]
    return gate.login(request, password, to_alfi=view == "alfi")


@app.get("/gate.css", include_in_schema=False)
def gate_css():
    return FileResponse(config.WEB_DIR / "gate.css", media_type="text/css")


@app.get("/gate-cat.png", include_in_schema=False)
def gate_cat():
    return FileResponse(config.WEB_DIR / "gate-cat.png", media_type="image/png")


# ---------- Сессия ----------
COOKIE = "alfi_session"


class Session(BaseModel):
    uid: str
    role: str
    is_admin: bool = False


def bearer(request: Request) -> str | None:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    return token.strip() if scheme.lower() == "bearer" else None


def session(request: Request) -> Session:
    token = bearer(request) if "authorization" in request.headers else request.cookies.get(COOKIE)
    claims = security.verify(token)
    if not claims:
        if token:
            security.log_event(None, "auth_fail", f"invalid_token ip={security.client_ip(request)}")
        raise HTTPException(401, "Нужен вход")
    uid, role = claims.get("uid"), claims.get("role")
    if not isinstance(uid, str) or not isinstance(role, str) or role not in ROLES:
        security.log_event(str(uid or ""), "auth_fail", f"invalid_role role={role}")
        raise HTTPException(403, "Недопустимая компания или роль")
    if not config.DEMO_MODE and not security.verify_company_membership(claims, uid, role):
        security.log_event(uid, "auth_fail", f"membership_denied role={role}")
        raise HTTPException(403, "Нет доступа к компании или роли")
    return Session(uid=uid, role=role, is_admin=claims.get("is_admin") is True)


def admin(request: Request):
    token = bearer(request)
    claims = security.verify(token or request.cookies.get(COOKIE))
    if not security.is_service_admin(session=claims, token=request.headers.get("x-admin-token") or token):
        security.log_event(claims.get("uid") if claims else None, "admin_denied",
                           f"ip={security.client_ip(request)} path={request.url.path}")
        raise HTTPException(403, "Требуются служебные права")


def demo_only():
    if not config.DEMO_MODE:
        raise HTTPException(403, "Деморежим выключен")


def limit_key(key: str, kind: str, uid: str | None = None, message: str = "Слишком много запросов, подождите минуту") -> None:
    decision = security.rate_check(key, kind)
    if not decision.allowed:
        security.log_event(uid, "rate_limit", f"{kind} key={key}")
        raise HTTPException(429, message, headers=decision.headers())


def limit(s: Session, kind: str) -> None:
    limit_key(s.uid, kind, uid=s.uid)


def sse(run_id: str, after_seq: int = 0) -> StreamingResponse:
    async def gen():
        yield f"event: start\ndata: {json.dumps({'run_id': run_id})}\n\n"
        async for ev in agent.events(run_id, after_seq):
            event_id = f"id: {ev['seq']}\n" if "seq" in ev else ""
            yield f"{event_id}event: {ev['type']}\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n"
    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "private, no-store", "X-Accel-Buffering": "no", "X-Run-Id": run_id})


# ---------- Служебное ----------
@app.get("/api/health")
def health(request: Request):
    if security.is_local_direct(request) and not request.headers.get("authorization") and not request.headers.get("x-admin-token"):
        return {"ok": db.ping()}
    admin(request)
    return {"ok": True, **db.counts(), "llm": bool(config.LLM_API_KEY), "exa": bool(config.EXA_API_KEY)}


@app.get("/api/meta")
def meta():
    return {"roles": {k: {"label": v["label"], "focus": v["focus"]} for k, v in ROLES.items()},
            "topics": TOPICS, "factors": {k: {"label": v["label"], "topic": v["topic"]} for k, v in FACTORS.items()},
            "sectors": {k: v["label"] for k, v in SECTORS.items()},
            "demo": config.DEMO_MODE}


@app.get("/api/demo/companies", dependencies=[Depends(demo_only)])
def demo_companies(request: Request, q: str = Query("", max_length=80), sector: str = Query("", max_length=40), featured: bool = True):
    limit_key(security.client_ip(request), "read")
    return {"items": profile.search_companies(q=q, sector=sector, featured_only=featured)}


@app.get("/api/demo/templates", dependencies=[Depends(demo_only)])
def demo_templates(request: Request):
    """Для тестовой плашки: компании из данных кейса и текстовые шаблоны «свой бизнес»."""
    limit_key(security.client_ip(request), "read")
    return {"companies": profile.demo_cases(), "texts": sandbox.TEMPLATES}


class SandboxIn(BaseModel):
    description: str = Field(min_length=15, max_length=1200)


@app.post("/api/demo/company", dependencies=[Depends(demo_only)])
def demo_company(body: SandboxIn, request: Request):
    limit_key(security.client_ip(request), "sandbox", message="Слишком много запросов")
    try:
        return sandbox.create(security.mask_pii(body.description)[0])
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


class SessionIn(BaseModel):
    uid: str = Field(min_length=3, max_length=20)
    role: str


def set_cookie(response: Response, request: Request, token: str):
    claims = security.verify(token)
    if not claims:
        raise HTTPException(401, "Сессия истекла")
    ttl = max(0, claims["exp"] - int(time.time()))
    response.set_cookie(
        COOKIE, token, max_age=ttl, path=config.SITE_BASE or "/",
        httponly=True, secure=security.cookie_secure(request), samesite="lax",
    )
    response.headers["Cache-Control"] = "no-store"


@app.post("/api/auth/session", dependencies=[Depends(demo_only)])
@app.post("/api/session", dependencies=[Depends(demo_only)])
def create_session(body: SessionIn, request: Request, response: Response):
    limit_key(security.client_ip(request), "session", message="Слишком много входов")
    if body.role not in ROLES:
        raise HTTPException(400, "Неизвестная роль")
    uid = body.uid.strip().upper()
    if not profile.company_exists(uid):
        raise HTTPException(404, "Компания не найдена")
    token = security.issue(uid, body.role)
    set_cookie(response, request, token)
    return {"token": token, "uid": uid, "role": body.role, "ttl_h": config.SESSION_TTL_H}


@app.post("/api/auth/cookie")
def exchange_cookie(request: Request, response: Response, s: Session = Depends(session)):
    limit_key(security.client_ip(request), "session", uid=s.uid, message="Слишком много входов")
    token = bearer(request)
    if not token:
        raise HTTPException(401, "Нужен Bearer-токен")
    set_cookie(response, request, token)
    return {"uid": s.uid, "role": s.role}


@app.post("/api/auth/logout")
def logout(request: Request, response: Response):
    response.delete_cookie(COOKIE, path=config.SITE_BASE or "/", httponly=True, secure=security.cookie_secure(request), samesite="lax")
    response.headers["Cache-Control"] = "no-store"
    return {"ok": True}


@app.get("/api/me")
def me(s: Session = Depends(session)):
    p = profile.build(s.uid)
    return {"uid": s.uid, "role": s.role, "role_label": ROLES[s.role]["label"], "focus": ROLES[s.role]["focus"],
            "company": {"title": p["title"], "sector": p["sector"], "sector_label": p["sector_label"], "revenue_label": p["revenue_label"],
                        "region": p["region"], "group": p["group"]["n"], "products": p["products"], "countries": p["countries"]},
            "budget": llm.budget_state()}


@app.get("/api/profile")
def get_profile(s: Session = Depends(session)):
    limit(s, "read")
    p = dict(profile.build(s.uid))
    p["sensitivities"] = sorted(p["sensitivities"].values(), key=lambda x: -x["value"])
    return p


# ---------- Лента и новости ----------
@lru_cache(maxsize=32)
def _home_deadlines(uid: str | None, role: str | None, revision: tuple):
    return ranking.upcoming_news(uid, role)


@app.get("/api/home/deadlines")
def home_deadlines(request: Request):
    has_session = "authorization" in request.headers or bool(request.cookies.get(COOKIE))
    current = session(request) if has_session or not config.DEMO_MODE else None
    uid = current.uid if current else None
    role = current.role if current else None
    limit_key(uid or security.client_ip(request), "read", uid=uid)
    revision = (str(config.DB_PATH), db.feed_revision(), int(time.time() // 60))
    items = _home_deadlines(uid, role, revision)
    return JSONResponse({"items": items}, headers={"Cache-Control": "private, no-store", "Vary": "Cookie, Authorization"})


@app.get("/api/feed/status")
def feed_status(s: Session = Depends(session)):
    return {"triage_running": ranking.triage_running(s.uid, s.role),
            "demo_published": demo_feed.publication(s.uid, s.role) if config.DEMO_MODE else None,
            "ingest_running": news.ingest_running(), "ingest_interval_min": config.INGEST_INTERVAL_MIN,
            "ingest": db.last_ingest_summary()}


@lru_cache(maxsize=32)
def _feed_snapshot(uid: str, role: str, browse: bool, use_picks: bool, revision: tuple):
    return ranking.feed(uid, role, browse=browse, use_picks=use_picks)


@app.get("/api/feed")
def get_feed(request: Request, q: str = Query("", max_length=200), offset: int = Query(0, ge=0),
             limit_n: int | None = Query(None, alias="limit", ge=1, le=200), s: Session = Depends(session)):
    limit(s, "read")
    status = feed_status(s)
    revision = (str(config.DB_PATH), db.feed_revision(), int(time.time() // 60), status["triage_running"])
    query = q.strip().casefold()
    browse = bool(query or offset or limit_n is not None)
    feed = _feed_snapshot(s.uid, s.role, browse, config.DEMO_MODE and not query, revision)
    # feed мог запустить фоновый триаж; клиент должен заметить его завершение при опросе.
    status['triage_running'] = ranking.triage_running(s.uid, s.role)
    items = feed["items"]
    if query:
        items = search.filter_feed_items(items, q, s.uid)
    size = limit_n if limit_n is not None else (config.FEED_SIZE if browse else len(items))
    result = {**feed, **status, "items": items[offset:offset+size], "total": len(items), "offset": offset,
              "limit": size, "has_more": offset+size < len(items)}
    version = hashlib.sha256(db.j({key: value for key, value in result.items() if key != "ms"}).encode()).hexdigest()
    etag = f'W/"{version}"'
    headers = {"ETag": etag, "Cache-Control": "private, no-cache", "Vary": "Authorization, Cookie"}
    matches = {value.strip().removeprefix("W/") for value in request.headers.get("if-none-match", "").split(",")}
    if "*" in matches or etag[2:] in matches:
        return Response(status_code=304, headers=headers)
    return JSONResponse({**result, "version": version}, headers=headers)


def require_news(news_id: str, s: Session) -> dict:
    item = news.get(news_id, uid=s.uid)
    if not item:
        raise HTTPException(404, "Новость не найдена")
    return item


@app.get("/api/news/{news_id}")
def get_news(news_id: str, s: Session = Depends(session)):
    limit(s, "read")
    n = require_news(news_id, s)
    sc = ranking.reasons_for(s.uid, s.role, news_id)
    n["reasons"] = (sc or {}).get("reasons", [])
    n["parts"] = (sc or {}).get("parts")
    return n


class SubmitIn(BaseModel):
    title: str = Field(min_length=8, max_length=300)
    text: str = Field(default="", max_length=8000)
    url: str | None = Field(default=None, max_length=500)


@app.post("/api/news/submit")
def submit_news(body: SubmitIn, s: Session = Depends(session)):
    limit(s, "submit")
    try:
        return ingest.submit_user_news(s.uid, s.role, body.title, body.text, body.url)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


# ---------- Разбор ----------
@app.get("/api/insight/{news_id}")
def get_insight(news_id: str, s: Session = Depends(session)):
    limit(s, "read")
    r = agent.cached(s.uid, s.role, news_id)
    if not r:
        return JSONResponse({"cached": False}, status_code=404)
    return r


@app.get("/api/insight/{news_id}/stream")
def stream_insight(news_id: str, force: bool = False, s: Session = Depends(session)):
    require_news(news_id, s)
    def on_new():
        if force or not agent.cached(s.uid, s.role, news_id):
            limit(s, "insight")

    return sse(agent.start_insight(s.uid, s.role, news_id, force=force, on_new=on_new).id)


class ClarifyIn(BaseModel):
    text: str = Field(min_length=5, max_length=600)


@app.get("/api/insight/{news_id}/clarifications")
def get_clarifications(news_id: str, s: Session = Depends(session)):
    limit(s, "read")
    require_news(news_id, s)
    return {"items": agent.list_clarifications(s.uid, s.role, news_id)}


@app.post("/api/insight/{news_id}/clarify")
def add_clarification(news_id: str, body: ClarifyIn, s: Session = Depends(session)):
    require_news(news_id, s)
    limit(s, "clarify")
    try:
        return agent.add_clarification(s.uid, s.role, news_id, body.text, source="user")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    news_id: str | None = None
    digest_id: str | None = Field(default=None, max_length=32)


def require_digest(digest_id: str, s: Session) -> dict:
    doc = digest.get_digest(s.uid, s.role, digest_id)
    if not doc:
        raise HTTPException(404, "Сводка не найдена")
    return doc


@app.post("/api/chat")
def chat(body: ChatIn, s: Session = Depends(session)):
    if body.digest_id:
        require_digest(body.digest_id, s)
    elif body.news_id:
        require_news(body.news_id, s)
    limit(s, "chat")
    news_id = None if body.digest_id else body.news_id
    return sse(agent.start_chat(s.uid, s.role, body.message, news_id, body.digest_id).id)


@app.get("/api/chat")
def chat_history(news_id: str = "", digest_id: str = "", s: Session = Depends(session)):
    if digest_id:
        require_digest(digest_id, s)
        return {"items": agent.chat_history(s.uid, s.role, digest_id=digest_id)}
    if news_id:
        require_news(news_id, s)
    return {"items": agent.chat_history(s.uid, s.role, news_id or None)}


@app.get("/api/chats")
def chat_list(s: Session = Depends(session)):
    limit(s, "read")
    return {"items": agent.chat_list(s.uid, s.role)}


class EditSection(BaseModel):
    key: str = Field(min_length=1, max_length=40)
    title: str = Field(default="", max_length=200)
    text: str = Field(default="", max_length=4000)


class EditIn(BaseModel):
    instruction: str = Field(min_length=1, max_length=2000)
    quote: str = Field(default="", max_length=1500)
    sections: list[EditSection] = Field(default_factory=list, max_length=20)


@app.post("/api/insight/{news_id}/edit")
def insight_edit(news_id: str, body: EditIn, s: Session = Depends(session)):
    require_news(news_id, s)
    limit(s, "chat")
    sections = [section.model_dump() for section in body.sections]
    return agent.edit_document(s.uid, s.role, news_id, body.instruction, sections, body.quote)


@app.delete("/api/chat")
def chat_clear(news_id: str = "", digest_id: str = "", s: Session = Depends(session)):
    if digest_id:
        require_digest(digest_id, s)
        agent.chat_clear(s.uid, s.role, digest_id=digest_id)
        return {"ok": True}
    if news_id:
        require_news(news_id, s)
    agent.chat_clear(s.uid, s.role, news_id or None)
    return {"ok": True}


# ---------- Сводки за день и неделю ----------
class DigestScheduleIn(BaseModel):
    on: bool = False
    time: str = Field(default="09:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    weekday: int = Field(default=0, ge=0, le=6)


class DigestSettingsIn(BaseModel):
    day: DigestScheduleIn | None = None
    week: DigestScheduleIn | None = None


class DigestBuildIn(BaseModel):
    period: Literal["day", "week", "range"]
    date_from: str | None = Field(default=None, pattern=r'^\d{4}-\d{2}-\d{2}$', max_length=10)
    date_to: str | None = Field(default=None, pattern=r'^\d{4}-\d{2}-\d{2}$', max_length=10)
    # force: «Обновить» в окне сводки, собрать даже если сводка за сегодня уже есть
    force: bool = False
    read: list[str] | None = Field(default=None, max_length=1000)

    @model_validator(mode='after')
    def valid_window(self):
        if self.period == 'range':
            if not self.date_from or not self.date_to or date.fromisoformat(self.date_from) > date.fromisoformat(self.date_to):
                raise ValueError('Укажите начало и конец периода в правильном порядке')
        elif self.date_from or self.date_to:
            raise ValueError('Даты указываются только для сводки за выбранный период')
        return self


class DigestReadIn(BaseModel):
    ids: list[str] = Field(default_factory=list, max_length=1000)


@app.get("/api/digests")
def digests_list(s: Session = Depends(session)):
    limit(s, "read")
    return digest.list_digests(s.uid, s.role)


@app.put("/api/digests/settings")
def digests_settings(body: DigestSettingsIn, s: Session = Depends(session)):
    limit(s, "feedback")
    digest.save_settings(s.uid, s.role, body.model_dump(exclude_none=True))
    return digest.list_digests(s.uid, s.role)


@app.post("/api/digests")
def digests_build(body: DigestBuildIn, s: Session = Depends(session)):
    if body.period == 'range':
        limit(s, 'read')
        return digest.calendar_digest(s.uid, s.role, body.date_from, body.date_to, read_ids=body.read,
                                      force=body.force, on_build=lambda: limit(s, 'digest'))
    # Сводка за сегодня уже есть: просто открываем её, лимит сборок не тратим
    today = None if body.force else digest.fresh_today(s.uid, s.role, body.period)
    if today:
        if body.read is not None:
            digest.save_read(s.uid, s.role, body.read)
        return {"status": "exists", "id": today["id"], "period": body.period}
    limit(s, "digest")
    return digest.request_build(s.uid, s.role, body.period, force=True, read_ids=body.read)


@app.put("/api/digests/read")
def digests_read(body: DigestReadIn, s: Session = Depends(session)):
    limit(s, "feedback")
    return {"ok": True, "n": digest.save_read(s.uid, s.role, body.ids)}


@app.get("/api/digests/{digest_id}")
def digests_get(digest_id: str, s: Session = Depends(session)):
    limit(s, "read")
    return require_digest(digest_id, s)


@app.delete("/api/digests/{digest_id}")
def digests_delete(digest_id: str, s: Session = Depends(session)):
    limit(s, "feedback")
    if not digest.delete_digest(s.uid, s.role, digest_id):
        raise HTTPException(404, "Сводка не найдена")
    return {"ok": True}


@app.post("/api/digests/{digest_id}/edit")
def digests_edit(digest_id: str, body: EditIn, s: Session = Depends(session)):
    require_digest(digest_id, s)
    limit(s, "chat")
    sections = [section.model_dump() for section in body.sections]
    return agent.edit_document(s.uid, s.role, None, body.instruction, sections, body.quote, subject="сводки новостей")


@app.get("/api/runs/{run_id}")
def get_run(run_id: str, s: Session = Depends(session)):
    state = agent.run_state(run_id, s.uid, s.role)
    if not state:
        raise HTTPException(404, "Запуск не найден")
    return state


@app.get("/api/runs/{run_id}/stream")
def resume_run(run_id: str, after_seq: int = Query(0, ge=0), last_event_id: int | None = Header(None, ge=0),
               s: Session = Depends(session)):
    get_run(run_id, s)
    return sse(run_id, max(after_seq, last_event_id or 0))


@app.get("/api/runs/{run_id}/trace")
def run_trace(run_id: str, s: Session = Depends(session)):
    t = agent.trace(run_id)
    if not t or t["uid"] != s.uid or t["role"] != s.role:
        raise HTTPException(404, "Запуск не найден")
    return t


# ---------- Обратная связь ----------
class FeedbackIn(BaseModel):
    news_id: str
    kind: str = Field(pattern="^(useful|not_relevant|undo|undo_useful|neutral|rating|expert|action)$")
    value: int = 0
    comment: str = Field(default="", max_length=1000)


@app.post("/api/feedback")
def feedback(body: FeedbackIn, s: Session = Depends(session)):
    limit(s, "feedback")
    require_news(body.news_id, s)
    if body.kind in feedback_svc.STATE_KINDS:
        return {"ok": True, **ranking.set_feedback(s.uid, s.role, body.news_id, body.kind)}
    return feedback_svc.record(s.uid, s.role, body.news_id, body.kind, body.value, body.comment)


# ---------- База знаний ----------
@app.get("/api/kb/docs")
def kb_docs(s: Session = Depends(session)):
    limit(s, "read")
    return {"items": [d for d in kb.docs() if security.can_access_kb_doc(s.model_dump(), d)]}


def require_doc(doc_id: str, s: Session):
    doc = kb.doc_row(doc_id)
    if not security.can_access_kb_doc(s.model_dump(), doc):
        if doc is not None:
            security.log_event(s.uid, "kb_acl_denied", f"doc={doc_id} role={s.role}")
        raise HTTPException(404, "Документ не найден")
    return doc


@app.get("/api/kb/search")
def kb_search(q: str = Query(min_length=1, max_length=300), limit_n: int = Query(8, alias="limit", ge=1, le=50), s: Session = Depends(session)):
    limit(s, "read")
    return {"items": search.search_kb(q, k=limit_n, session=s.model_dump())}


@app.get("/api/kb/docs/{doc_id}")
def kb_doc(doc_id: str, s: Session = Depends(session)):
    limit(s, "read")
    doc = kb.doc(doc_id)
    if not security.can_access_kb_doc(s.model_dump(), doc):
        if doc is not None:
            security.log_event(s.uid, "kb_acl_denied", f"doc={doc_id} role={s.role}")
        raise HTTPException(404, "Документ не найден")
    return doc


@app.get("/api/kb/chunks/{chunk_id}")
def kb_chunk(chunk_id: str, s: Session = Depends(session)):
    limit(s, "read")
    chunk = kb.chunk(chunk_id)
    if not chunk:
        raise HTTPException(404, "Фрагмент не найден")
    require_doc(chunk["doc_id"], s)
    return chunk


@app.get("/api/kb/pdf/{doc_id}")
def kb_pdf(doc_id: str, s: Session = Depends(session)):
    limit(s, "read")
    doc = require_doc(doc_id, s)
    root = config.PDF_DIR.resolve()
    path = (root / doc["file"]).resolve()
    if not path.is_relative_to(root):
        raise HTTPException(404, "PDF не найден")
    if not path or not path.exists():
        raise HTTPException(404, "PDF не найден")
    return FileResponse(path, media_type="application/pdf", headers={"Content-Disposition": "inline", "Cache-Control": "private, max-age=300"})


# ---------- Метрики и сбор ----------
@app.get("/api/metrics", dependencies=[Depends(admin)])
def get_metrics():
    return metrics.all_metrics()


@app.get("/api/ingest/state", dependencies=[Depends(admin)])
def ingest_state():
    return news.state()


@app.post("/api/ingest/run", dependencies=[Depends(admin)])
def ingest_run():
    limit_key("service-admin", "ingest", message="Слишком много запросов")
    return ingest.trigger_background_ingest()


class FreshStaticFiles(StaticFiles):
    """Фронтенд без устаревшего кэша: ES-модули импортируются без ?v=, и без этого заголовка
    браузер после деплоя держит старые файлы. no-cache не запрещает кэш, а заставляет сверяться по ETag (ответ 304)."""

    def file_response(self, full_path, *args, **kwargs):
        response = super().file_response(full_path, *args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


# ---------- Статика с версией сборки в пути ----------
# Модули импортируют друг друга без ?v=, поэтому раньше браузер на каждом переходе сверял с сервером
# ~30 файлов (304 на каждый) и показывал каркас страницы. Теперь html ссылается на /v/<сборка>/js/...:
# относительные импорты наследуют этот префикс, файлы кэшируются навсегда и берутся из кэша без запросов.
# Сборка = отпечаток имён, размеров и времени правки файлов, после деплоя или правки он меняется сам.
ASSET_DIRS = ("css", "js", "img")
ASSET_LINK = re.compile(r'(src|href)="(?:\./)?((?:css|js|img)/[^"?#]+)(?:\?[^"#]*)?"')


def asset_build() -> str:
    fingerprint = hashlib.sha1()
    for folder in ASSET_DIRS:
        for file in sorted((config.WEB_DIR / folder).rglob("*")):
            if file.is_file():
                info = file.stat()
                fingerprint.update(f"{file.relative_to(config.WEB_DIR)}:{info.st_size}:{info.st_mtime_ns}".encode())
    return fingerprint.hexdigest()[:10]


def html_page(name: str, headers: dict | None = None) -> HTMLResponse:
    build = asset_build()
    html = (config.WEB_DIR / name).read_text(encoding="utf-8")
    html = ASSET_LINK.sub(lambda match: f'{match[1]}="v/{build}/{match[2]}"', html)
    return HTMLResponse(html, headers={"Cache-Control": "no-cache", **(headers or {})})


class VersionedFiles(StaticFiles):
    """/v/<сборка>/js/x.js -> web/js/x.js. Сборку из пути отбрасываем: старая вкладка после деплоя
    всё равно получит файл, а не 404."""

    def get_path(self, scope):
        path = super().get_path(scope)
        _build, _sep, rest = path.partition(os.sep)
        if rest.split(os.sep)[0] not in ASSET_DIRS:
            return "__missing__"
        return rest

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


@app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
@app.api_route("/index.html", methods=["GET", "HEAD"], include_in_schema=False)
def home_page():
    # С главной Chrome заранее готовит «Все новости»: переход на /alfi без ожидания
    return html_page("index.html", {"Speculation-Rules": f'"{config.SITE_BASE}/speculation-rules.json"'})


@app.get("/speculation-rules.json", include_in_schema=False)
def speculation_rules():
    rules = {"prerender": [{"source": "list", "urls": [config.SITE_BASE + "/alfi"], "eagerness": "eager"}]}
    return JSONResponse(rules, media_type="application/speculationrules+json", headers={"Cache-Control": "no-cache"})


@app.api_route("/alfi", methods=["GET", "HEAD"], include_in_schema=False)
def alfi_page():
    return html_page("news.html")


@app.api_route("/alfi/", methods=["GET", "HEAD"], include_in_schema=False)
@app.api_route("/news.html", methods=["GET", "HEAD"], include_in_schema=False)
def alfi_redirect(request: Request):
    target = config.SITE_BASE + "/alfi"
    if request.url.query:
        target += "?" + request.url.query
    return RedirectResponse(target, status_code=308)


app.mount("/v", VersionedFiles(directory=config.WEB_DIR), name="assets")
# Последний маршрут обслуживает фронтенд.
app.mount("/", FreshStaticFiles(directory=config.WEB_DIR, html=True), name="web")
