# Changelog

All notable changes to this project are documented here, newest first.
Format loosely follows [Keep a Changelog](https://keepachangelog.com/);
versioning follows [Semantic Versioning](https://semver.org/).

## [Unreleased] - v1.0.0 - Release Candidate

**Sprint 12: v1.0.0 Release Candidate.** Release hardening - no new
features, no application logic changes. Repository cleanup (removed stray
files left by earlier local testing, obsolete `.gitkeep` placeholders);
professional `README.md` rewrite; new `docs/ARCHITECTURE.md` (system
diagram, request/queue/reply flow, worker/scheduler lifecycle, OAuth,
monitoring, and analytics flow reference); this `CHANGELOG.md`; a full
security review (see `docs/RELEASE_NOTES_v1.0.0.md`); a full regression run
of the test suite; and a Docker/Nginx/compose configuration verification
pass. See `docs/RELEASE_NOTES_v1.0.0.md` for the full release readiness
report.

---

## [0.11.2] - Sprint 11C: VPS Deployment & Production Launch

Deployment automation for a real Ubuntu VPS - infrastructure only, no
application code changed.

**Added**
- `docs/VPS_SETUP.md` - Ubuntu 24.04 prep: required packages, Docker +
  Compose install, UFW firewall (only 22/80/443, app port stays
  loopback-only), non-root deploy user, SSH hardening, UTC timezone,
  `unattended-upgrades`, daemon-level Docker log rotation.
- `scripts/deploy.sh`, `update.sh`, `backup.sh`, `restore.sh`,
  `healthcheck.sh` (plus a shared `scripts/lib.sh`) - pull/validate/deploy,
  a backup-first minimal-downtime update with automatic rollback on a
  failed health check, SQLite/logs/certs/config backup with retention
  pruning, restore-from-latest-backup, and a multi-layer health check
  (Docker, Nginx, FastAPI, OAuth, Monitoring, Scheduler).
- `systemd/claude-x-bot.service` - boots the Compose stack automatically
  after a VPS reboot.
- `logrotate/claude-x-bot-nginx` - rotates Nginx's file-based logs (not
  covered by `docker logs`' own rotation).
- `docs/PRODUCTION_CHECKLIST.md`, `docs/RELEASE.md` - launch checklist and
  the upgrade/rollback/version-tagging process.

**Fixed**
- `healthcheck.sh`'s Scheduler check now reports as its own section
  (previously silently bundled into the Monitoring section).
- `backups/` added to `.gitignore` - the config backup archive contains a
  copy of `.env` with live credentials.

---

## [0.11.1] - Sprint 11B: Nginx + HTTPS Production Deployment

**Added**
- `docker-compose.prod.yml`, `Dockerfile.prod` - the app behind Nginx.
- `nginx/nginx.conf`, `nginx/conf.d/claude-x-bot.conf` - reverse proxy,
  gzip, direct static-file serving with long-lived caching, rate limiting,
  security headers (HSTS, X-Frame-Options, X-Content-Type-Options,
  Referrer-Policy, Permissions-Policy, a CDN-scoped Content-Security-Policy).
- Let's Encrypt via a `certbot` sidecar service; HTTP→HTTPS redirect;
  `docs/HTTPS.md` covering the certificate bootstrap (nginx can't start
  referencing a certificate that doesn't exist yet) and renewal.
- `docs/NGINX.md`, `docs/BACKUP.md`, `docs/DEPLOYMENT.md`.
- `nginx/local/claude-x-bot.local.conf` + `docker-compose.local-nginx.yml`
  - a local-development path that exercises the same Nginx behavior over
    plain HTTP, with no certificate required.

**Fixed**
- A real Nginx `add_header` inheritance bug: the `/static/` location set
  its own `Cache-Control` header, which (per Nginx's inheritance rule)
  silently dropped every server-level security header for static
  responses. Fixed by repeating them explicitly; locked in with a
  regression test.

---

## [0.11.0] - Sprint 11A: Docker Production Packaging

**Added**
- Multi-stage production `Dockerfile` (Python 3.13-slim, non-root user, no
  `--reload`, single process by design), `docker-compose.yml` (persistent
  SQLite/logs volumes, `restart: unless-stopped`, `/health`-based
  healthcheck), `.dockerignore`, `.env.production.example`.
- `startup.sh`/`startup.bat`, `docs/DOCKER.md` (install, build, run,
  update, backup, restore, logs, troubleshooting).
- `docker/entrypoint.sh` runs `alembic upgrade head` automatically on every
  container start.

---

## [0.10.1] - Sprint 10B: Production Monitoring Dashboard

**Added**
- `/dashboard/monitoring` and `GET /monitoring/status` /`/alerts`/`/logs` -
  seven live health checks (Database, Scheduler, Reply Worker, Claude API,
  Twitter API, OAuth, Queue Engine), a live worker monitor panel, an alert
  center, and a filterable live log viewer, auto-refreshing every 10s.
- Lightweight in-process telemetry ("last request/error") added to
  `ClaudeService` and `TwitterService` so health checks never need to make
  a new external API call of their own.
- An "Overall Health" card on the main dashboard linking to the Monitoring
  page.

---

## [0.10.0] - Sprint 10A: Production Analytics Dashboard

**Added**
- `/dashboard/analytics` and `GET /dashboard/analytics/data` - Claude
  usage/cost, X API activity, queue throughput, and the reply funnel, over
  a selectable date range (Today/7 Days/30 Days/Custom), with four charts
  and CSV/JSON export.
- `latency_ms` tracking on `ReplyDraft` (new column/migration) and an X API
  rate-limit snapshot in `TwitterService`, both feeding the new analytics.

---

## [0.9.5] - Sprint 9.5: Production Safety Controls

**Added**
- Runtime dry-run/live toggle for the reply worker, persisted in the
  database (`worker_config` table) - replaces a static environment
  variable, and takes effect on the very next worker tick with no restart.
- Emergency stop / resume for outgoing posting only (the scheduler, tweet
  monitor, and draft generation keep running while paused).
- Bulk "retry failed" for dead-lettered queue items, preserving attempt
  counters.
- `/dashboard/worker` - the last 100 reply-worker events (claims, posts,
  retries, dead-letters, mode changes, start/stop), and a site-wide
  SAFE MODE / LIVE MODE banner.

---

## [0.4.0] - Sprint 9: X Reply Worker

**Added**
- `ReplyWorkerService` - posts approved replies to X automatically,
  reusing the queue engine and `TwitterService`; retry with exponential
  backoff, rate-limit-aware backoff, `GET /worker/status`.

**Fixed** (post-release hardening, same version)
- A claimed queue item could be left stranded in `processing` if
  `TwitterService` raised an exception it didn't wrap as
  `TwitterServiceError` (e.g. an unrefreshable OAuth token) - every
  exception path now funnels through the queue's `fail()`.
- `GET /worker/status` always reported `processed=0 failed=0 retries=0`
  even after successful processing - the in-process stats counters weren't
  being incremented on the actual success/fail paths; fixed and covered by
  a live end-to-end verification.
- Added stale-`processing`-item recovery (>5 minutes) as a second line of
  defense against a process dying mid-item.

---

## [0.3.0] - Sprint 8: Human Approval Workflow

**Added**
- `ApprovalService` - `pending → approved | rejected → posted` for every
  reply draft; approve/reject (with a required reason)/edit (280-char
  limit) via `/approval/*` and the dashboard's Replies page (search,
  status filter, preview modal, approval history).

---

## [0.2.0] - Sprint 7B: Admin Dashboard UI

**Added**
- The first server-rendered admin dashboard - Jinja2 + HTMX + Bootstrap 5,
  no client-side framework or build step. Status/statistics cards, a
  pending-replies table, the Queue and Logs pages, dark mode, and a
  responsive mobile layout.

---

## [0.1.0] - Phase 5: Claude AI Reply Engine

**Added**
- Initial foundation: FastAPI app skeleton, SQLAlchemy models, the tweet
  monitoring engine (`MonitorService`, X API v2 recent search), the reply
  queue engine (`QueueService`), and the Claude reply-generation engine
  (`ClaudeService`, `PromptBuilder`, content safety filter). The starting
  point every later sprint built on.
