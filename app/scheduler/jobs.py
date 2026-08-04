"""Scheduled background jobs."""

from datetime import timedelta

from app.core.logger import logger
from app.db.database import SessionLocal
from app.services.monitor_service import MonitorServiceError, get_monitor_controller
from app.services.queue_service import QueueService
from app.services.reply_worker_service import run_reply_worker_once
from app.services.token_manager import AuthenticationRequiredException, TokenManager
from app.workers.incoming_worker import process_incoming_queue

PROACTIVE_REFRESH_THRESHOLD = timedelta(minutes=15)


def refresh_x_token_if_expiring() -> None:
    """Proactively refresh the stored X OAuth2 token if it is close to expiring."""
    db = SessionLocal()
    manager = TokenManager(db=db)
    try:
        refreshed = manager.ensure_fresh(threshold=PROACTIVE_REFRESH_THRESHOLD)
        if refreshed:
            logger.info("Background job proactively refreshed the X OAuth2 token")
    except AuthenticationRequiredException as exc:
        logger.error(f"Background token refresh requires re-authentication: {exc}")
    finally:
        manager.close()
        db.close()


def poll_monitored_tweets() -> None:
    """Run one tweet-monitoring poll cycle, if monitoring is currently enabled."""
    controller = get_monitor_controller()
    if not controller.is_running():
        return

    db = SessionLocal()
    manager = TokenManager(db=db)
    try:
        controller.poll_once(db=db, token_manager=manager)
    except AuthenticationRequiredException as exc:
        logger.error(f"Monitor poll skipped: X authentication required: {exc}")
    except MonitorServiceError as exc:
        logger.error(f"Monitor poll failed: {exc}")
    finally:
        manager.close()
        db.close()


def recover_stale_queue_items() -> None:
    """Reset any queue item stuck in `processing` (a worker crashed mid-item) back to pending."""
    db = SessionLocal()
    try:
        recovered = QueueService(db).recover_stale_processing()
        if recovered:
            logger.warning(f"Reply queue cycle: recovered {recovered} stale processing item(s)")
    finally:
        db.close()


def process_reply_queues() -> None:
    """Run one processing cycle for the incoming queue and one item from the outgoing queue."""
    recover_stale_queue_items()

    incoming_processed = process_incoming_queue()
    outgoing_processed = run_reply_worker_once()

    if incoming_processed or outgoing_processed:
        logger.info(
            f"Reply queue cycle: incoming={incoming_processed} item(s) processed, "
            f"outgoing={outgoing_processed} item(s) processed"
        )
