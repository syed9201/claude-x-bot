"""Scheduled background jobs."""

from datetime import timedelta

from app.core.logger import logger
from app.db.database import SessionLocal
from app.services.monitor_service import MonitorServiceError, get_monitor_controller
from app.services.token_manager import AuthenticationRequiredException, TokenManager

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
