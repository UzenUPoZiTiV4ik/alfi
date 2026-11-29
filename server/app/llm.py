"""Клиент LLM-шлюза (OpenAI-совместимый LiteLLM): бюджет, повторы, запасная модель, журнал вызовов.

Главное правило: у reasoning-моделей размышления отключаются явно (`reasoning.enabled=false`),
иначе они тратят до 3000 токенов и возвращают пустой content.
`usage.cost` шлюз отдаёт уже в рублях, пишем его в llm_calls.
"""
from __future__ import annotations

import json
import math
import os
import re
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any

import httpx
from pydantic_core import from_json

from . import config, db, security

_lock = threading.Lock()
LLM_MAX_CONCURRENCY = max(1, int(config.env("LLM_MAX_CONCURRENCY", "4")))
_slots = threading.BoundedSemaphore(LLM_MAX_CONCURRENCY)
# Upper-bound tariff per 1k tokens (input and output). Configure for the most expensive enabled model.
MAX_RUB_PER_1K = float(config.env("LLM_MAX_RUB_PER_1K", "0.5"))
_client: httpx.Client | None = None


class BudgetExceeded(RuntimeError):
    pass


class LLMError(RuntimeError):
    pass


def client() -> httpx.Client:
    global _client
    with _lock:
        if _client is None:
            _client = httpx.Client(timeout=httpx.Timeout(config.LLM_TIMEOUT, connect=15))
        return _client


_reach: dict = {"t": 0.0, "ok": True}


def reachable(ttl: float = 120) -> bool:
    """Отвечает ли шлюз LLM: быстрый запрос с таймаутом в 4 с, результат помним ttl секунд."""
    if time.time() - _reach["t"] < ttl:
        return _reach["ok"]
    try:
        response = httpx.get(f"{config.LLM_BASE_URL}/models", timeout=4.0,
                             headers={"Authorization": f"Bearer {config.LLM_API_KEY}"})
        ok = response.is_success
    except httpx.HTTPError:
        ok = False
    _reach.update(t=time.time(), ok=ok)
    return ok


def today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def spent_today() -> float:
    r = db.q1("SELECT COALESCE(SUM(cost_rub),0) s FROM llm_calls WHERE day=?", (today(),))
    return float(r["s"]) if r else 0.0


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def _prune_stale_in_tx(connection, *, include_own_pid: bool = False, max_age_sec: float = 600.0) -> int:
    """Удаляет зависшие брони от умерших процессов, прошлых дней или старше max_age_sec."""
    cur_day = today()
    now_ts = time.time()
    own_pid = os.getpid()
    rows = connection.execute("SELECT id, day, worker_pid, created FROM llm_reservations").fetchall()
    dead_ids = []
    for row in rows:
        rid, rday, pid, created = row["id"], row["day"], int(row["worker_pid"] or 0), float(row["created"] or 0.0)
        stale_day = rday < cur_day
        stale_age = created <= 0.0 or (now_ts - created) > max_age_sec
        dead_pid = (pid <= 0) or (include_own_pid and pid == own_pid) or (not _pid_alive(pid))
        if stale_day or stale_age or dead_pid:
            dead_ids.append(rid)
    if dead_ids:
        connection.executemany("DELETE FROM llm_reservations WHERE id=?", [(rid,) for rid in dead_ids])
    return len(dead_ids)


def prune_stale_reservations(*, include_own_pid: bool = False, max_age_sec: float = 600.0) -> int:
    with db.transaction() as connection:
        return _prune_stale_in_tx(connection, include_own_pid=include_own_pid, max_age_sec=max_age_sec)


def _balance(day: str) -> dict:
    return db.q1("""SELECT (SELECT COALESCE(SUM(cost_rub),0) FROM llm_calls WHERE day=?) spent,
                           (SELECT COALESCE(SUM(amount),0) FROM llm_reservations WHERE day=?) reserved""", (day, day))


def budget_state() -> dict:
    prune_stale_reservations()
    balance = _balance(today())
    s = balance["spent"]
    reserved = balance["reserved"]
    return {
        "spent_rub": round(s, 3), "soft_rub": config.BUDGET_SOFT_RUB, "hard_rub": config.BUDGET_HARD_RUB,
        "reserved_rub": round(reserved, 3), "deep_allowed": s + reserved < config.BUDGET_SOFT_RUB, "reset": "00:00 UTC",
    }


def _log(claim, purpose: str, model: str, run_id: str | None, usage: dict, ms: int, ok: bool, error: str = "") -> float:
    day, estimate, claim_id = claim
    # Paid 2xx responses without usage are conservatively charged at the reserved price.
    cost = usage.get("cost")
    try:
        cost = float(cost)
    except (TypeError, ValueError):
        cost = estimate if ok or usage else 0.0
    if not math.isfinite(cost) or cost < 0:
        cost = estimate
    with db.transaction() as connection:
        connection.execute(
            """INSERT INTO llm_calls(ts,day,purpose,model,run_id,prompt_tokens,completion_tokens,cost_rub,ms,ok,error)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (datetime.now(timezone.utc).isoformat(), day, purpose, model, run_id, usage.get("prompt_tokens", 0),
             usage.get("completion_tokens", 0), cost, ms, int(ok), security.redact_secrets(error)[:300]),
        )
        connection.execute("DELETE FROM llm_reservations WHERE id=?", (claim_id,))
    return cost


def estimate_cost(body: dict) -> float:
    # UTF-8 bytes bound text tokens from above; include protocol framing and tool schemas.
    tokens = len(db.j(body).encode()) + 128 + body["max_tokens"]
    if not 0 < MAX_RUB_PER_1K < float("inf") or body["max_tokens"] < 1:
        raise LLMError("Неверный тариф или лимит токенов")
    return tokens * MAX_RUB_PER_1K / 1000


@contextmanager
def _reservation(body: dict, deep: bool):
    amount = estimate_cost(body)
    ceiling = min(config.BUDGET_SOFT_RUB, config.BUDGET_HARD_RUB) if deep else config.BUDGET_HARD_RUB
    if not _slots.acquire(timeout=config.LLM_TIMEOUT):
        raise LLMError("Истёк срок ожидания в очереди LLM")
    try:
        claim_id = uuid.uuid4().hex
        day = today()
        # BEGIN IMMEDIATE serializes admission across threads AND uvicorn workers.
        with db.transaction() as connection:
            _prune_stale_in_tx(connection)
            balance = _balance(day)
            if balance["spent"] + balance["reserved"] + amount > ceiling:
                raise BudgetExceeded("Недостаточно дневного бюджета для вызова")
            connection.execute(
                "INSERT INTO llm_reservations(id,day,amount,worker_pid,created) VALUES(?,?,?,?,?)",
                (claim_id, day, amount, os.getpid(), time.time()),
            )
        try:
            yield day, amount, claim_id
        finally:
            db.ex("DELETE FROM llm_reservations WHERE id=?", (claim_id,))
    finally:
        _slots.release()


def _body(messages, model, *, purpose='chat', max_tokens=1500, temperature=0.3, json_mode=False,
          tools=None, reasoning=None, reasoning_effort=None, **_):
    enabled = config.reasoning_enabled(purpose, reasoning)
    effort = config.reasoning_effort_for(purpose, reasoning_effort) if enabled else ''
    headroom = {'low': 1024, 'medium': 2048, 'high': 3072}.get(effort, 2048)
    body = {'model': model, 'messages': messages, 'temperature': temperature,
            'max_tokens': min(max_tokens + headroom, 8192) if enabled and max_tokens < 6000 else max_tokens,
            'reasoning': {'enabled': enabled}}
    if effort:
        body['reasoning']['effort'] = effort
    if json_mode:
        body['response_format'] = {'type': 'json_object'}
    if tools:
        body.update(tools=tools, tool_choice='auto')
    return body


def chat(
    messages: list[dict],
    *,
    role: str = "agent",
    model: str | None = None,
    purpose: str = "chat",
    run_id: str | None = None,
    max_tokens: int = 1500,
    temperature: float = 0.3,
    json_mode: bool = False,
    tools: list[dict] | None = None,
    timeout: float | None = None,
    deep: bool = False,
    reasoning: bool | None = None,
    reasoning_effort: str | None = None,
    single_attempt: bool = False,
) -> dict:
    """Один вызов модели. Возвращает {content, tool_calls, usage, cost, model, ms}.

    deep=True: вызов из глубокого разбора, он блокируется мягким порогом бюджета.
    Остальные вызовы блокируются только жёстким порогом.
    """
    if not config.LLM_API_KEY:
        raise LLMError("LLM_API_KEY не задан")

    primary = model or config.MODELS[role]
    # The primary critic may also be the service-wide fallback. Keep a distinct reviewer on failure.
    backup = config.MODELS['critic_fallback' if role == 'critic' else 'fallback']
    chain = [primary] + ([backup] if primary != backup and role != 'vision' else [])
    use_reasoning = config.reasoning_enabled(purpose, reasoning)
    last_err = ""
    for mi, m in enumerate(chain[:1] if single_attempt else chain):
        if m not in config.ALLOWED_MODELS:
            raise LLMError(f"Модель {m} не из списка кейса")
        # На запасной модели всегда выключаем reasoning для максимальной надёжности и скорости
        body = _body(messages, m, purpose=purpose, max_tokens=max_tokens, temperature=temperature, json_mode=json_mode,
                     tools=tools, reasoning=use_reasoning and not mi, reasoning_effort=reasoning_effort)
        for attempt in range(1 if single_attempt else 2):
            t0 = time.time()
            with _reservation(body, deep) as claim:
                try:
                    r = client().post(
                        f"{config.LLM_BASE_URL}/chat/completions",
                        headers={"Authorization": f"Bearer {config.LLM_API_KEY}"},
                        json=body, timeout=timeout or config.LLM_TIMEOUT,
                    )
                    ms = int((time.time() - t0) * 1000)
                    if r.status_code >= 500 or r.status_code == 429:
                        last_err = f"{r.status_code} {r.text[:200]}"
                        _log(claim, purpose, m, run_id, {}, ms, False, last_err)
                        if not single_attempt:
                            time.sleep(1.5 * (attempt + 1))
                        continue
                    if r.status_code >= 400:
                        last_err = f"{r.status_code} {r.text[:300]}"
                        _log(claim, purpose, m, run_id, {}, ms, False, last_err)
                        break  # 4xx не лечится повтором, пробуем запасную модель
                    d = r.json()
                    msg = (d.get("choices") or [{}])[0].get("message") or {}
                    usage = d.get("usage") or {}
                    content = msg.get("content") or ""
                    tcs = msg.get("tool_calls") or []
                    if not content.strip() and not tcs:
                        last_err = "пустой ответ"
                        _log(claim, purpose, m, run_id, usage or {"cost": claim[1]}, ms, False, last_err)
                        continue
                    cost = _log(claim, purpose, m, run_id, usage, ms, True)
                    return {"content": content, "tool_calls": tcs, "usage": usage, "cost": cost, "model": m, "ms": ms,
                            "fallback": mi > 0, "reasoning": use_reasoning}
                except (httpx.TimeoutException, httpx.TransportError) as e:
                    ms = int((time.time() - t0) * 1000)
                    last_err = security.redact_secrets(f"{type(e).__name__}: {e}")
                    _log(claim, purpose, m, run_id, {}, ms, False, last_err)
    raise LLMError(f"Модели недоступны: {security.redact_secrets(last_err)[:200]}")


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


def parse_json(text: str) -> Any:
    """Терпимый разбор JSON из ответа модели: снимает ```-обёртку, ищет первый объект."""
    t = _FENCE.sub("", (text or "").strip())
    try:
        return json.loads(t)
    except ValueError:
        pass
    start = min([i for i in (t.find("{"), t.find("[")) if i >= 0], default=-1)
    if start < 0:
        raise ValueError("в ответе нет JSON")
    depth, instr, esc = 0, False, False
    for i in range(start, len(t)):
        ch = t[i]
        if instr:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                instr = False
            continue
        if ch == '"':
            instr = True
        elif ch in "{[":
            depth += 1
        elif ch in "}]":
            depth -= 1
            if depth == 0:
                return json.loads(t[start:i + 1])
    # обрезан по лимиту токенов: закрываем скобки, при неудаче откатываемся к последней запятой
    return repair_truncated(t[start:])


def repair_truncated(s: str) -> Any:
    cur = s
    for _ in range(60):
        try:
            return json.loads(_close(cur))
        except ValueError:
            cut = cur.rstrip().rstrip(",").rfind(",")
            if cut <= 0:
                break
            cur = cur[:cut]
    raise ValueError("не удалось восстановить обрезанный JSON")


def _close(s: str) -> str:
    stack, instr, esc = [], False, False
    for ch in s:
        if instr:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                instr = False
            continue
        if ch == '"':
            instr = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]" and stack:
            stack.pop()
    s = s.rstrip().rstrip(",")
    if instr:
        s += '"'
    return s + "".join(reversed(stack))


def chat_json(messages: list[dict], **kw) -> tuple[Any, dict]:
    """Вызов в JSON-режиме. При невалидном JSON один повтор с напоминанием."""
    kw.setdefault("json_mode", True)
    r = chat(messages, **kw)
    try:
        return parse_json(r["content"]), r
    except ValueError:
        if kw.get('single_attempt'):
            raise
        # ответ обрезан по max_tokens: повтор дал бы тот же обрыв, поэтому чиним хвост
        if (r["usage"].get("completion_tokens") or 0) >= kw.get("max_tokens", 1500) - 5:
            t = _FENCE.sub("", r["content"].strip())
            i = t.find("{")
            if i >= 0:
                try:
                    out = repair_truncated(t[i:])
                    r["truncated"] = True
                    return out, r
                except ValueError:
                    pass
        r2 = chat(messages + [{"role": "assistant", "content": r["content"][:2000]},
                              {"role": "user", "content": "Ответ не является валидным JSON. Верни только JSON по схеме."}], **kw)
        r2["cost"] += r["cost"]
        return parse_json(r2["content"]), r2


def parse_partial_json(text: str) -> dict | None:
    """Читает недописанный JSON: начатые строки остаются, оборванные ключи и escape-последовательности отбрасываются."""
    raw = _FENCE.sub('', text.strip())
    if not raw.startswith('{'):
        return None
    try:
        obj = from_json(raw, allow_partial='trailing-strings')
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


def chat_json_stream(messages: list[dict], *, on_partial=None, on_stream_fallback=None, throttle_ms=150,
                     stream_only=False, **kw) -> tuple[Any, dict]:
    if not config.LLM_API_KEY:
        raise LLMError('LLM_API_KEY не задан')
    model = kw.get('model') or config.MODELS[kw.get('role', 'agent')]
    if model not in config.ALLOWED_MODELS:
        raise LLMError(f'Модель {model} не из списка кейса')
    options = {**kw, 'model': model, 'json_mode': True}
    body = _body(messages, **options)
    body.update(stream=True, stream_options={'include_usage': True})
    headers = {'Authorization': f'Bearer {config.LLM_API_KEY}'}
    purpose = kw.get('purpose', 'chat')
    spent = 0.0
    for include_usage in (True, False):
        if not include_usage:
            body.pop('stream_options')
        with _reservation(body, kw.get('deep', False)) as claim:
            started = time.monotonic()
            last_emit = float('-inf')
            previous = None
            usage = {}
            content = ''
            paid = False
            ended = False
            try:
                with client().stream('POST', f'{config.LLM_BASE_URL}/chat/completions', json=body, headers=headers,
                                     timeout=kw.get('timeout') or config.LLM_TIMEOUT) as response:
                    response.raise_for_status()
                    paid = True
                    for line in response.iter_lines():
                        if not line.startswith('data:'):
                            continue
                        data = line[5:].strip()
                        if data == '[DONE]':
                            ended = True
                            break
                        chunk = json.loads(data)
                        if not isinstance(chunk, dict) or chunk.get('error'):
                            raise ValueError('Шлюз прервал поток')
                        usage = chunk.get('usage') or usage
                        choice = (chunk.get('choices') or [{}])[0]
                        ended |= choice.get('finish_reason') == 'stop'
                        delta = (choice.get('delta') or {}).get('content')
                        if not delta:
                            continue
                        content += delta
                        now = time.monotonic()
                        if on_partial and now - last_emit >= throttle_ms / 1000:
                            partial = parse_partial_json(content)
                            if partial and partial != previous:
                                previous = partial
                                last_emit = now
                                try:
                                    on_partial(partial)
                                except Exception:  # ошибка получателя не должна повторять оплаченный запрос
                                    pass
                if not ended:
                    raise ValueError('Поток закрыт до окончания ответа')
                obj = json.loads(_FENCE.sub('', content.strip()))
                if not isinstance(obj, dict):
                    raise ValueError('Ожидался JSON-объект')
            except (httpx.HTTPError, ValueError, TypeError, AttributeError, IndexError) as err:
                ms = int((time.monotonic() - started) * 1000)
                spent += _log(claim, purpose, model, kw.get('run_id'), usage or ({'cost': claim[1]} if paid else {}), ms, False, str(err))
                if include_usage and isinstance(err, httpx.HTTPStatusError) and err.response.status_code in (400, 422):
                    continue
                break
            ms = int((time.monotonic() - started) * 1000)
            cost = _log(claim, purpose, model, kw.get('run_id'), usage, ms, True)
            return obj, {'content': content, 'tool_calls': [], 'usage': usage, 'cost': spent + cost, 'model': model,
                         'ms': ms, 'fallback': False, 'stream_options': include_usage, 'reasoning': body['reasoning']['enabled']}
    if stream_only:
        raise LLMError('Не получен полный JSON по стриму')
    # Слот и бронь потока уже освобождены, дальше обычная цепочка повторов и запасных моделей.
    if on_stream_fallback:
        on_stream_fallback()
    obj, meta = chat_json(messages, **kw)
    return obj, {**meta, 'cost': meta['cost'] + spent, 'stream_fallback': True}
