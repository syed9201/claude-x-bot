"""Unit tests for ApprovalService: approve, reject, edit, search/filter, and post-queue behavior."""

from collections.abc import Generator
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.database import Base
from app.models.post_queue import PostQueue
from app.models.reply_draft import ReplyDraft, ReplyDraftStatus
from app.models.reply_queue import QueueStatus, QueueType, ReplyQueueItem
from app.services.approval_service import (
    MAX_REPLY_LENGTH,
    ApprovalService,
    DraftNotFoundError,
    InvalidApprovalStateError,
    ReplyTooLongError,
)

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
        prompt="system\n\nTweet: Chelsea sign a new striker.\nWrite a reply to this tweet.",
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


def test_approve_reply_sets_metadata_and_queues_the_reply(db: Session) -> None:
    draft = _make_pending_draft(db, tweet_id="123", reply="Great signing!")
    service = ApprovalService(db=db)

    result = service.approve_reply(draft.id, approved_by="alice")

    assert result.status == ReplyDraftStatus.APPROVED
    assert result.approved_by == "alice"
    assert result.approved_at is not None

    queued = db.query(PostQueue).filter_by(draft_id=draft.id).one()
    assert queued.tweet_id == "123"
    assert queued.reply_text == "Great signing!"

    outgoing_item = db.query(ReplyQueueItem).filter_by(queue_type=QueueType.OUTGOING, reply_id=draft.id).one()
    assert outgoing_item.tweet_id == "123"
    assert outgoing_item.status == QueueStatus.PENDING


def test_approve_reply_twice_raises_invalid_state(db: Session) -> None:
    draft = _make_pending_draft(db)
    service = ApprovalService(db=db)
    service.approve_reply(draft.id, approved_by="alice")

    with pytest.raises(InvalidApprovalStateError):
        service.approve_reply(draft.id, approved_by="bob")

    assert db.query(PostQueue).filter_by(draft_id=draft.id).count() == 1


def test_reject_reply_sets_status_reason_and_does_not_queue(db: Session) -> None:
    draft = _make_pending_draft(db)
    service = ApprovalService(db=db)

    result = service.reject_reply(draft.id, reason="Off-brand tone")

    assert result.status == ReplyDraftStatus.REJECTED
    assert result.rejection_reason == "Off-brand tone"
    assert db.query(PostQueue).filter_by(draft_id=draft.id).count() == 0


def test_reject_an_already_approved_draft_raises_invalid_state(db: Session) -> None:
    draft = _make_pending_draft(db)
    service = ApprovalService(db=db)
    service.approve_reply(draft.id, approved_by="alice")

    with pytest.raises(InvalidApprovalStateError):
        service.reject_reply(draft.id, reason="too late")


def test_edit_reply_updates_text_and_marks_edited(db: Session) -> None:
    draft = _make_pending_draft(db, reply="Original reply")
    service = ApprovalService(db=db)

    result = service.edit_reply(draft.id, new_text="Edited reply", edited_by="alice")

    assert result.reply == "Edited reply"
    assert result.edited is True
    assert result.edited_by == "alice"
    assert result.edited_at is not None
    assert result.status == ReplyDraftStatus.PENDING


def test_edit_reply_after_approval_raises_invalid_state(db: Session) -> None:
    draft = _make_pending_draft(db)
    service = ApprovalService(db=db)
    service.approve_reply(draft.id, approved_by="alice")

    with pytest.raises(InvalidApprovalStateError):
        service.edit_reply(draft.id, new_text="too late", edited_by="alice")


def test_edit_reply_rejects_text_over_max_length(db: Session) -> None:
    draft = _make_pending_draft(db)
    service = ApprovalService(db=db)
    too_long = "x" * (MAX_REPLY_LENGTH + 1)

    with pytest.raises(ReplyTooLongError) as exc_info:
        service.edit_reply(draft.id, new_text=too_long, edited_by="alice")

    assert exc_info.value.length == MAX_REPLY_LENGTH + 1
    db.refresh(draft)
    assert draft.reply != too_long


def test_edit_reply_allows_text_at_exactly_max_length(db: Session) -> None:
    draft = _make_pending_draft(db)
    service = ApprovalService(db=db)
    exactly_max = "x" * MAX_REPLY_LENGTH

    result = service.edit_reply(draft.id, new_text=exactly_max, edited_by="alice")

    assert result.reply == exactly_max


def test_approve_reply_uses_the_edited_reply_text(db: Session) -> None:
    draft = _make_pending_draft(db, reply="Original reply")
    service = ApprovalService(db=db)
    service.edit_reply(draft.id, new_text="Edited reply", edited_by="alice")

    service.approve_reply(draft.id, approved_by="alice")

    queued = db.query(PostQueue).filter_by(draft_id=draft.id).one()
    assert queued.reply_text == "Edited reply"


def test_list_drafts_with_no_filters_returns_everything_newest_first(db: Session) -> None:
    first = _make_pending_draft(db, tweet_id="1")
    second = _make_pending_draft(db, tweet_id="2")

    service = ApprovalService(db=db)
    results = service.list_drafts()

    assert [d.id for d in results] == [second.id, first.id]


def test_list_drafts_filters_by_status(db: Session) -> None:
    pending = _make_pending_draft(db, tweet_id="1")
    approved = _make_pending_draft(db, tweet_id="2")
    approved.status = ReplyDraftStatus.APPROVED
    db.commit()

    service = ApprovalService(db=db)
    results = service.list_drafts(status=ReplyDraftStatus.APPROVED)

    assert [d.id for d in results] == [approved.id]
    assert pending.id not in [d.id for d in results]


def test_list_drafts_searches_reply_text(db: Session) -> None:
    _make_pending_draft(db, tweet_id="1", reply="Great signing for the club!")
    other = _make_pending_draft(db, tweet_id="2", reply="Congrats to the team")

    service = ApprovalService(db=db)
    results = service.list_drafts(search="Congrats")

    assert [d.id for d in results] == [other.id]


def test_list_drafts_searches_tweet_text_in_prompt(db: Session) -> None:
    match = _make_pending_draft(db, tweet_id="1")  # prompt contains "Chelsea sign a new striker."
    service = ApprovalService(db=db)

    results = service.list_drafts(search="striker")

    assert [d.id for d in results] == [match.id]


def test_list_drafts_search_is_case_insensitive(db: Session) -> None:
    match = _make_pending_draft(db, tweet_id="1", reply="Great SIGNING!")
    service = ApprovalService(db=db)

    results = service.list_drafts(search="signing")

    assert [d.id for d in results] == [match.id]


def test_list_drafts_combines_status_and_search(db: Session) -> None:
    target = _make_pending_draft(db, tweet_id="1", reply="Great signing!")
    target.status = ReplyDraftStatus.APPROVED
    _make_pending_draft(db, tweet_id="2", reply="Great signing but pending")
    db.commit()

    service = ApprovalService(db=db)
    results = service.list_drafts(status=ReplyDraftStatus.APPROVED, search="signing")

    assert [d.id for d in results] == [target.id]


def test_list_drafts_respects_limit(db: Session) -> None:
    for i in range(5):
        _make_pending_draft(db, tweet_id=str(i))

    service = ApprovalService(db=db)
    results = service.list_drafts(limit=2)

    assert len(results) == 2


def test_list_history_excludes_pending_drafts(db: Session) -> None:
    pending = _make_pending_draft(db, tweet_id="1")
    approved = _make_pending_draft(db, tweet_id="2")
    service = ApprovalService(db=db)
    service.approve_reply(approved.id, approved_by="alice")

    results = service.list_history()

    assert [d.id for d in results] == [approved.id]
    assert pending.id not in [d.id for d in results]


def test_list_history_includes_rejected_and_posted(db: Session) -> None:
    rejected = _make_pending_draft(db, tweet_id="1")
    posted = _make_pending_draft(db, tweet_id="2")
    service = ApprovalService(db=db)
    service.reject_reply(rejected.id, reason="not relevant")
    posted.status = ReplyDraftStatus.POSTED
    db.commit()

    results = service.list_history()

    assert {d.id for d in results} == {rejected.id, posted.id}


def test_list_history_orders_by_approved_at_then_created_at(db: Session) -> None:
    service = ApprovalService(db=db)
    older_approved = _make_pending_draft(db, tweet_id="1")
    service.approve_reply(older_approved.id, approved_by="alice")
    older_approved.approved_at = datetime(2020, 1, 1, tzinfo=timezone.utc)
    db.commit()

    newer_rejected = _make_pending_draft(db, tweet_id="2")
    service.reject_reply(newer_rejected.id, reason="n/a")
    newer_rejected.created_at = datetime(2020, 6, 1, tzinfo=timezone.utc)
    db.commit()

    results = service.list_history()

    assert [d.id for d in results] == [newer_rejected.id, older_approved.id]


def test_list_history_respects_limit(db: Session) -> None:
    service = ApprovalService(db=db)
    for i in range(5):
        draft = _make_pending_draft(db, tweet_id=str(i))
        service.reject_reply(draft.id, reason="n/a")

    results = service.list_history(limit=2)

    assert len(results) == 2
