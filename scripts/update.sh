#!/usr/bin/env bash
# Update an already-running Claude X Bot deployment: back up first, build the
# new image while the old one keeps serving traffic, then swap only the app
# container - with an automatic rollback if the new version fails its
# health check.
#
# Usage:
#   ./scripts/update.sh
#   COMPOSE_FILE=docker-compose.yml ./scripts/update.sh
#
# On "zero-downtime": with a single app instance behind Nginx (deliberate -
# this app's tweet monitor/reply worker/token refresh run as a single
# in-process scheduler that must never run twice against the same X
# account, so we don't run two app instances to eliminate the swap gap), the
# few seconds it takes the recreated container to become healthy again is
# not literally zero downtime at the TCP level. What this script actually
# guarantees: the OLD container keeps serving every request through the
# entire (slow) image build, the swap itself is the only interruption, it's
# backed up first, and it's health-checked with an automatic rollback to the
# previous image if the new one doesn't come up healthy. See docs/RELEASE.md.

set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

require_cmd docker
require_cmd curl
require_repo_root

log_info "==> Updating Claude X Bot (compose file: ${COMPOSE_FILE})"

validate_env_file

log_info "--> Backing up current state before touching anything"
"${LIB_DIR}/backup.sh"

PREVIOUS_IMAGE_ID="$(docker inspect --format='{{.Image}}' "${APP_CONTAINER}" 2>/dev/null || true)"
if [ -n "${PREVIOUS_IMAGE_ID}" ]; then
    log_info "--> Current image recorded for rollback: ${PREVIOUS_IMAGE_ID}"
else
    log_warn "No running ${APP_CONTAINER} container found - nothing to roll back to if the update fails."
fi

log_info "--> Pulling latest repository"
if [ -d .git ]; then
    git fetch --quiet origin
    git pull --ff-only
    log_success "Repository up to date: $(git rev-parse --short HEAD)"
else
    log_warn "Not a git checkout - updating the working tree in place."
fi

log_info "--> Building the new app image (old container keeps serving traffic during this)"
compose build "${APP_CONTAINER}"

log_info "--> Swapping in the new app container"
compose up -d --no-deps "${APP_CONTAINER}"

log_info "--> Waiting for the new container's health endpoint"
if wait_for_http_200 "${APP_HEALTH_URL}" 20 3; then
    log_success "New version is healthy. Update complete."
    compose ps
    exit 0
fi

log_error "New version failed its health check."
compose logs --tail 80 "${APP_CONTAINER}" || true

if [ -z "${PREVIOUS_IMAGE_ID}" ]; then
    log_error "No previous image recorded - cannot auto-rollback. Investigate manually, or run scripts/restore.sh."
    exit 1
fi

APP_IMAGE_TAG="$(compose config --images "${APP_CONTAINER}")"
log_warn "--> Rolling back ${APP_IMAGE_TAG} to the previous image (${PREVIOUS_IMAGE_ID})"
docker tag "${PREVIOUS_IMAGE_ID}" "${APP_IMAGE_TAG}"
# No --build here: retagging the old image back onto the tag the compose
# file expects means `up` finds it already present and uses it as-is.
compose up -d --no-deps "${APP_CONTAINER}"

if wait_for_http_200 "${APP_HEALTH_URL}" 20 3; then
    log_warn "Rolled back successfully. The new version's image was NOT removed - fix it and try again."
    exit 1
else
    log_error "Rollback also failed its health check. Manual intervention required - see docs/RELEASE.md#rollback-procedure."
    exit 1
fi
