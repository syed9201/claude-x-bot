#!/usr/bin/env bash
# Deploy Claude X Bot: pull the latest code, validate config, bring the stack
# up, and verify it's actually healthy before declaring success.
#
# Usage:
#   ./scripts/deploy.sh                              # uses docker-compose.prod.yml
#   COMPOSE_FILE=docker-compose.yml ./scripts/deploy.sh
#
# Intended for first deploy AND redeploys alike. For an already-running
# production stack where you want to minimize the gap between old and new
# code, use scripts/update.sh instead (it backs up first and can roll back
# automatically if the new version fails its health check).

set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

require_cmd docker
require_cmd git
require_cmd curl
require_repo_root

log_info "==> Deploying Claude X Bot (compose file: ${COMPOSE_FILE})"

log_info "--> Pulling latest repository"
if [ -d .git ]; then
    git fetch --quiet origin
    git pull --ff-only
    log_success "Repository up to date: $(git rev-parse --short HEAD)"
else
    log_warn "Not a git checkout (no .git directory) - skipping git pull. Deploying working tree as-is."
fi

log_info "--> Validating .env"
validate_env_file

log_info "--> Pulling upstream images (nginx/certbot; the app image is built locally)"
compose pull --ignore-buildable

log_info "--> Building and starting the stack"
compose up -d --build

log_info "--> Waiting for the app's health endpoint (${APP_HEALTH_URL})"
if wait_for_http_200 "${APP_HEALTH_URL}" 20 3; then
    log_success "Health check passed - deploy complete."
else
    log_error "Health check did not pass within the timeout."
    log_error "Recent app logs:"
    compose logs --tail 50 "${APP_CONTAINER}" || true
    exit 1
fi

log_info "--> Container status"
compose ps
