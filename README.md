# Claude X Bot

A production-ready X (Twitter) reply bot: it monitors accounts/keywords,
drafts replies with Claude, routes every draft through human approval, and
posts approved replies automatically - with a full admin dashboard,
production analytics, live health monitoring, and a complete Docker + Nginx
+ HTTPS deployment path.

**Status:** v1.0.0 release candidate. See [CHANGELOG.md](CHANGELOG.md) and
[docs/RELEASE_NOTES_v1.0.0.md](docs/RELEASE_NOTES_v1.0.0.md).

## Contents

- [Project overview](#project-overview)
- [Architecture](#architecture)
- [Features](#features)
- [Screenshots](#screenshots)
- [Installation](#installation)
- [Docker Quick Start](#docker-quick-start)
- [Development setup](#development-setup)
- [Production deployment](#production-deployment)
- [Environment variables](#environment-variables)
- [Monitoring](#monitoring)
- [Analytics](#analytics)
- [OAuth login](#oauth-login)
- [Backup & Restore](#backup--restore)
- [Health checks](#health-checks)
- [Troubleshooting](#troubleshooting)
- [Roadmap](#roadmap)
- [License](#license)

## Project overview

Claude X Bot watches X for tweets matching configured accounts, keywords, or
hashtags, drafts a reply with Claude (Anthropic's API), runs the draft
through a content safety filter, and holds it for human approval before
anything is ever posted. Nothing reaches X without a person approving it
first, unless dry-run mode is off and an operator has explicitly approved
that specific draft.

Everything - tweet ingestion, draft generation, approval, and posting -
flows through one queue engine and is visible in a server-rendered admin
dashboard: pending replies, live queue state, worker activity, production
analytics, and real-time health monitoring, all in one FastAPI application
with no separate frontend build.

## Architecture

One FastAPI process: HTTP requests, the admin dashboard, and every
background job (tweet polling, queue processing, token refresh) run
together via an in-process APScheduler - no message broker, no separate
worker process. SQLite is the database; Claude and X are the only external
dependencies.

```
Client ──► [Nginx, production] ──► FastAPI (Uvicorn)
                                       │
                         ┌─────────────┼──────────────┐
                         │             │              │
                    JSON API      Dashboard       APScheduler
                   (/auth, /queue,  (HTMX +        (tweet poll,
                    /worker, ...)   Jinja2)         queue drain,
                         │             │             token refresh)
                         └──────┬──────┘
                                ▼
                          Service layer
                                │
                    ┌───────────┼───────────┐
                    ▼           ▼           ▼
                 SQLite    Claude API    X API v2
```

Full detail - request/queue/reply flow, the worker and scheduler lifecycle,
OAuth, monitoring, and analytics - is in
**[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)**.

## Features

- **Tweet monitoring** - polls X's search API for configured accounts,
  keywords, and hashtags; dedupes and queues new tweets automatically.
- **Claude-drafted replies** - a fixed persona/tone system prompt plus
  per-tweet context, with a content safety filter rejecting unsafe drafts
  before a human ever sees them.
- **Human approval workflow** - every draft is `pending → approved/rejected
  → posted`; approve, reject (with a reason), or edit (280-char limit) from
  the API or the dashboard.
- **Reply queue engine** - all processing goes through a durable,
  retrying, dead-lettering queue (`incoming → approval → outgoing`) - see
  [docs/ARCHITECTURE.md#queue-flow](docs/ARCHITECTURE.md#queue-flow).
- **Automatic posting** - a dedicated worker posts approved replies to X,
  respects rate limits, and never leaves a claimed item stuck mid-process.
- **Admin dashboard** - server-rendered (Jinja2 + HTMX + Bootstrap 5, no
  JS build step): queue, replies, worker activity, settings, logs.
- **Production analytics** - Claude token/cost usage, X API activity, queue
  throughput, and reply funnel metrics, filterable by date range, exportable
  as CSV/JSON.
- **Live health monitoring** - Database/Scheduler/Worker/Claude/Twitter/
  OAuth/Queue status at a glance, an alert center, and a live log viewer.
- **Runtime safety controls** - dry-run/live toggle and an emergency stop
  for the outgoing worker, both changeable from the dashboard with no
  restart required.
- **Production deployment path** - multi-stage Docker build, Nginx reverse
  proxy with gzip/caching/security headers, Let's Encrypt HTTPS, systemd
  boot persistence, and deploy/update/backup/restore/healthcheck scripts for
  a real Ubuntu VPS.

## Screenshots

<!-- Add real screenshots before publishing - these are placeholders. -->

| Dashboard | Analytics |
|---|---|
| ![Admin dashboard](docs/screenshots/dashboard.png) | ![Analytics](docs/screenshots/analytics.png) |

| Monitoring | Replies (approval queue) |
|---|---|
| ![Monitoring](docs/screenshots/monitoring.png) | ![Replies](docs/screenshots/replies.png) |

## Installation

**Prerequisites:**

- Python 3.13 (for local development) or Docker Engine 24+ with the Compose
  plugin (for everything else)
- An Anthropic API key
- X (Twitter) OAuth2 app credentials (client id/secret, bearer token,
  initial access/refresh token pair)

```bash
git clone <this-repo>
cd claude-x-bot
```

From here, pick one of the two paths below.

## Docker Quick Start

The fastest way to get the whole stack running locally:

```bash
cp .env.production.example .env   # fill in ANTHROPIC_API_KEY and the X_* credentials
./startup.sh                      # or startup.bat on Windows
```

This builds and starts the app via `docker-compose.yml` (SQLite on a
persistent volume, automatic restart, `/health`-based container healthcheck)
and exposes it on `http://localhost:8000`. Open
`http://localhost:8000/dashboard` and `http://localhost:8000/dashboard/monitoring`.

Full detail (build, run, update, logs, troubleshooting) is in
[docs/DOCKER.md](docs/DOCKER.md). To also exercise Nginx locally (HTTP only,
no certificate needed), see
[docs/NGINX.md#local-development-http-only](docs/NGINX.md#local-development-http-only).

## Development setup

Running directly on the host, with auto-reload, for active development:

```bash
python3.13 -m venv .venv
source .venv/bin/activate      # Windows: .venv\Scripts\activate

pip install -r requirements-dev.txt

cp .env.example .env           # fill in ANTHROPIC_API_KEY and the X_* credentials
alembic upgrade head

uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

Run the test suite with `pytest` (see [Testing](#final-regression) in
`CHANGELOG.md`'s release notes for the current pass count, or just run it -
it's fast). After changing a model in `app/models/`, generate a migration:

```bash
alembic revision --autogenerate -m "describe your change"
alembic upgrade head
```

## Production deployment

Two supported paths, both Docker Compose-based - see the comparison table
in [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md#three-deployment-options):

- **`docker-compose.yml`** - the app directly, no reverse proxy. Good for
  running behind a proxy/load balancer you already operate.
- **`docker-compose.prod.yml`** - the app behind Nginx with a real Let's
  Encrypt certificate, gzip, static-file caching, security headers, and
  rate limiting. This is the path for a public-internet deployment.

For a real Ubuntu VPS from scratch (system prep, firewall, SSH hardening,
Docker install, systemd boot persistence, deploy/update/backup automation),
follow in order:

1. [docs/VPS_SETUP.md](docs/VPS_SETUP.md) - prepare the server
2. [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) - clone, configure, bring up the stack
3. [docs/HTTPS.md](docs/HTTPS.md) - obtain and renew the TLS certificate
4. [docs/PRODUCTION_CHECKLIST.md](docs/PRODUCTION_CHECKLIST.md) - verify before calling it launched
5. [docs/RELEASE.md](docs/RELEASE.md) - upgrading and rolling back afterward

**Run exactly one deployment at a time against a given X account.** The
tweet monitor, reply worker, and token refresh all run as a single
in-process scheduler - a second running instance duplicates every posted
reply. See [docs/ARCHITECTURE.md#worker-lifecycle](docs/ARCHITECTURE.md#worker-lifecycle).

## Environment variables

All required variables live in `.env` (copy from `.env.example` for local
dev or `.env.production.example` for a real deployment - the latter also
documents the Nginx/HTTPS-only variables). `Settings`
(`app/core/config.py`) is the single source of truth:

| Variable | Default | Required | Purpose |
|---|---|---|---|
| `APP_NAME` | `Claude X Bot` | no | Display name (dashboard, `/config`) |
| `APP_VERSION` | `1.0.0` | no | Surfaced on `/dashboard/settings` and `/monitoring/status` |
| `ENVIRONMENT` | `development` | no | Free-text label, shown in settings/monitoring |
| `DEBUG` | `false` | no | FastAPI debug mode |
| `DATABASE_URL` | `sqlite:///./app.db` | no | SQLAlchemy URL (Docker overrides this to the mounted volume path) |
| `LOG_LEVEL` | `INFO` | no | Loguru sink level |
| `CORS_ORIGINS` | `["*"]` | no | Restrict this in production |
| `ANTHROPIC_API_KEY` | - | **yes** | Claude API authentication |
| `X_CLIENT_ID` | - | **yes** | X OAuth2 app client id |
| `X_CLIENT_SECRET` | - | **yes** | X OAuth2 app client secret |
| `X_BEARER_TOKEN` | - | **yes** | X API app-only bearer token |
| `X_ACCESS_TOKEN` | - | **yes** | Initial access token (seeds `oauth_tokens` on first run only) |
| `X_REFRESH_TOKEN` | - | **yes** | Initial refresh token (same, first-run only) |
| `X_REDIRECT_URI` | - | **yes** | Must match the callback URL registered with your X app |

`.env.production.example` additionally documents `DOMAIN_NAME`/
`CERTBOT_EMAIL` - not read by the application (Settings ignores unrecognized
variables), just a convenient single place to record the values used in the
Nginx/Let's Encrypt setup commands.

Dry-run/live posting mode and the emergency stop are **not** environment
variables - they're runtime settings stored in the database, controlled
from `/dashboard/settings`, and take effect on the worker's very next tick
with no restart required.

## Monitoring

`/dashboard/monitoring` (auto-refreshes every 10s) and `GET
/monitoring/status` report seven live health checks (Database, Scheduler,
Reply Worker, Claude API, Twitter API, OAuth, Queue Engine), worker/queue/
system detail, an alert center, and a filterable live log viewer. Every
check is computed live from real state - no health check makes its own new
external API call, so loading the page never burns Claude/X quota. Full
detail: [docs/ARCHITECTURE.md#monitoring-flow](docs/ARCHITECTURE.md#monitoring-flow).

`scripts/healthcheck.sh` checks the same layers (plus the Docker containers
themselves) from the command line - useful for cron/alerting.

## Analytics

`/dashboard/analytics` and `GET /dashboard/analytics/data` aggregate Claude
usage/cost, X API activity, queue throughput, and the reply funnel over a
selectable date range (Today/7 Days/30 Days/Custom), with four charts and
CSV/JSON export. Unlike Monitoring's live snapshot, Analytics is historical
- see [docs/ARCHITECTURE.md#analytics-flow](docs/ARCHITECTURE.md#analytics-flow)
for exactly what's range-scoped versus always-today.

## OAuth login

`TokenManager` handles X token refresh automatically - you should rarely
need to do this manually. If `/auth/status` ever reports
`authenticated: false` (the stored refresh token was revoked or expired):

1. Visit `GET /auth/login` in a browser - it redirects to X's OAuth2
   consent screen.
2. Approve. X redirects back to `GET /auth/callback` (must exactly match
   `X_REDIRECT_URI`), which exchanges the code and persists a fresh token
   pair.
3. `TokenManager` takes over automatic refresh again from there.

Full flow detail: [docs/ARCHITECTURE.md#oauth-flow](docs/ARCHITECTURE.md#oauth-flow).

## Backup & Restore

```bash
./scripts/backup.sh            # SQLite database, logs, TLS certs, config
./scripts/restore.sh           # restores the latest backup (asks to confirm)
```

Backups are timestamped archives under `backups/` (gitignored - a config
archive contains a copy of `.env`, never commit it), pruned automatically
after `BACKUP_RETENTION_DAYS` (default 14). Full procedure, including
disaster recovery and how to verify a backup is actually restorable:
[docs/BACKUP.md](docs/BACKUP.md).

## Health checks

- `GET /health` - liveness probe, used by Docker's own `HEALTHCHECK` and
  Nginx's `depends_on: condition: service_healthy`.
- `GET /monitoring/status` - deep health, every subsystem (see
  [Monitoring](#monitoring) above).
- `scripts/healthcheck.sh` - both of the above, plus Docker container
  state, from the command line. Exits non-zero if anything is unhealthy.

## Troubleshooting

- **Container won't start / `unhealthy` in `docker compose ps`** - check
  `docker compose logs claude-x-bot`; almost always a missing/invalid
  required env var (see [Environment variables](#environment-variables)).
- **Replies posting twice** - you're running more than one instance
  against the same X account. See
  [Production deployment](#production-deployment).
- **`OAuth` shows red on `/dashboard/monitoring`** - the refresh token was
  revoked. See [OAuth login](#oauth-login).
- **Nginx won't start (`cannot load certificate`)** - the Let's Encrypt
  bootstrap step wasn't completed yet. See
  [docs/HTTPS.md](docs/HTTPS.md#initial-certificate-bootstrap).
- **Queue backlog growing / worker not processing** - check the Reply
  Worker card on `/dashboard/monitoring`; it may be paused (emergency stop)
  - resume from `/dashboard/settings`.
- More: [docs/DOCKER.md#troubleshooting](docs/DOCKER.md#troubleshooting) and
  [docs/HTTPS.md#troubleshooting](docs/HTTPS.md#troubleshooting).

## Roadmap

Not commitments - directions that make sense from here, roughly in order of
likely value:

- Multi-account support (currently one X account per deployment)
- Additional LLM providers as alternatives to Claude
- Richer analytics (per-tweet-source breakdowns, longer retention windows)
- Websocket-based live dashboard updates (currently HTMX polling)
- Automated Nginx TLS reload after Certbot renewal (currently a documented
  host cron job, by deliberate choice - see
  [docs/HTTPS.md#renewal](docs/HTTPS.md#renewal))
- A stricter, nonce-based Content-Security-Policy (currently scoped to
  allow the dashboard's CDN assets and inline handlers - see
  [docs/NGINX.md#security-headers](docs/NGINX.md#security-headers))

## License

No license file is currently included in this repository. Until one is
added, the default is **all rights reserved** - this code is not licensed
for reuse, modification, or redistribution by anyone other than the
repository owner. If you intend to open-source this project, add a
`LICENSE` file (e.g. MIT, Apache-2.0) before publishing.
