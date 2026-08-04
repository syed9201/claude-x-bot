# Production Deployment Guide (Nginx + HTTPS)

This is the end-to-end path from a fresh server to Claude X Bot running behind
Nginx with a real Let's Encrypt certificate. It builds on top of
[docs/DOCKER.md](DOCKER.md) (Sprint 11A's base container packaging) by adding
a reverse proxy, TLS termination, gzip, static-file caching, and security
headers (Sprint 11B).

For the deeper detail behind each piece, see:

- [docs/NGINX.md](NGINX.md) - the reverse proxy configuration itself
- [docs/HTTPS.md](HTTPS.md) - obtaining and renewing the Let's Encrypt certificate
- [docs/BACKUP.md](BACKUP.md) - backing up and restoring the full production stack

## Three deployment options

| | `docker-compose.yml` (11A) | `docker-compose.local-nginx.yml` | `docker-compose.prod.yml` (11B) |
|---|---|---|---|
| Use case | Local/internal, or behind a proxy you already run | Local testing of the Nginx layer itself | Public internet, this repo owns the proxy + TLS |
| Exposes | `localhost:8000` directly | `localhost:8080` via Nginx (HTTP only); app itself only on `127.0.0.1:8000` | Nginx's configured host ports (see its `ports:`); app itself only on `127.0.0.1:8000` |
| TLS | None (bring your own) | None - no HTTPS server block at all | Let's Encrypt via Certbot |
| Certificate required to start? | N/A | No | Yes (see [docs/HTTPS.md](HTTPS.md)) |
| Static files | Served by the app | Served by Nginx directly (faster, cached) | Served by Nginx directly (faster, cached) |

**Run exactly one of these against a given `.env`/X account at a time.** All
three start the same application container with its own in-process
APScheduler (reply worker, tweet monitor, token refresh); running more than
one against the same X credentials would duplicate every scheduled action,
including posting each approved reply twice. They intentionally share the
same named data volumes (`claude-x-bot-sqlite-data`, `claude-x-bot-logs`), so
moving from one to another later does not lose data - just don't run more
than one simultaneously.

`docker-compose.local-nginx.yml` exists purely to exercise Nginx (reverse
proxy, gzip, static caching, security headers) without needing a domain or
certificate - see [docs/NGINX.md](NGINX.md#local-development-http-only).
HTTPS itself is not part of that path and stays documented for production
(`docker-compose.prod.yml`) only.

## Prerequisites

- A server with Docker Engine 24+ and the Compose plugin, ports 80 and 443
  open to the internet
- A domain name with an A/AAAA record pointing at the server's public IP
  (required for Let's Encrypt's HTTP-01 challenge to succeed)
- An Anthropic API key and X (Twitter) OAuth2 app credentials

## Step-by-step

### 1. Clone and configure

```bash
git clone <this-repo>
cd claude-x-bot
cp .env.production.example .env
```

Edit `.env`: fill in `ANTHROPIC_API_KEY`, the `X_*` credentials, and set
`DOMAIN_NAME`/`CERTBOT_EMAIL` to your real domain and an email you control
(Let's Encrypt uses it for expiry notices). Set `X_REDIRECT_URI` and
`CORS_ORIGINS` to your real `https://` domain, not the placeholder.

### 2. Point nginx at your domain

```bash
sed -i "s/your-domain.example.com/$(grep DOMAIN_NAME .env | cut -d= -f2)/g" nginx/conf.d/claude-x-bot.conf
```

or edit `nginx/conf.d/claude-x-bot.conf` by hand - every occurrence of
`your-domain.example.com` needs to become your real domain. See
[docs/NGINX.md](NGINX.md) for what each block does.

### 3. Bootstrap a certificate

Nginx's HTTPS server block references a certificate file that does not exist
yet - it will fail to start until one is issued. This is a one-time manual
step, fully covered in [docs/HTTPS.md](HTTPS.md#initial-certificate-bootstrap).
In short: bring Nginx up in a temporary HTTP-only mode, obtain the real
certificate via Certbot's webroot method, then start the full stack.

### 4. Bring up the full stack

```bash
docker compose -f docker-compose.prod.yml up -d --build
docker compose -f docker-compose.prod.yml ps    # all three services "healthy"/"Up"
```

Verify:

```bash
curl -I http://your-domain.example.com/         # 301 -> https
curl -I https://your-domain.example.com/health  # 200, security headers present
```

Then open `https://your-domain.example.com/dashboard` and
`https://your-domain.example.com/dashboard/monitoring` in a browser.

### 5. Confirm renewal is running

```bash
docker compose -f docker-compose.prod.yml logs certbot
```

See [docs/HTTPS.md](HTTPS.md#renewal) for how renewal + the required Nginx
reload work.

## Updating

```bash
git pull
docker compose -f docker-compose.prod.yml up -d --build
```

The app container's entrypoint runs `alembic upgrade head` automatically on
every start (unchanged from Sprint 11A) - no manual migration step. Nginx and
Certbot only need rebuilding if you changed their config/compose definitions.

## Rolling back

```bash
git checkout <previous-tag-or-commit>
docker compose -f docker-compose.prod.yml up -d --build
```

Data (SQLite, logs, certificates) lives in named volumes independent of the
image, so rolling back the code does not touch it. If a migration in the
rolled-back version is incompatible with the current schema, restore from
backup instead (see [docs/BACKUP.md](BACKUP.md)).

## Stopping

```bash
docker compose -f docker-compose.prod.yml down       # stops + removes containers, keeps volumes
docker compose -f docker-compose.prod.yml down -v     # DESTROYS volumes too - deletes app.db, logs, and certificates
```

## What this sprint did not change

Per Sprint 11B's constraints, nothing here modifies `ReplyWorkerService`,
`QueueService`, the scheduler, Analytics, Monitoring, OAuth logic, or any API
endpoint - this is infrastructure only. The application behaves identically
whether reached via `docker-compose.yml` (11A, direct) or
`docker-compose.prod.yml` (11B, behind Nginx).
