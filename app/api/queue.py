"""Queue engine inspection and management endpoints."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.models.reply_queue import QueueStatus, QueueType, ReplyQueueItem
from app.schemas.queue import QueueItemResponse, QueueStatsResponse
from app.services.queue_service import (
    InvalidQueueStateError,
    QueueItemNotFoundError,
    QueueService,
    get_queue_service,
)

router = APIRouter(prefix="/queue", tags=["queue"])


@router.get("", response_model=list[QueueItemResponse])
async def list_queue_items(
    queue_service: Annotated[QueueService, Depends(get_queue_service)],
    queue_type: QueueType | None = None,
    status_filter: Annotated[QueueStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[QueueItemResponse]:
    """Return queue items, newest first, optionally filtered by queue_type and/or status."""
    items = queue_service.list_items(queue_type=queue_type, status=status_filter, limit=limit)
    return [item_to_response(item) for item in items]


@router.get("/stats", response_model=QueueStatsResponse)
async def get_queue_stats(
    queue_service: Annotated[QueueService, Depends(get_queue_service)],
) -> QueueStatsResponse:
    """Return item counts by status, across all queue types."""
    return QueueStatsResponse(**queue_service.stats())


@router.get("/failed", response_model=list[QueueItemResponse])
async def list_failed_items(
    queue_service: Annotated[QueueService, Depends(get_queue_service)],
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[QueueItemResponse]:
    """Return dead-lettered items (the DLQ), newest first."""
    return [item_to_response(item) for item in queue_service.list_failed(limit=limit)]


@router.post("/retry/{item_id}", response_model=QueueItemResponse)
async def retry_queue_item(
    item_id: int,
    queue_service: Annotated[QueueService, Depends(get_queue_service)],
) -> QueueItemResponse:
    """Manually redrive a dead-lettered item back into pending processing."""
    try:
        item = queue_service.retry(item_id)
    except QueueItemNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except InvalidQueueStateError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return item_to_response(item)


@router.delete("/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_queue_item(
    item_id: int,
    queue_service: Annotated[QueueService, Depends(get_queue_service)],
) -> None:
    """Permanently remove a queue item."""
    try:
        queue_service.delete(item_id)
    except QueueItemNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


def item_to_response(item: ReplyQueueItem) -> QueueItemResponse:
    """Build the API response shape for a single ReplyQueueItem."""
    return QueueItemResponse(
        id=item.id,
        queue_type=item.queue_type,
        tweet_id=item.tweet_id,
        reply_id=item.reply_id,
        priority=item.priority,
        status=item.status,
        attempts=item.attempts,
        max_attempts=item.max_attempts,
        scheduled_at=item.scheduled_at,
        started_at=item.started_at,
        completed_at=item.completed_at,
        last_error=item.last_error,
        created_at=item.created_at,
        updated_at=item.updated_at,
    )
