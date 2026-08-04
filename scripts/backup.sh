#!/usr/bin/env bash
# Back up the SQLite database, logs, and config for Claude X Bot.
#
# Usage:
#   ./scripts/backup.sh
#   BACKUP_RETENTION_DAYS=30 ./scripts/backup.sh
#
# Writes timestamped archives to backups/ (override with BACKUP_DIR). See
# docs/BACKUP.md for the restore procedure and disaster-recovery notes -
# scripts/restore.sh automates restoring what this script produces.

set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

require_cmd docker
require_repo_root

STAMP="$(date -u +%Y%m%d-%H%M%S)"
mkdir -p "${BACKUP_DIR}"

log_info "==> Backing up Claude X Bot to ${BACKUP_DIR} (stamp: ${STAMP})"

# --- 1. SQLite database + logs (named Docker volumes) --------------------------

backup_volume() {
    local volume_name="$1"
    local archive_name="$2"

    if ! docker volume inspect "${volume_name}" >/dev/null 2>&1; then
        log_warn "volume ${volume_name} does not exist - skipping (not used by ${COMPOSE_FILE}?)"
        return 0
    fi

    local archive_path="${BACKUP_DIR}/${archive_name}-${STAMP}.tar.gz"
    docker run --rm \
        -v "${volume_name}:/data:ro" \
        -v "${BACKUP_DIR}:/backup" \
        alpine tar czf "/backup/$(basename "${archive_path}")" -C /data .
    log_success "backed up ${volume_name} -> ${archive_path}"
}

log_info "--> SQLite database (claude-x-bot-sqlite-data)"
backup_volume "claude-x-bot-sqlite-data" "sqlite-data"

log_info "--> Application logs (claude-x-bot-logs)"
backup_volume "claude-x-bot-logs" "logs"

log_info "--> TLS certificates, if present (claude-x-bot-letsencrypt)"
backup_volume "claude-x-bot-letsencrypt" "letsencrypt"

# --- 2. Config: .env + nginx conf.d (plain host files, not Docker volumes) -----

log_info "--> Config (.env, nginx/conf.d, nginx/local, nginx/nginx.conf)"
CONFIG_ARCHIVE="${BACKUP_DIR}/config-${STAMP}.tar.gz"
CONFIG_TAR_ARGS=()
[ -f "${REPO_ROOT}/.env" ] && CONFIG_TAR_ARGS+=(".env")
[ -d "${REPO_ROOT}/nginx" ] && CONFIG_TAR_ARGS+=("nginx")

if [ "${#CONFIG_TAR_ARGS[@]}" -eq 0 ]; then
    log_warn "nothing to back up for config (.env and nginx/ both missing)"
else
    tar czf "${CONFIG_ARCHIVE}" -C "${REPO_ROOT}" "${CONFIG_TAR_ARGS[@]}"
    log_success "backed up config -> ${CONFIG_ARCHIVE}"
fi

# --- 3. Retention: prune archives older than BACKUP_RETENTION_DAYS -------------

log_info "--> Pruning backups older than ${BACKUP_RETENTION_DAYS} days"
DELETED_COUNT=0
while IFS= read -r -d '' old_file; do
    rm -f "${old_file}"
    DELETED_COUNT=$((DELETED_COUNT + 1))
done < <(find "${BACKUP_DIR}" -maxdepth 1 -name '*.tar.gz' -mtime "+${BACKUP_RETENTION_DAYS}" -print0)
log_info "removed ${DELETED_COUNT} backup(s) older than ${BACKUP_RETENTION_DAYS} days"

log_success "==> Backup complete: ${BACKUP_DIR}"
ls -lh "${BACKUP_DIR}"/*"${STAMP}"* 2>/dev/null || true
