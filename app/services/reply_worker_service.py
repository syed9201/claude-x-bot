"""ReplyWorkerService: posts approved replies from the outgoing queue to X.

Consumes QueueType.OUTGOING (populated by ApprovalService when a draft is approved).
Reuses QueueService for claiming/completing/failing queue items and TwitterService for
the actual X API call — this is the only place either is orchestrated together for
posting, so the incoming worker, dashboard, and this service all share one queue and
one X client implementation rather than each rolling their own.

Invariant: once `dequeue()` claims an item (moving it to PROCESSING), this service
guarantees it always ends the tick as either COMPLETED or FAILED/PENDING-for-retry —
never left stranded in PROCESSING. Every exception path funnels through `_fail()`.

Mode (dry-run/live) and the emergency pause are read from `WorkerConfigService` fresh
at the start of every `process_once()` call — never cached — so a change made via the
dashboard's control panel takes effect on the very next tick, no restart required.
"""

import json
import time
from dataclasses import dataclass, replace
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.core.logger import logger
from app.db.database import SessionLocal
from app.models.reply_draft import ReplyDraft, ReplyDraftStatus
from app.models.reply_queue import QueueStatus, QueueType, ReplyQueueItem
from app.models.worker_config import WorkerConfig
from app.services.queue_service import QueueService
from app.services.token_manager import TokenManager
from app.services.twitter_service import TwitterRateLimitError, TwitterService
from app.services.worker_activity_service import WorkerActivityService
from app.services.worker_config_service import WorkerConfigService


@dataclass
class ReplyWorkerStats:
    """Runtime state of the reply worker, as reported by GET /worker/status."""

    running: bool = False
    last_run: datetime | None = None
    processed: int = 0
    failed: int = 0
    retries: int = 0
    current_job: str | None = None


class ReplyWorkerService:
    """Posts the single oldest-pending outgoing-queue item to X, once per `process_once()` call."""

    def __init__(self, db: Session, twitter_service: TwitterService) -> None:
        self._db = db
        self._twitter_service = twitter_service
        self._queue_service = QueueService(db)
        self._config_service = WorkerConfigService(db)
        self._activity_service = WorkerActivityService(db)

    def process_once(self) -> int:
        """Claim and post the oldest pending outgoing item, if any.

        Returns 1 if an item was claimed (regardless of success/failure), 0 if the
        outgoing queue had nothing due, or the worker is currently paused.
        """
        _stats.running = True
        _stats.last_run = datetime.now(timezone.utc)

        config = self._config_service.get_config()
        if config.paused:
            logger.info("Reply worker: paused (emergency stop active), skipping this cycle")
            return 0

        logger.info(f"Reply worker: checking outgoing queue (mode={WorkerConfigService.mode_label(config)})")

        items = self._queue_service.dequeue(QueueType.OUTGOING, limit=1)
        if not items:
            logger.info("Reply worker: outgoing queue empty, nothing to post")
            return 0

        item = items[0]
        logger.info(f"Reply worker: claimed item {item.id} (tweet_id={item.tweet_id!r}, reply_id={item.reply_id!r})")
        self._activity_service.log(
            action="claim",
            result="info",
            mode=WorkerConfigService.mode_label(config),
            tweet_id=item.tweet_id,
        )
        _stats.current_job = f"posting reply to tweet {item.tweet_id}" if item.tweet_id else f"processing item {item.id}"
        try:
            self._process_item(item, config)
        finally:
            _stats.current_job = None
        return 1

    def _process_item(self, item: ReplyQueueItem, config: WorkerConfig) -> None:
        start = time.perf_counter()
        logger.info(f"Reply worker: processing item {item.id}")

        try:
            self._post_item(item, config, start)
        except TwitterRateLimitError as exc:
            logger.warning(
                f"Reply worker: rate limited processing item {item.id}, "
                f"retry_after={exc.retry_after_seconds:.0f}s"
            )
            self._fail(item, config, str(exc), min_delay_seconds=exc.retry_after_seconds)
        except Exception as exc:  # noqa: BLE001 - a claimed item must never be left stuck in "processing"
            logger.error(f"Reply worker: unexpected error processing item {item.id}: {exc!r}")
            self._fail(item, config, str(exc))

    def _post_item(self, item: ReplyQueueItem, config: WorkerConfig, start: float) -> None:
        if item.reply_id is None:
            self._fail(item, config, "Outgoing queue item is missing reply_id")
            return

        draft = self._db.get(ReplyDraft, item.reply_id)
        if draft is None:
            self._fail(item, config, f"Reply draft {item.reply_id} not found")
            return

        if draft.status != ReplyDraftStatus.APPROVED:
            self._fail(item, config, f"Reply draft {draft.id} is {draft.status.value}, expected approved")
            return

        if not item.tweet_id:
            self._fail(item, config, f"Reply draft {draft.id} has no source tweet_id to reply to")
            return

        mode = WorkerConfigService.mode_label(config)

        if config.dry_run:
            logger.warning(
                f"Reply worker: DRY_RUN active, not calling TwitterService.post_reply() for item {item.id} "
                f"(draft_id={draft.id}, would reply to tweet {item.tweet_id!r} with {draft.reply!r})"
            )
            self._queue_service.complete(item.id)
            _stats.processed += 1
            duration_ms = (time.perf_counter() - start) * 1000
            self._activity_service.log(
                action="post",
                result="dry_run",
                mode=mode,
                tweet_id=item.tweet_id,
                duration_ms=duration_ms,
                detail=f"draft_id={draft.id}",
            )
            return

        posted = self._twitter_service.post_reply(tweet_id=item.tweet_id, text=draft.reply)

        now = datetime.now(timezone.utc)
        draft.status = ReplyDraftStatus.POSTED
        draft.posted_at = now
        draft.tweet_reply_id = posted.id
        draft.x_response = json.dumps({"id": posted.id, "text": posted.text})
        self._db.commit()

        self._queue_service.complete(item.id)
        _stats.processed += 1

        latency_ms = (time.perf_counter() - start) * 1000
        logger.info(
            f"Reply worker: posted draft_id={draft.id} as tweet {posted.id} "
            f"in reply to {item.tweet_id} in {latency_ms:.0f}ms"
        )
        self._activity_service.log(
            action="post",
            result="success",
            mode=mode,
            tweet_id=item.tweet_id,
            duration_ms=latency_ms,
            detail=f"draft_id={draft.id} posted_tweet_id={posted.id}",
        )

    def _fail(self, item: ReplyQueueItem, config: WorkerConfig, error: str, *, min_delay_seconds: float = 0.0) -> None:
        mode = WorkerConfigService.mode_label(config)
        failed_item = self._queue_service.fail(item.id, error, min_delay_seconds=min_delay_seconds)
        if failed_item.status == QueueStatus.FAILED:
            _stats.failed += 1
            logger.error(f"Reply worker: item {item.id} moved to the failed queue after max retries: {error}")
            self._activity_service.log(
                action="post", result="failed", mode=mode, tweet_id=item.tweet_id, error=error
            )
        else:
            _stats.retries += 1
            logger.warning(
                f"Reply worker: item {item.id} will retry "
                f"(attempt {failed_item.attempts}/{failed_item.max_attempts}): {error}"
            )
            self._activity_service.log(
                action="post", result="retry", mode=mode, tweet_id=item.tweet_id, error=error
            )


_stats = ReplyWorkerStats()


def get_worker_status() -> ReplyWorkerStats:
    """Return a snapshot copy of the reply worker's current stats."""
    return replace(_stats)


def run_reply_worker_once() -> int:
    """Open the resources a single reply-worker tick needs, run it, and clean up.

    This is what the scheduler calls every 15 seconds; it's also reusable standalone
    (e.g. from a manual trigger) without depending on the scheduler being active.
    """
    db = SessionLocal()
    token_manager = TokenManager(db=db)
    twitter_service = TwitterService(token_manager=token_manager)
    worker = ReplyWorkerService(db=db, twitter_service=twitter_service)
    try:
        return worker.process_once()
    finally:
        token_manager.close()
        db.close()
