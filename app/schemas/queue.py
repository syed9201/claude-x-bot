"""Pydantic schemas for the queue engine endpoints."""

from datetime import datetime

from pydantic import BaseModel, field_serializer

from app.models.reply_queue import QueueStatus, QueueType
from app.utils.datetime import ensure_utc


class QueueItemResponse(BaseModel):
    """A single reply_queue row, as returned by GET /queue and friends."""

    id: int
    queue_type: QueueType
    tweet_id: str | None
    reply_id: int | None
    priority: int
    status: QueueStatus
    attempts: int
    max_attempts: int
    scheduled_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    last_error: str | None
    created_at: datetime
    updated_at: datetime

    @field_serializer("scheduled_at", "started_at", "completed_at", "created_at", "updated_at")
    def _serialize_timestamp(self, value: datetime | None) -> str | None:
        if value is None:
            return None
        return ensure_utc(value).isoformat().replace("+00:00", "Z")


class QueueStatsResponse(BaseModel):
    """Output of GET /queue/stats: item counts by status, across all queue types."""

    pending: int
    processing: int
    completed: int
    failed: int
