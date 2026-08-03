"""Tests for the GET/POST/DELETE /queue/* endpoints."""

from collections.abc import Generator
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.database import Base, get_db
from app.main import app
from app.models.reply_queue import QueueStatus, QueueType, ReplyQueueItem

engine = create_engine(
    "sqlite:///:memory:",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestSessionLocal = sessionmaker(bind=engine)

client = TestClient(app)


def _override_get_db() -> Generator[Session, None, None]:
    db = TestSessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(autouse=True)
def _isolated_db() -> Generator[None, None, None]:
    Base.metadata.create_all(bind=engine)
    app.dependency_overrides[get_db] = _override_get_db
    yield
    app.dependency_overrides.pop(get_db, None)
    Base.metadata.drop_all(bind=engine)


def _create_item(
    *,
    queue_type: QueueType = QueueType.INCOMING,
    status: QueueStatus = QueueStatus.PENDING,
    tweet_id: str | None = "123",
    attempts: int = 0,
    max_attempts: int = 3,
    last_error: str | None = None,
) -> int:
    session = TestSessionLocal()
    item = ReplyQueueItem(
        queue_type=queue_type,
        tweet_id=tweet_id,
        reply_id=None,
        priority=5,
        status=status,
        attempts=attempts,
        max_attempts=max_attempts,
        scheduled_at=datetime.now(timezone.utc) - timedelta(seconds=1),
        last_error=last_error,
    )
    session.add(item)
    session.commit()
    session.refresh(item)
    item_id = item.id
    session.close()
    return item_id


def test_list_queue_items_returns_all_items() -> None:
    _create_item(tweet_id="1")
    _create_item(tweet_id="2")

    response = client.get("/queue")
    body = response.json()

    assert response.status_code == 200
    assert len(body) == 2


def test_list_queue_items_filters_by_queue_type() -> None:
    _create_item(queue_type=QueueType.INCOMING, tweet_id="1")
    _create_item(queue_type=QueueType.OUTGOING, tweet_id="2")

    response = client.get("/queue", params={"queue_type": "incoming"})
    body = response.json()

    assert response.status_code == 200
    assert [item["tweet_id"] for item in body] == ["1"]


def test_list_queue_items_filters_by_status() -> None:
    _create_item(status=QueueStatus.PENDING, tweet_id="1")
    _create_item(status=QueueStatus.COMPLETED, tweet_id="2")

    response = client.get("/queue", params={"status": "completed"})
    body = response.json()

    assert response.status_code == 200
    assert [item["tweet_id"] for item in body] == ["2"]


def test_get_queue_stats_returns_counts_by_status() -> None:
    _create_item(status=QueueStatus.PENDING)
    _create_item(status=QueueStatus.PENDING)
    _create_item(status=QueueStatus.PROCESSING)
    _create_item(status=QueueStatus.COMPLETED)
    _create_item(status=QueueStatus.FAILED)

    response = client.get("/queue/stats")
    body = response.json()

    assert response.status_code == 200
    assert body == {"pending": 2, "processing": 1, "completed": 1, "failed": 1}


def test_get_queue_stats_is_zero_filled_when_empty() -> None:
    response = client.get("/queue/stats")

    assert response.status_code == 200
    assert response.json() == {"pending": 0, "processing": 0, "completed": 0, "failed": 0}


def test_list_failed_returns_only_dead_lettered_items() -> None:
    _create_item(status=QueueStatus.PENDING, tweet_id="1")
    _create_item(status=QueueStatus.FAILED, tweet_id="2", attempts=3, last_error="boom")

    response = client.get("/queue/failed")
    body = response.json()

    assert response.status_code == 200
    assert len(body) == 1
    assert body[0]["tweet_id"] == "2"
    assert body[0]["last_error"] == "boom"


def test_retry_redrives_a_failed_item() -> None:
    item_id = _create_item(status=QueueStatus.FAILED, attempts=3, last_error="boom")

    response = client.post(f"/queue/retry/{item_id}")
    body = response.json()

    assert response.status_code == 200
    assert body["status"] == "pending"
    assert body["attempts"] == 0
    assert body["last_error"] is None


def test_retry_returns_409_when_item_is_not_failed() -> None:
    item_id = _create_item(status=QueueStatus.PENDING)

    response = client.post(f"/queue/retry/{item_id}")

    assert response.status_code == 409


def test_retry_returns_404_when_item_missing() -> None:
    response = client.post("/queue/retry/999")

    assert response.status_code == 404


def test_delete_removes_the_item() -> None:
    item_id = _create_item()

    response = client.delete(f"/queue/{item_id}")
    assert response.status_code == 204

    listing = client.get("/queue").json()
    assert item_id not in [item["id"] for item in listing]


def test_delete_returns_404_when_item_missing() -> None:
    response = client.delete("/queue/999")

    assert response.status_code == 404
