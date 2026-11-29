"""Настройки сервиса: переменные окружения, роли моделей, лимиты запросов и безопасности, пути.

Все значения можно переопределить через .env или окружение контейнера.
"""
from __future__ import annotations

import logging
import os
import re
import secrets
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parents[1]
_LOG = logging.getLogger(__name__)


def _load_env(path: Path) -> None:
    """Минимальный загрузчик .env без внешних зависимостей. Окружение важнее файла."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_env(SERVER_DIR / ".env")
_load_env(SERVER_DIR.parent / ".env")


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def flag(name: str, default: bool = False) -> bool:
    return env(name, "true" if default else "false").strip().lower() in {"1", "true", "yes", "on"}


_RATE_RX = re.compile(r"^\s*(\d+)\s*/\s*(\d+)\s*([smh]?)\s*$", re.IGNORECASE)
_RATE_UNIT = {"": 1, "s": 1, "m": 60, "h": 3600}


def parse_rate_limit(raw: str, default: tuple[int, int]) -> tuple[int, int]:
    """Разбор лимита запросов из .env формата 'N/WINDOW' (например '12/60', '5/5m', '0' = без лимита)."""
    val = (raw or "").strip().lower()
    if not val:
        return default
    if val in {"0", "off", "false", "none", "unlimited"}:
        return (0, 0)
    m = _RATE_RX.match(val)
    if not m:
        _LOG.warning("Неверный формат лимита '%s', используется значение по умолчанию %s/%s", raw, default[0], default[1])
        return default
    count = int(m.group(1))
    window = int(m.group(2)) * _RATE_UNIT[m.group(3).lower()]
    if count <= 0 or window <= 0:
        return (0, 0)
    return (count, window)


# ---------- Пути ----------
DATA_DIR = Path(env("DATA_DIR", str(SERVER_DIR / "data")))
RAW_DIR = Path(env("RAW_DIR", str(DATA_DIR / "raw")))
KB_DIR = Path(env("KB_DIR", str(DATA_DIR / "kb")))
PDF_DIR = Path(env("PDF_DIR", str(KB_DIR / "pdf")))
DB_PATH = Path(env("DB_PATH", str(DATA_DIR / "alfi.db")))
WEB_DIR = Path(env("WEB_DIR", str(SERVER_DIR.parent / "web")))

# ---------- LLM-шлюз (только модели из списка кейса) ----------
LLM_BASE_URL = env("LLM_BASE_URL", "https://alfahack-gateway26.ru/v1").rstrip("/")
LLM_API_KEY = env("LLM_API_KEY")
# Режим мышления: "off"/"false" - выкл везде, "selective" - только на выбранных шагах, "on"/"true" - везде
LLM_REASONING_MODE = env("LLM_REASONING", "false").strip().lower()
LLM_REASONING = LLM_REASONING_MODE in {"1", "true", "yes", "on"}
LLM_REASONING_PURPOSES = {p.strip() for p in env("LLM_REASONING_PURPOSES", "synth,repair").split(",") if p.strip()}
# Уровень усилия рассуждений для reasoning-шагов: "" (по умолчанию шлюза), "low", "medium", "high"
LLM_REASONING_EFFORT = env("LLM_REASONING_EFFORT", "").strip().lower()
LLM_TIMEOUT = float(env("LLM_TIMEOUT", "90"))
# Демо-разбор по шаблону: "1" - всегда, "auto" - когда шлюз LLM недоступен, "0" - никогда
INSIGHT_DEMO = env("INSIGHT_DEMO", "auto").lower()
# "fast" - поток и проверка правилами; "deep" - план, поиск, независимый критик и доработка.
# TTFT и полное время измеряются отдельно: см. раздел «замеры» в README.
INSIGHT_MODE = env("INSIGHT_MODE", "fast").strip().lower()
FAST_SYNTH_MAX_TOKENS = 1600


def _fast_routing() -> tuple[str, str]:
    # Сохраняем смысл явного MODEL_AGENT в существующих установках, если MODEL_FAST не задан.
    winner = 'z-ai/glm-5.3-flash'
    model = env('MODEL_FAST') or env('MODEL_AGENT') or winner
    effort = env('FAST_REASONING_EFFORT', 'low' if model == winner else 'off').strip().lower()
    return model, 'low' if effort == 'low' else 'off'


_FAST_MODEL, FAST_REASONING_EFFORT = _fast_routing()


def reasoning_enabled(purpose: str, override: bool | None = None) -> bool:
    if override is not None:
        return bool(override)
    if LLM_REASONING:
        return True
    if LLM_REASONING_MODE == "selective":
        return purpose in LLM_REASONING_PURPOSES
    return False


def reasoning_effort_for(purpose: str, override: str | None = None) -> str:
    eff = (override if override is not None else LLM_REASONING_EFFORT).strip().lower()
    return eff if eff in {"low", "medium", "high"} else ""


ALLOWED_MODELS = {
    "deepseek/deepseek-v4.1-flash",
    "z-ai/glm-5.3-flash",
    "google/gemma-4-26b-a4b-it",
    "qwen/qwen3.6-35b-a3b",
    "qwen/qwen3-vl-30b-a3b-instruct",
    "moonshotai/kimi-k2.6",
}

# Роли и условия измерений: README, docs/bench. Разделяем разные требования к задержке и формату.
MODELS = {
    "agent": env("MODEL_AGENT", "deepseek/deepseek-v4.1-flash"),     # deep, чат, триаж и редактирование
    "fast": _FAST_MODEL,                                              # потоковый синтез и точечная доработка
    "digest": env("MODEL_DIGEST", "z-ai/glm-5.3-flash"),             # сводки за день и неделю, без reasoning
    "extract": env("MODEL_EXTRACT", "google/gemma-4-26b-a4b-it"),    # разметка новостей пачками
    "critic": env("MODEL_CRITIC", "qwen/qwen3.6-35b-a3b"),           # независимая проверка только в deep
    "critic_fallback": env("MODEL_CRITIC_FALLBACK", "z-ai/glm-5.3-flash"),
    "fallback": env("MODEL_FALLBACK", "qwen/qwen3.6-35b-a3b"),       # запасная при сбоях
    "vision": env("MODEL_VISION", "qwen/qwen3-vl-30b-a3b-instruct"), # OCR сканов на Linux
}

# ---------- Бюджет ----------
# Локальные предохранители ниже квоты шлюза. Лимит и остаток самого ключа см. в /key/info.
# После мягкого порога разборы не стартуют, работают кэш и правила.
BUDGET_SOFT_RUB = float(env("BUDGET_SOFT_RUB", "400"))
BUDGET_HARD_RUB = float(env("BUDGET_HARD_RUB", "450"))

# ---------- Exa (только /contents: читать сайты за антиботом) ----------
EXA_API_KEY = env("EXA_API_KEY")
EXA_PROXY = env("EXA_PROXY").strip()
EXA_DAILY_LIMIT = int(env("EXA_DAILY_LIMIT", "300"))

# ---------- Сервис ----------
SESSION_SECRET = env("SESSION_SECRET")
SITE_PASSWORD = env("SITE_PASSWORD")
SITE_SECRET = env("SITE_SECRET") or SESSION_SECRET or secrets.token_hex(32)
SITE_BASE = env("SITE_BASE").rstrip("/")
SITE_COOKIE_TTL_H = int(env("SITE_COOKIE_TTL_H", "168"))
ADMIN_API_TOKEN = env("ADMIN_API_TOKEN")
SESSION_TTL_H = int(env("SESSION_TTL_H", "12"))
INGEST_ON_START = flag("INGEST_ON_START", False)
INGEST_INTERVAL_MIN = int(env("INGEST_INTERVAL_MIN", "60"))  # автосбор новостей, 0: выключен
INGEST_EXTRACT_LIMIT = int(env("INGEST_EXTRACT_LIMIT", "240"))
DEMO_MODE = env("ALFI_DEMO_MODE").strip().lower() in {"1", "true"}
CORS_ORIGINS = [o.strip() for o in env("CORS_ORIGINS", "").split(",") if o.strip()]

# ---------- Безопасность и лимиты запросов (.env) ----------
TRUSTED_PROXIES = [p.strip() for p in env("TRUSTED_PROXIES", "127.0.0.1,::1,172.16.0.0/12").split(",") if p.strip()]
COOKIE_SECURE = env("COOKIE_SECURE", "auto").strip().lower()  # auto | true | false
CSRF_PROTECT = flag("CSRF_PROTECT", True)
ENABLE_DOCS = flag("ENABLE_DOCS", DEMO_MODE)
MAX_REQUEST_BODY_BYTES = max(4096, int(env("MAX_REQUEST_BODY_BYTES", "65536")))
GATE_MAX_BODY_BYTES = max(512, int(env("GATE_MAX_BODY_BYTES", "4096")))
MAX_RSS_BYTES = max(65536, int(env("MAX_RSS_BYTES", str(5 * 1024 * 1024))))

RATE_LIMIT_ENABLED = flag("RATE_LIMIT_ENABLED", True)
RATE_LIMIT_MAX_KEYS = max(256, int(env("RATE_LIMIT_MAX_KEYS", "10000")))
RATE_LIMIT_GATE_BLOCK_SEC = max(0, int(env("RATE_LIMIT_GATE_BLOCK_SEC", "900")))

RATE_LIMIT_DEFAULTS: dict[str, tuple[int, int]] = {
    "global": (180, 60),    # общий лимит на /api/* с одного IP
    "read": (90, 60),       # чтение ленты, профиля, БЗ, демо-списков
    "chat": (12, 60),       # сообщения в чат агента
    "insight": (6, 60),     # запуск новых глубоких разборов
    "digest": (6, 300),     # ручная сборка сводки за день или неделю
    "clarify": (10, 60),    # уточнения контекста компании
    "submit": (5, 300),     # отправка своей новости
    "sandbox": (5, 300),    # создание тестовой компании по описанию (LLM)
    "session": (30, 60),    # входы и обмен токена на cookie
    "feedback": (30, 60),   # оценки и скрытия новостей
    "ingest": (2, 600),     # ручной запуск сбора новостей
    "gate": (6, 300),       # неверные пароли на /api/gate
}

RATE_LIMITS: dict[str, tuple[int, int]] = {
    kind: parse_rate_limit(env(f"RATE_LIMIT_{kind.upper()}", ""), default)
    for kind, default in RATE_LIMIT_DEFAULTS.items()
}

# Лимиты контекста синтеза: больше раздувает промпт до 12k токенов и цену
MAX_BANK_CHUNKS = 14
MAX_NEWS_CTX = 8
FEED_SIZE = 24
DEMO_PREWARM_CARDS = flag('DEMO_PREWARM_CARDS', False)
FEED_THRESHOLD = 0.16
