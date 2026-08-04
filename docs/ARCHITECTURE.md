# Architecture

How Claude X Bot is put together: the system as a whole, then each major
flow through it. This is the detailed reference; [README.md](../README.md)
is the entry point and links here for depth.

## Contents

- [System diagram](#system-diagram)
- [Request flow](#request-flow)
- [Queue flow](#queue-flow)
- [Reply flow](#reply-flow)
- [Worker lifecycle](#worker-lifecycle)
- [Scheduler lifecycle](#scheduler-lifecycle)
- [OAuth flow](#oauth-flow)
- [Monitoring flow](#monitoring-flow)
- [Analytics flow](#analytics-flow)

---

## System diagram

```
                                   Internet
                                       │
                        ┌──────────────┴──────────────┐
                        │   (production only)          │
                        │   Nginx (80/443)              │
                        │   - TLS termination            │
                        │   - gzip, static caching        │
                        │   - security headers              │
                        └──────────────┬──────────────────┘
                                       │  proxy_pass :8000
                                       ▼
                        ┌─────────────────────────────────────┐
                        │           FastAPI app (Uvicorn)       │
                        │                                        │
                        │  ┌───────────────┐  ┌────────────────┐ │
                        │  │  JSON API      │  │  Dashboard      │ │
                        │  │  /auth/*       │  │  (Jinja2+HTMX)  │ │
                        │  │  /monitor/*    │  │  /dashboard/*   │ │
                        │  │  /reply/*      │  │                 │ │
                        │  │  /approval/*   │  └────────────────┘ │
                        │  │  /queue/*      │                     │
                        │  │  /worker/*     │  ┌────────────────┐ │
                        │  │  /monitoring/* │  │  APScheduler    │ │
                        │  │  /health       │  │  (in-process)   │ │
                        │  └───────┬────────┘  │  - tweet poll   │ │
                        │          │            │  - queue drain  │ │
                        │          │            │  - token refresh│ │
                        │          │            └────────┬───────┘ │
                        │          └───────────┬──────────┘         │
                        │                      ▼                    │
                        │            Services (business logic)      │
                        │  MonitorService, ReplyService,            │
                        │  ApprovalService, QueueService,           │
                        │  ReplyWorkerService, TokenManager,        │
                        │  AnalyticsService, MonitoringService      │
                        └──────┬──────────────────┬──────────────┬──┘
                               │                  │              │
                               ▼                  ▼              ▼
                     ┌──────────────┐   ┌──────────────────┐  ┌─────────────┐
                     │   SQLite     │   │  Anthropic Claude  │  │  X (Twitter) │
                     │  (app.db)    │   │  Messages API       │  │  API v2      │
                     │  reply_queue,│   │  (reply generation)  │  │  (search,    │
                     │  reply_drafts│   └──────────────────────┘  │  post,      │
                     │  worker_*,   │                              │  OAuth2)    │
                     │  oauth_tokens│                              └─────────────┘
                     └──────────────┘
```

One process, one in-process scheduler. There is no message broker, no
separate worker process, no distributed queue - `reply_queue` is a table in
the same SQLite database the API reads and writes, and every background job
runs as an APScheduler tick inside the same Uvicorn process serving HTTP
requests. This is deliberate and load-bearing: see
[Worker lifecycle](#worker-lifecycle) for why running a second instance
against the same X account is unsafe.

## Request flow

A single incoming HTTP request, start to finish:

```
Client
  │
  ▼
[Nginx, prod only] ── TLS termination, adds X-Forwarded-* headers ──┐
  │                                                                  │
  ▼                                                                  │
Uvicorn ──► FastAPI routing (app/api/router.py) ──► one of:  ◄───────┘
  │
  ├─ JSON API router (e.g. app/api/queue.py)
  │     └─► Pydantic request validation
  │           └─► Service layer (app/services/*.py) - all business logic lives here
  │                 └─► SQLAlchemy session (app/db/database.py) ──► SQLite
  │           └─► Pydantic response schema (app/schemas/*.py) ──► JSON
  │
  └─ Dashboard router (app/api/dashboard.py)
        └─► same service layer as above
              └─► Jinja2 template (app/templates/*.html) ──► HTML
                    (HTMX-polled fragments re-render the same templates
                     server-side; there is no client-side framework)
```

Routers never touch the database directly - they depend on a service class
(constructor-injected via FastAPI's `Depends`), and services never render
HTML or build a JSON response themselves. This separation is why the
Dashboard and the JSON API can both drive the same underlying data (e.g.
`ApprovalService`) without duplicating logic.

## Queue flow

Nothing is processed inline. Every tweet, draft, and outgoing reply moves
through the `reply_queue` table, owned entirely by `QueueService`
(`app/services/queue_service.py`):

```
Tweet ingested (MonitorService)
        │
        ▼
 ┌────────────┐   IncomingWorker: generate a Claude draft
 │  incoming  │──────────────────────────────────────────┐
 └────────────┘                                            │
                                                             ▼
                                                    ┌──────────────┐
                                                    │   approval    │◄── human review
                                                    └──────┬───────┘     (/approval/* or
                                                           │             the dashboard)
                                            ApprovalService.approve_reply()
                                                           ▼
                                                    ┌──────────────┐
                                                    │   outgoing    │
                                                    └──────┬───────┘
                                                           │  ReplyWorkerService: post to X
                                                           ▼
                                                        posted
```

Every lane shares the same item lifecycle: `pending → processing →
completed`, or `failed` after exhausting retries (dead-lettered, visible at
`GET /queue/failed`, redrivable with `POST /queue/retry/{id}` or in bulk via
`POST /worker/retry-failed`).

- **Claiming**: `dequeue()` claims a batch inside a transaction; on any
  dialect other than SQLite it uses `SELECT ... FOR UPDATE SKIP LOCKED` so
  multiple workers could safely drain the same lane without double-processing
  a row (moot today - SQLite plus a single process - but the queue engine
  doesn't assume that stays true forever).
- **Retries**: exponential backoff (30s, 60s, 120s, ... capped at 15
  minutes) up to `max_attempts` (default 3), or the failure's own minimum
  delay if longer (e.g. an X rate limit's `Retry-After`).
- **Stale-item recovery**: `recover_stale_processing()` runs at the start of
  every queue-processing tick and resets anything stuck in `processing` for
  more than 5 minutes back to `pending` - a safety net for a process that
  died mid-item.
- **Approval lane has no automated worker** - it's the human-in-the-loop
  step by design; only a person (via `/approval/*` or the dashboard) moves
  an item out of it.

## Reply flow

From a tweet appearing to a reply being posted:

1. **Ingest** - `MonitorService` polls X's recent-search endpoint on a
   schedule, dedupes by `tweet_id`, and enqueues each new tweet onto
   `incoming`.
2. **Generate** - `IncomingWorker` claims from `incoming`, calls
   `ReplyService.generate_reply()`, which calls `ClaudeService` (the
   Anthropic Messages API directly over HTTPX, no SDK), then runs the result
   through `safety_filter.py` (rejects hate/violence/adult-content
   phrasing). Every attempt - safe or rejected - is persisted to
   `reply_drafts` for audit visibility; a safe draft is enqueued onto
   `approval`, a rejected one is not.
3. **Approve** - a human reviews the draft (`/approval/*` API or the
   Replies dashboard page: preview, approve, reject with a reason, or edit
   the text - up to 280 characters). Approving enqueues onto `outgoing`
   carrying the draft's *current* text, so an edit-then-approve queues the
   edited version.
4. **Post** - `ReplyWorkerService` claims the oldest `outgoing` item and
   calls `TwitterService.post_reply()`. On success the draft is marked
   `posted` with the new tweet's id and X's response persisted; on failure
   it follows the queue's normal retry/dead-letter path (see
   [Worker lifecycle](#worker-lifecycle) for the rate-limit-aware variant).

Dry-run mode (toggle at `/dashboard/settings`, persisted in the
`worker_config` table) stops at step 4's actual API call - it logs what
would have been posted and marks the item `completed` without calling X, so
the rest of the pipeline can be exercised safely.

## Worker lifecycle

`ReplyWorkerService` (`app/services/reply_worker_service.py`) is the only
thing that posts to X. Once per scheduler tick (every 15 seconds):

```
tick start
   │
   ▼
read WorkerConfig fresh from the DB (dry_run? paused?)  ── never cached,
   │                                                        so a dashboard
   ▼                                                        toggle takes
paused? ──yes──► skip this tick, return                     effect on the
   │no                                                       very next tick
   ▼
claim one oldest-pending "outgoing" item
   │
   ▼
no item? ──yes──► nothing to do, return
   │no
   ▼
dry_run? ──yes──► log + mark completed, done
   │no
   ▼
call TwitterService.post_reply()
   │
   ├─ success ──► mark draft posted, mark queue item completed
   │
   ├─ TwitterRateLimitError (429) ──► fail() with the API's own
   │                                   Retry-After as the *minimum* wait
   │
   └─ any other exception (including ones TwitterService doesn't wrap,
      e.g. an X token that can no longer be refreshed) ──► fail()
```

**Crash safety is the load-bearing invariant here**: every exception path
funnels through `fail()`, so a claimed item is guaranteed to end the tick
either `completed` or `failed`/retrying - never stranded in `processing`.
This was a real bug in an early version (an unwrapped exception could
escape and leave an item claimed forever) and is now covered by a dedicated
regression test.

**Why only one instance, ever**: this worker, the tweet monitor, and the
OAuth token refresh job all run as APScheduler jobs inside the same process.
There's no distributed lock between instances. Running two copies of this
application against the same X account - two `docker compose` stacks, two
Uvicorn workers, a naive horizontal scale-out - means two schedulers
independently claiming and posting, which duplicates every reply. This is
the single most important operational constraint in the whole system and is
called out in `docker/Dockerfile`'s header comment, `docs/DEPLOYMENT.md`,
and `docs/RELEASE.md`.

## Scheduler lifecycle

One `APScheduler` `BackgroundScheduler` (`app/scheduler/scheduler.py`),
started in FastAPI's lifespan handler and shut down on process exit. Three
jobs, registered once at startup:

| Job | Interval | Does |
|---|---|---|
| `poll_monitored_tweets` | 60s | Runs `MonitorService`'s poll cycle (only while monitoring is enabled) |
| `process_reply_queues` | 15s | Drains a batch of `incoming`, then one `outgoing` item via `ReplyWorkerService` |
| `refresh_x_token_if_expiring` | 30 min | Proactively refreshes the X OAuth token if it expires within 15 minutes |

All three are independent - pausing the reply worker (emergency stop, see
[docs/DOCKER.md](DOCKER.md)) does not pause tweet collection or token
refresh; they're separate jobs, not separate settings on one job. The
scheduler itself has no concept of "paused" - `WorkerConfig.paused` is read
and acted on *inside* `process_reply_queues`, not enforced by disabling the
job.

## OAuth flow

`TokenManager` (`app/services/token_manager.py`) is the single source of
truth for the X OAuth2 access token - nothing else calls X directly.

**Bootstrap** (first run only): `X_ACCESS_TOKEN`/`X_REFRESH_TOKEN` from
`.env` seed the `oauth_tokens` table. From then on the database row is
authoritative and `.env`'s values are never read again.

**Steady state**:

```
any X API call
   │
   ▼
TokenManager.get_valid_access_token()
   │
   ├─ token still valid (with leeway) ──► return it, no network call
   │
   └─ expired ──► POST to X's token endpoint with the refresh_token
                     │
                     ├─ success ──► persist new access/refresh token + expiry, return it
                     │
                     └─ rejected/unreachable ──► AuthenticationRequiredException
                                                    (surfaces as 401 at the API layer)
```

A scheduler job proactively refreshes at the 15-minutes-to-expiry mark
(above), so a live request rarely hits an actually-expired token in the
first place; `TwitterService` also retries once after a forced refresh on
any `401`/`403` as a second line of defense. Token values are never logged
- only provider name and expiry timestamps.

**Re-authenticating** (if the refresh token itself is ever revoked):
`GET /auth/login` redirects to X's OAuth2 consent screen (Authorization
Code + PKCE); the callback (`GET /auth/callback`, matching `X_REDIRECT_URI`)
exchanges the code and persists a fresh token pair, and `TokenManager`
takes over again from there. `GET /auth/status` reports current state.

## Monitoring flow

`MonitoringService` (`app/services/monitoring_service.py`) is entirely
read-only observability, computed live on every request - nothing here is
persisted or scheduled:

```
GET /monitoring/status
   │
   ▼
seven live health checks, in parallel intent (sequential in code):
   Database (a real `SELECT 1`)         Twitter API (telemetry from the
   Scheduler (`scheduler.running`)       last real X API call/error)
   Reply Worker (staleness of the        OAuth (TokenManager.get_token_status(),
     last scheduler tick + pause state)    which may itself refresh the token)
   Claude API (telemetry from the        Queue Engine (live backlog size
     last real Claude call/error)          from QueueService.stats())
   │
   ▼
overall = the worst of the seven (healthy < warning < offline)
   │
   ▼
+ worker/API/queue/system detail sections, + derived alerts
  (queue backlog, worker stopped, rate limit low, etc.)
```

No health check makes a *new* external API call on your behalf - Claude and
Twitter health are inferred from telemetry already recorded by the last
real call each service made (a small in-process "last request/error"
struct each of `ClaudeService`/`TwitterService` updates on every call),
specifically so that loading the Monitoring page or hitting the endpoint
doesn't itself burn API quota. The dashboard page and
`scripts/healthcheck.sh` both read this same endpoint.

## Analytics flow

`AnalyticsService` (`app/services/analytics_service.py`) aggregates
historical data over a selected date range - contrast with Monitoring's
always-live snapshot:

```
GET /dashboard/analytics/data?range=7d
   │
   ▼
resolve_date_window() ──► (start, end) in UTC
   │                        "today" / "7d" / "30d" / "custom" (?start=&end=)
   ▼
five independent aggregations over that window, each a read-only query
against reply_drafts / reply_queue / worker_events (no caching, no
pre-computed rollup table - small dataset, computed fresh each time):
   Overview (always today, regardless of the selected range - "how's
     today going" vs. "how did this range go")
   Claude usage (tokens, cost, latency, average reply length)
   X API activity (posts created, rate-limit snapshot)
   Queue health (live pending/processing/completed/failed + historical
     retry count and average wait time)
   Charts (hourly reply distribution, daily posts, queue throughput,
     token usage - one data point per day in range, or per hour of day)
```

Export (`GET /dashboard/analytics/export?format=csv|json`) reuses the exact
same aggregation - the export is never a separately-maintained code path
that could drift from what the dashboard displays.
