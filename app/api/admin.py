"""Admin backend API: read-only aggregated system state for the future admin dashboard.

Backend only — no HTML here (see `app/api/dashboard.py` for the server-rendered UI).
Every request through this router is logged via the router-level dependency below.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from app.core.logger import logger
from app.schemas.admin import (
    AdminActivityResponse,
    AdminDashboardResponse,
    AdminHealthResponse,
    AdminSystemResponse,
    DatabaseStatusResponse,
    ErrorActivityItem,
    OAuthActivityItem,
    QueueActivityItem,
    ReplyActivityItem,
    ReplyStatsResponse,
    SchedulerActivityItem,
    SchedulerJobResponse,
    SchedulerStatusResponse,
)
from app.schemas.queue import QueueStatsResponse
from app.services.admin_service import AdminService, get_admin_service


def _log_admin_request(request: Request) -> None:
    """Router-level dependency: log every admin request, regardless of which endpoint."""
    logger.info(f"Admin request: {request.method} {request.url.path}")


router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(_log_admin_request)])


@router.get("/dashboard", response_model=AdminDashboardResponse)
async def get_admin_dashboard(
    admin_service: Annotated[AdminService, Depends(get_admin_service)],
) -> AdminDashboardResponse:
    """Return the single glanceable admin overview: connections, scheduler, queue, reply stats."""
    dashboard = admin_service.get_dashboard()
    return AdminDashboardResponse(
        twitter_connected=dashboard.twitter_connected,
        claude_connected=dashboard.claude_connected,
        scheduler_running=dashboard.scheduler_running,
        queue=QueueStatsResponse(**dashboard.queue),
        reply_stats=ReplyStatsResponse(
            drafts=dashboard.reply_stats.drafts,
            approved=dashboard.reply_stats.approved,
            rejected=dashboard.reply_stats.rejected,
            posted=dashboard.reply_stats.posted,
        ),
    )


@router.get("/system", response_model=AdminSystemResponse)
async def get_admin_system(
    admin_service: Annotated[AdminService, Depends(get_admin_service)],
) -> AdminSystemResponse:
    """Return application identity plus live database, scheduler, and queue state."""
    system = admin_service.get_system()
    return AdminSystemResponse(
        app_name=system.app_name,
        app_version=system.app_version,
        environment=system.environment,
        database=DatabaseStatusResponse(connected=system.database.connected, dialect=system.database.dialect),
        scheduler=SchedulerStatusResponse(
            running=system.scheduler.running,
            jobs=[SchedulerJobResponse(id=job.id, next_run_time=job.next_run_time) for job in system.scheduler.jobs],
        ),
        queue=QueueStatsResponse(**system.queue),
    )


@router.get("/health", response_model=AdminHealthResponse)
async def get_admin_health(
    admin_service: Annotated[AdminService, Depends(get_admin_service)],
) -> AdminHealthResponse:
    """Run a live check against each external dependency and report overall health."""
    health = admin_service.get_health()
    return AdminHealthResponse(
        healthy=health.healthy, twitter=health.twitter, claude=health.claude, database=health.database
    )


@router.get("/activity", response_model=AdminActivityResponse)
async def get_admin_activity(
    admin_service: Annotated[AdminService, Depends(get_admin_service)],
    limit: Annotated[int, Query(ge=1, le=100)] = 10,
) -> AdminActivityResponse:
    """Return the latest activity across OAuth, replies, the queue, errors, and the scheduler."""
    activity = admin_service.get_activity(limit=limit)
    return AdminActivityResponse(
        oauth=[
            OAuthActivityItem(
                provider=item.provider,
                connected=item.connected,
                expires_at=item.expires_at,
                updated_at=item.updated_at,
            )
            for item in activity.oauth
        ],
        replies=[
            ReplyActivityItem(id=item.id, tweet_id=item.tweet_id, status=item.status, created_at=item.created_at)
            for item in activity.replies
        ],
        queue=[
            QueueActivityItem(
                id=item.id,
                queue_type=item.queue_type,
                status=item.status,
                attempts=item.attempts,
                last_error=item.last_error,
                updated_at=item.updated_at,
            )
            for item in activity.queue
        ],
        errors=[ErrorActivityItem(message=item.message) for item in activity.errors],
        scheduler=[
            SchedulerActivityItem(id=item.id, next_run_time=item.next_run_time) for item in activity.scheduler
        ],
    )
