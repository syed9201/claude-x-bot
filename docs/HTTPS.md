# HTTPS: Let's Encrypt Setup and Renewal

TLS is terminated by Nginx using a free certificate from Let's Encrypt,
obtained and kept renewed by the `certbot` service in
`docker-compose.prod.yml`.

## How it fits together

- `nginx/conf.d/claude-x-bot.conf` has two server blocks: port 80 (serves the
  ACME HTTP-01 challenge, redirects everything else to HTTPS) and port 443
  (the real site, referencing the certificate).
- The `certbot_webroot` volume is mounted into both `nginx` (read-only, to
  serve challenge files) and `certbot` (read-write, to write them) at
  `/var/www/certbot`.
- The `letsencrypt_certs` volume holds the actual certificate/key files at
  the standard Certbot path, `/etc/letsencrypt/live/<domain>/`, mounted
  read-only into `nginx` and read-write into `certbot`.
- The `certbot` service only *renews* existing certificates (a loop calling
  `certbot renew` every 12 hours, which no-ops unless a cert is within 30
  days of expiry). It does not obtain the first certificate automatically.

## The chicken-and-egg problem

Nginx's HTTPS server block declares `ssl_certificate` /
`ssl_certificate_key` paths. Nginx validates those files exist **at
startup** - if they don't, Nginx refuses to start at all, taking the HTTP
block (which serves the ACME challenge needed to *get* the certificate) down
with it. You cannot obtain the certificate through a Nginx that won't start
because it's missing the certificate. This is solved with a one-time manual
bootstrap before the stack's normal `docker compose up -d` applies.

## Initial certificate bootstrap

Do this once, before the first real deploy. Replace
`your-domain.example.com` and the email below with your real values (they
should match `DOMAIN_NAME`/`CERTBOT_EMAIL` in `.env`).

**1. Temporarily swap in an HTTP-only config**, so Nginx can start without a
certificate:

```bash
mv nginx/conf.d/claude-x-bot.conf /tmp/claude-x-bot.conf.real

cat > nginx/conf.d/claude-x-bot.conf <<'EOF'
server {
    listen 80;
    listen [::]:80;
    server_name your-domain.example.com;

    location /.well-known/acme-challenge/ {
        root /var/www/certbot;
    }

    location / {
        return 200 "Claude X Bot: HTTPS is being configured, please wait.\n";
        add_header Content-Type text/plain;
    }
}
EOF
```

**2. Start the app and Nginx** (not Certbot's renewal loop yet - the
one-off issuance command below runs Certbot directly):

```bash
docker compose -f docker-compose.prod.yml up -d claude-x-bot nginx
```

**3. Request the certificate** via the webroot method - Nginx is already
serving `/.well-known/acme-challenge/` from the shared volume, so this
requires no downtime and no port juggling:

```bash
docker compose -f docker-compose.prod.yml run --rm certbot \
  certonly --webroot -w /var/www/certbot \
  -d your-domain.example.com \
  --email admin@your-domain.example.com \
  --agree-tos --no-eff-email
```

Sanity-check the flow first against Let's Encrypt's **staging** environment
if you want to avoid burning your production rate limit (5 duplicate
certificates per exact domain set per week) while testing - add
`--staging` to the command above. Staging certs aren't browser-trusted, so
re-run without `--staging` for the real one once you've confirmed the
webroot path/permissions work.

**4. Restore the real config and reload** now that the certificate files
actually exist on the `letsencrypt_certs` volume:

```bash
mv /tmp/claude-x-bot.conf.real nginx/conf.d/claude-x-bot.conf
docker compose -f docker-compose.prod.yml exec nginx nginx -t      # should print "syntax is ok" / "test is successful"
docker compose -f docker-compose.prod.yml exec nginx nginx -s reload
```

**5. Bring up the rest of the stack** (starts the Certbot renewal loop):

```bash
docker compose -f docker-compose.prod.yml up -d
```

Verify:

```bash
curl -I https://your-domain.example.com/health
# HTTP/2 200
```

## HTTP -> HTTPS redirect

The port-80 server block's catch-all `location /` returns a `301` to the
`https://` version of the same URL:

```nginx
location / {
    return 301 https://$host$request_uri;
}
```

The `/.well-known/acme-challenge/` location is matched first (Nginx picks
the most specific matching `location`), so ACME validation traffic is served
directly and never redirected - this is why renewal (below) doesn't need any
special-casing around the redirect.

## Renewal

The `certbot` service in `docker-compose.prod.yml` runs:

```sh
while :; do
  certbot renew --webroot -w /var/www/certbot --quiet
  sleep 12h
done
```

This is Certbot's own documented pattern for Docker deployments. `certbot
renew` checks every certificate under `/etc/letsencrypt/live/` and only
actually renews ones within 30 days of expiry, so a 12-hour check interval
is safe to leave running indefinitely with no manual intervention for
issuance.

**Nginx does not automatically pick up a renewed certificate file** - it
reads the certificate once at startup/reload and keeps using that copy in
memory. After a renewal, Nginx needs an `nginx -s reload` (not a restart -
reload is zero-downtime) to start using the new file. This repo
deliberately does **not** mount the Docker socket into any container to
automate that reload - doing so would hand that container root-equivalent
control over the host, which is a real security cost for a "reload nginx"
convenience in a sprint that's otherwise about hardening (security headers,
rate limiting, non-root containers). Instead, schedule a host-level cron job:

```cron
# /etc/cron.d/claude-x-bot-nginx-reload
0 3 * * * root cd /path/to/claude-x-bot && docker compose -f docker-compose.prod.yml exec nginx nginx -s reload >> /var/log/claude-x-bot-nginx-reload.log 2>&1
```

`nginx -s reload` is always safe to run even if nothing renewed that day -
it's a cheap, zero-downtime operation. Daily is frequent enough given
Certbot only actually renews within the last 30 days of a 90-day
certificate lifetime.

Check when a certificate actually renewed:

```bash
docker compose -f docker-compose.prod.yml logs certbot | grep -i "renew"
docker compose -f docker-compose.prod.yml run --rm certbot certificates
```

## Troubleshooting

**`nginx -t` fails with "cannot load certificate"**
The bootstrap step (above) wasn't completed, or the domain in
`ssl_certificate`/`ssl_certificate_key` doesn't match the directory Certbot
actually wrote to. Check `docker compose -f docker-compose.prod.yml run
--rm certbot certificates` for the exact path.

**ACME challenge fails / Certbot reports a connection or timeout error**
Almost always DNS or firewall: confirm the domain's A/AAAA record points at
this server's public IP, and that port 80 is reachable from the internet
(not just from inside your network) - Let's Encrypt's validation servers
connect from the public internet, not from `localhost`.

**Rate limited by Let's Encrypt**
You likely ran the real (non-`--staging`) issuance command too many times
while debugging. Use `--staging` while iterating; switch to production only
once the webroot path is confirmed working. Rate limits reset weekly.

**Certificate expired despite the renewal loop running**
Check `docker compose -f docker-compose.prod.yml logs certbot` for renewal
errors, and confirm the host cron job reloading Nginx is actually installed
and running (`grep claude-x-bot /etc/cron.d/*` or `crontab -l`) - a
successfully renewed certificate that Nginx never reloaded to pick up will
still look "expired" from a browser's perspective.
