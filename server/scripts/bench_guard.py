"""Общие предохранители измерений: отдельная SQLite и внешний бюджет всего ключа."""
from __future__ import annotations

import json
import math
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from app import config, db, llm, profile, search


def atomic_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(path.suffix + '.tmp')
    part.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    part.replace(path)


def gateway_get(url: str) -> dict:
    response = llm.client().get(url, headers={'Authorization': 'Bearer ' + config.LLM_API_KEY}, timeout=10)
    response.raise_for_status()
    return response.json()


def check_key_budget(stop_at: float = 340) -> dict:
    # Локальный spent_today() в свежей временной БД не видит прод и соседние бенчмарки.
    base = urlsplit(config.LLM_BASE_URL)
    info = gateway_get(f'{base.scheme}://{base.netloc}/key/info')['info']
    spent = float(info['spend'])
    limit = float(info['max_budget'])
    if not all(math.isfinite(v) for v in (spent, limit, stop_at)) or not 0 <= spent < min(limit, stop_at):
        raise RuntimeError('Достигнут порог расходов ключа, замер остановлен')
    return {'spent_rub': round(spent, 5), 'max_rub': limit, 'stop_at_rub': stop_at,
            'reset_at': info.get('budget_reset_at')}


@contextmanager
def isolated_db():
    # db.conn() кэширует соединение в thread-local: подмены одного пути недостаточно.
    with (tempfile.TemporaryDirectory(prefix='alfi-bench-') as tmp,
          patch.object(config, 'DB_PATH', Path(tmp) / 'measure.db'),
          patch.object(db, '_local', threading.local()),
          patch.object(config, 'EXA_API_KEY', '')):
        profile.invalidate_cache()
        search.invalidate()
        db.init()
        try:
            yield
        finally:
            profile.invalidate_cache()
            search.invalidate()
            db.conn().close()
