# Backup & Restore (Production Stack)

This covers `docker-compose.prod.yml`'s full set of persistent data. If
you're running the simpler `docker-compose.yml` setup instead (no Nginx),
[docs/DOCKER.md](DOCKER.md#backup) already covers its two volumes -
everything below about `claude-x-bot-sqlite-data` and `claude-x-bot-logs`
applies identically there, since both compose files intentionally share
those same volume names.

## What needs backing up

| Volume | Contents | Loss impact |
|---|---|---|
| `claude-x-bot-sqlite-data` | `app.db` - every reply draft, queue item, approval, worker event, OAuth token | Full data loss: history, pending approvals, queue state |
| `claude-x-bot-logs` | `logs/app.log` (rotated) | Operational history only - not required for the app to function |
| `claude-x-bot-letsencrypt` | The Let's Encrypt certificate + private key | Not catastrophic - a new one can be re-issued (subject to rate limits) - but avoids a HTTPS outage while that happens |
| `claude-x-bot-certbot-webroot` | Transient ACME challenge files | Nothing worth backing up - regenerated on demand |
| `claude-x-bot-nginx-logs` | Nginx access/error logs | Operational history only |

`nginx/*.conf` and `docker-compose.prod.yml` themselves are just files in
this git repository - back them up the same way you back up any other code
(git remote, tags), not via volume snapshots.

## Backup

Create a `backups/` directory once, then snapshot each volume with a
throwaway Alpine container (works whether the stack is running or not -
these are read-only tar operations against the volume):

```bash
mkdir -p backups
STAMP=$(date +%Y%m%d-%H%M%S)

for VOLUME in claude-x-bot-sqlite-data claude-x-bot-logs claude-x-bot-letsencrypt; do
  docker run --rm \
    -v "${VOLUME}":/data -v "$(pwd)/backups":/backup \
    alpine tar czf "/backup/${VOLUME}-${STAMP}.tar.gz" -C /data .
done
```

For a live database snapshot without stopping the app (SQLite handles a
concurrent read-copy fine for a point-in-time backup):

```bash
docker compose -f docker-compose.prod.yml exec claude-x-bot python -c \
  "import shutil; shutil.copy('/app/data/app.db', '/app/data/app.db.bak')"
docker cp claude-x-bot:/app/data/app.db.bak "backups/app.db.${STAMP}.bak"
docker compose -f docker-compose.prod.yml exec claude-x-bot rm /app/data/app.db.bak
```

Automate this with a daily cron job (pair it with the Nginx-reload cron job
from [docs/HTTPS.md](HTTPS.md#renewal)):

```cron
0 2 * * * root cd /path/to/claude-x-bot && ./scripts/backup.sh >> /var/log/claude-x-bot-backup.log 2>&1
```

(There's no `scripts/backup.sh` shipped in this repo - wrap the loop above
in a script if you want a single cron entry; the commands are copy-pasteable
as-is otherwise.)

**Store backups off the host.** A backup sitting next to the volume it backs
up doesn't survive the disk/server failure it's meant to protect against -
copy the `backups/` directory to object storage or another machine.

## Restore

Stop the affected service(s) first so nothing writes mid-restore:

```bash
docker compose -f docker-compose.prod.yml stop claude-x-bot

docker run --rm \
  -v claude-x-bot-sqlite-data:/data -v "$(pwd)/backups":/backup \
  alpine sh -c "rm -rf /data/* && tar xzf /backup/claude-x-bot-sqlite-data-<timestamp>.tar.gz -C /data"

docker compose -f docker-compose.prod.yml start claude-x-bot
```

Substitute the volume name and archive filename to restore
`claude-x-bot-logs` or `claude-x-bot-letsencrypt` the same way (stop
`nginx` instead of `claude-x-bot` before restoring the certificate volume,
then start it again).

On restart, the entrypoint runs `alembic upgrade head` again automatically -
a no-op if the restored database is already at the current schema version,
or a normal forward migration if you're restoring an older backup taken
before a schema change shipped.

## Disaster recovery (full host loss)

1. Provision a new host, install Docker, clone the repo.
2. Restore `.env` and `nginx/conf.d/claude-x-bot.conf` from your code/secrets
   backup (not a volume - these are files in the repo checkout, see the
   note above).
3. Restore the `claude-x-bot-sqlite-data` and `claude-x-bot-logs` volumes
   from your most recent backup archives (create the volumes first with
   `docker volume create claude-x-bot-sqlite-data` etc., or just let the
   restore commands above create them implicitly via `docker run -v`).
4. If you also restored `claude-x-bot-letsencrypt` and the domain's DNS
   already points at the new host's IP, the existing certificate will still
   be valid (Let's Encrypt certs aren't tied to a specific host). Otherwise,
   run the initial bootstrap again ([docs/HTTPS.md](HTTPS.md#initial-certificate-bootstrap))
   to obtain a fresh one.
5. `docker compose -f docker-compose.prod.yml up -d --build`.

## Verifying a backup is actually restorable

A backup you've never test-restored is a hope, not a backup. Periodically
restore the latest archive into a scratch volume on a non-production
machine and confirm the app boots against it:

```bash
docker volume create claude-x-bot-sqlite-data-test
docker run --rm -v claude-x-bot-sqlite-data-test:/data -v "$(pwd)/backups":/backup \
  alpine tar xzf /backup/claude-x-bot-sqlite-data-<timestamp>.tar.gz -C /data
# point a throwaway container's DATABASE_URL at this volume and confirm it boots
```
