"""Unit tests for ApprovalService: approve, reject, edit, and post-queue behavior."""

from collections.abc import Generator

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.database import Base
from app.models.post_queue import PostQueue
from app.models.reply_draft import ReplyDraft, ReplyDraftStatus
from app.services.approval_service import ApprovalService, DraftNotFoundError, InvalidApprovalStateError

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


def _make_pending_draft(db: Session, *, tweet_id: str | None = "123", reply: str = "Nice signing!") -> ReplyDraft:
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
    db.add(draft)
    db.commit()
    db.refresh(draft)
    return draft


def test_list_pending_returns_only_pending_drafts(db: Session) -> None:
    pending = _make_pending_draft(db, tweet_id="1")
    approved = _make_pending_draft(db, tweet_id="2")
    approved.status = ReplyDraftStatus.APPROVED
    db.commit()

    service = ApprovalService(db=db)
    results = service.list_pending()

    assert [d.id for d in results] == [pending.id]


def test_get_raises_when_draft_missing(db: Session) -> None:
    service = ApprovalService(db=db)

    with pytest.raises(DraftNotFoundError):
        service.get(999)


def test_approve_sets_metadata_and_queues_the_reply(db: Session) -> None:
    draft = _make_pending_draft(db, tweet_id="123", reply="Great signing!")
    service = ApprovalService(db=db)

    result = service.approve(draft.id, approved_by="alice")

    assert result.status == ReplyDraftStatus.APPROVED
    assert result.approved_by == "alice"
    assert result.approved_at is not None

    queued = db.query(PostQueue).filter_by(draft_id=draft.id).one()
    assert queued.tweet_id == "123"
    assert queued.reply_text == "Great signing!"


def test_approve_twice_raises_invalid_state(db: Session) -> None:
    draft = _make_pending_draft(db)
    service = ApprovalService(db=db)
    service.approve(draft.id, approved_by="alice")

    with pytest.raises(InvalidApprovalStateError):
        service.approve(draft.id, approved_by="bob")

    assert db.query(PostQueue).filter_by(draft_id=draft.id).count() == 1


def test_reject_sets_status_and_does_not_queue(db: Session) -> None:
    draft = _make_pending_draft(db)
    service = ApprovalService(db=db)

    result = service.reject(draft.id)

    assert result.status == ReplyDraftStatus.REJECTED
    assert db.query(PostQueue).filter_by(draft_id=draft.id).count() == 0


def test_reject_an_already_approved_draft_raises_invalid_state(db: Session) -> None:
    draft = _make_pending_draft(db)
    service = ApprovalService(db=db)
    service.approve(draft.id, approved_by="alice")

    with pytest.raises(InvalidApprovalStateError):
        service.reject(draft.id)


def test_edit_updates_reply_text_and_marks_edited(db: Session) -> None:
    draft = _make_pending_draft(db, reply="Original reply")
    service = ApprovalService(db=db)

    result = service.edit(draft.id, new_reply="Edited reply")

    assert result.reply == "Edited reply"
    assert result.edited is True
    assert result.edited_at is not None
    assert result.status == ReplyDraftStatus.PENDING


def test_edit_after_approval_raises_invalid_state(db: Session) -> None:
    draft = _make_pending_draft(db)
    service = ApprovalService(db=db)
    service.approve(draft.id, approved_by="alice")

    with pytest.raises(InvalidApprovalStateError):
        service.edit(draft.id, new_reply="too late")


def test_approve_uses_the_edited_reply_text(db: Session) -> None:
    draft = _make_pending_draft(db, reply="Original reply")
    service = ApprovalService(db=db)
    service.edit(draft.id, new_reply="Edited reply")

    service.approve(draft.id, approved_by="alice")

    queued = db.query(PostQueue).filter_by(draft_id=draft.id).one()
    assert queued.reply_text == "Edited reply"
