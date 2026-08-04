#!/usr/bin/env bash
# Check every layer of a running Claude X Bot deployment: Docker, Nginx,
# FastAPI, OAuth, the Monitoring endpoint, and the scheduler - and print a
# pass/fail report. Exits non-zero if anything is unhealthy, so it's safe to
# use in cron (`*/5 * * * * .../scripts/healthcheck.sh || mail -s alert ...`)
# or as a manual post-deploy sanity check.
#
# Usage:
#   ./scripts/healthcheck.sh
#   COMPOSE_FILE=docker-compose.yml ./scripts/healthcheck.sh   # no nginx to check

set -uo pipefail   # deliberately NOT -e: this script's job is to keep checking
                    # every layer even after an earlier one fails, then report
                    # all of them together.
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

require_cmd docker
require_cmd curl
require_repo_root

PASS_COUNT=0
FAIL_COUNT=0
WARN_COUNT=0

pass() { PASS_COUNT=$((PASS_COUNT + 1)); printf "  ${COLOR_GREEN}[PASS]${COLOR_RESET} %s\n" "$1"; }
fail() { FAIL_COUNT=$((FAIL_COUNT + 1)); printf "  ${COLOR_RED}[FAIL]${COLOR_RESET} %s\n" "$1"; }
warn() { WARN_COUNT=$((WARN_COUNT + 1)); printf "  ${COLOR_YELLOW}[WARN]${COLOR_RESET} %s\n" "$1"; }

HAVE_JQ=0
command -v jq >/dev/null 2>&1 && HAVE_JQ=1

# Extract a top-level (or dotted-path, jq-style) JSON field with jq if
# available, otherwise a best-effort grep fallback for simple string/bool
# fields - good enough for the flat-ish fields this script reads, not a
# general JSON parser.
json_field() {
    local json="$1" path="$2"
    if [ "${HAVE_JQ}" -eq 1 ]; then
        echo "${json}" | jq -r "${path} // \"\"" 2>/dev/null
    else
        local key
        key="$(echo "${path}" | sed 's/^\.//' | tr '.' '_')"
        echo "${json}" | grep -oE "\"${key##*_}\"[[:space:]]*:[[:space:]]*\"?[a-zA-Z0-9_.]+\"?" | head -1 | sed -E 's/.*:[[:space:]]*"?([a-zA-Z0-9_.]+)"?/\1/'
    fi
}

echo "==> Claude X Bot health check (compose file: ${COMPOSE_FILE})"
echo ""

# --- 1. Docker -----------------------------------------------------------------

echo "-- Docker --"
if docker info >/dev/null 2>&1; then
    pass "Docker daemon is reachable"
else
    fail "Docker daemon is not reachable (is it running? are you in the docker group?)"
fi

APP_STATE="$(docker inspect --format='{{.State.Status}}' "${APP_CONTAINER}" 2>/dev/null || echo "missing")"
if [ "${APP_STATE}" = "running" ]; then
    pass "Container '${APP_CONTAINER}' is running"
else
    fail "Container '${APP_CONTAINER}' is not running (state: ${APP_STATE})"
fi

APP_HEALTH_STATE="$(docker inspect --format='{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "${APP_CONTAINER}" 2>/dev/null || echo "missing")"
case "${APP_HEALTH_STATE}" in
    healthy) pass "Docker healthcheck for '${APP_CONTAINER}': healthy" ;;
    none)    warn "Container '${APP_CONTAINER}' has no Docker healthcheck configured" ;;
    missing) fail "Could not read health state for '${APP_CONTAINER}' (container missing?)" ;;
    *)       fail "Docker healthcheck for '${APP_CONTAINER}': ${APP_HEALTH_STATE}" ;;
esac

# --- 2. Nginx --------------------------------------------------------------------

echo ""
echo "-- Nginx --"
NGINX_STATE="$(docker inspect --format='{{.State.Status}}' "${NGINX_CONTAINER}" 2>/dev/null || echo "missing")"
if [ "${NGINX_STATE}" = "missing" ]; then
    warn "Container '${NGINX_CONTAINER}' not found - skipping (expected if ${COMPOSE_FILE} runs the app without Nginx)"
elif [ "${NGINX_STATE}" = "running" ]; then
    pass "Container '${NGINX_CONTAINER}' is running"
    NGINX_HEALTH_STATE="$(docker inspect --format='{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "${NGINX_CONTAINER}" 2>/dev/null || echo "missing")"
    case "${NGINX_HEALTH_STATE}" in
        healthy) pass "Docker healthcheck for '${NGINX_CONTAINER}': healthy" ;;
        none)    warn "Container '${NGINX_CONTAINER}' has no Docker healthcheck configured" ;;
        *)       fail "Docker healthcheck for '${NGINX_CONTAINER}': ${NGINX_HEALTH_STATE}" ;;
    esac
else
    fail "Container '${NGINX_CONTAINER}' is not running (state: ${NGINX_STATE})"
fi

# --- 3. FastAPI --------------------------------------------------------------------

echo ""
echo "-- FastAPI (${APP_HEALTH_URL}) --"
if HEALTH_BODY="$(curl --silent --show-error --fail --max-time 5 "${APP_HEALTH_URL}")"; then
    pass "GET /health returned 200: ${HEALTH_BODY}"
else
    fail "GET /health did not return 200 (is the app up? correct port?)"
fi

# --- 4. OAuth ------------------------------------------------------------------------

echo ""
echo "-- OAuth (/auth/status) --"
AUTH_URL="${AUTH_STATUS_URL:-http://127.0.0.1:8000/auth/status}"
if AUTH_BODY="$(curl --silent --show-error --fail --max-time 5 "${AUTH_URL}")"; then
    AUTHENTICATED="$(json_field "${AUTH_BODY}" ".authenticated")"
    if [ "${AUTHENTICATED}" = "true" ]; then
        pass "X OAuth is authenticated"
    else
        fail "X OAuth is NOT authenticated - re-authorize from /dashboard/settings (response: ${AUTH_BODY})"
    fi
else
    fail "GET /auth/status was not reachable"
fi

# --- 5. Monitoring endpoint (also feeds the Scheduler check below) -----------------

echo ""
echo "-- Monitoring (/monitoring/status) --"
MONITORING_URL="${MONITORING_STATUS_URL:-http://127.0.0.1:8000/monitoring/status}"
MONITORING_REACHABLE=0
if MONITORING_BODY="$(curl --silent --show-error --fail --max-time 5 "${MONITORING_URL}")"; then
    MONITORING_REACHABLE=1
    pass "GET /monitoring/status is reachable"

    OVERALL="$(json_field "${MONITORING_BODY}" ".overall")"
    case "${OVERALL}" in
        healthy) pass "Overall status: healthy" ;;
        warning) warn "Overall status: warning" ;;
        offline) fail "Overall status: offline" ;;
        *)       warn "Overall status: unknown/unparsed (${OVERALL:-empty}) - install jq for reliable parsing" ;;
    esac

    if [ "${HAVE_JQ}" -eq 1 ]; then
        QUEUE_STATUS="$(echo "${MONITORING_BODY}" | jq -r '.queue.status // ""')"
        WORKER_STATUS="$(echo "${MONITORING_BODY}" | jq -r '.worker.status // ""')"
    else
        warn "jq not installed - queue/worker sub-status checks are skipped (see docs/VPS_SETUP.md)"
        QUEUE_STATUS=""
        WORKER_STATUS=""
    fi

    if [ -n "${QUEUE_STATUS}" ]; then
        [ "${QUEUE_STATUS}" = "offline" ] && fail "Queue engine: ${QUEUE_STATUS}" || pass "Queue engine: ${QUEUE_STATUS}"
    fi
    if [ -n "${WORKER_STATUS}" ]; then
        [ "${WORKER_STATUS}" = "offline" ] && fail "Reply worker: ${WORKER_STATUS}" || pass "Reply worker: ${WORKER_STATUS}"
    fi
else
    fail "GET /monitoring/status was not reachable"
fi

# --- 6. Scheduler (from the same /monitoring/status response, reported separately) --

echo ""
echo "-- Scheduler --"
if [ "${MONITORING_REACHABLE}" -eq 1 ] && [ "${HAVE_JQ}" -eq 1 ]; then
    SCHEDULER_STATUS="$(echo "${MONITORING_BODY}" | jq -r '.scheduler.status // ""')"
    if [ -n "${SCHEDULER_STATUS}" ]; then
        [ "${SCHEDULER_STATUS}" = "healthy" ] && pass "Scheduler: healthy" || fail "Scheduler: ${SCHEDULER_STATUS}"
    else
        warn "Scheduler status not present in /monitoring/status response"
    fi
elif [ "${MONITORING_REACHABLE}" -eq 1 ]; then
    warn "jq not installed - cannot parse scheduler status (see docs/VPS_SETUP.md)"
else
    fail "Cannot check scheduler status - /monitoring/status was not reachable"
fi

# --- Summary -----------------------------------------------------------------------

echo ""
echo "==> ${PASS_COUNT} passed, ${WARN_COUNT} warned, ${FAIL_COUNT} failed"

if [ "${FAIL_COUNT}" -gt 0 ]; then
    exit 1
fi
exit 0
