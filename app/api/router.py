"""Top-level API router aggregating all versioned/unversioned routes."""

from fastapi import APIRouter

from app.api import (
    admin,
    approval,
    auth,
    claude,
    config,
    dashboard,
    dev,
    football,
    health,
    monitor,
    monitoring,
    queue,
    reply,
    twitter,
    worker,
)
from app.core.config import settings

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(config.router)
api_router.include_router(twitter.router)
api_router.include_router(auth.router)
api_router.include_router(monitor.router)
api_router.include_router(reply.router)
api_router.include_router(claude.router)
api_router.include_router(approval.router)
api_router.include_router(queue.router)
api_router.include_router(admin.router)
api_router.include_router(worker.router)
api_router.include_router(monitoring.router)
api_router.include_router(dashboard.router)
api_router.include_router(football.router)

if settings.ENVIRONMENT == "development":
    # Dev-only utility endpoints (e.g. POST /dev/seed-reply): not mounted at all
    # outside development, so there's no route for a production deployment to expose.
    api_router.include_router(dev.router)
