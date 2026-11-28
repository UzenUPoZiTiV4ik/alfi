#!/bin/sh
set -eu

python -m scripts.bootstrap
exec uvicorn app.main:app \
  --host 0.0.0.0 \
  --port "${PORT:-8000}" \
  --workers 1 \
  --no-server-header \
  --timeout-graceful-shutdown 15 \
  --limit-concurrency "${UVICORN_LIMIT_CONCURRENCY:-128}"
