"""Tests for the GET/POST /approval/* endpoints."""

from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.database import Base, get_db
from app.main import app
from app.models.post_queue import PostQueue
from app.models.reply_draft import ReplyDraft, ReplyDraftStatus
from app.services.approval_service import MAX_REPLY_LENGTH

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


def _create_pending_draft(*, tweet_id: str | None = "123", reply: str = "Nice signing!") -> int:
    session = TestSessionLocal()
    draft = ReplyDraft(
        tweet_id=tweet_id,
        prompt="system\n\nuser",
        reply=reply,
        model="claude-sonnet-5",
        tokens_input=10,
        tokens_output=20,
        cost_estimate=0.001,
        status=ReplyDraftStatus.PENDING,
    )
    session.add(draft)
    session.commit()
    session.refresh(draft)
    draft_id = draft.id
    session.close()
    return draft_id


def test_list_pending_returns_only_pending_drafts() -> None:
    pending_id = _create_pending_draft(tweet_id="1")
    other_id = _create_pending_draft(tweet_id="2")
    session = TestSessionLocal()
    other = session.get(ReplyDraft, other_id)
    other.status = ReplyDraftStatus.APPROVED
    session.commit()
    session.close()

    response = client.get("/approval/pending")
    body = response.json()

    assert response.status_code == 200
    assert [d["id"] for d in body] == [pending_id]


def test_get_draft_returns_404_when_missing() -> None:
    response = client.get("/approval/999")

    assert response.status_code == 404


def test_get_draft_returns_the_draft() -> None:
    draft_id = _create_pending_draft()

    response = client.get(f"/approval/{draft_id}")
    body = response.json()

    assert response.status_code == 200
    assert body["id"] == draft_id
    assert body["status"] == "pending"
    assert body["rejection_reason"] is None
    assert body["edited_by"] is None


def test_approve_sets_status_and_queues_reply() -> None:
    draft_id = _create_pending_draft(reply="Great signing!")

    response = client.post(f"/approval/{draft_id}/approve", json={"approved_by": "alice"})
    body = response.json()

    assert response.status_code == 200
    assert body["status"] == "approved"
    assert body["approved_by"] == "alice"
    assert body["approved_at"] is not None

    session = TestSessionLocal()
    queued = session.query(PostQueue).filter_by(draft_id=draft_id).one()
    session.close()
    assert queued.reply_text == "Great signing!"


def test_approve_without_body_uses_default_approver() -> None:
    draft_id = _create_pending_draft()

    response = client.post(f"/approval/{draft_id}/approve")
    body = response.json()

    assert response.status_code == 200
    assert body["approved_by"] == "unknown"


def test_approve_returns_404_when_missing() -> None:
    response = client.post("/approval/999/approve")

    assert response.status_code == 404


def test_approve_twice_returns_409() -> None:
    draft_id = _create_pending_draft()
    client.post(f"/approval/{draft_id}/approve")

    response = client.post(f"/approval/{draft_id}/approve")

    assert response.status_code == 409


def test_reject_sets_status_and_reason() -> None:
    draft_id = _create_pending_draft()

    response = client.post(f"/approval/{draft_id}/reject", json={"reason": "Off-brand tone"})
    body = response.json()

    assert response.status_code == 200
    assert body["status"] == "rejected"
    assert body["rejection_reason"] == "Off-brand tone"


def test_reject_requires_a_reason() -> None:
    draft_id = _create_pending_draft()

    response = client.post(f"/approval/{draft_id}/reject", json={})

    assert response.status_code == 422


def test_reject_rejects_an_empty_reason() -> None:
    draft_id = _create_pending_draft()

    response = client.post(f"/approval/{draft_id}/reject", json={"reason": ""})

    assert response.status_code == 422


def test_reject_returns_404_when_missing() -> None:
    response = client.post("/approval/999/reject", json={"reason": "n/a"})

    assert response.status_code == 404


def test_reject_twice_returns_409() -> None:
    draft_id = _create_pending_draft()
    client.post(f"/approval/{draft_id}/reject", json={"reason": "first"})

    response = client.post(f"/approval/{draft_id}/reject", json={"reason": "second"})

    assert response.status_code == 409


def test_edit_updates_reply_text_and_default_editor() -> None:
    draft_id = _create_pending_draft(reply="Original reply")

    response = client.post(f"/approval/{draft_id}/edit", json={"reply": "Edited reply"})
    body = response.json()

    assert response.status_code == 200
    assert body["reply"] == "Edited reply"
    assert body["edited"] is True
    assert body["edited_by"] == "unknown"
    assert body["edited_at"] is not None
    assert body["status"] == "pending"


def test_edit_uses_the_provided_editor() -> None:
    draft_id = _create_pending_draft()

    response = client.post(f"/approval/{draft_id}/edit", json={"reply": "Edited reply", "edited_by": "alice"})
    body = response.json()

    assert response.status_code == 200
    assert body["edited_by"] == "alice"


def test_edit_rejects_text_over_max_length() -> None:
    draft_id = _create_pending_draft()

    response = client.post(f"/approval/{draft_id}/edit", json={"reply": "x" * (MAX_REPLY_LENGTH + 1)})

    assert response.status_code == 422


def test_edit_after_reject_returns_409() -> None:
    draft_id = _create_pending_draft()
    client.post(f"/approval/{draft_id}/reject", json={"reason": "not relevant"})

    response = client.post(f"/approval/{draft_id}/edit", json={"reply": "too late"})

    assert response.status_code == 409
