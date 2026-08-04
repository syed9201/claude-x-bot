"""Pydantic schemas for the reply worker status and control-panel endpoints."""

from datetime import datetime, timezone

from pydantic import BaseModel, field_serializer


def _serialize_utc(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class WorkerStatusResponse(BaseModel):
    """Current running state and cumulative stats of the reply worker."""

    running: bool
    last_run: datetime | None
    processed: int
    failed: int
    retries: int

    @field_serializer("last_run")
    def _serialize_last_run(self, value: datetime | None) -> str | None:
        return _serialize_utc(value)


class WorkerConfigResponse(BaseModel):
    """The reply worker's current runtime configuration, as returned by GET/POST /worker/config."""

    dry_run: bool
    paused: bool
    updated_at: datetime
    updated_by: str | None
    paused_at: datetime | None
    paused_by: str | None

    @field_serializer("updated_at", "paused_at")
    def _serialize_timestamp(self, value: datetime | None) -> str | None:
        return _serialize_utc(value)


class UpdateWorkerConfigRequest(BaseModel):
    """Input to POST /worker/config."""

    dry_run: bool
    changed_by: str | None = None


class WorkerActionRequest(BaseModel):
    """Optional input to POST /worker/stop, /worker/start, and /worker/retry-failed."""

    actor: str | None = None


class RetryFailedResponse(BaseModel):
    """Output of POST /worker/retry-failed."""

    retried: int


class WorkerEventResponse(BaseModel):
    """A single reply-worker activity event, as listed on /dashboard/worker."""

    id: int
    created_at: datetime
    action: str
    tweet_id: str | None
    result: str
    duration_ms: float | None
    mode: str
    error: str | None
    actor: str | None
    detail: str | None

    @field_serializer("created_at")
    def _serialize_created_at(self, value: datetime) -> str | None:
        return _serialize_utc(value)
