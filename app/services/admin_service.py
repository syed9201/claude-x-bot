"""Admin service: aggregates cross-cutting system state for the admin backend API.

Composes existing services rather than re-deriving their logic — `DashboardService`
for connection/config status, `QueueService` for queue stats, `TokenManager` for
the X auth health check, and the process-wide scheduler for job/run state — plus
a handful of trivial, non-business read queries (latest OAuth tokens, latest reply
drafts) that no existing service already exposes.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Annotated

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.logger import logger
from app.db.database import get_db
from app.models.oauth_token import OAuthToken
from app.models.reply_draft import ReplyDraft
from app.scheduler.scheduler import get_scheduler
from app.services.dashboard_service import DashboardService, get_dashboard_service
from app.services.queue_service import QueueService, get_queue_service
from app.services.token_manager import AuthenticationRequiredException, TokenManager, get_token_manager
from app.utils.datetime import ensure_utc

DEFAULT_ACTIVITY_LIMIT = 10
ERROR_LOG_LEVELS = ("ERROR", "CRITICAL")


@dataclass
class ReplyStats:
    """Reply draft counts by status."""

    drafts: int
    approved: int
    rejected: int
    posted: int


@dataclass
class AdminDashboard:
    """The single glanceable admin overview."""

    twitter_connected: bool
    claude_connected: bool
    scheduler_running: bool
    queue: dict[str, int]
    reply_stats: ReplyStats


@dataclass
class DatabaseStatus:
    """Database connectivity, checked live against the request's own session."""

    connected: bool
    dialect: str


@dataclass
class SchedulerJob:
    """A single registered background job."""

    id: str
    next_run_time: datetime | None


@dataclass
class SchedulerStatus:
    """Scheduler running state and its registered jobs."""

    running: bool
    jobs: list[SchedulerJob]


@dataclass
class AdminSystem:
    """Application, database, scheduler, and queue state."""

    app_name: str
    app_version: str
    environment: str
    database: DatabaseStatus
    scheduler: SchedulerStatus
    queue: dict[str, int]


@dataclass
class AdminHealth:
    """Overall health plus each dependency checked."""

    healthy: bool
    twitter: bool
    claude: bool
    database: bool


@dataclass
class OAuthActivity:
    """The most recent state of a stored OAuth2 token."""

    provider: str
    connected: bool
    expires_at: datetime
    updated_at: datetime


@dataclass
class ReplyActivity:
    """A recently generated reply draft."""

    id: int
    tweet_id: str | None
    status: str
    created_at: datetime


@dataclass
class QueueActivity:
    """A recent reply_queue item."""

    id: int
    queue_type: str
    status: str
    attempts: int
    last_error: str | None
    updated_at: datetime


@dataclass
class ErrorActivity:
    """A single error/critical line tailed from the application log."""

    message: str


@dataclass
class SchedulerActivity:
    """A registered background job's next scheduled run."""

    id: str
    next_run_time: datetime | None


@dataclass
class AdminActivity:
    """The latest activity across every subsystem."""

    oauth: list[OAuthActivity]
    replies: list[ReplyActivity]
    queue: list[QueueActivity]
    errors: list[ErrorActivity]
    scheduler: list[SchedulerActivity]


class AdminService:
    """Read-only aggregation for the admin backend API. Never mutates state."""

    def __init__(
        self,
        db: Session,
        dashboard_service: DashboardService,
        queue_service: QueueService,
        token_manager: TokenManager,
        scheduler: BackgroundScheduler,
    ) -> None:
        self._db = db
        self._dashboard_service = dashboard_service
        self._queue_service = queue_service
        self._token_manager = token_manager
        self._scheduler = scheduler

    def get_dashboard(self) -> AdminDashboard:
        """Build the single glanceable admin overview."""
        summary = self._dashboard_service.get_summary()
        return AdminDashboard(
            twitter_connected=summary.twitter_connected,
            claude_connected=summary.claude_configured,
            scheduler_running=self._scheduler.running,
            queue=self._queue_service.stats(),
            reply_stats=ReplyStats(
                drafts=summary.pending_count,
                approved=summary.approved_count,
                rejected=summary.rejected_count,
                posted=summary.posted_count,
            ),
        )

    def get_system(self) -> AdminSystem:
        """Report application identity plus live database/scheduler/queue state."""
        return AdminSystem(
            app_name=settings.APP_NAME,
            app_version=settings.APP_VERSION,
            environment=settings.ENVIRONMENT,
            database=self._check_database(),
            scheduler=SchedulerStatus(running=self._scheduler.running, jobs=self._scheduler_jobs()),
            queue=self._queue_service.stats(),
        )

    def get_health(self) -> AdminHealth:
        """Run a live check against each external dependency and roll up overall health."""
        database_status = self._check_database()
        twitter_ok = self._check_twitter()
        claude_ok = self._dashboard_service.get_summary().claude_configured

        return AdminHealth(
            healthy=database_status.connected and twitter_ok and claude_ok,
            twitter=twitter_ok,
            claude=claude_ok,
            database=database_status.connected,
        )

    def get_activity(self, *, limit: int = DEFAULT_ACTIVITY_LIMIT) -> AdminActivity:
        """Return the latest activity across OAuth, replies, the queue, errors, and the scheduler."""
        return AdminActivity(
            oauth=self._recent_oauth(limit),
            replies=self._recent_replies(limit),
            queue=self._recent_queue(limit),
            errors=self._recent_errors(limit),
            scheduler=[SchedulerActivity(id=job.id, next_run_time=job.next_run_time) for job in self._scheduler_jobs()],
        )

    def _scheduler_jobs(self) -> list[SchedulerJob]:
        return [SchedulerJob(id=job.id, next_run_time=job.next_run_time) for job in self._scheduler.get_jobs()]

    def _check_database(self) -> DatabaseStatus:
        dialect = self._db.get_bind().dialect.name
        try:
            self._db.execute(select(1))
            return DatabaseStatus(connected=True, dialect=dialect)
        except SQLAlchemyError as exc:
            logger.error(f"Admin health check: database connectivity check failed: {exc}")
            return DatabaseStatus(connected=False, dialect=dialect)

    def _check_twitter(self) -> bool:
        try:
            token = self._token_manager.get_token_status()
        except AuthenticationRequiredException as exc:
            logger.warning(f"Admin health check: X authentication unavailable: {exc}")
            return False
        return bool(token.refresh_token)

    def _recent_oauth(self, limit: int) -> list[OAuthActivity]:
        tokens = self._db.scalars(select(OAuthToken).order_by(OAuthToken.updated_at.desc()).limit(limit))
        now = datetime.now(timezone.utc)
        return [
            OAuthActivity(
                provider=token.provider,
                connected=ensure_utc(token.expires_at) > now,
                expires_at=ensure_utc(token.expires_at),
                updated_at=ensure_utc(token.updated_at),
            )
            for token in tokens
        ]

    def _recent_replies(self, limit: int) -> list[ReplyActivity]:
        drafts = self._db.scalars(
            select(ReplyDraft).order_by(ReplyDraft.created_at.desc(), ReplyDraft.id.desc()).limit(limit)
        )
        return [
            ReplyActivity(
                id=draft.id,
                tweet_id=draft.tweet_id,
                status=draft.status.value,
                created_at=ensure_utc(draft.created_at),
            )
            for draft in drafts
        ]

    def _recent_queue(self, limit: int) -> list[QueueActivity]:
        items = self._queue_service.list_items(limit=limit)
        return [
            QueueActivity(
                id=item.id,
                queue_type=item.queue_type.value,
                status=item.status.value,
                attempts=item.attempts,
                last_error=item.last_error,
                updated_at=ensure_utc(item.updated_at),
            )
            for item in items
        ]

    def _recent_errors(self, limit: int) -> list[ErrorActivity]:
        lines = DashboardService.list_recent_logs()
        error_lines = [line for line in lines if any(f"| {level}" in line for level in ERROR_LOG_LEVELS)]
        return [ErrorActivity(message=line) for line in error_lines[-limit:]]


def get_admin_service(
    db: Annotated[Session, Depends(get_db)],
    dashboard_service: Annotated[DashboardService, Depends(get_dashboard_service)],
    queue_service: Annotated[QueueService, Depends(get_queue_service)],
    token_manager: Annotated[TokenManager, Depends(get_token_manager)],
    scheduler: Annotated[BackgroundScheduler, Depends(get_scheduler)],
) -> AdminService:
    """FastAPI dependency that provides a request-scoped AdminService."""
    return AdminService(
        db=db,
        dashboard_service=dashboard_service,
        queue_service=queue_service,
        token_manager=token_manager,
        scheduler=scheduler,
    )
