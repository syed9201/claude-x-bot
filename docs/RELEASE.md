# Release Process

How a code change goes from merged to running in production, and how to get
back out if it doesn't work.

## Upgrade procedure

Routine application updates (no Nginx/Docker/systemd config changes):

```bash
./scripts/update.sh
```

This is the "zero-downtime" path documented in `scripts/update.sh`'s own
header: it backs up first, builds the new image while the old container
keeps serving, swaps only the app container, health-checks the result, and
automatically rolls back to the previous image if the health check fails.
See the script's comments for exactly what "zero-downtime" does and doesn't
guarantee with this app's single-instance constraint.

If the change also touched `docker-compose.prod.yml`, `nginx/`, or
`Dockerfile.prod`, use `scripts/deploy.sh` instead - `update.sh` only
recreates the app container (`--no-deps`), so Nginx/Certbot config changes
need the full `deploy.sh` sequence to actually take effect:

```bash
./scripts/deploy.sh
```

After either, confirm with:

```bash
./scripts/healthcheck.sh
```

and re-run anything in [docs/PRODUCTION_CHECKLIST.md](PRODUCTION_CHECKLIST.md)
that the change plausibly affected.

## Rollback procedure

**Automatic** - `scripts/update.sh` already rolls back on its own if the new
version fails its post-swap health check. No action needed; check its
output/exit code.

**Manual** - if a bad version made it past the health check (e.g. it starts
fine but is subtly broken), or you need to roll back something `update.sh`
didn't touch:

```bash
git log --oneline -10                 # find the last known-good commit/tag
git checkout <previous-tag-or-commit>
./scripts/deploy.sh
```

Data (SQLite, logs, certificates) lives in named Docker volumes independent
of the application image, so a code rollback never touches it on its own.

**If the rollback target's schema is incompatible** with the current
database (i.e. a migration ran that the older code doesn't understand),
code rollback alone isn't enough - restore the pre-upgrade database backup
too:

```bash
./scripts/restore.sh          # restores the latest backup, taken automatically
                               # by update.sh right before it touched anything
```

then redeploy the older code as above. This is exactly why `update.sh`
backs up unconditionally before every update, even ones that "should" be
safe.

## Version tagging

Semantic versioning (`vMAJOR.MINOR.PATCH`):

- **MAJOR** - breaking changes to the database schema that require a
  restore-from-backup to roll back (not just a code rollback), or removed
  API endpoints.
- **MINOR** - new features, additive API endpoints, additive migrations that
  remain backward-compatible with the previous code version.
- **PATCH** - bug fixes, dependency bumps, infra-only changes (this sprint's
  own changes - Nginx config, deploy scripts - are all PATCH-level from the
  application's point of view, since they don't change app behavior).

Tag after `docs/PRODUCTION_CHECKLIST.md` passes on the deployed version, not
before:

```bash
git tag -a v1.3.0 -m "Sprint 11C: VPS deployment automation"
git push origin v1.3.0
```

`APP_VERSION` in `.env` (surfaced on `/dashboard/settings` and in
`/monitoring/status`'s `version` field) should match the git tag - bump it
in `.env.production.example`'s default and your real `.env` together with
the tag, so the running app can always self-report which release it is.

## Release checklist

Before tagging and calling a version released:

- [ ] `pytest` passes locally / in CI (full suite, not just the changed area)
- [ ] `docker compose -f docker-compose.prod.yml config --quiet` succeeds
      (compose file is syntactically valid)
- [ ] If Nginx config changed: `nginx -t` against it (see
      [docs/NGINX.md#validating-changes](NGINX.md#validating-changes))
- [ ] Changelog/release notes written (what changed, any operator action
      required - e.g. a new required `.env` variable)
- [ ] Deployed to production via `scripts/update.sh` or `scripts/deploy.sh`
- [ ] `scripts/healthcheck.sh` exits `0` against the deployed version
- [ ] Relevant rows of [docs/PRODUCTION_CHECKLIST.md](PRODUCTION_CHECKLIST.md)
      re-verified (all of it, if Nginx/Docker/systemd config changed)
- [ ] Git tag created and pushed (above)
- [ ] If anything required a manual rollback during this release, that's a
      signal to fix before the next one, not just move on
