"""Pydantic schemas for the admin backend API (GET /admin/*)."""

from datetime import datetime, timezone

from pydantic import BaseModel, field_serializer

from app.schemas.queue import QueueStatsResponse


def _serialize_utc(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class ReplyStatsResponse(BaseModel):
    """Reply draft counts by status, as returned in GET /admin/dashboard."""

    drafts: int
    approved: int
    rejected: int
    posted: int


class AdminDashboardResponse(BaseModel):
    """Output of GET /admin/dashboard: the single glanceable admin overview."""

    twitter_connected: bool
    claude_connected: bool
    scheduler_running: bool
    queue: QueueStatsResponse
    reply_stats: ReplyStatsResponse


class DatabaseStatusResponse(BaseModel):
    """Database connectivity, as reported in GET /admin/system."""

    connected: bool
    dialect: str


class SchedulerJobResponse(BaseModel):
    """A single registered background job, as reported in GET /admin/system."""

    id: str
    next_run_time: datetime | None

    @field_serializer("next_run_time")
    def _serialize_next_run_time(self, value: datetime | None) -> str | None:
        return _serialize_utc(value)


class SchedulerStatusResponse(BaseModel):
    """Scheduler running state and its registered jobs, as reported in GET /admin/system."""

    running: bool
    jobs: list[SchedulerJobResponse]


class AdminSystemResponse(BaseModel):
    """Output of GET /admin/system: application, database, scheduler, and queue state."""

    app_name: str
    app_version: str
    environment: str
    database: DatabaseStatusResponse
    scheduler: SchedulerStatusResponse
    queue: QueueStatsResponse


class AdminHealthResponse(BaseModel):
    """Output of GET /admin/health: overall health plus each dependency checked."""

    healthy: bool
    twitter: bool
    claude: bool
    database: bool


class OAuthActivityItem(BaseModel):
    """The most recent state of a stored OAuth2 token, as reported in GET /admin/activity."""

    provider: str
    connected: bool
    expires_at: datetime
    updated_at: datetime

    @field_serializer("expires_at", "updated_at")
    def _serialize_timestamp(self, value: datetime) -> str | None:
        return _serialize_utc(value)


class ReplyActivityItem(BaseModel):
    """A recently generated reply draft, as reported in GET /admin/activity."""

    id: int
    tweet_id: str | None
    status: str
    created_at: datetime

    @field_serializer("created_at")
    def _serialize_created_at(self, value: datetime) -> str | None:
        return _serialize_utc(value)


class QueueActivityItem(BaseModel):
    """A recent reply_queue item, as reported in GET /admin/activity."""

    id: int
    queue_type: str
    status: str
    attempts: int
    last_error: str | None
    updated_at: datetime

    @field_serializer("updated_at")
    def _serialize_updated_at(self, value: datetime) -> str | None:
        return _serialize_utc(value)


class ErrorActivityItem(BaseModel):
    """A single error/critical line tailed from the application log."""

    message: str


class SchedulerActivityItem(BaseModel):
    """A registered background job's next scheduled run, as reported in GET /admin/activity."""

    id: str
    next_run_time: datetime | None

    @field_serializer("next_run_time")
    def _serialize_next_run_time(self, value: datetime | None) -> str | None:
        return _serialize_utc(value)


class AdminActivityResponse(BaseModel):
    """Output of GET /admin/activity: the latest activity across every subsystem."""

    oauth: list[OAuthActivityItem]
    replies: list[ReplyActivityItem]
    queue: list[QueueActivityItem]
    errors: list[ErrorActivityItem]
    scheduler: list[SchedulerActivityItem]
