# Nginx Configuration Reference

This document covers the **production** Nginx setup (`docker-compose.prod.yml`),
which terminates real HTTPS traffic and is the config you should follow when
deploying to the internet. Everything below - certificate paths, the HTTP-only
redirect purpose, the placeholder-domain replacement step - applies to that
setup only.

For running Nginx locally without a domain or certificate (e.g. to test the
reverse proxy, gzip, or security headers on a dev machine), use
`docker-compose.local-nginx.yml` instead - see
[Local development (HTTP only)](#local-development-http-only) below. HTTPS
itself is intentionally not part of that path; it stays documented here, for
production, only.

Two files, mounted read-only into the `nginx` service by `docker-compose.prod.yml`:

- `nginx/nginx.conf` -> `/etc/nginx/nginx.conf` - global settings (gzip, logging, the shared rate-limit zone)
- `nginx/conf.d/claude-x-bot.conf` -> `/etc/nginx/conf.d/claude-x-bot.conf` - the actual site (upstream, HTTP redirect, HTTPS server)

## Before your first deploy

Replace the placeholder domain in `nginx/conf.d/claude-x-bot.conf`:

```bash
sed -i 's/your-domain.example.com/bot.yourcompany.com/g' nginx/conf.d/claude-x-bot.conf
```

It appears three times: `server_name` on both server blocks, and the
`ssl_certificate`/`ssl_certificate_key` paths (which must match wherever
Certbot actually wrote the certificate - see [docs/HTTPS.md](HTTPS.md)).

## Reverse proxy

```nginx
upstream claude_x_bot_app {
    server claude-x-bot:8000;
    keepalive 16;
}
```

`claude-x-bot` is the app service's name on the `claude-x-bot-net` Docker
network defined in `docker-compose.prod.yml` - Docker's embedded DNS resolves
it automatically, no IP addresses or `depends_on` ordering hacks needed
(Nginx also has an explicit `depends_on: condition: service_healthy` on the
app so it never even attempts to start until the app's own healthcheck
passes).

The `location /` block proxies everything not otherwise matched to that
upstream, forwarding the headers the app needs to see the real client:

- `X-Real-IP`, `X-Forwarded-For` - the client's actual IP (otherwise the app
  would only ever see Nginx's container IP)
- `X-Forwarded-Proto` - so the app knows the original request was HTTPS even
  though Nginx talks to it over plain HTTP internally
- `Host` - preserves the original Host header

## Static file caching

```nginx
location /static/ {
    alias /usr/share/nginx/static/;
    expires 30d;
    add_header Cache-Control "public, immutable";
    access_log off;
}
```

Rather than proxying `/static/*` requests through to the FastAPI app (which
mounts the same directory via Starlette's `StaticFiles` for the non-Nginx
deployment path), Nginx serves `app/static/` directly from a read-only bind
mount. This is strictly faster - no Python process in the request path - and
lets browsers cache CSS/JS for 30 days. If you ever change a static asset's
*content* without renaming the file, clients with a cached copy won't see
the update until the 30 days elapses; this app's static files
(`dashboard.css`, `theme.js`, `analytics-charts.js`) are small and change
rarely, so this trade-off is intentional. Bump the filename (or the `expires`
value) if you need an immediate cache bust.

## Gzip

Configured globally in `nginx.conf` for text-ish MIME types (HTML, CSS, JS,
JSON, SVG, fonts) at compression level 6 - a reasonable CPU/size trade-off.
Applies automatically to both the proxied app responses and the
directly-served static files.

## Security headers

Set on the HTTPS server block only (in `conf.d/claude-x-bot.conf`):

| Header | Value | Why |
|---|---|---|
| `Strict-Transport-Security` | `max-age=31536000; includeSubDomains` | tells browsers to never downgrade to HTTP for a year |
| `X-Frame-Options` | `SAMEORIGIN` | blocks the dashboard from being framed by another origin (clickjacking) |
| `X-Content-Type-Options` | `nosniff` | stops browsers guessing content-types away from what Nginx/the app declared |
| `Referrer-Policy` | `strict-origin-when-cross-origin` | avoids leaking full URLs (which can include query strings) to third-party referrers |
| `Permissions-Policy` | `geolocation=(), microphone=(), camera=()` | this app uses none of these; explicitly denies them |
| `Content-Security-Policy` | see below | |

**On the CSP specifically:** the dashboard's templates (built up over Sprints
7-10B) load Bootstrap, Bootstrap Icons, and HTMX from `cdn.jsdelivr.net`/
`unpkg.com`, Chart.js from `cdn.jsdelivr.net`, and use inline `<script>`
blocks (the dark-mode toggle) and inline event handlers (e.g. the Analytics
range-filter `<select>`). The shipped policy allowlists exactly those CDN
origins and keeps `'unsafe-inline'` for `script-src`/`style-src` so the
existing pages keep working unmodified - Sprint 11B is infrastructure-only
and must not break the UI. A stricter, nonce-based CSP (dropping
`'unsafe-inline'`) is possible but requires moving those inline
scripts/handlers into external files first, which is an application-level
change out of scope here. Tighten it in a follow-up sprint if you need
stricter CSP compliance.

## Basic abuse protection

```nginx
limit_req_zone $binary_remote_addr zone=general_limit:10m rate=20r/s;
```

declared once in `nginx.conf`, applied in the `location /` block with
`limit_req zone=general_limit burst=40 nodelay;` - allows sustained 20
requests/second per client IP with a burst of 40 before Nginx starts
returning `429`. The `/health` endpoint is exempt (no rate limit, no access
log) so external uptime monitors don't get throttled or spam the logs.

## Validating changes

You need Docker to actually run Nginx's own config test (this repo's dev
sandbox has no Docker daemon, so this could not be executed as part of
Sprint 11B - run it yourself before deploying):

```bash
docker run --rm \
  -v "$(pwd)/nginx/nginx.conf:/etc/nginx/nginx.conf:ro" \
  -v "$(pwd)/nginx/conf.d:/etc/nginx/conf.d:ro" \
  nginx:1.27-alpine nginx -t
```

Or, against the running stack:

```bash
docker compose -f docker-compose.prod.yml exec nginx nginx -t
```

## Applying changes without downtime

Config-only changes (no image rebuild needed, since the files are bind-mounted):

```bash
docker compose -f docker-compose.prod.yml exec nginx nginx -t   # test first
docker compose -f docker-compose.prod.yml exec nginx nginx -s reload
```

`reload` gracefully replaces Nginx's worker processes with zero dropped
connections - no need to restart the container.

## Local development (HTTP only)

```bash
docker compose -f docker-compose.local-nginx.yml up -d --build
curl -I http://localhost:8080/health
```

This brings up the same app image and the same Nginx image, but swaps in
`nginx/local/claude-x-bot.local.conf` instead of the production
`nginx/conf.d/` directory. That file has no HTTPS server block at all, so
Nginx never evaluates an `ssl_certificate`/`ssl_certificate_key` directive
and never needs `fullchain.pem`/`privkey.pem` to exist - it starts cleanly
against a bare repo checkout, no domain or Let's Encrypt bootstrap required.
It keeps the same reverse proxy, gzip, static-file caching, and security
headers (minus `Strict-Transport-Security`, which is meaningless without
HTTPS) as production, so you're still exercising the real Nginx behavior,
just over plain HTTP on `localhost:8080`.

This path is for local testing only. HTTPS is not part of it and remains
documented for production (`docker-compose.prod.yml`) only - see
[docs/HTTPS.md](HTTPS.md). Don't run this alongside `docker-compose.yml` or
`docker-compose.prod.yml` against the same `.env`/X account - see
[docs/DEPLOYMENT.md](DEPLOYMENT.md).
