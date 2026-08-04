# Release Notes: v1.0.0

**Release type:** Release candidate (Sprint 12: release hardening - no new
features, no application logic changes).

## Overview

v1.0.0 is the first release-hardened build of Claude X Bot: a complete,
production-deployable X reply bot with human-in-the-loop approval, a full
admin dashboard, production analytics, live health monitoring, and a
verified Docker + Nginx + HTTPS + Ubuntu VPS deployment path. Every prior
sprint's functionality is included; this release adds documentation,
cleanup, and verification on top - nothing behavioral changed.

## Major features

- **Core reply pipeline** - tweet monitoring, Claude-drafted replies with a
  content safety filter, human approval (approve/reject/edit), and
  automatic posting to X, all durable through a retrying/dead-lettering
  queue engine.
- **Admin dashboard** - server-rendered (Jinja2 + HTMX + Bootstrap 5, no JS
  build step): Replies, Queue, Worker Activity, Logs, Settings.
- **Production Analytics** (`/dashboard/analytics`) - Claude usage/cost, X
  API activity, queue throughput, and the reply funnel over a selectable
  date range, with CSV/JSON export.
- **Production Monitoring** (`/dashboard/monitoring`) - seven live health
  checks, a live worker monitor, an alert center, and a filterable live log
  viewer, auto-refreshing every 10 seconds.
- **Runtime safety controls** - dry-run/live toggle and an emergency stop
  for outgoing posting, both changeable from the dashboard with zero
  restart required.
- **Full production deployment path** - a multi-stage Docker build, an
  Nginx reverse proxy (gzip, static caching, security headers, rate
  limiting), Let's Encrypt HTTPS, systemd boot persistence, and
  deploy/update/backup/restore/healthcheck automation for a real Ubuntu
  24.04 VPS.

See [CHANGELOG.md](../CHANGELOG.md) for the version-by-version history and
[docs/ARCHITECTURE.md](ARCHITECTURE.md) for how it all fits together.

## Breaking changes

None. This is the first tagged release - there is no prior public version
to break compatibility with. Internally, `v0.9.5` replaced the `DRY_RUN`
environment variable with a database-backed runtime setting; anyone running
a pre-`v0.9.5` checkout with `DRY_RUN` set in `.env` should remove it (it's
silently ignored, not read) and use `/dashboard/settings` instead.

## Known limitations

- **Single-instance only** - the tweet monitor, reply worker, and OAuth
  token refresh all run as one in-process scheduler. Running more than one
  instance against the same X account duplicates every scheduled action,
  including posting each approved reply twice. There is no distributed
  lock or multi-instance coordination. See
  [docs/ARCHITECTURE.md#worker-lifecycle](ARCHITECTURE.md#worker-lifecycle).
- **SQLite only** - not a Postgres/MySQL-tested configuration. Fine for this
  application's actual write volume (one X account's worth of tweets/
  replies), but a deliberate scope boundary, not an oversight.
- **One X account per deployment** - no multi-tenancy.
- **No LICENSE file** - the repository currently has no license file, so it
  defaults to all-rights-reserved. Add one (e.g. MIT, Apache-2.0) before
  any public/open-source distribution - see
  [README.md#license](../README.md#license).
- **Content-Security-Policy is intentionally permissive** - `'unsafe-inline'`
  for `script-src`/`style-src`, to avoid breaking the dashboard's existing
  CDN-hosted assets and inline event handlers without a broader front-end
  change. Documented, deliberate, not accidental - see
  [docs/NGINX.md#security-headers](NGINX.md#security-headers).
- **Nginx TLS reload after certificate renewal is a documented manual/cron
  step**, not automated - deliberately, to avoid mounting the Docker socket
  into any container. See [docs/HTTPS.md#renewal](HTTPS.md#renewal).
- **Cost estimates are approximate** - Claude cost figures use list pricing
  as an observability aid, not an authoritative billing number.

## Upgrade instructions

**From any prior sprint's checkout:**

```bash
./scripts/backup.sh          # back up first, always
git pull
./scripts/update.sh          # or scripts/deploy.sh if Nginx/Docker config changed
./scripts/healthcheck.sh     # confirm everything is green
```

`docker/entrypoint.sh` runs `alembic upgrade head` automatically on every
container start - no manual migration step for any prior version's
database.

**If upgrading from before v0.9.5** (i.e. skipping straight to v1.0.0 from
an old checkout): remove `DRY_RUN` from `.env` if present (no longer read;
harmless to leave, but it's dead configuration) and set the mode from
`/dashboard/settings` after upgrading - a fresh deployment always starts in
the safe dry-run mode regardless.

**First-time production deployment:** start at
[docs/VPS_SETUP.md](VPS_SETUP.md), then
[docs/DEPLOYMENT.md](DEPLOYMENT.md), then work through
[docs/PRODUCTION_CHECKLIST.md](PRODUCTION_CHECKLIST.md) before calling it
launched.

## Verification performed for this release

- Full test suite: **634 passed, 0 failed, 0 skipped** (see
  `docs/RELEASE_NOTES_v1.0.0.md`'s companion release-readiness report for
  detail).
- Both `docker/Dockerfile` and `Dockerfile.prod` built successfully and were
  booted end-to-end (migrations, scheduler startup, `/health` returning
  200, Docker's own `HEALTHCHECK` reporting `healthy`) against a disposable
  isolated container - not the Docker application behavior itself, which
  was not modified.
- All three Compose files (`docker-compose.yml`, `docker-compose.prod.yml`,
  `docker-compose.local-nginx.yml`) validated with `docker compose config`.
- A full security review found no committed secrets, correct `.gitignore`/
  `.dockerignore` coverage, non-root containers throughout, and no
  sensitive data exposed via logs or the dashboard.
