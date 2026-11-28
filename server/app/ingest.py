"""Служба загрузки новостей, фонового планировщика и пользовательской отправки событий.

Вынесена из HTTP-слоя (main.py), чтобы веб-обработчики не управляли потоками, БД и внешними запросами напрямую.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone

from . import config, dates, db, digest, kb, llm, news, ranking, security, webpage


_picks_lock = threading.Lock()


def refresh_demo_picks() -> None:
    if config.DEMO_MODE:
        with _picks_lock:
            try:
                ranking.prepare_demo_picks()
            except Exception:
                logging.getLogger(__name__).exception("Не удалось обновить подборки демо-компаний")


def ingest_and_refresh() -> None:
    if news.ingest()["status"] == "ok":
        refresh_demo_picks()


def is_stale() -> bool:
    last = db.last_ingest_summary()
    if not last or not last.get("finished"):
        return True
    finished = dates.parse_utc_safe(last["finished"])
    age = (datetime.now(timezone.utc) - finished).total_seconds() / 60
    return age >= max(5, config.INGEST_INTERVAL_MIN)


def scheduler_loop() -> None:
    """Новости собираются сами: при старте, если данные устарели, и дальше по расписанию."""
    if config.INGEST_ON_START or is_stale():
        try:
            ingest_and_refresh()
        except Exception:  # noqa: BLE001 сбор повторится в следующий раз
            pass
    while config.INGEST_INTERVAL_MIN > 0:
        time.sleep(60)
        if is_stale() and not news.ingest_running():
            try:
                ingest_and_refresh()
            except Exception:  # noqa: BLE001
                pass


def warm_feeds(rows: list[dict]) -> None:
    for row in rows:
        try:
            ranking.feed(row["uid"], row["role"], triage_on=False)
        except KeyError:
            continue  # компания могла исчезнуть после нового импорта


def startup() -> None:
    """Инициализация хранилища, базы знаний, прогрева лент и фонового сборщика."""
    db.init()
    llm.prune_stale_reservations(include_own_pid=True)
    kb.ensure_loaded()
    if config.DEMO_MODE:
        threading.Thread(target=refresh_demo_picks, daemon=True).start()
    recent = db.recent_pref_keys(limit=8)
    if recent:
        threading.Thread(target=warm_feeds, args=(recent,), daemon=True).start()
    if config.INGEST_ON_START or config.INGEST_INTERVAL_MIN > 0:
        threading.Thread(target=scheduler_loop, daemon=True).start()
    # Сводки по расписанию собираются всегда, даже если сбор новостей выключен
    digest.start_scheduler()


def trigger_background_ingest() -> dict:
    """Неблокирующий запуск сбора новостей из служебного API."""
    if news.state()["running"]:
        return {"status": "busy"}
    threading.Thread(target=ingest_and_refresh, daemon=True).start()
    return {"status": "started"}


def submit_user_news(uid: str, role: str, title: str, text: str = "", url: str | None = None) -> dict:
    """Обработка пользовательской новости: защита от SSRF/инъекций/ПД, подгрузка текста по URL, сохранение и скоринг."""
    raw_url = (url or "").strip() or None
    clean_url = None
    if raw_url:
        try:
            clean_url = security.validate_public_url(raw_url, resolve_dns=True)
        except ValueError as exc:
            security.log_event(uid, "ssrf_blocked", f"submit_news url={raw_url[:200]}")
            raise ValueError(str(exc)) from exc
    if security.injection_score(title + " " + (text or "")):
        security.log_event(uid, "prompt_injection_submit", title[:200])
        raise ValueError("Текст похож на попытку изменить инструкции")
    body_text = text or ""
    if clean_url and len(body_text) < 200:
        try:
            # Сначала напрямую, Exa только если сайт закрыт антиботом
            page = webpage.read(clean_url, chars=6000)
            if page.get("text"):
                body_text = page["text"]
        except Exception:  # noqa: BLE001 работаем с тем, что ввёл пользователь
            pass
    if body_text != (text or "") and security.injection_score(body_text):
        security.log_event(uid, "prompt_injection_submit", f"fetched url={clean_url or ''}"[:200])
    clean_title, _ = security.mask_pii(title)
    clean_text, _ = security.mask_pii(body_text)
    news_id = news.submit(clean_title, clean_text, clean_url, uid)
    scored = ranking.reasons_for(uid, role, news_id)
    return {
        "id": news_id,
        "score": round((scored or {}).get("score", 0), 3),
        "reasons": (scored or {}).get("reasons", []),
        "relevant": bool(scored and scored["score"] >= config.FEED_THRESHOLD),
    }
