"""Reply worker status and control-panel endpoints."""

from typing import Annotated

from fastapi import APIRouter, Body, Depends

from app.core.logger import logger
from app.models.reply_queue import QueueType
from app.models.worker_config import WorkerConfig
from app.schemas.worker import (
    RetryFailedResponse,
    UpdateWorkerConfigRequest,
    WorkerActionRequest,
    WorkerConfigResponse,
    WorkerStatusResponse,
)
from app.services.queue_service import QueueService, get_queue_service
from app.services.reply_worker_service import get_worker_status
from app.services.worker_activity_service import WorkerActivityService, get_worker_activity_service
from app.services.worker_config_service import WorkerConfigService, get_worker_config_service

router = APIRouter(prefix="/worker", tags=["worker"])

DEFAULT_ACTOR = "api"


def _config_to_response(config: WorkerConfig) -> WorkerConfigResponse:
    return WorkerConfigResponse(
        dry_run=config.dry_run,
        paused=config.paused,
        updated_at=config.updated_at,
        updated_by=config.updated_by,
        paused_at=config.paused_at,
        paused_by=config.paused_by,
    )


@router.get("/status", response_model=WorkerStatusResponse)
async def get_status() -> WorkerStatusResponse:
    """Report the reply worker's running state and cumulative post/fail/retry counts."""
    stats = get_worker_status()
    return WorkerStatusResponse(
        running=stats.running,
        last_run=stats.last_run,
        processed=stats.processed,
        failed=stats.failed,
        retries=stats.retries,
    )


@router.get("/config", response_model=WorkerConfigResponse)
async def get_config(
    config_service: Annotated[WorkerConfigService, Depends(get_worker_config_service)],
) -> WorkerConfigResponse:
    """Return the reply worker's current dry-run/live mode and pause state."""
    return _config_to_response(config_service.get_config())


@router.post("/config", response_model=WorkerConfigResponse)
async def update_config(
    payload: UpdateWorkerConfigRequest,
    config_service: Annotated[WorkerConfigService, Depends(get_worker_config_service)],
) -> WorkerConfigResponse:
    """Toggle dry-run/live mode. Takes effect on the worker's next processing cycle —
    no restart required."""
    config = config_service.set_dry_run(payload.dry_run, changed_by=payload.changed_by or DEFAULT_ACTOR)
    return _config_to_response(config)


@router.post("/stop", response_model=WorkerConfigResponse)
async def stop_worker(
    config_service: Annotated[WorkerConfigService, Depends(get_worker_config_service)],
    payload: Annotated[WorkerActionRequest | None, Body()] = None,
) -> WorkerConfigResponse:
    """Emergency stop: pause outgoing posting immediately. The scheduler, the incoming
    worker, and the tweet monitor keep running — only posting to X is paused."""
    actor = (payload.actor if payload else None) or DEFAULT_ACTOR
    config = config_service.pause(paused_by=actor)
    return _config_to_response(config)


@router.post("/start", response_model=WorkerConfigResponse)
async def start_worker(
    config_service: Annotated[WorkerConfigService, Depends(get_worker_config_service)],
    payload: Annotated[WorkerActionRequest | None, Body()] = None,
) -> WorkerConfigResponse:
    """Resume outgoing posting after an emergency stop."""
    actor = (payload.actor if payload else None) or DEFAULT_ACTOR
    config = config_service.resume(resumed_by=actor)
    return _config_to_response(config)


@router.post("/retry-failed", response_model=RetryFailedResponse)
async def retry_failed(
    queue_service: Annotated[QueueService, Depends(get_queue_service)],
    config_service: Annotated[WorkerConfigService, Depends(get_worker_config_service)],
    activity_service: Annotated[WorkerActivityService, Depends(get_worker_activity_service)],
    payload: Annotated[WorkerActionRequest | None, Body()] = None,
) -> RetryFailedResponse:
    """Reset every failed outgoing item back to pending, preserving attempt counters."""
    actor = (payload.actor if payload else None) or DEFAULT_ACTOR
    retried = queue_service.retry_all_failed(queue_type=QueueType.OUTGOING)

    logger.info(f"Worker retry-failed: {retried} item(s) reset to pending, initiated by {actor!r}")
    activity_service.log(
        action="retry_failed",
        result="info",
        mode=WorkerConfigService.mode_label(config_service.get_config()),
        actor=actor,
        detail=f"{retried} item(s) reset to pending",
    )
    return RetryFailedResponse(retried=retried)
