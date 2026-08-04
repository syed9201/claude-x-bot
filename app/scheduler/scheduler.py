"""Background scheduler wiring for periodic maintenance jobs."""

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger

from app.core.logger import logger
from app.scheduler.jobs import (
    collect_football_tweets,
    poll_monitored_tweets,
    process_reply_queues,
    refresh_x_token_if_expiring,
)

TOKEN_REFRESH_INTERVAL_MINUTES = 30
MONITOR_POLL_INTERVAL_SECONDS = 60
REPLY_QUEUE_POLL_INTERVAL_SECONDS = 15
FOOTBALL_COLLECTOR_INTERVAL_SECONDS = 30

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
    scheduler.add_job(
        process_reply_queues,
        trigger=IntervalTrigger(seconds=REPLY_QUEUE_POLL_INTERVAL_SECONDS),
        id="process_reply_queues",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        collect_football_tweets,
        trigger=IntervalTrigger(seconds=FOOTBALL_COLLECTOR_INTERVAL_SECONDS),
        id="collect_football_tweets",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    scheduler.start()
    logger.info(f"Background scheduler started (X token refresh every {TOKEN_REFRESH_INTERVAL_MINUTES} minutes)")
    logger.info(f"Background scheduler started (tweet monitor poll every {MONITOR_POLL_INTERVAL_SECONDS}s)")
    logger.info(f"Background scheduler started (reply queue processing every {REPLY_QUEUE_POLL_INTERVAL_SECONDS}s)")
    logger.info(
        f"Background scheduler started (football tweet collector cycle every "
        f"{FOOTBALL_COLLECTOR_INTERVAL_SECONDS}s)"
    )


def shutdown_scheduler() -> None:
    """Stop all background jobs."""
    scheduler.shutdown(wait=False)
    logger.info("Background scheduler stopped")


def get_scheduler() -> BackgroundScheduler:
    """FastAPI dependency / accessor for the process-wide scheduler singleton."""
    return scheduler
