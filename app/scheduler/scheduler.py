"""Background scheduler wiring for periodic maintenance jobs."""

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger

from app.core.logger import logger
from app.scheduler.jobs import poll_monitored_tweets, refresh_x_token_if_expiring

TOKEN_REFRESH_INTERVAL_MINUTES = 30
MONITOR_POLL_INTERVAL_SECONDS = 60

scheduler = BackgroundScheduler(timezone="UTC")


def start_scheduler() -> None:
    """Register and start all background jobs."""
    scheduler.add_job(
        refresh_x_token_if_expiring,
        trigger=IntervalTrigger(minutes=TOKEN_REFRESH_INTERVAL_MINUTES),
        id="refresh_x_token",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        poll_monitored_tweets,
        trigger=IntervalTrigger(seconds=MONITOR_POLL_INTERVAL_SECONDS),
        id="poll_monitored_tweets",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    scheduler.start()
    logger.info(f"Background scheduler started (X token refresh every {TOKEN_REFRESH_INTERVAL_MINUTES} minutes)")
    logger.info(f"Background scheduler started (tweet monitor poll every {MONITOR_POLL_INTERVAL_SECONDS}s)")


def shutdown_scheduler() -> None:
    """Stop all background jobs."""
    scheduler.shutdown(wait=False)
    logger.info("Background scheduler stopped")
