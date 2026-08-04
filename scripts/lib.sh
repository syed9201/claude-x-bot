#!/usr/bin/env bash
# Shared helpers for scripts/{deploy,update,backup,restore,healthcheck}.sh.
# Not a standalone script - sourced by the others: `source "$(dirname "$0")/lib.sh"`.

set -euo pipefail

# These scripts target a real Ubuntu VPS (this sprint's whole point) where
# this has no effect - MSYS_NO_PATHCONV is only read by Git-for-Windows' Git
# Bash. Without it, Git Bash auto-"corrects" `docker run -v` container-side
# paths like `/data` as if they were Windows paths, silently mounting the
# wrong thing (or nothing) - exported here so anyone testing these scripts
# from Git Bash on Windows gets a correct `docker run -v` without having to
# know that quirk exists.
export MSYS_NO_PATHCONV=1

# --- Paths -------------------------------------------------------------------

# Resolve the repo root from this file's own location, so every script works
# regardless of the caller's current working directory (cron jobs in
# particular never start in the repo checkout).
LIB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${LIB_DIR}/.." && pwd)"
BACKUP_DIR="${BACKUP_DIR:-${REPO_ROOT}/backups}"

# Which compose file to operate on - override with `COMPOSE_FILE=docker-compose.yml ./scripts/deploy.sh`.
COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.prod.yml}"

APP_CONTAINER="${APP_CONTAINER:-claude-x-bot}"
NGINX_CONTAINER="${NGINX_CONTAINER:-claude-x-bot-nginx}"
APP_HEALTH_URL="${APP_HEALTH_URL:-http://127.0.0.1:8000/health}"

BACKUP_RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-14}"

# --- Output --------------------------------------------------------------------

if [ -t 1 ]; then
    COLOR_RED='\033[0;31m'
    COLOR_GREEN='\033[0;32m'
    COLOR_YELLOW='\033[0;33m'
    COLOR_RESET='\033[0m'
else
    COLOR_RED=''
    COLOR_GREEN=''
    COLOR_YELLOW=''
    COLOR_RESET=''
fi

log_info()    { printf '%s\n' "$*"; }
log_success() { printf "${COLOR_GREEN}%s${COLOR_RESET}\n" "$*"; }
log_warn()    { printf "${COLOR_YELLOW}WARN: %s${COLOR_RESET}\n" "$*" >&2; }
log_error()   { printf "${COLOR_RED}ERROR: %s${COLOR_RESET}\n" "$*" >&2; }

# --- Preconditions -------------------------------------------------------------

require_cmd() {
    if ! command -v "$1" >/dev/null 2>&1; then
        log_error "required command not found: $1 (see docs/VPS_SETUP.md)"
        exit 1
    fi
}

require_repo_root() {
    cd "${REPO_ROOT}"
}

compose() {
    docker compose -f "${REPO_ROOT}/${COMPOSE_FILE}" "$@"
}

# Fail loudly if .env is missing or still has obvious template placeholders -
# a deploy against an unfilled .env fails in confusing ways much later
# (wrong Claude/X credentials) if this isn't caught up front.
validate_env_file() {
    local env_file="${REPO_ROOT}/.env"

    if [ ! -f "${env_file}" ]; then
        log_error ".env not found at ${env_file}"
        log_error "Copy .env.production.example to .env and fill in every value first."
        exit 1
    fi

    local placeholder_patterns=(
        "your-production-domain.example.com"
        "your-domain.example.com"
        "sk-ant-your-production-key-here"
        "admin@your-domain.example.com"
    )
    local found_placeholder=0
    for pattern in "${placeholder_patterns[@]}"; do
        if grep -q "${pattern}" "${env_file}"; then
            log_error ".env still contains the template placeholder: ${pattern}"
            found_placeholder=1
        fi
    done

    local required_vars=(ANTHROPIC_API_KEY X_CLIENT_ID X_CLIENT_SECRET X_BEARER_TOKEN X_ACCESS_TOKEN X_REFRESH_TOKEN X_REDIRECT_URI)
    for var in "${required_vars[@]}"; do
        if ! grep -qE "^${var}=.+" "${env_file}"; then
            log_error ".env is missing a value for required variable: ${var}"
            found_placeholder=1
        fi
    done

    if [ "${found_placeholder}" -ne 0 ]; then
        log_error ".env validation failed - fix the issues above before deploying."
        exit 1
    fi

    log_success ".env validation passed"
}

# Poll a URL until it returns HTTP 200, or give up after a timeout.
wait_for_http_200() {
    local url="$1"
    local attempts="${2:-20}"
    local delay_seconds="${3:-3}"

    local i
    for ((i = 1; i <= attempts; i++)); do
        if curl --silent --show-error --fail --max-time 5 --output /dev/null "${url}"; then
            return 0
        fi
        sleep "${delay_seconds}"
    done
    return 1
}
