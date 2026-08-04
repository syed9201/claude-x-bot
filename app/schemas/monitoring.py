"""Pydantic schemas for the production monitoring dashboard's JSON endpoints."""

from datetime import datetime, timezone

from pydantic import BaseModel, field_serializer


def _serialize_utc(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class HealthCardResponse(BaseModel):
    """One Part-1 status card."""

    name: str
    status: str
    message: str
    last_checked: datetime
    response_time_ms: float | None

    @field_serializer("last_checked")
    def _serialize_last_checked(self, value: datetime) -> str | None:
        return _serialize_utc(value)


class LastReplyEventResponse(BaseModel):
    at: datetime
    tweet_id: str | None
    detail: str | None

    @field_serializer("at")
    def _serialize_at(self, value: datetime) -> str | None:
        return _serialize_utc(value)


class WorkerMonitorResponse(BaseModel):
    """Part 2: the live worker monitor panel."""

    running: bool
    current_job: str | None
    jobs_processed: int
    jobs_failed: int
    retries: int
    average_processing_time_ms: float | None
    last_successful_reply: LastReplyEventResponse | None
    last_failed_reply: LastReplyEventResponse | None
    current_queue_size: int


class ClaudeApiHealthResponse(BaseModel):
    """Part 3: Claude API health."""

    authenticated: bool
    latency_ms: float | None
    last_request_at: datetime | None
    last_error: str | None

    @field_serializer("last_request_at")
    def _serialize_last_request_at(self, value: datetime | None) -> str | None:
        return _serialize_utc(value)


class TwitterApiHealthResponse(BaseModel):
    """Part 3: X (Twitter) API health."""

    authenticated: bool
    rate_limit_remaining: int | None
    rate_limit_reset: datetime | None
    last_api_call_at: datetime | None
    last_error: str | None

    @field_serializer("rate_limit_reset", "last_api_call_at")
    def _serialize_timestamp(self, value: datetime | None) -> str | None:
        return _serialize_utc(value)


class QueueHealthResponse(BaseModel):
    """Part 4: queue health."""

    pending: int
    processing: int
    completed: int
    failed: int
    dead_letter_queue: int
    retry_queue: int
    oldest_pending_item_at: datetime | None
    average_queue_wait_seconds: float | None

    @field_serializer("oldest_pending_item_at")
    def _serialize_oldest_pending_item_at(self, value: datetime | None) -> str | None:
        return _serialize_utc(value)


class SystemHealthResponse(BaseModel):
    """Part 5: system health."""

    uptime_seconds: float
    process_id: int
    version: str
    environment: str
    database_size_bytes: int
    log_directory_size_bytes: int
    memory_usage_mb: float
    cpu_usage_percent: float
    python_version: str
    operating_system: str


class MemorySummaryResponse(BaseModel):
    usage_mb: float


class CpuSummaryResponse(BaseModel):
    usage_percent: float


class DiskSummaryResponse(BaseModel):
    database_size_bytes: int
    log_directory_size_bytes: int


class MonitoringStatusResponse(BaseModel):
    """GET /monitoring/status: Database, Worker, Scheduler, Twitter, Claude, OAuth,
    Queue, Memory, CPU, Disk, Version, Uptime, Timestamp - plus the richer per-part
    detail (worker_monitor / claude_api / twitter_api / queue_health / system)."""

    overall: str
    timestamp: datetime
    database: HealthCardResponse
    worker: HealthCardResponse
    scheduler: HealthCardResponse
    twitter: HealthCardResponse
    claude: HealthCardResponse
    oauth: HealthCardResponse
    queue: HealthCardResponse
    memory: MemorySummaryResponse
    cpu: CpuSummaryResponse
    disk: DiskSummaryResponse
    version: str
    uptime_seconds: float
    worker_monitor: WorkerMonitorResponse
    claude_api: ClaudeApiHealthResponse
    twitter_api: TwitterApiHealthResponse
    queue_health: QueueHealthResponse
    system: SystemHealthResponse

    @field_serializer("timestamp")
    def _serialize_timestamp(self, value: datetime) -> str | None:
        return _serialize_utc(value)


class AlertResponse(BaseModel):
    """Part 6: a single alert."""

    severity: str
    time: datetime
    message: str
    resolution_hint: str

    @field_serializer("time")
    def _serialize_time(self, value: datetime) -> str | None:
        return _serialize_utc(value)


class AlertsResponse(BaseModel):
    """GET /monitoring/alerts."""

    alerts: list[AlertResponse]


class LogEntryResponse(BaseModel):
    """Part 7: a single filtered log line."""

    level: str
    category: str
    message: str


class LogsResponse(BaseModel):
    """GET /monitoring/logs."""

    logs: list[LogEntryResponse]
