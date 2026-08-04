#!/usr/bin/env bash
# Restore Claude X Bot's SQLite database, logs, and config from the most
# recent backup produced by scripts/backup.sh.
#
# Usage:
#   ./scripts/restore.sh                  # restores the latest backup, asks to confirm
#   ./scripts/restore.sh --yes            # skip the confirmation prompt (cron/automation)
#   ./scripts/restore.sh --stamp 20260101-030000   # restore a specific backup instead of the latest
#
# This OVERWRITES the current database/logs/config with the backup's
# contents - see docs/BACKUP.md for the full procedure and disaster-recovery
# notes.

set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

require_cmd docker
require_repo_root

ASSUME_YES=0
REQUESTED_STAMP=""

while [ $# -gt 0 ]; do
    case "$1" in
        --yes|-y)
            ASSUME_YES=1
            shift
            ;;
        --stamp)
            REQUESTED_STAMP="${2:-}"
            [ -z "${REQUESTED_STAMP}" ] && { log_error "--stamp requires a value"; exit 1; }
            shift 2
            ;;
        *)
            log_error "unknown argument: $1"
            log_error "usage: $0 [--yes] [--stamp YYYYMMDD-HHMMSS]"
            exit 1
            ;;
    esac
done

if [ ! -d "${BACKUP_DIR}" ]; then
    log_error "backup directory does not exist: ${BACKUP_DIR}"
    exit 1
fi

# Find the newest archive matching a given prefix (e.g. "sqlite-data"),
# optionally pinned to a specific timestamp.
find_archive() {
    local prefix="$1"
    if [ -n "${REQUESTED_STAMP}" ]; then
        local exact="${BACKUP_DIR}/${prefix}-${REQUESTED_STAMP}.tar.gz"
        [ -f "${exact}" ] && echo "${exact}"
        return 0
    fi
    find "${BACKUP_DIR}" -maxdepth 1 -name "${prefix}-*.tar.gz" | sort | tail -n 1
}

SQLITE_ARCHIVE="$(find_archive sqlite-data)"
LOGS_ARCHIVE="$(find_archive logs)"
LETSENCRYPT_ARCHIVE="$(find_archive letsencrypt)"
CONFIG_ARCHIVE="$(find_archive config)"

if [ -z "${SQLITE_ARCHIVE}" ] && [ -z "${LOGS_ARCHIVE}" ] && [ -z "${LETSENCRYPT_ARCHIVE}" ] && [ -z "${CONFIG_ARCHIVE}" ]; then
    if [ -n "${REQUESTED_STAMP}" ]; then
        log_error "no backup archives found for stamp ${REQUESTED_STAMP} in ${BACKUP_DIR}"
    else
        log_error "no backup archives found in ${BACKUP_DIR} - nothing to restore"
    fi
    exit 1
fi

log_info "==> Restore plan:"
[ -n "${SQLITE_ARCHIVE}" ]      && log_info "    sqlite database <- $(basename "${SQLITE_ARCHIVE}")"
[ -n "${LOGS_ARCHIVE}" ]        && log_info "    logs            <- $(basename "${LOGS_ARCHIVE}")"
[ -n "${LETSENCRYPT_ARCHIVE}" ] && log_info "    TLS certs       <- $(basename "${LETSENCRYPT_ARCHIVE}")"
[ -n "${CONFIG_ARCHIVE}" ]      && log_info "    config (.env, nginx/) <- $(basename "${CONFIG_ARCHIVE}")"

if [ "${ASSUME_YES}" -ne 1 ]; then
    log_warn "This OVERWRITES the current database, logs, certificates, and config with the above."
    read -r -p "Continue? [y/N] " REPLY
    case "${REPLY}" in
        [yY]|[yY][eE][sS]) ;;
        *) log_info "Aborted."; exit 1 ;;
    esac
fi

log_info "--> Stopping the app (and nginx, if present) before restoring"
compose stop "${APP_CONTAINER}" 2>/dev/null || true
compose stop "${NGINX_CONTAINER}" 2>/dev/null || true

restore_volume() {
    local volume_name="$1"
    local archive_path="$2"

    if [ -z "${archive_path}" ]; then
        return 0
    fi
    if ! docker volume inspect "${volume_name}" >/dev/null 2>&1; then
        docker volume create "${volume_name}" >/dev/null
    fi

    docker run --rm \
        -v "${volume_name}:/data" \
        -v "${BACKUP_DIR}:/backup:ro" \
        alpine sh -c "rm -rf /data/* /data/..?* /data/.[!.]* 2>/dev/null; tar xzf /backup/$(basename "${archive_path}") -C /data"
    log_success "restored ${volume_name} from $(basename "${archive_path}")"
}

restore_volume "claude-x-bot-sqlite-data" "${SQLITE_ARCHIVE}"
restore_volume "claude-x-bot-logs" "${LOGS_ARCHIVE}"
restore_volume "claude-x-bot-letsencrypt" "${LETSENCRYPT_ARCHIVE}"

if [ -n "${CONFIG_ARCHIVE}" ]; then
    log_info "--> Restoring config to ${REPO_ROOT}"
    tar xzf "${CONFIG_ARCHIVE}" -C "${REPO_ROOT}"
    log_success "restored config from $(basename "${CONFIG_ARCHIVE}")"
fi

log_info "--> Starting the stack back up"
compose up -d

log_info "--> Waiting for the app's health endpoint"
if wait_for_http_200 "${APP_HEALTH_URL}" 20 3; then
    log_success "==> Restore complete and the app is healthy."
else
    log_error "Restore finished but the health check did not pass - check logs:"
    compose logs --tail 50 "${APP_CONTAINER}" || true
    exit 1
fi
