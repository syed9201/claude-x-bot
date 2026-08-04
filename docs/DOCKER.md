# Docker Deployment Guide

Production packaging for Claude X Bot: a single container running the FastAPI
app (Uvicorn), its in-process APScheduler background jobs (tweet monitor,
reply queue processing, X token refresh), and a SQLite database on a
persistent volume.

## Contents

- [Installation](#installation)
- [Build](#build)
- [Run](#run)
- [Update](#update)
- [Backup](#backup)
- [Restore](#restore)
- [Logs](#logs)
- [Troubleshooting](#troubleshooting)

---

## Installation

**Prerequisites:**

- Docker Engine 24+ with the Compose plugin (`docker compose version` should work)
- An Anthropic API key and a set of X (Twitter) OAuth2 app credentials

**One-time setup:**

```bash
git clone <this-repo>
cd claude-x-bot
cp .env.production.example .env
```

Edit `.env` and fill in every value - at minimum `ANTHROPIC_API_KEY`,
`X_CLIENT_ID`, `X_CLIENT_SECRET`, `X_BEARER_TOKEN`, `X_ACCESS_TOKEN`,
`X_REFRESH_TOKEN`, and `X_REDIRECT_URI` (must be the real, HTTPS,
publicly-reachable callback URL registered with your X app). `.env` is
git-ignored - it never gets committed or baked into the image.

---

## Build

The image is a two-stage build (`docker/Dockerfile`): a `builder` stage
installs dependencies into a venv, and the `runtime` stage ships only that
venv plus the application code, running as a non-root user on Python
3.13-slim.

```bash
docker compose build
```

or, without Compose:

```bash
docker build -f docker/Dockerfile -t claude-x-bot:latest .
```

---

## Run

**Recommended** - via the startup script, which checks for `.env` first:

```bash
./startup.sh          # Linux/macOS
startup.bat           # Windows
```

**Equivalent manual command:**

```bash
docker compose up -d --build
```

This starts one container named `claude-x-bot`:

- Publishes the app on `http://localhost:8000` (dashboard at `/dashboard`,
  monitoring at `/dashboard/monitoring`)
- Loads every variable in `.env`
- Restarts automatically (`restart: unless-stopped`) unless you explicitly
  stop it
- Runs `alembic upgrade head` on every start before the server boots (see
  `docker/entrypoint.sh`), so schema migrations apply automatically
- Mounts two named volumes so data survives container recreation:
  - `claude-x-bot-sqlite-data` -> `/app/data` (the `app.db` SQLite file)
  - `claude-x-bot-logs` -> `/app/logs` (the application log file)

**Do not scale this service to multiple replicas or run Uvicorn with
`--workers > 1`.** The tweet monitor, reply queue worker, and X token
refresh all run as a single in-process APScheduler instance. A second
process would run its own independent scheduler and duplicate every tick -
including posting every approved reply twice. If you need more HTTP
throughput, put a cache/CDN in front of the dashboard rather than scaling
the container.

Check it's healthy:

```bash
docker compose ps                 # STATUS column should show "healthy"
curl http://localhost:8000/health # {"status": "healthy"}
```

---

## Update

Pull the new code, rebuild, and recreate the container. The named volumes
(and therefore `app.db` and `logs/`) are untouched by this:

```bash
git pull
docker compose up -d --build
```

The entrypoint runs `alembic upgrade head` automatically on the new
container's first start, so any new migrations apply without a manual step.

To update just the base image / dependencies without a code change:

```bash
docker compose build --no-cache
docker compose up -d
```

---

## Backup

Back up the two named volumes. The simplest approach uses a throwaway
container to tar each volume to a file on the host:

```bash
mkdir -p backups

docker run --rm \
  -v claude-x-bot-sqlite-data:/data -v "$(pwd)/backups":/backup \
  alpine tar czf /backup/sqlite-data-$(date +%Y%m%d-%H%M%S).tar.gz -C /data .

docker run --rm \
  -v claude-x-bot-logs:/data -v "$(pwd)/backups":/backup \
  alpine tar czf /backup/logs-$(date +%Y%m%d-%H%M%S).tar.gz -C /data .
```

For just the database file, without stopping the container (SQLite handles
concurrent readers fine for a snapshot copy):

```bash
docker compose exec claude-x-bot python -c \
  "import shutil; shutil.copy('/app/data/app.db', '/app/data/app.db.bak')"
docker cp claude-x-bot:/app/data/app.db.bak ./backups/app.db.bak
```

Keep backups off the host running the container - copy them somewhere
durable (object storage, another machine, etc.).

---

## Restore

Stop the app first so nothing writes to the database mid-restore:

```bash
docker compose stop claude-x-bot

docker run --rm \
  -v claude-x-bot-sqlite-data:/data -v "$(pwd)/backups":/backup \
  alpine sh -c "rm -rf /data/* && tar xzf /backup/sqlite-data-<timestamp>.tar.gz -C /data"

docker compose start claude-x-bot
```

Substitute the logs volume name/archive to restore `logs/` the same way.
On start, the entrypoint runs `alembic upgrade head` again, which is a
no-op if the restored database is already at the current schema version.

---

## Logs

Application logs (loguru) go both to stdout (captured by Docker) and to the
rotating file on the `claude-x-bot-logs` volume:

```bash
docker compose logs -f claude-x-bot        # follow container stdout
docker compose logs --tail 200 claude-x-bot

docker compose exec claude-x-bot tail -f logs/app.log
```

The dashboard also has a live log viewer with level/category filtering at
`/dashboard/monitoring` (auto-refreshes every 10s) and a plain tail at
`/dashboard/logs`.

---

## Troubleshooting

**Container shows `unhealthy` in `docker compose ps`**
Check `docker compose logs claude-x-bot` for a startup exception (most often
a missing/invalid required env var - `ANTHROPIC_API_KEY`, `X_CLIENT_ID`, etc.
are required and the app will fail to boot without them). The healthcheck
itself calls `GET /health` inside the container every 30s.

**`alembic upgrade head` fails on startup**
The container logs will show the migration error. If the database file is
corrupted or from an incompatible schema, restore from a backup (see
above) or, for a non-production/throwaway environment only, remove the
`claude-x-bot-sqlite-data` volume to start fresh:
`docker compose down && docker volume rm claude-x-bot-sqlite-data`.

**Replies are being posted twice**
You are almost certainly running more than one instance of this container
(multiple replicas, `--workers > 1`, or a second `docker compose up` against
the same `.env`/X credentials elsewhere). See the warning in
[Run](#run) - only one instance may run against a given X account at a time.

**Port 8000 already in use**
Change the host-side port in `docker-compose.yml`'s `ports:` mapping, e.g.
`"8080:8000"`, then re-run `docker compose up -d`.

**X OAuth token expired / "OAuth" shows red on the Monitoring page**
Re-authorize the X connection from `/dashboard/settings`, or update
`X_ACCESS_TOKEN`/`X_REFRESH_TOKEN` in `.env` and recreate the container
(`docker compose up -d`) so it picks up the new values - the app only reads
`.env` values at startup (via `seed_initial_token_from_settings`, which only
seeds an initial token if none exists in the database yet; after that,
token refresh is handled automatically and stored in `app.db`).

**Changes to code aren't showing up**
This image is built once, not hot-reloaded (`--reload` is intentionally
never used in production). Rebuild after any code change:
`docker compose up -d --build`.

**Need a shell inside the running container**
```bash
docker compose exec claude-x-bot sh
```
