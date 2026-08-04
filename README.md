# Claude X Bot

Production-ready FastAPI service for Claude X Bot.

## Tech stack

- Python 3.12
- FastAPI + Uvicorn
- SQLAlchemy 2.0 + Alembic
- Pydantic Settings
- Loguru
- HTTPX
- Tweepy
- APScheduler
- Anthropic Claude API (via HTTPX, no SDK)
- Jinja2 + HTMX + Bootstrap 5 (admin dashboard — server-rendered, no React/Vue)

## Project structure

```
app/
    api/         # Route handlers / API routers
    core/        # Configuration, logging, cross-cutting concerns
    db/          # Database engine, session, declarative base
    models/      # SQLAlchemy ORM models
    schemas/     # Pydantic request/response schemas
    services/    # Business logic
    workers/     # Background task workers
    scheduler/   # Scheduled/periodic jobs
    prompts/     # LLM prompt templates
    utils/       # Shared helper utilities
    main.py      # FastAPI application entrypoint

tests/           # Test suite
docker/          # Container build files
scripts/         # Operational / dev scripts
logs/            # Application log output (gitignored)
alembic/         # Database migrations
```

## Getting started

### 1. Create a virtual environment

```bash
python3.12 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
```

### 2. Install dependencies

```bash
pip install -r requirements.txt
```

### 3. Configure environment variables

```bash
cp .env.example .env
```

Edit `.env` to match your local setup. `ANTHROPIC_API_KEY` and the `X_*` (X/Twitter API)
credentials are required — the app will fail to start without them.

### 4. Run database migrations

```bash
alembic upgrade head
```

### 5. Run the development server

```bash
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

The API will be available at `http://localhost:8000`.

## API endpoints

| Method | Path      | Description                     |
|--------|-----------|----------------------------------|
| GET    | `/`       | Service identification           |
| GET    | `/health` | Health check for uptime probes   |
| GET    | `/config` | Non-sensitive runtime configuration |
| GET    | `/twitter/me` | Authenticated X user (id, username, name) |
| GET    | `/auth/login` | Redirects to X's OAuth2 consent screen |
| GET    | `/auth/callback` | X's OAuth2 redirect target; exchanges the code and persists the token |
| GET    | `/auth/status` | X OAuth2 authentication state |
| POST   | `/monitor/start` | Enable tweet monitoring |
| POST   | `/monitor/stop` | Disable tweet monitoring |
| POST   | `/monitor/poll` | Run one polling cycle immediately, regardless of running state |
| GET    | `/monitor/status` | Monitor running state and cumulative stats |
| GET    | `/monitor/tweets` | Most recently ingested tweets |
| GET    | `/monitor/debug` | Run one raw search request and return the exact request/response |
| POST   | `/reply/generate` | Generate a Claude reply for a tweet |
| GET    | `/reply/drafts` | Most recently generated reply drafts |
| GET    | `/claude/debug` | Run one raw, non-retrying Claude request and return the exact request/response |
| GET    | `/approval/pending` | Reply drafts awaiting human review |
| GET    | `/approval/{id}` | A single reply draft |
| POST   | `/approval/{id}/approve` | Approve a pending draft and queue it for posting |
| POST   | `/approval/{id}/reject` | Reject a pending draft |
| POST   | `/approval/{id}/edit` | Edit a pending draft's reply text |
| GET    | `/queue` | Queue items, newest first (`?queue_type=`, `?status=`, `?limit=`) |
| GET    | `/queue/stats` | Item counts by status, across all queue types |
| GET    | `/queue/failed` | Dead-lettered items (the DLQ) |
| POST   | `/queue/retry/{id}` | Manually redrive a dead-lettered item back to pending |
| DELETE | `/queue/{id}` | Permanently remove a queue item |
| GET    | `/worker/status` | Reply worker running state and processed/failed/retry counts |
| GET    | `/dashboard` | Admin dashboard: status cards + pending replies |
| GET    | `/dashboard/queue` | Reply Queue page |
| GET    | `/dashboard/logs` | Logs page |
| GET    | `/dashboard/settings` | Settings page |

Interactive API docs are available at `/docs` (Swagger UI) and `/redoc`.

## Database

On startup the app verifies database connectivity and creates any missing
tables via `Base.metadata.create_all` (see `app/db/database.py`). Schema
changes should still go through Alembic migrations so history stays intact.

Models: `Tweet` (`app/models/tweet.py`) tracks ingested tweets and their
reply-processing status; `Reply` (`app/models/reply.py`) tracks Claude-drafted
replies pending approval and posting; `OAuthToken` (`app/models/oauth_token.py`)
stores the current OAuth2 credentials per provider (one row per `provider`);
`ReplyQueueItem` (`app/models/reply_queue.py`, table `reply_queue`) is the
queue engine's own state — see [Reply queue engine](#reply-queue-engine) below.

Create a new migration after changing models in `app/models/`:

```bash
alembic revision --autogenerate -m "describe your change"
alembic upgrade head
```

## X OAuth2 token management

`TokenManager` (`app/services/token_manager.py`) is the source of truth for the
X OAuth2 access token. On first run, the app seeds `oauth_tokens` from the
`X_ACCESS_TOKEN`/`X_REFRESH_TOKEN` values in `.env`; from then on, the
database record is authoritative and `.env` is no longer consulted.

- `TwitterService` never uses a cached token — every call asks `TokenManager`
  for a currently valid one, refreshing automatically if it has expired.
- On a `401`/`403` from the X API, the request is retried once after forcing
  a token refresh.
- A background job (APScheduler, `app/scheduler/`) checks token expiry every
  30 minutes and proactively refreshes if less than 15 minutes remain, so
  requests rarely hit an expired token in the first place.
- If the refresh token is invalid, revoked, or the token endpoint is
  unreachable after one retry, `TokenManager` raises
  `AuthenticationRequiredException`, which the API layer surfaces as `401`.
- Token values are never logged — only provider name and expiry timestamps.

Check current status with `GET /auth/status`.

### (Re-)authenticating

If the stored refresh token is ever invalid or revoked (`/auth/status` reports
`authenticated: false` even after an attempted refresh), visit `GET /auth/login`
in a browser. It redirects to X's OAuth2 consent screen (Authorization Code +
PKCE); after you approve, X redirects back to `GET /auth/callback`
(`X_REDIRECT_URI` in `.env`, which must exactly match the callback URL
registered for this app in the X Developer Portal), which exchanges the code
and persists a fresh `access_token`/`refresh_token` pair to `oauth_tokens`.
From then on, `TokenManager` takes over automatic refresh again.

## Tweet monitoring engine

`MonitorService` (`app/services/monitor_service.py`) polls the X API v2 recent
search endpoint (`GET /2/tweets/search/recent`) for a configurable set of
rules, and stores newly seen tweets. It does **not** reply — that's a
separate, not-yet-built stage.

Rule types (`app/services/monitor_service.py::DEFAULT_RULES`):

- **Accounts** — `from:FabrizioRomano`, `from:ChelseaFC`, `from:UEFA`
- **Keywords** — `Mudryk`, `Chelsea`, `Transfer`
- **Hashtags** — `#Chelsea`, `#UEFA`, `#EURO2028`

All rules for a poll are combined into one `OR` query (split into multiple
requests only if the combined query would exceed X's length limit), and
`-is:retweet` is applied to cut pure-retweet noise. Each chunk tracks its own
`since_id` so subsequent polls only fetch tweets newer than the last one seen.

- Auth always goes through `TokenManager.get_valid_access_token()` — the
  monitor never holds its own token. On `401`/`403` it forces one refresh and
  retries.
- Failed requests (`429`, `5xx`, network errors) retry with exponential
  backoff (`1s, 2s, 4s`, capped at 30s); `429` also respects the `Retry-After`
  / rate-limit-reset headers. Non-retryable `4xx` responses fail immediately.
- Every poll cycle, its latency, duplicate count, and rate-limit headers
  (`x-rate-limit-remaining`/`-limit`/`-reset`) are logged.
- Tweets are deduplicated by `tweet_id` (unique constraint on `tweets`) before
  insert — matches within the same batch are also caught.

A background job (`app/scheduler/jobs.py::poll_monitored_tweets`) runs every
60 seconds and polls only while monitoring is enabled via `POST
/monitor/start`; `POST /monitor/stop` disables it again. `GET /monitor/status`
reports `running`, `last_poll`, and cumulative `tweets_collected` /
`duplicates_skipped`. `GET /monitor/tweets` lists the most recently ingested
tweets (`?limit=`, default 50, max 200).

`last_poll` is recorded the moment a cycle *starts*, not only when it finishes
cleanly — so `/monitor/status` can tell "never polled" apart from "polling
but failing every time" (e.g. an expired/revoked token). `POST /monitor/poll`
runs one cycle immediately regardless of the start/stop state and reports
`{"success", "tweets_found", "tweets_saved"}` for that single cycle —
useful for on-demand checks or debugging without waiting for the next
scheduled tick.

`GET /monitor/debug` runs a single, non-retrying, non-persisting search
request and returns the exact request/response: `endpoint`, `query`,
`http_status`, the full `response_body`, whether an Authorization header was
attached, the `x-rate-limit-*` headers, and `error_body` on failure. Use it
to see precisely what X sent back (e.g. a `402 credits-depleted` from an
exhausted API plan looks identical to "no results" unless you inspect the
actual response).

## Claude AI reply engine

`ClaudeService` (`app/services/claude_service.py`) calls the Anthropic
Messages API directly over HTTPX (no SDK dependency) using
`ANTHROPIC_API_KEY`. `PromptBuilder` builds the fixed system prompt (official
social media manager persona, 260-character max, friendly/professional tone,
no politics/offensive language/spam/unnecessary hashtags, never hallucinate)
plus a per-tweet user prompt from tweet text, author, language, and optional
conversation context.

- Claude replies are truncated to 260 characters at a word boundary as a
  code-level backstop, since the prompt instruction alone isn't guaranteed.
- Requests retry once on a network error, `429`, or `5xx`; other failures
  (e.g. `400`, `401`) fail immediately since retrying won't help.
- Every request logs prompt length, latency, token usage, and an estimated
  cost (list-price approximation, not a billing figure).

`ReplyService` (`app/services/reply_service.py`) orchestrates generation: it
calls Claude, runs the reply through a content safety filter
(`app/services/safety_filter.py`) that rejects hate/violence/adult-content
phrasing, and persists **every** attempt — safe or rejected — to the
`reply_drafts` table (`prompt`, `reply`, `model`, token counts, cost
estimate, `status`). A rejected reply raises `UnsafeReplyError`, which
`POST /reply/generate` surfaces as `422`; a Claude API failure surfaces as
`502`. `GET /reply/drafts` lists the most recent drafts (`?limit=`, default
50, max 200), including rejected ones, for audit visibility.

`GET /claude/debug` runs a single, non-retrying request against a fixed
sample tweet and returns `{"endpoint", "model", "status", "response"}`. It
also logs the full request (masked `x-api-key`, headers, request JSON) and
response for troubleshooting — e.g. a `400` with `"credit balance too low"`
means the Anthropic account needs credits, not a code fix.

## Human approval workflow

Every reply draft moves through `pending → approved | rejected → posted`.
An `approved` draft lands in the legacy `post_queue` table *and* gets an
`outgoing` entry in the queue engine (see below) — the outgoing worker is
what actually posts it to X and flips it to `posted`.

`ApprovalService` (`app/services/approval_service.py`) enforces that
`approve_reply`/`reject_reply`/`edit_reply` only apply to `pending` drafts —
attempting any of them on an already-approved/rejected draft raises
`InvalidApprovalStateError` (`409` at the API layer); an unknown draft id
raises `DraftNotFoundError` (`404`); an edit longer than 280 characters (X's
reply limit) raises `ReplyTooLongError` (`422`).

- `GET /approval/pending` — drafts awaiting review, newest first.
- `GET /approval/{id}` — a single draft.
- `POST /approval/{id}/approve` — optional body `{"approved_by": "..."}`
  (defaults to `"unknown"` if omitted — there's no auth/identity system yet
  to derive this from automatically). Sets `approved_by`/`approved_at` and
  inserts a `post_queue` row carrying the draft's *current* reply text (so
  an edit-then-approve queues the edited version, not the original).
- `POST /approval/{id}/reject` — body `{"reason": "..."}` (required).
  Sets status to `rejected` and persists `rejection_reason`; nothing is
  queued.
- `POST /approval/{id}/edit` — body `{"reply": "...", "edited_by": "..."}`
  (`edited_by` optional, defaults to `"unknown"`). Updates the reply text and
  sets `edited`/`edited_by`/`edited_at`. Only allowed while `pending`, and
  only up to 280 characters.

`ApprovalService.list_drafts(status=, search=)` backs the dashboard's
Replies page: an optional status filter plus a case-insensitive search
against the reply text or the original tweet text (embedded in the stored
prompt).

Approve, reject, edit, and queue events are all logged.

### Replies dashboard (`/dashboard/replies`)

Search box and status filter (all/pending/approved/rejected/posted) drive
the same table used for the 15s HTMX auto-refresh, so a search or filter
survives each poll. Each row has a **Preview** button (read-only modal:
full reply, model, token usage, estimated cost, and — depending on
status — who approved/edited it and when, or why it was rejected).
Pending rows additionally get **Approve**, **Edit**, and **Reject**
buttons; the edit modal enforces the 280-character limit with a live
counter, and reject opens a modal requiring a reason before submitting.

## Reply queue engine

All tweet processing goes through the `reply_queue` table — nothing is
processed inline. `QueueService` (`app/services/queue_service.py`) is the
single entry point: producers call `enqueue()`, workers call `dequeue()` to
atomically claim a batch of due items from one lane, then report the outcome
per item via `complete()` or `fail()`.

**Lanes** (`QueueType`): `incoming` → `approval` → `outgoing`, plus `failed`
for dead-lettered items. **Item status** (`QueueStatus`): `pending` →
`processing` → `completed`, or `failed`.

```
Tweet ingested (monitor)  ──►  incoming queue
                                    │  IncomingWorker: generate Claude draft
                                    ▼
                              approval queue          (human review via
                                    │                   /approval/* or the
                                    │  ApprovalService    dashboard)
                                    ▼
                              outgoing queue
                                    │  ReplyWorkerService: post to X
                                    ▼
                                 posted
```

- **Producers**: `MonitorController._ingest` enqueues every newly seen tweet
  onto `incoming`. `IncomingWorker` enqueues each generated draft onto
  `approval`. `ApprovalService.approve_reply()` enqueues the approved draft
  onto `outgoing` (and marks its `approval` entry completed; `reject_reply()`
  does the same without an `outgoing` entry).
- **Workers**: `app/workers/incoming_worker.py::process_incoming_queue()`
  claims a batch of `incoming` items, generates a Claude reply via
  `ReplyService`, and either enqueues onto `approval` (success) or completes
  the item without one (blocked by the safety filter — a final outcome, not
  a retryable failure). The `outgoing` lane is drained by `ReplyWorkerService`
  (see [X reply worker](#x-reply-worker) below) instead of a `workers/` module,
  since it needed richer stats tracking than a plain function.
- **Retries**: a failed item retries with exponential backoff
  (30s, 60s, 120s, ... capped at 15 minutes) up to `max_attempts` (default
  3), or longer if the failure carries its own minimum delay (e.g. an X API
  rate limit's `Retry-After`). Once exhausted, it's dead-lettered
  (`status=failed`) instead of being rescheduled — visible at
  `GET /queue/failed` and redrivable with `POST /queue/retry/{id}` (resets
  `attempts` to 0 and reschedules immediately).
- **Concurrency**: `dequeue()` claims rows inside a transaction; on any
  dialect other than SQLite it uses `SELECT ... FOR UPDATE SKIP LOCKED` so
  multiple worker processes can safely drain the same lane without
  double-processing a row.
- A scheduled job (`app/scheduler/jobs.py::process_reply_queues`) runs every
  15 seconds: a batch of the incoming lane, then one single item from the
  outgoing lane (the approval lane has no automated worker — it's the
  human-in-the-loop step).
- Every enqueue, claim, completion, retry, and dead-letter is logged with
  latency and attempt count.

`GET /queue` lists items newest-first (`?queue_type=`, `?status=`, `?limit=`,
default 100, max 500). `GET /queue/stats` returns
`{"pending", "processing", "completed", "failed"}` counts across all lanes.
`GET /queue/failed` lists only dead-lettered items. `POST /queue/retry/{id}`
returns `404` for an unknown id or `409` if the item isn't currently failed.
`DELETE /queue/{id}` permanently removes an item regardless of status.

## X reply worker

`ReplyWorkerService` (`app/services/reply_worker_service.py`) is what actually
posts approved replies to X. It reuses `QueueService` (to claim/complete/fail
the `outgoing` lane) and `TwitterService` (to make the authenticated X API
call) rather than re-implementing either — this is the only place they're
orchestrated together for posting.

- Every 15 seconds (the same `process_reply_queues` scheduler tick described
  above), it claims and posts exactly **one** oldest-pending `outgoing` item —
  deliberately one at a time rather than a batch, to stay gentle on X's rate
  limits.
- On success: the `ReplyDraft` is set to `posted`, with `posted_at`,
  `tweet_reply_id` (the id of the newly created reply tweet), and
  `x_response` (the relevant bits of X's response, as JSON) all persisted;
  the queue item is marked `completed`.
- On failure: a normal `TwitterServiceError` retries with the queue's usual
  exponential backoff. A `TwitterRateLimitError` (X returned 429) instead
  enforces at least the API's own `Retry-After`/`x-rate-limit-reset` as the
  minimum wait (`QueueService.fail(..., min_delay_seconds=...)`), so a rate
  limit is actually respected rather than retried too soon. Either way, once
  `max_attempts` is exhausted the item is dead-lettered exactly like any other
  queue failure.
- **Crash safety**: once an item is claimed, every exception path — including
  ones `TwitterService` doesn't wrap as `TwitterServiceError`, like an X OAuth
  token that can no longer be refreshed — funnels through `fail()`. A claimed
  item is guaranteed to end the tick `completed` or `failed`/retrying, never
  stranded in `processing`.
- **Stale-item recovery**: as a second line of defense (e.g. the process was
  killed mid-item), `QueueService.recover_stale_processing()` runs at the
  start of every `process_reply_queues` tick and resets any item that's been
  `processing` for more than 5 minutes back to `pending` — across all lanes,
  not just outgoing.
- **`DRY_RUN`** (env var, default `false`): when set, the worker never calls
  `TwitterService.post_reply()` — it logs what it would have posted and marks
  the item `completed` directly. Useful for exercising the whole queue →
  worker → dashboard pipeline locally without posting to a real X account.
- Cumulative stats (`processed`, `failed`, `retries`, `last_run`, `running`)
  are tracked in-process and exposed at `GET /worker/status` — the same shape
  surfaces as the dashboard's **Reply Worker** status card.

## Admin dashboard

Server-rendered at `/dashboard` — Jinja2 templates (`app/templates/`) styled
with Bootstrap 5 (native dark mode via `data-bs-theme`) and Bootstrap Icons,
with HTMX for live updates. No React, no Vue, no build step; static assets
(`app/static/`) are served directly and Bootstrap/HTMX are loaded from CDN.

Pages: `/dashboard` (status cards + pending replies table), `/dashboard/queue`
(post queue), `/dashboard/logs` (tail of `logs/app.log`), `/dashboard/settings`
(read-only config — secrets are never rendered).

- The dashboard, queue, and logs pages self-poll every 15 seconds via
  `hx-trigger="every 15s"` against `/dashboard/fragments/*` endpoints, which
  return the same HTML partials used for the initial page render.
- **Twitter/Claude status cards are configuration checks, not live pings** —
  they read the stored token/API-key presence, not a real API call. Polling
  a real endpoint every 15 seconds indefinitely would burn Claude credits and
  risk hammering X's OAuth refresh; that tradeoff wasn't worth it for a
  glanceable status card.
- Approve/Reject/Edit buttons in the pending table hit dashboard-specific
  endpoints (`POST /dashboard/pending/{id}/approve|reject|edit`) that reuse
  `ApprovalService` and return the refreshed table HTML — kept separate from
  the JSON `/approval/*` API so neither has to compromise its response shape
  for the other.
- Edit opens a Bootstrap modal (loaded via `hx-get`, pre-filled with the
  current reply text); Save posts through HTMX and the modal closes itself
  on a successful response via `hx-on::after-request`.
- Dark mode preference is stored in `localStorage` and applied before first
  paint to avoid a flash of the wrong theme.

Verified with a real headless-browser pass (Playwright): all 9 cards render,
the edit → save → approve → queue flow works end-to-end with the modal
closing automatically, dark mode toggles correctly, and the layout reflows
cleanly at a 390px mobile width with no horizontal overflow.

## Running tests

```bash
pytest
```

## Docker

Production deployment via Docker Compose - persistent SQLite volume, automatic
restarts, and a `/health`-based container healthcheck:

```bash
cp .env.production.example .env   # then fill in your credentials
./startup.sh                      # or startup.bat on Windows
```

Full instructions (build, run, update, backup, restore, logs, troubleshooting)
are in [docs/DOCKER.md](docs/DOCKER.md).

## Logging

Logs are written to stdout and to rotating files under `logs/` via Loguru.
Configure verbosity with the `LOG_LEVEL` environment variable.
