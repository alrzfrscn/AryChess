# syntax=docker/dockerfile:1

# --- Frontend: vendor libraries + compiled Tailwind CSS -------------------
FROM node:20-alpine AS web
WORKDIR /src
COPY package.json package-lock.json ./
RUN npm ci && npm cache clean --force
COPY scripts ./scripts
COPY src/chess_master/web ./src/chess_master/web
RUN npm run build

# --- Runtime: slim non-root Python ASGI app (no desktop/PyWebView) --------
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CHESS_MASTER_PUBLIC=1 \
    CHESS_MASTER_HOST=0.0.0.0 \
    PORT=8000 \
    CHESS_MASTER_DB_PATH=/app/state/chess_master.db \
    CHESS_MASTER_FORWARDED_ALLOW_IPS=

WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src
COPY --from=web /src/src/chess_master/web ./src/chess_master/web

RUN groupadd --gid 1000 chess \
    && useradd --uid 1000 --gid 1000 --create-home --shell /bin/sh chess \
    && pip install --no-cache-dir ".[web]" \
    && mkdir -p /app/state \
    && chown -R chess:chess /app/state

USER chess

VOLUME ["/app/state"]
EXPOSE 8000

CMD ["sh", "-c", "PROXY=--no-proxy-headers; if [ -n \"${CHESS_MASTER_FORWARDED_ALLOW_IPS:-}\" ]; then PROXY=\"--proxy-headers --forwarded-allow-ips=$CHESS_MASTER_FORWARDED_ALLOW_IPS\"; fi; exec uvicorn chess_master.bridge.asgi_app:create_public_app --factory --host \"${CHESS_MASTER_HOST:-0.0.0.0}\" --port \"${PORT:-8000}\" --workers 1 $PROXY --ws-max-size 8192 --timeout-keep-alive 15 --limit-concurrency 1500"]
