#!/usr/bin/env bash
# Container entrypoint: apply pending database migrations, then run the CMD
# (uvicorn by default, but overridable - e.g. `docker compose run claude-x-bot
# alembic downgrade -1` for one-off maintenance).
set -euo pipefail

mkdir -p /app/data /app/logs

echo "[entrypoint] Applying database migrations (alembic upgrade head)..."
alembic upgrade head

echo "[entrypoint] Starting: $*"
exec "$@"
