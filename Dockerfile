# Альфи: API, агент и фронтенд в одном изолированном non-root контейнере
FROM python:3.13-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:0.12.9 /uv /usr/local/bin/uv
ENV UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1

WORKDIR /app/server
COPY server/pyproject.toml server/uv.lock server/.python-version ./
# INSTALL_OCR=1 ставит только pymupdf (без pytest и python-docx) для OCR PDF при первом запуске
ARG INSTALL_OCR=1
RUN if [ "$INSTALL_OCR" = "1" ]; then \
      uv sync --locked --no-dev --group ocr --no-install-project; \
    else \
      uv sync --locked --no-dev --no-install-project; \
    fi

FROM python:3.13-slim AS runtime

ARG APP_UID=1000
ARG APP_GID=1000

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/app/server/.venv/bin:$PATH"

RUN groupadd -g "${APP_GID}" alfi \
    && useradd -u "${APP_UID}" -g "${APP_GID}" -m -s /usr/sbin/nologin alfi \
    && mkdir -p /app/server/data /app/web \
    && chown "${APP_UID}:${APP_GID}" /app/server/data

WORKDIR /app/server
# Окружение и код принадлежат root (только чтение для процесса); запись разрешена только в /app/server/data и /tmp
COPY --from=builder /app/server/.venv /app/server/.venv
COPY server/app ./app
COPY server/scripts ./scripts
COPY web /app/web
COPY server/scripts/entrypoint.sh /usr/local/bin/alfi-entrypoint
RUN chmod 0755 /usr/local/bin/alfi-entrypoint

USER alfi
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4)"
ENTRYPOINT ["/usr/local/bin/alfi-entrypoint"]
