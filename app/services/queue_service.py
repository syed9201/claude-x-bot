"""Queue service: the single entry point all tweet processing must go through.

Backed by the `reply_queue` table. Producers (the tweet monitor, the approval
workflow) call `enqueue()`. Workers call `dequeue()` to atomically claim a
batch of due items from one lane, then report the outcome of each item via
`complete()` or `fail()`. A failed item retries with exponential backoff until
`max_attempts` is exhausted, at which point it is dead-lettered
(status=FAILED) for inspection via GET /queue/failed and manual redrive via
`retry()`.
"""

from datetime import datetime, timedelta, timezone
from typing import Annotated

from fastapi import Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.logger import logger
from app.db.database import get_db
from app.models.reply_queue import QueueStatus, QueueType, ReplyQueueItem
from app.utils.datetime import ensure_utc

DEFAULT_PRIORITY = 5
DEFAULT_MAX_ATTEMPTS = 3
RETRY_BACKOFF_BASE_SECONDS = 30.0
RETRY_BACKOFF_MAX_SECONDS = 900.0
STALE_PROCESSING_THRESHOLD = timedelta(minutes=5)


class QueueItemNotFoundError(Exception):
    """Raised when a reply_queue item id does not exist."""


class InvalidQueueStateError(Exception):
    """Raised when a queue action is attempted on an item in an incompatible state."""


class QueueService:
    """Enqueues, claims, and resolves items in the `reply_queue` table."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def enqueue(
        self,
        queue_type: QueueType,
        *,
        tweet_id: str | None = None,
        reply_id: int | None = None,
        priority: int = DEFAULT_PRIORITY,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        scheduled_at: datetime | None = None,
    ) -> ReplyQueueItem:
        """Add a new item to `queue_type`, pending immediate (or scheduled) processing."""
        item = ReplyQueueItem(
            queue_type=queue_type,
            tweet_id=tweet_id,
            reply_id=reply_id,
            priority=priority,
            status=QueueStatus.PENDING,
            attempts=0,
            max_attempts=max_attempts,
            scheduled_at=scheduled_at or datetime.now(timezone.utc),
        )
        self._db.add(item)
        self._db.commit()
        self._db.refresh(item)

        logger.info(
            f"Queue enqueue: id={item.id} queue_type={queue_type.value} tweet_id={tweet_id!r} "
            f"reply_id={reply_id!r} priority={priority}"
        )
        return item

    def dequeue(self, queue_type: QueueType, *, limit: int = 1) -> list[ReplyQueueItem]:
        """Atomically claim up to `limit` due, pending items from `queue_type` for processing.

        Claimed items are moved to PROCESSING and stamped with `started_at` before being
        returned, so a crashed worker leaves visible evidence rather than silently losing work.
        On dialects that support it (anything but SQLite), the claim uses
        `SELECT ... FOR UPDATE SKIP LOCKED` so multiple worker processes can safely dequeue
        from the same lane concurrently without double-processing a row.
        """
        now = datetime.now(timezone.utc)
        stmt = (
            select(ReplyQueueItem)
            .where(
                ReplyQueueItem.queue_type == queue_type,
                ReplyQueueItem.status == QueueStatus.PENDING,
                ReplyQueueItem.scheduled_at <= now,
            )
            .order_by(ReplyQueueItem.priority.asc(), ReplyQueueItem.scheduled_at.asc(), ReplyQueueItem.id.asc())
            .limit(limit)
        )
        if self._db.get_bind().dialect.name != "sqlite":
            stmt = stmt.with_for_update(skip_locked=True)

        items = list(self._db.scalars(stmt))
        if not items:
            return []

        claimed_at = datetime.now(timezone.utc)
        for item in items:
            item.status = QueueStatus.PROCESSING
            item.started_at = claimed_at
        self._db.commit()
        for item in items:
            self._db.refresh(item)

        logger.info(f"Queue dequeue: claimed {len(items)} item(s) from queue_type={queue_type.value}")
        return items

    def complete(self, item_id: int) -> ReplyQueueItem:
        """Mark a claimed item as successfully processed."""
        item = self.get(item_id)
        latency_ms = self._latency_ms(item)

        item.status = QueueStatus.COMPLETED
        item.completed_at = datetime.now(timezone.utc)
        self._db.commit()
        self._db.refresh(item)

        logger.info(
            f"Queue complete: id={item.id} queue_type={item.queue_type.value} "
            f"latency={latency_ms:.0f}ms attempts={item.attempts}"
        )
        return item

    def fail(self, item_id: int, error: str, *, min_delay_seconds: float = 0.0) -> ReplyQueueItem:
        """Record a failed processing attempt.

        Retries with exponential backoff while attempts remain; once `max_attempts` is
        reached, the item is dead-lettered (status=FAILED) instead of being rescheduled.
        `min_delay_seconds` lets a caller enforce a longer wait than the default backoff
        would give — e.g. an API's own rate-limit reset time — without changing the
        retry/dead-letter bookkeeping.
        """
        item = self.get(item_id)
        latency_ms = self._latency_ms(item)

        item.attempts += 1
        item.last_error = error

        if item.attempts >= item.max_attempts:
            item.status = QueueStatus.FAILED
            logger.error(
                f"Queue dead-letter: id={item.id} queue_type={item.queue_type.value} "
                f"attempts={item.attempts}/{item.max_attempts} latency={latency_ms:.0f}ms error={error!r}"
            )
        else:
            backoff = max(self._backoff_seconds(item.attempts), min_delay_seconds)
            item.status = QueueStatus.PENDING
            item.scheduled_at = datetime.now(timezone.utc) + timedelta(seconds=backoff)
            logger.warning(
                f"Queue retry scheduled: id={item.id} queue_type={item.queue_type.value} "
                f"attempts={item.attempts}/{item.max_attempts} backoff={backoff:.0f}s "
                f"latency={latency_ms:.0f}ms error={error!r}"
            )

        self._db.commit()
        self._db.refresh(item)
        return item

    def recover_stale_processing(
        self, *, max_age: timedelta = STALE_PROCESSING_THRESHOLD, queue_type: QueueType | None = None
    ) -> int:
        """Reset items stuck in PROCESSING back to PENDING if claimed more than `max_age` ago.

        A worker that crashes (or is killed) after claiming an item but before calling
        `complete()`/`fail()` leaves it stranded in PROCESSING forever — this is the
        recovery path for that, so a dead worker doesn't permanently orphan work. Resets
        `started_at` but leaves `attempts` untouched, since this isn't counted as a failed
        attempt (the item was never actually processed).
        """
        cutoff = datetime.now(timezone.utc) - max_age
        stmt = select(ReplyQueueItem).where(
            ReplyQueueItem.status == QueueStatus.PROCESSING,
            ReplyQueueItem.started_at.is_not(None),
            ReplyQueueItem.started_at <= cutoff,
        )
        if queue_type is not None:
            stmt = stmt.where(ReplyQueueItem.queue_type == queue_type)

        stale_items = list(self._db.scalars(stmt))
        if not stale_items:
            return 0

        now = datetime.now(timezone.utc)
        for item in stale_items:
            age_seconds = (now - ensure_utc(item.started_at)).total_seconds()
            logger.warning(
                f"Queue recovery: id={item.id} queue_type={item.queue_type.value} stuck in processing "
                f"for {age_seconds:.0f}s, resetting to pending"
            )
            item.status = QueueStatus.PENDING
            item.started_at = None
            item.last_error = f"Recovered from stale processing state (stuck for {age_seconds:.0f}s)"

        self._db.commit()
        logger.warning(f"Queue recovery: reset {len(stale_items)} stale processing item(s) to pending")
        return len(stale_items)

    def retry(self, item_id: int) -> ReplyQueueItem:
        """Manually redrive a dead-lettered item back into pending processing."""
        item = self.get(item_id)
        if item.status != QueueStatus.FAILED:
            raise InvalidQueueStateError(f"Queue item {item.id} is {item.status.value}, expected failed")

        item.status = QueueStatus.PENDING
        item.attempts = 0
        item.last_error = None
        item.started_at = None
        item.completed_at = None
        item.scheduled_at = datetime.now(timezone.utc)
        self._db.commit()
        self._db.refresh(item)

        logger.info(f"Queue retry: id={item.id} queue_type={item.queue_type.value} manually redriven")
        return item

    def retry_all_failed(self, *, queue_type: QueueType | None = None) -> int:
        """Bulk-redrive every dead-lettered item back to pending, preserving `attempts` and
        `last_error` (unlike `retry()`, which resets a single item's attempt count for a
        fresh start). Backs the reply-worker control panel's "Retry Failed Items" action —
        returns the number of items redriven.
        """
        stmt = select(ReplyQueueItem).where(ReplyQueueItem.status == QueueStatus.FAILED)
        if queue_type is not None:
            stmt = stmt.where(ReplyQueueItem.queue_type == queue_type)

        items = list(self._db.scalars(stmt))
        if not items:
            return 0

        now = datetime.now(timezone.utc)
        for item in items:
            item.status = QueueStatus.PENDING
            item.scheduled_at = now
        self._db.commit()

        scope = queue_type.value if queue_type is not None else "all queue types"
        logger.info(f"Queue bulk retry: reset {len(items)} failed item(s) to pending ({scope})")
        return len(items)

    def delete(self, item_id: int) -> None:
        """Permanently remove a queue item."""
        item = self.get(item_id)
        self._db.delete(item)
        self._db.commit()
        logger.info(f"Queue delete: id={item_id}")

    def get(self, item_id: int) -> ReplyQueueItem:
        """Return a single queue item by id."""
        item = self._db.get(ReplyQueueItem, item_id)
        if item is None:
            raise QueueItemNotFoundError(f"Queue item {item_id} not found")
        return item

    def list_items(
        self,
        *,
        queue_type: QueueType | None = None,
        status: QueueStatus | None = None,
        limit: int = 100,
    ) -> list[ReplyQueueItem]:
        """Return queue items, newest first, optionally filtered by lane and/or status."""
        stmt = select(ReplyQueueItem).order_by(ReplyQueueItem.created_at.desc(), ReplyQueueItem.id.desc())
        if queue_type is not None:
            stmt = stmt.where(ReplyQueueItem.queue_type == queue_type)
        if status is not None:
            stmt = stmt.where(ReplyQueueItem.status == status)
        return list(self._db.scalars(stmt.limit(limit)))

    def list_failed(self, *, limit: int = 100) -> list[ReplyQueueItem]:
        """Return dead-lettered items (the DLQ), newest first."""
        return self.list_items(status=QueueStatus.FAILED, limit=limit)

    def stats(self) -> dict[str, int]:
        """Return item counts by status, across all queue types."""
        rows = self._db.execute(select(ReplyQueueItem.status, func.count()).group_by(ReplyQueueItem.status)).all()
        counts = {row_status.value: count for row_status, count in rows}
        return {status.value: counts.get(status.value, 0) for status in QueueStatus}

    def find_latest_by_reply(self, queue_type: QueueType, reply_id: int) -> ReplyQueueItem | None:
        """Return the most recently created item in `queue_type` for `reply_id`, if any."""
        return self._db.scalar(
            select(ReplyQueueItem)
            .where(ReplyQueueItem.queue_type == queue_type, ReplyQueueItem.reply_id == reply_id)
            .order_by(ReplyQueueItem.id.desc())
            .limit(1)
        )

    @staticmethod
    def _backoff_seconds(attempts: int) -> float:
        return min(RETRY_BACKOFF_BASE_SECONDS * (2 ** (attempts - 1)), RETRY_BACKOFF_MAX_SECONDS)

    @staticmethod
    def _latency_ms(item: ReplyQueueItem) -> float:
        if item.started_at is None:
            return 0.0
        return (datetime.now(timezone.utc) - ensure_utc(item.started_at)).total_seconds() * 1000


def get_queue_service(db: Annotated[Session, Depends(get_db)]) -> QueueService:
    """FastAPI dependency that provides a request-scoped QueueService."""
    return QueueService(db=db)
