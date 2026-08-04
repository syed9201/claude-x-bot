"""Production monitoring API: live health, alerts, and filtered logs.

Backend only - no HTML here (see `app/api/dashboard.py` for the server-rendered
Monitoring page). Read-only: every endpoint composes MonitoringService, which itself
never mutates worker, queue, or scheduler state.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.schemas.monitoring import (
    AlertResponse,
    AlertsResponse,
    ClaudeApiHealthResponse,
    CpuSummaryResponse,
    DiskSummaryResponse,
    HealthCardResponse,
    LastReplyEventResponse,
    LogEntryResponse,
    LogsResponse,
    MemorySummaryResponse,
    MonitoringStatusResponse,
    QueueHealthResponse,
    SystemHealthResponse,
    TwitterApiHealthResponse,
    WorkerMonitorResponse,
)
from app.services.monitoring_service import (
    LOG_CATEGORIES,
    LOG_LEVELS,
    MAX_LOG_ENTRIES,
    MonitoringService,
    get_monitoring_service,
)

router = APIRouter(prefix="/monitoring", tags=["monitoring"])


def _card_response(card) -> HealthCardResponse:
    return HealthCardResponse(
        name=card.name,
        status=card.status,
        message=card.message,
        last_checked=card.last_checked,
        response_time_ms=card.response_time_ms,
    )


def _last_reply_response(event) -> LastReplyEventResponse | None:
    if event is None:
        return None
    return LastReplyEventResponse(at=event.at, tweet_id=event.tweet_id, detail=event.detail)


@router.get("/status", response_model=MonitoringStatusResponse)
async def get_status(
    monitoring_service: Annotated[MonitoringService, Depends(get_monitoring_service)],
) -> MonitoringStatusResponse:
    """Database, Worker, Scheduler, Twitter, Claude, OAuth, Queue, Memory, CPU, Disk,
    Version, Uptime, Timestamp - plus the fuller per-part detail behind each card."""
    status = monitoring_service.get_status()
    cards = {card.name: card for card in status.cards}

    return MonitoringStatusResponse(
        overall=status.overall,
        timestamp=status.checked_at,
        database=_card_response(cards["Database"]),
        worker=_card_response(cards["Reply Worker"]),
        scheduler=_card_response(cards["Scheduler"]),
        twitter=_card_response(cards["Twitter API"]),
        claude=_card_response(cards["Claude API"]),
        oauth=_card_response(cards["OAuth"]),
        queue=_card_response(cards["Queue Engine"]),
        memory=MemorySummaryResponse(usage_mb=status.system.memory_usage_mb),
        cpu=CpuSummaryResponse(usage_percent=status.system.cpu_usage_percent),
        disk=DiskSummaryResponse(
            database_size_bytes=status.system.database_size_bytes,
            log_directory_size_bytes=status.system.log_directory_size_bytes,
        ),
        version=status.system.version,
        uptime_seconds=status.system.uptime_seconds,
        worker_monitor=WorkerMonitorResponse(
            running=status.worker.running,
            current_job=status.worker.current_job,
            jobs_processed=status.worker.jobs_processed,
            jobs_failed=status.worker.jobs_failed,
            retries=status.worker.retries,
            average_processing_time_ms=status.worker.average_processing_time_ms,
            last_successful_reply=_last_reply_response(status.worker.last_successful_reply),
            last_failed_reply=_last_reply_response(status.worker.last_failed_reply),
            current_queue_size=status.worker.current_queue_size,
        ),
        claude_api=ClaudeApiHealthResponse(
            authenticated=status.claude.authenticated,
            latency_ms=status.claude.latency_ms,
            last_request_at=status.claude.last_request_at,
            last_error=status.claude.last_error,
        ),
        twitter_api=TwitterApiHealthResponse(
            authenticated=status.twitter.authenticated,
            rate_limit_remaining=status.twitter.rate_limit_remaining,
            rate_limit_reset=status.twitter.rate_limit_reset,
            last_api_call_at=status.twitter.last_api_call_at,
            last_error=status.twitter.last_error,
        ),
        queue_health=QueueHealthResponse(
            pending=status.queue.pending,
            processing=status.queue.processing,
            completed=status.queue.completed,
            failed=status.queue.failed,
            dead_letter_queue=status.queue.dead_letter_queue,
            retry_queue=status.queue.retry_queue,
            oldest_pending_item_at=status.queue.oldest_pending_item_at,
            average_queue_wait_seconds=status.queue.average_queue_wait_seconds,
        ),
        system=SystemHealthResponse(
            uptime_seconds=status.system.uptime_seconds,
            process_id=status.system.process_id,
            version=status.system.version,
            environment=status.system.environment,
            database_size_bytes=status.system.database_size_bytes,
            log_directory_size_bytes=status.system.log_directory_size_bytes,
            memory_usage_mb=status.system.memory_usage_mb,
            cpu_usage_percent=status.system.cpu_usage_percent,
            python_version=status.system.python_version,
            operating_system=status.system.operating_system,
        ),
    )


@router.get("/alerts", response_model=AlertsResponse)
async def get_alerts(
    monitoring_service: Annotated[MonitoringService, Depends(get_monitoring_service)],
) -> AlertsResponse:
    """Currently active alerts, derived live from the current health snapshot."""
    alerts = monitoring_service.list_alerts()
    return AlertsResponse(
        alerts=[
            AlertResponse(severity=a.severity, time=a.time, message=a.message, resolution_hint=a.resolution_hint)
            for a in alerts
        ]
    )


@router.get("/logs", response_model=LogsResponse)
async def get_logs(
    level: Annotated[str | None, Query(description=f"One of {LOG_LEVELS}")] = None,
    category: Annotated[str | None, Query(description=f"One of {LOG_CATEGORIES}")] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LOG_ENTRIES)] = MAX_LOG_ENTRIES,
) -> LogsResponse:
    """The last `limit` log lines (max 500), newest first, optionally filtered by
    level (INFO/WARNING/ERROR) and/or category (WORKER/CLAUDE/TWITTER/SYSTEM)."""
    logs = MonitoringService.list_logs(level=level, category=category, limit=limit)
    return LogsResponse(logs=[LogEntryResponse(level=e.level, category=e.category, message=e.message) for e in logs])
