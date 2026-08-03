"""Top-level API router aggregating all versioned/unversioned routes."""

from fastapi import APIRouter

from app.api import admin, approval, auth, claude, config, dashboard, health, monitor, queue, reply, twitter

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
api_router.include_router(dashboard.router)
