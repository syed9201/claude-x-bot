"""Unit tests for QueueService: enqueue, dequeue, complete, fail, retry, and stats."""

from collections.abc import Generator
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.database import Base
from app.models.reply_queue import QueueStatus, QueueType, ReplyQueueItem
from app.services.queue_service import (
    InvalidQueueStateError,
    QueueItemNotFoundError,
    QueueService,
)
from app.utils.datetime import ensure_utc

engine = create_engine(
    "sqlite:///:memory:",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestSessionLocal = sessionmaker(bind=engine)


@pytest.fixture
def db() -> Generator[Session, None, None]:
    Base.metadata.create_all(bind=engine)
    session = TestSessionLocal()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(bind=engine)


def test_enqueue_creates_a_pending_item(db: Session) -> None:
    service = QueueService(db)

    item = service.enqueue(QueueType.INCOMING, tweet_id="123")

    assert item.id is not None
    assert item.queue_type == QueueType.INCOMING
    assert item.tweet_id == "123"
    assert item.status == QueueStatus.PENDING
    assert item.attempts == 0
    assert item.max_attempts == 3
    assert item.priority == 5
    assert item.scheduled_at is not None


def test_dequeue_claims_pending_items_and_marks_processing(db: Session) -> None:
    service = QueueService(db)
    service.enqueue(QueueType.INCOMING, tweet_id="1")
    service.enqueue(QueueType.INCOMING, tweet_id="2")

    claimed = service.dequeue(QueueType.INCOMING, limit=10)

    assert len(claimed) == 2
    assert all(item.status == QueueStatus.PROCESSING for item in claimed)
    assert all(item.started_at is not None for item in claimed)


def test_dequeue_only_returns_items_from_the_requested_lane(db: Session) -> None:
    service = QueueService(db)
    service.enqueue(QueueType.INCOMING, tweet_id="1")
    service.enqueue(QueueType.OUTGOING, tweet_id="2")

    claimed = service.dequeue(QueueType.INCOMING, limit=10)

    assert [item.tweet_id for item in claimed] == ["1"]


def test_dequeue_respects_limit(db: Session) -> None:
    service = QueueService(db)
    for i in range(5):
        service.enqueue(QueueType.INCOMING, tweet_id=str(i))

    claimed = service.dequeue(QueueType.INCOMING, limit=2)

    assert len(claimed) == 2


def test_dequeue_does_not_reclaim_already_processing_items(db: Session) -> None:
    service = QueueService(db)
    service.enqueue(QueueType.INCOMING, tweet_id="1")
    service.dequeue(QueueType.INCOMING, limit=10)

    second_claim = service.dequeue(QueueType.INCOMING, limit=10)

    assert second_claim == []


def test_dequeue_orders_by_priority_then_scheduled_at(db: Session) -> None:
    service = QueueService(db)
    low = service.enqueue(QueueType.INCOMING, tweet_id="low", priority=9)
    high = service.enqueue(QueueType.INCOMING, tweet_id="high", priority=1)

    claimed = service.dequeue(QueueType.INCOMING, limit=10)

    assert [item.id for item in claimed] == [high.id, low.id]


def test_dequeue_skips_items_scheduled_in_the_future(db: Session) -> None:
    service = QueueService(db)
    service.enqueue(
        QueueType.INCOMING, tweet_id="future", scheduled_at=datetime.now(timezone.utc) + timedelta(hours=1)
    )

    claimed = service.dequeue(QueueType.INCOMING, limit=10)

    assert claimed == []


def test_complete_marks_item_completed(db: Session) -> None:
    service = QueueService(db)
    item = service.enqueue(QueueType.INCOMING, tweet_id="1")
    service.dequeue(QueueType.INCOMING, limit=10)

    result = service.complete(item.id)

    assert result.status == QueueStatus.COMPLETED
    assert result.completed_at is not None


def test_fail_reschedules_with_backoff_while_attempts_remain(db: Session) -> None:
    service = QueueService(db)
    item = service.enqueue(QueueType.OUTGOING, tweet_id="1", max_attempts=3)
    service.dequeue(QueueType.OUTGOING, limit=10)

    result = service.fail(item.id, "network timeout")

    assert result.status == QueueStatus.PENDING
    assert result.attempts == 1
    assert result.last_error == "network timeout"
    assert ensure_utc(result.scheduled_at) > datetime.now(timezone.utc)


def test_fail_respects_min_delay_seconds_when_longer_than_backoff(db: Session) -> None:
    service = QueueService(db)
    item = service.enqueue(QueueType.OUTGOING, tweet_id="1", max_attempts=3)
    service.dequeue(QueueType.OUTGOING, limit=10)

    result = service.fail(item.id, "rate limited", min_delay_seconds=500.0)

    assert result.status == QueueStatus.PENDING
    assert (ensure_utc(result.scheduled_at) - datetime.now(timezone.utc)).total_seconds() >= 490


def test_fail_ignores_min_delay_seconds_when_shorter_than_backoff(db: Session) -> None:
    service = QueueService(db)
    item = service.enqueue(QueueType.OUTGOING, tweet_id="1", max_attempts=3)
    service.dequeue(QueueType.OUTGOING, limit=10)

    result = service.fail(item.id, "network timeout", min_delay_seconds=1.0)

    # Default backoff (30s for the first retry) still wins over a smaller min_delay_seconds.
    assert (ensure_utc(result.scheduled_at) - datetime.now(timezone.utc)).total_seconds() >= 25


def test_fail_dead_letters_after_max_attempts(db: Session) -> None:
    service = QueueService(db)
    item = service.enqueue(QueueType.OUTGOING, tweet_id="1", max_attempts=2)

    service.dequeue(QueueType.OUTGOING, limit=10)
    first = service.fail(item.id, "error 1")
    assert first.status == QueueStatus.PENDING

    # Force the retry to be immediately due, then claim and fail it again.
    item_row = db.get(ReplyQueueItem, item.id)
    item_row.scheduled_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    db.commit()

    service.dequeue(QueueType.OUTGOING, limit=10)
    second = service.fail(item.id, "error 2")

    assert second.status == QueueStatus.FAILED
    assert second.attempts == 2
    assert second.last_error == "error 2"


def test_retry_redrives_a_dead_lettered_item(db: Session) -> None:
    service = QueueService(db)
    item = service.enqueue(QueueType.OUTGOING, tweet_id="1", max_attempts=1)
    service.dequeue(QueueType.OUTGOING, limit=10)
    service.fail(item.id, "permanent-looking error")

    result = service.retry(item.id)

    assert result.status == QueueStatus.PENDING
    assert result.attempts == 0
    assert result.last_error is None


def test_retry_all_failed_resets_every_failed_item_and_preserves_attempts(db: Session) -> None:
    service = QueueService(db)
    dead1 = service.enqueue(QueueType.OUTGOING, tweet_id="1", max_attempts=1)
    dead2 = service.enqueue(QueueType.OUTGOING, tweet_id="2", max_attempts=1)
    service.dequeue(QueueType.OUTGOING, limit=10)
    service.fail(dead1.id, "boom 1")
    service.fail(dead2.id, "boom 2")
    still_pending = service.enqueue(QueueType.OUTGOING, tweet_id="3", max_attempts=1)

    retried = service.retry_all_failed(queue_type=QueueType.OUTGOING)

    assert retried == 2
    refreshed1 = service.get(dead1.id)
    refreshed2 = service.get(dead2.id)
    assert refreshed1.status == QueueStatus.PENDING
    assert refreshed2.status == QueueStatus.PENDING
    # Unlike retry(), the bulk redrive preserves the attempt count and error history.
    assert refreshed1.attempts == 1
    assert refreshed1.last_error == "boom 1"
    assert service.get(still_pending.id).status == QueueStatus.PENDING


def test_retry_all_failed_returns_zero_when_nothing_is_failed(db: Session) -> None:
    service = QueueService(db)
    service.enqueue(QueueType.OUTGOING, tweet_id="1")

    retried = service.retry_all_failed(queue_type=QueueType.OUTGOING)

    assert retried == 0


def test_retry_all_failed_respects_queue_type_filter(db: Session) -> None:
    service = QueueService(db)
    outgoing_dead = service.enqueue(QueueType.OUTGOING, tweet_id="1", max_attempts=1)
    incoming_dead = service.enqueue(QueueType.INCOMING, tweet_id="2", max_attempts=1)
    service.dequeue(QueueType.OUTGOING, limit=10)
    service.dequeue(QueueType.INCOMING, limit=10)
    service.fail(outgoing_dead.id, "boom")
    service.fail(incoming_dead.id, "boom")

    retried = service.retry_all_failed(queue_type=QueueType.OUTGOING)

    assert retried == 1
    assert service.get(outgoing_dead.id).status == QueueStatus.PENDING
    assert service.get(incoming_dead.id).status == QueueStatus.FAILED


def test_retry_all_failed_without_queue_type_covers_every_lane(db: Session) -> None:
    service = QueueService(db)
    outgoing_dead = service.enqueue(QueueType.OUTGOING, tweet_id="1", max_attempts=1)
    incoming_dead = service.enqueue(QueueType.INCOMING, tweet_id="2", max_attempts=1)
    service.dequeue(QueueType.OUTGOING, limit=10)
    service.dequeue(QueueType.INCOMING, limit=10)
    service.fail(outgoing_dead.id, "boom")
    service.fail(incoming_dead.id, "boom")

    retried = service.retry_all_failed()

    assert retried == 2
    assert service.get(outgoing_dead.id).status == QueueStatus.PENDING
    assert service.get(incoming_dead.id).status == QueueStatus.PENDING


def test_retry_raises_when_item_is_not_failed(db: Session) -> None:
    service = QueueService(db)
    item = service.enqueue(QueueType.OUTGOING, tweet_id="1")

    with pytest.raises(InvalidQueueStateError):
        service.retry(item.id)


def test_get_raises_when_item_missing(db: Session) -> None:
    service = QueueService(db)

    with pytest.raises(QueueItemNotFoundError):
        service.get(999)


def test_delete_removes_the_item(db: Session) -> None:
    service = QueueService(db)
    item = service.enqueue(QueueType.INCOMING, tweet_id="1")

    service.delete(item.id)

    with pytest.raises(QueueItemNotFoundError):
        service.get(item.id)


def test_delete_raises_when_item_missing(db: Session) -> None:
    service = QueueService(db)

    with pytest.raises(QueueItemNotFoundError):
        service.delete(999)


def test_list_items_filters_by_queue_type_and_status(db: Session) -> None:
    service = QueueService(db)
    service.enqueue(QueueType.INCOMING, tweet_id="1")
    outgoing = service.enqueue(QueueType.OUTGOING, tweet_id="2")
    service.dequeue(QueueType.OUTGOING, limit=10)
    service.complete(outgoing.id)

    incoming_items = service.list_items(queue_type=QueueType.INCOMING)
    completed_items = service.list_items(status=QueueStatus.COMPLETED)

    assert [item.tweet_id for item in incoming_items] == ["1"]
    assert [item.id for item in completed_items] == [outgoing.id]


def test_list_failed_returns_only_dead_lettered_items(db: Session) -> None:
    service = QueueService(db)
    ok_item = service.enqueue(QueueType.OUTGOING, tweet_id="1", max_attempts=1)
    dead_item = service.enqueue(QueueType.OUTGOING, tweet_id="2", max_attempts=1)
    service.dequeue(QueueType.OUTGOING, limit=10)
    service.fail(dead_item.id, "boom")

    failed = service.list_failed()

    assert [item.id for item in failed] == [dead_item.id]
    assert ok_item.id not in [item.id for item in failed]


def test_stats_counts_items_by_status_across_all_queue_types(db: Session) -> None:
    service = QueueService(db)
    service.enqueue(QueueType.INCOMING, tweet_id="1")
    service.enqueue(QueueType.OUTGOING, tweet_id="2")
    to_fail = service.enqueue(QueueType.OUTGOING, tweet_id="3", max_attempts=1)
    to_complete = service.enqueue(QueueType.APPROVAL, tweet_id="4")

    service.dequeue(QueueType.OUTGOING, limit=10)
    service.fail(to_fail.id, "boom")
    service.dequeue(QueueType.APPROVAL, limit=10)
    service.complete(to_complete.id)

    stats = service.stats()

    assert stats == {"pending": 1, "processing": 1, "completed": 1, "failed": 1}


def test_find_latest_by_reply_returns_the_most_recent_match(db: Session) -> None:
    service = QueueService(db)
    service.enqueue(QueueType.APPROVAL, reply_id=42)
    newest = service.enqueue(QueueType.APPROVAL, reply_id=42)
    service.enqueue(QueueType.APPROVAL, reply_id=99)

    found = service.find_latest_by_reply(QueueType.APPROVAL, 42)

    assert found is not None
    assert found.id == newest.id


def test_find_latest_by_reply_returns_none_when_no_match(db: Session) -> None:
    service = QueueService(db)

    assert service.find_latest_by_reply(QueueType.APPROVAL, 1) is None


def test_recover_stale_processing_resets_items_older_than_max_age(db: Session) -> None:
    service = QueueService(db)
    item = service.enqueue(QueueType.OUTGOING, tweet_id="1")
    service.dequeue(QueueType.OUTGOING, limit=10)

    stale_row = db.get(ReplyQueueItem, item.id)
    stale_row.started_at = datetime.now(timezone.utc) - timedelta(minutes=10)
    db.commit()

    recovered = service.recover_stale_processing(max_age=timedelta(minutes=5))

    assert recovered == 1
    refreshed = service.get(item.id)
    assert refreshed.status == QueueStatus.PENDING
    assert refreshed.started_at is None
    assert "stale processing" in refreshed.last_error
    assert refreshed.attempts == 0  # not counted as a failed attempt


def test_recover_stale_processing_leaves_recent_processing_items_alone(db: Session) -> None:
    service = QueueService(db)
    item = service.enqueue(QueueType.OUTGOING, tweet_id="1")
    service.dequeue(QueueType.OUTGOING, limit=10)

    recovered = service.recover_stale_processing(max_age=timedelta(minutes=5))

    assert recovered == 0
    refreshed = service.get(item.id)
    assert refreshed.status == QueueStatus.PROCESSING


def test_recover_stale_processing_ignores_non_processing_items(db: Session) -> None:
    service = QueueService(db)
    item = service.enqueue(QueueType.OUTGOING, tweet_id="1")
    # Never dequeued, so it's PENDING, not PROCESSING - must not be touched.

    recovered = service.recover_stale_processing(max_age=timedelta(minutes=0))

    assert recovered == 0
    refreshed = service.get(item.id)
    assert refreshed.status == QueueStatus.PENDING


def test_recover_stale_processing_can_filter_by_queue_type(db: Session) -> None:
    service = QueueService(db)
    outgoing_item = service.enqueue(QueueType.OUTGOING, tweet_id="1")
    incoming_item = service.enqueue(QueueType.INCOMING, tweet_id="2")
    service.dequeue(QueueType.OUTGOING, limit=10)
    service.dequeue(QueueType.INCOMING, limit=10)

    old = datetime.now(timezone.utc) - timedelta(minutes=10)
    db.get(ReplyQueueItem, outgoing_item.id).started_at = old
    db.get(ReplyQueueItem, incoming_item.id).started_at = old
    db.commit()

    recovered = service.recover_stale_processing(max_age=timedelta(minutes=5), queue_type=QueueType.OUTGOING)

    assert recovered == 1
    assert service.get(outgoing_item.id).status == QueueStatus.PENDING
    assert service.get(incoming_item.id).status == QueueStatus.PROCESSING
