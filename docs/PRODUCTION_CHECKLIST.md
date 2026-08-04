# Production Launch Checklist

Work through this top to bottom before calling a deployment "launched."
Each item names the exact command or page to check - none of it is a
judgment call.

- [ ] **DNS configured** - the domain's A/AAAA record resolves to the VPS's
      public IP: `dig +short your-domain.example.com` matches `curl -s
      ifconfig.me` on the VPS.
- [ ] **SSL active** - `curl -I https://your-domain.example.com/health`
      returns `HTTP/2 200` with no certificate warning, and
      `docker compose -f docker-compose.prod.yml run --rm certbot certificates`
      shows a non-expired cert for the right domain. See
      [docs/HTTPS.md](HTTPS.md).
- [ ] **OAuth authenticated** - `curl -s http://127.0.0.1:8000/auth/status |
      jq .authenticated` returns `true` (or check the OAuth card on
      `/dashboard/monitoring`). Covered by `scripts/healthcheck.sh`.
- [ ] **Monitoring healthy** - `/dashboard/monitoring` shows `Overall:
      Healthy`, and `curl -s http://127.0.0.1:8000/monitoring/status | jq
      .overall` returns `"healthy"`.
- [ ] **Queue healthy** - the Queue Engine card on `/dashboard/monitoring` is
      green, with no unexpected backlog (`.queue.status` in
      `/monitoring/status` is `"healthy"`, not `"warning"`/`"offline"`).
- [ ] **Worker healthy** - the Reply Worker card on `/dashboard/monitoring`
      is green (`.worker.status` is `"healthy"`) and `Last Successful Reply`
      is recent, or explainably absent (e.g. dry-run mode / no approved
      replies yet).
- [ ] **Scheduler running** - the Scheduler card on `/dashboard/monitoring`
      is green. If it's ever red, the container needs a restart -
      `docker compose -f docker-compose.prod.yml restart claude-x-bot`.
- [ ] **Backups verified** - `./scripts/backup.sh` has been run at least
      once successfully and produced non-empty archives in `backups/`
      (`ls -lh backups/`). A cron job is scheduled to run it regularly (see
      [docs/BACKUP.md](BACKUP.md)).
- [ ] **Restore tested** - `./scripts/restore.sh` has actually been run
      against a backup at least once (ideally on a scratch/staging copy, not
      production) and confirmed the app comes back up healthy afterward. A
      backup nobody has ever restored is a hope, not a backup - see
      [docs/BACKUP.md](BACKUP.md#verifying-a-backup-is-actually-restorable).
- [ ] **Logs rotating** - `logrotate/claude-x-bot-nginx` is installed to
      `/etc/logrotate.d/` and `sudo logrotate --debug
      /etc/logrotate.d/claude-x-bot-nginx` runs without error;
      `/etc/docker/daemon.json` has the `json-file` `max-size`/`max-file`
      limits set (`docker inspect claude-x-bot --format '{{.HostConfig.LogConfig}}'`
      shows them applied). See [docs/DEPLOYMENT.md#logging--retention](DEPLOYMENT.md#logging--retention).
- [ ] **Security headers** - `curl -sI https://your-domain.example.com/ | grep -Ei
      'strict-transport|x-frame|x-content-type|content-security'` shows all
      four. See [docs/NGINX.md](NGINX.md#security-headers).
- [ ] **Docker healthchecks** - `docker compose -f docker-compose.prod.yml
      ps` shows `healthy` (not `starting`/`unhealthy`) for both
      `claude-x-bot` and `nginx`. `./scripts/healthcheck.sh` exits `0`.
- [ ] **Automatic restart** - `docker inspect claude-x-bot --format
      '{{.HostConfig.RestartPolicy.Name}}'` prints `unless-stopped` for
      every service; `systemctl is-enabled claude-x-bot.service` prints
      `enabled` (survives a VPS reboot - see [systemd/claude-x-bot.service](../systemd/claude-x-bot.service)).

## After checking every box

Tag the release (see [docs/RELEASE.md](RELEASE.md#version-tagging)) and
keep this checklist's results somewhere you'll find them again - a launch
note in your team's usual place, a comment on the deploy PR, whatever you'd
want to find during an incident six months from now asking "was this ever
actually verified?"

## Re-running this checklist

Nothing here is launch-only - re-run it after any of: a domain change, a
certificate renewal failure, a VPS migration, or any `docs/RELEASE.md`
upgrade that touched Nginx/Docker/systemd config (not needed for a routine
app-only `scripts/update.sh` that only changes application code).
