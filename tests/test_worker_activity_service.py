"""Unit tests for WorkerActivityService: the audit trail behind /dashboard/worker."""

from collections.abc import Generator

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.database import Base
from app.services.worker_activity_service import WorkerActivityService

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


def test_log_persists_all_provided_fields(db: Session) -> None:
    service = WorkerActivityService(db)

    event = service.log(
        action="post",
        result="success",
        mode="live",
        tweet_id="123",
        duration_ms=42.5,
        error=None,
        actor="alice",
        detail="draft_id=7 posted_tweet_id=999",
    )

    assert event.id is not None
    assert event.action == "post"
    assert event.result == "success"
    assert event.mode == "live"
    assert event.tweet_id == "123"
    assert event.duration_ms == 42.5
    assert event.error is None
    assert event.actor == "alice"
    assert event.detail == "draft_id=7 posted_tweet_id=999"
    assert event.created_at is not None


def test_log_allows_optional_fields_to_be_omitted(db: Session) -> None:
    service = WorkerActivityService(db)

    event = service.log(action="stop", result="info", mode="dry_run")

    assert event.tweet_id is None
    assert event.duration_ms is None
    assert event.error is None
    assert event.actor is None
    assert event.detail is None


def test_list_recent_returns_events_newest_first(db: Session) -> None:
    service = WorkerActivityService(db)
    service.log(action="claim", result="info", mode="live", tweet_id="1")
    service.log(action="post", result="success", mode="live", tweet_id="1")
    service.log(action="claim", result="info", mode="live", tweet_id="2")

    events = service.list_recent()

    assert [e.tweet_id for e in events] == ["2", "1", "1"]


def test_list_recent_respects_the_limit(db: Session) -> None:
    service = WorkerActivityService(db)
    for i in range(5):
        service.log(action="claim", result="info", mode="live", tweet_id=str(i))

    events = service.list_recent(limit=2)

    assert len(events) == 2
    # Still newest-first even when truncated.
    assert [e.tweet_id for e in events] == ["4", "3"]


def test_list_recent_returns_empty_list_when_no_events_logged(db: Session) -> None:
    service = WorkerActivityService(db)

    assert service.list_recent() == []
