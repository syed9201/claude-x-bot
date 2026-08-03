"""Scheduled background jobs."""

from datetime import timedelta

from app.core.logger import logger
from app.db.database import SessionLocal
from app.services.monitor_service import MonitorServiceError, get_monitor_controller
from app.services.token_manager import AuthenticationRequiredException, TokenManager
from app.workers.incoming_worker import process_incoming_queue
from app.workers.outgoing_worker import process_outgoing_queue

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


def process_reply_queues() -> None:
    """Run one processing cycle for the incoming and outgoing reply_queue lanes."""
    incoming_processed = process_incoming_queue()
    outgoing_processed = process_outgoing_queue()

    if incoming_processed or outgoing_processed:
        logger.info(
            f"Reply queue cycle: incoming={incoming_processed} item(s) processed, "
            f"outgoing={outgoing_processed} item(s) processed"
        )
