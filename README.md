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

Interactive API docs are available at `/docs` (Swagger UI) and `/redoc`.

## Database

On startup the app verifies database connectivity and creates any missing
tables via `Base.metadata.create_all` (see `app/db/database.py`). Schema
changes should still go through Alembic migrations so history stays intact.

Models: `Tweet` (`app/models/tweet.py`) tracks ingested tweets and their
reply-processing status; `Reply` (`app/models/reply.py`) tracks Claude-drafted
replies pending approval and posting; `OAuthToken` (`app/models/oauth_token.py`)
stores the current OAuth2 credentials per provider (one row per `provider`).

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

Every reply draft moves through `pending → approved | rejected`, with
`approved` drafts additionally landing in a post queue (`posted` is reserved
for a future posting stage — nothing in this codebase posts to X yet).

`ApprovalService` (`app/services/approval_service.py`) enforces that
approve/reject/edit only apply to `pending` drafts — attempting any of them
on an already-approved/rejected draft raises `InvalidApprovalStateError`
(`409` at the API layer); an unknown draft id raises `DraftNotFoundError`
(`404`).

- `GET /approval/pending` — drafts awaiting review, newest first.
- `GET /approval/{id}` — a single draft.
- `POST /approval/{id}/approve` — optional body `{"approved_by": "..."}`
  (defaults to `"unknown"` if omitted — there's no auth/identity system yet
  to derive this from automatically). Sets `approved_by`/`approved_at` and
  inserts a `post_queue` row carrying the draft's *current* reply text (so
  an edit-then-approve queues the edited version, not the original).
- `POST /approval/{id}/reject` — sets status to `rejected`; nothing is
  queued.
- `POST /approval/{id}/edit` — body `{"reply": "edited reply"}`. Updates the
  reply text and sets `edited`/`edited_at`. Only allowed while `pending`.

Approve, reject, edit, and queue events are all logged.

## Running tests

```bash
pytest
```

## Docker

Build and run the container:

```bash
docker build -f docker/Dockerfile -t claude-x-bot .
docker run --env-file .env -p 8000:8000 claude-x-bot
```

## Logging

Logs are written to stdout and to rotating files under `logs/` via Loguru.
Configure verbosity with the `LOG_LEVEL` environment variable.
