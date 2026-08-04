"""Tests for the development-only POST /dev/seed-reply endpoint."""

from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import app.api.dev as dev_api
from app.db.database import Base, get_db
from app.main import app
from app.models.reply_draft import ReplyDraft, ReplyDraftStatus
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


def test_seed_reply_creates_a_pending_draft_with_the_expected_content() -> None:
    response = client.post("/dev/seed-reply")
    body = response.json()

    assert response.status_code == 200
    assert body["tweet_id"] == "test-123"
    assert body["status"] == "pending"
    assert isinstance(body["draft_id"], int)

    session = TestSessionLocal()
    draft = session.get(ReplyDraft, body["draft_id"])
    session.close()

    assert draft is not None
    assert draft.tweet_id == "test-123"
    assert draft.status == ReplyDraftStatus.PENDING
    assert draft.reply == "Exciting signing! Looking forward to seeing him in action."
    assert "Chelsea sign a new striker." in draft.prompt


def test_seed_reply_creates_an_approval_queue_item() -> None:
    response = client.post("/dev/seed-reply")
    body = response.json()

    session = TestSessionLocal()
    queue_item = session.get(ReplyQueueItem, body["queue_item_id"])
    session.close()

    assert queue_item is not None
    assert queue_item.queue_type == QueueType.APPROVAL
    assert queue_item.status == QueueStatus.PENDING
    assert queue_item.reply_id == body["draft_id"]
    assert queue_item.tweet_id == "test-123"


def test_seed_reply_creates_a_new_draft_on_each_call() -> None:
    first = client.post("/dev/seed-reply").json()
    second = client.post("/dev/seed-reply").json()

    assert first["draft_id"] != second["draft_id"]

    session = TestSessionLocal()
    count = session.query(ReplyDraft).filter_by(tweet_id="test-123").count()
    session.close()
    assert count == 2


def test_seed_reply_is_refused_outside_development(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dev_api.settings, "ENVIRONMENT", "production")

    response = client.post("/dev/seed-reply")

    assert response.status_code == 404

    session = TestSessionLocal()
    count = session.query(ReplyDraft).count()
    session.close()
    assert count == 0
