"""Unit tests for the incoming and outgoing reply_queue workers."""

from collections.abc import Generator
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.database import Base
from app.models.reply_draft import ReplyDraft, ReplyDraftStatus
from app.models.reply_queue import QueueStatus, QueueType
from app.models.tweet import Tweet
from app.services.claude_service import ClaudeServiceError
from app.services.queue_service import QueueService
from app.services.reply_service import GeneratedReply, UnsafeReplyError
from app.services.twitter_service import TwitterServiceError
from app.workers import incoming_worker, outgoing_worker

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


def _make_tweet(db: Session, *, tweet_id: str = "123") -> Tweet:
    tweet = Tweet(
        tweet_id=tweet_id,
        author_id="1",
        author_username="author1",
        text="Chelsea sign a new striker.",
        language="en",
        conversation_id=tweet_id,
        created_at=datetime.now(timezone.utc),
        processed=False,
    )
    db.add(tweet)
    db.commit()
    db.refresh(tweet)
    return tweet


class _FakeReplyService:
    def __init__(self, *, draft_id: int = 1, unsafe: bool = False, error: bool = False) -> None:
        self._draft_id = draft_id
        self._unsafe = unsafe
        self._error = error
        self.calls = 0

    def generate_reply(self, tweet_context: object) -> GeneratedReply:
        self.calls += 1
        if self._error:
            raise ClaudeServiceError("Claude API returned status=500")
        if self._unsafe:
            raise UnsafeReplyError("violence")
        return GeneratedReply(reply="Great signing!", draft_id=self._draft_id)


class _FakeTwitterService:
    def __init__(self, *, posted_id: str = "999", error: bool = False) -> None:
        self._posted_id = posted_id
        self._error = error
        self.calls: list[tuple[str, str]] = []

    def post_reply(self, *, tweet_id: str, text: str) -> str:
        self.calls.append((tweet_id, text))
        if self._error:
            raise TwitterServiceError("X API request failed")
        return self._posted_id


# --- incoming worker ---------------------------------------------------------------------


def test_incoming_worker_generates_a_draft_and_enqueues_approval(db: Session) -> None:
    tweet = _make_tweet(db)
    queue_service = QueueService(db)
    item = queue_service.enqueue(QueueType.INCOMING, tweet_id=tweet.tweet_id)
    reply_service = _FakeReplyService(draft_id=42)

    incoming_worker._process_item(item, db=db, queue_service=queue_service, reply_service=reply_service)

    completed = queue_service.get(item.id)
    assert completed.status == QueueStatus.COMPLETED

    approval_items = queue_service.list_items(queue_type=QueueType.APPROVAL)
    assert len(approval_items) == 1
    assert approval_items[0].reply_id == 42
    assert approval_items[0].tweet_id == tweet.tweet_id

    db.refresh(tweet)
    assert tweet.processed is True


def test_incoming_worker_completes_without_approval_when_reply_is_unsafe(db: Session) -> None:
    tweet = _make_tweet(db)
    queue_service = QueueService(db)
    item = queue_service.enqueue(QueueType.INCOMING, tweet_id=tweet.tweet_id)
    reply_service = _FakeReplyService(unsafe=True)

    incoming_worker._process_item(item, db=db, queue_service=queue_service, reply_service=reply_service)

    completed = queue_service.get(item.id)
    assert completed.status == QueueStatus.COMPLETED
    assert queue_service.list_items(queue_type=QueueType.APPROVAL) == []


def test_incoming_worker_fails_the_item_on_a_transient_claude_error(db: Session) -> None:
    tweet = _make_tweet(db)
    queue_service = QueueService(db)
    item = queue_service.enqueue(QueueType.INCOMING, tweet_id=tweet.tweet_id, max_attempts=3)
    reply_service = _FakeReplyService(error=True)

    incoming_worker._process_item(item, db=db, queue_service=queue_service, reply_service=reply_service)

    failed = queue_service.get(item.id)
    assert failed.status == QueueStatus.PENDING
    assert failed.attempts == 1
    assert "500" in failed.last_error


def test_incoming_worker_fails_when_tweet_not_found(db: Session) -> None:
    queue_service = QueueService(db)
    item = queue_service.enqueue(QueueType.INCOMING, tweet_id="does-not-exist")
    reply_service = _FakeReplyService()

    incoming_worker._process_item(item, db=db, queue_service=queue_service, reply_service=reply_service)

    failed = queue_service.get(item.id)
    assert failed.attempts == 1
    assert reply_service.calls == 0


def test_incoming_worker_fails_when_item_has_no_tweet_id(db: Session) -> None:
    queue_service = QueueService(db)
    item = queue_service.enqueue(QueueType.INCOMING, tweet_id=None)
    reply_service = _FakeReplyService()

    incoming_worker._process_item(item, db=db, queue_service=queue_service, reply_service=reply_service)

    failed = queue_service.get(item.id)
    assert failed.attempts == 1
    assert reply_service.calls == 0


# --- outgoing worker ----------------------------------------------------------------------


def _make_approved_draft(db: Session, *, tweet_id: str = "123") -> ReplyDraft:
    draft = ReplyDraft(
        tweet_id=tweet_id,
        prompt="system\n\nuser",
        reply="Great signing!",
        model="claude-sonnet-5",
        tokens_input=10,
        tokens_output=20,
        cost_estimate=0.001,
        status=ReplyDraftStatus.APPROVED,
    )
    db.add(draft)
    db.commit()
    db.refresh(draft)
    return draft


def test_outgoing_worker_posts_an_approved_draft_and_marks_it_posted(db: Session) -> None:
    draft = _make_approved_draft(db)
    queue_service = QueueService(db)
    item = queue_service.enqueue(QueueType.OUTGOING, tweet_id=draft.tweet_id, reply_id=draft.id)
    twitter_service = _FakeTwitterService(posted_id="999")

    outgoing_worker._process_item(item, db=db, queue_service=queue_service, twitter_service=twitter_service)

    completed = queue_service.get(item.id)
    assert completed.status == QueueStatus.COMPLETED
    assert twitter_service.calls == [(draft.tweet_id, draft.reply)]

    db.refresh(draft)
    assert draft.status == ReplyDraftStatus.POSTED


def test_outgoing_worker_fails_when_draft_missing(db: Session) -> None:
    queue_service = QueueService(db)
    item = queue_service.enqueue(QueueType.OUTGOING, tweet_id="123", reply_id=999)
    twitter_service = _FakeTwitterService()

    outgoing_worker._process_item(item, db=db, queue_service=queue_service, twitter_service=twitter_service)

    failed = queue_service.get(item.id)
    assert failed.attempts == 1
    assert twitter_service.calls == []


def test_outgoing_worker_fails_when_draft_not_approved(db: Session) -> None:
    draft = _make_approved_draft(db)
    draft.status = ReplyDraftStatus.PENDING
    db.commit()
    queue_service = QueueService(db)
    item = queue_service.enqueue(QueueType.OUTGOING, tweet_id=draft.tweet_id, reply_id=draft.id)
    twitter_service = _FakeTwitterService()

    outgoing_worker._process_item(item, db=db, queue_service=queue_service, twitter_service=twitter_service)

    failed = queue_service.get(item.id)
    assert failed.attempts == 1
    assert twitter_service.calls == []


def test_outgoing_worker_fails_when_item_has_no_reply_id(db: Session) -> None:
    queue_service = QueueService(db)
    item = queue_service.enqueue(QueueType.OUTGOING, tweet_id="123", reply_id=None)
    twitter_service = _FakeTwitterService()

    outgoing_worker._process_item(item, db=db, queue_service=queue_service, twitter_service=twitter_service)

    failed = queue_service.get(item.id)
    assert failed.attempts == 1
    assert twitter_service.calls == []


def test_outgoing_worker_fails_when_no_tweet_id_to_reply_to(db: Session) -> None:
    draft = _make_approved_draft(db, tweet_id=None)
    queue_service = QueueService(db)
    item = queue_service.enqueue(QueueType.OUTGOING, tweet_id=None, reply_id=draft.id)
    twitter_service = _FakeTwitterService()

    outgoing_worker._process_item(item, db=db, queue_service=queue_service, twitter_service=twitter_service)

    failed = queue_service.get(item.id)
    assert failed.attempts == 1
    assert twitter_service.calls == []


def test_outgoing_worker_fails_on_twitter_service_error(db: Session) -> None:
    draft = _make_approved_draft(db)
    queue_service = QueueService(db)
    item = queue_service.enqueue(QueueType.OUTGOING, tweet_id=draft.tweet_id, reply_id=draft.id)
    twitter_service = _FakeTwitterService(error=True)

    outgoing_worker._process_item(item, db=db, queue_service=queue_service, twitter_service=twitter_service)

    failed = queue_service.get(item.id)
    assert failed.attempts == 1
    assert failed.status == QueueStatus.PENDING

    db.refresh(draft)
    assert draft.status == ReplyDraftStatus.APPROVED
