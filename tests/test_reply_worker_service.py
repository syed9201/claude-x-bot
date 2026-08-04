"""Unit tests for ReplyWorkerService: posting approved replies to X from the outgoing queue."""

from collections.abc import Generator

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.database import Base
from app.models.reply_draft import ReplyDraft, ReplyDraftStatus
from app.models.reply_queue import QueueStatus, QueueType
from app.models.worker_config import WorkerConfig
from app.services import reply_worker_service
from app.services.queue_service import QueueService
from app.services.reply_worker_service import ReplyWorkerService, ReplyWorkerStats, get_worker_status
from app.services.token_manager import AuthenticationRequiredException
from app.services.twitter_service import PostedTweet, TwitterRateLimitError, TwitterServiceError
from app.services.worker_activity_service import WorkerActivityService
from app.services.worker_config_service import WorkerConfigService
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


@pytest.fixture(autouse=True)
def _isolated_stats(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reset the process-wide worker stats singleton so tests can't leak state into each other."""
    monkeypatch.setattr(reply_worker_service, "_stats", ReplyWorkerStats())


@pytest.fixture(autouse=True)
def _default_worker_config(db: Session) -> WorkerConfig:
    """Seed a live-mode, unpaused config by default, so these tests exercise the real
    TwitterService call path deterministically. Tests that specifically want dry-run or
    paused behavior flip it explicitly via WorkerConfigService, which overrides this."""
    config = WorkerConfig(dry_run=False, paused=False)
    db.add(config)
    db.commit()
    db.refresh(config)
    return config


class _FakeTwitterService:
    def __init__(self, *, posted: PostedTweet | None = None, error: Exception | None = None) -> None:
        self._posted = posted or PostedTweet(id="999", text="Great signing!")
        self._error = error
        self.calls: list[tuple[str, str]] = []

    def post_reply(self, *, tweet_id: str, text: str) -> PostedTweet:
        self.calls.append((tweet_id, text))
        if self._error:
            raise self._error
        return self._posted


def _make_approved_draft(db: Session, *, tweet_id: str | None = "123") -> ReplyDraft:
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


# --- process_once ---------------------------------------------------------------------------


def test_process_once_returns_zero_when_queue_is_empty(db: Session) -> None:
    worker = ReplyWorkerService(db=db, twitter_service=_FakeTwitterService())

    result = worker.process_once()

    assert result == 0
    status = get_worker_status()
    assert status.running is True
    assert status.last_run is not None


def test_process_once_processes_only_the_oldest_pending_item(db: Session) -> None:
    draft1 = _make_approved_draft(db, tweet_id="1")
    draft2 = _make_approved_draft(db, tweet_id="2")
    queue_service = QueueService(db)
    queue_service.enqueue(QueueType.OUTGOING, tweet_id=draft1.tweet_id, reply_id=draft1.id)
    queue_service.enqueue(QueueType.OUTGOING, tweet_id=draft2.tweet_id, reply_id=draft2.id)
    twitter_service = _FakeTwitterService()
    worker = ReplyWorkerService(db=db, twitter_service=twitter_service)

    result = worker.process_once()

    assert result == 1
    assert len(twitter_service.calls) == 1
    assert twitter_service.calls[0] == (draft1.tweet_id, draft1.reply)


# --- successful post -------------------------------------------------------------------------


def test_successful_post_updates_draft_and_completes_queue_item(db: Session) -> None:
    draft = _make_approved_draft(db)
    queue_service = QueueService(db)
    item = queue_service.enqueue(QueueType.OUTGOING, tweet_id=draft.tweet_id, reply_id=draft.id)
    twitter_service = _FakeTwitterService(posted=PostedTweet(id="999", text="Great signing!"))
    worker = ReplyWorkerService(db=db, twitter_service=twitter_service)

    worker.process_once()

    db.refresh(draft)
    assert draft.status == ReplyDraftStatus.POSTED
    assert draft.tweet_reply_id == "999"
    assert draft.posted_at is not None
    assert '"id": "999"' in draft.x_response
    assert '"text": "Great signing!"' in draft.x_response

    completed = queue_service.get(item.id)
    assert completed.status == QueueStatus.COMPLETED

    assert get_worker_status().processed == 1


def test_current_job_is_set_while_processing_and_cleared_afterward(db: Session) -> None:
    draft = _make_approved_draft(db)
    queue_service = QueueService(db)
    queue_service.enqueue(QueueType.OUTGOING, tweet_id=draft.tweet_id, reply_id=draft.id)

    observed_current_job: list[str | None] = []

    class _ObservingTwitterService(_FakeTwitterService):
        def post_reply(self, *, tweet_id: str, text: str) -> PostedTweet:
            observed_current_job.append(reply_worker_service._stats.current_job)
            return super().post_reply(tweet_id=tweet_id, text=text)

    worker = ReplyWorkerService(db=db, twitter_service=_ObservingTwitterService())
    worker.process_once()

    assert observed_current_job == [f"posting reply to tweet {draft.tweet_id}"]
    assert get_worker_status().current_job is None


def test_current_job_is_cleared_even_when_processing_fails(db: Session) -> None:
    queue_service = QueueService(db)
    queue_service.enqueue(QueueType.OUTGOING, tweet_id="123", reply_id=None)  # missing reply_id -> immediate fail
    worker = ReplyWorkerService(db=db, twitter_service=_FakeTwitterService())

    worker.process_once()

    assert get_worker_status().current_job is None


def test_successful_post_logs_claim_and_success_activity_events(db: Session) -> None:
    draft = _make_approved_draft(db)
    queue_service = QueueService(db)
    queue_service.enqueue(QueueType.OUTGOING, tweet_id=draft.tweet_id, reply_id=draft.id)
    worker = ReplyWorkerService(db=db, twitter_service=_FakeTwitterService())

    worker.process_once()

    events = WorkerActivityService(db).list_recent()
    actions_and_results = [(e.action, e.result) for e in events]
    assert ("claim", "info") in actions_and_results
    assert ("post", "success") in actions_and_results
    assert all(e.mode == "live" for e in events)


# --- permanent failures -----------------------------------------------------------------------


def test_fails_when_reply_id_missing(db: Session) -> None:
    queue_service = QueueService(db)
    item = queue_service.enqueue(QueueType.OUTGOING, tweet_id="123", reply_id=None)
    worker = ReplyWorkerService(db=db, twitter_service=_FakeTwitterService())

    worker.process_once()

    failed = queue_service.get(item.id)
    assert failed.attempts == 1


def test_fails_when_draft_missing(db: Session) -> None:
    queue_service = QueueService(db)
    item = queue_service.enqueue(QueueType.OUTGOING, tweet_id="123", reply_id=999)
    worker = ReplyWorkerService(db=db, twitter_service=_FakeTwitterService())

    worker.process_once()

    failed = queue_service.get(item.id)
    assert failed.attempts == 1


def test_fails_when_draft_not_approved(db: Session) -> None:
    draft = _make_approved_draft(db)
    draft.status = ReplyDraftStatus.PENDING
    db.commit()
    queue_service = QueueService(db)
    item = queue_service.enqueue(QueueType.OUTGOING, tweet_id=draft.tweet_id, reply_id=draft.id)
    twitter_service = _FakeTwitterService()
    worker = ReplyWorkerService(db=db, twitter_service=twitter_service)

    worker.process_once()

    failed = queue_service.get(item.id)
    assert failed.attempts == 1
    assert twitter_service.calls == []


def test_fails_when_no_tweet_id(db: Session) -> None:
    draft = _make_approved_draft(db, tweet_id=None)
    queue_service = QueueService(db)
    item = queue_service.enqueue(QueueType.OUTGOING, tweet_id=None, reply_id=draft.id)
    twitter_service = _FakeTwitterService()
    worker = ReplyWorkerService(db=db, twitter_service=twitter_service)

    worker.process_once()

    failed = queue_service.get(item.id)
    assert failed.attempts == 1
    assert twitter_service.calls == []


# --- retry / dead-letter / rate limiting ------------------------------------------------------


def test_generic_twitter_error_retries_and_increments_retry_stat(db: Session) -> None:
    draft = _make_approved_draft(db)
    queue_service = QueueService(db)
    item = queue_service.enqueue(QueueType.OUTGOING, tweet_id=draft.tweet_id, reply_id=draft.id, max_attempts=3)
    twitter_service = _FakeTwitterService(error=TwitterServiceError("X API request failed"))
    worker = ReplyWorkerService(db=db, twitter_service=twitter_service)

    worker.process_once()

    failed = queue_service.get(item.id)
    assert failed.status == QueueStatus.PENDING
    assert failed.attempts == 1
    assert get_worker_status().retries == 1
    assert get_worker_status().failed == 0

    db.refresh(draft)
    assert draft.status == ReplyDraftStatus.APPROVED

    events = WorkerActivityService(db).list_recent()
    assert ("post", "retry") in [(e.action, e.result) for e in events]


def test_dead_letters_after_max_attempts_and_increments_failed_stat(db: Session) -> None:
    draft = _make_approved_draft(db)
    queue_service = QueueService(db)
    item = queue_service.enqueue(QueueType.OUTGOING, tweet_id=draft.tweet_id, reply_id=draft.id, max_attempts=1)
    twitter_service = _FakeTwitterService(error=TwitterServiceError("boom"))
    worker = ReplyWorkerService(db=db, twitter_service=twitter_service)

    worker.process_once()

    failed = queue_service.get(item.id)
    assert failed.status == QueueStatus.FAILED
    assert get_worker_status().failed == 1
    assert get_worker_status().retries == 0

    events = WorkerActivityService(db).list_recent()
    assert ("post", "failed") in [(e.action, e.result) for e in events]


def test_rate_limit_error_enforces_retry_after_as_minimum_backoff(db: Session) -> None:
    draft = _make_approved_draft(db)
    queue_service = QueueService(db)
    item = queue_service.enqueue(QueueType.OUTGOING, tweet_id=draft.tweet_id, reply_id=draft.id, max_attempts=3)
    twitter_service = _FakeTwitterService(error=TwitterRateLimitError(500.0))
    worker = ReplyWorkerService(db=db, twitter_service=twitter_service)

    before = ensure_utc(item.scheduled_at)
    worker.process_once()

    failed = queue_service.get(item.id)
    assert failed.status == QueueStatus.PENDING
    scheduled_at = ensure_utc(failed.scheduled_at)
    assert (scheduled_at - before).total_seconds() >= 490  # ~500s, allowing for test runtime
    assert get_worker_status().retries == 1


# --- crash safety: a claimed item must never be left stuck in "processing" -------------------


def test_unexpected_exception_still_resolves_the_item_instead_of_leaving_it_processing(db: Session) -> None:
    """Regression test: an exception TwitterService never wraps as TwitterServiceError (e.g. a
    token refresh failure) used to propagate uncaught, leaving the claimed item stranded in
    PROCESSING forever and skipping every stat increment. It must now always resolve."""
    draft = _make_approved_draft(db)
    queue_service = QueueService(db)
    item = queue_service.enqueue(QueueType.OUTGOING, tweet_id=draft.tweet_id, reply_id=draft.id, max_attempts=3)
    twitter_service = _FakeTwitterService(error=RuntimeError("boom, totally unexpected"))
    worker = ReplyWorkerService(db=db, twitter_service=twitter_service)

    worker.process_once()

    resolved = queue_service.get(item.id)
    assert resolved.status != QueueStatus.PROCESSING
    assert resolved.status == QueueStatus.PENDING
    assert resolved.attempts == 1
    assert "boom" in resolved.last_error
    assert get_worker_status().retries == 1


def test_authentication_required_exception_still_resolves_the_item(db: Session) -> None:
    """The specific real-world case: TwitterService.post_reply() raising
    AuthenticationRequiredException (an expired/revoked X refresh token) is not a
    TwitterServiceError, but must still resolve the queue item rather than crash the tick."""
    draft = _make_approved_draft(db)
    queue_service = QueueService(db)
    item = queue_service.enqueue(QueueType.OUTGOING, tweet_id=draft.tweet_id, reply_id=draft.id, max_attempts=1)
    twitter_service = _FakeTwitterService(error=AuthenticationRequiredException("X refresh token is invalid"))
    worker = ReplyWorkerService(db=db, twitter_service=twitter_service)

    worker.process_once()

    resolved = queue_service.get(item.id)
    assert resolved.status == QueueStatus.FAILED
    assert get_worker_status().failed == 1


# --- dry-run mode (runtime-configurable via WorkerConfigService) --------------------------


def test_dry_run_skips_the_real_post_and_completes_the_item(db: Session) -> None:
    WorkerConfigService(db).set_dry_run(True, changed_by="test")
    draft = _make_approved_draft(db)
    queue_service = QueueService(db)
    item = queue_service.enqueue(QueueType.OUTGOING, tweet_id=draft.tweet_id, reply_id=draft.id)
    twitter_service = _FakeTwitterService()
    worker = ReplyWorkerService(db=db, twitter_service=twitter_service)

    result = worker.process_once()

    assert result == 1
    assert twitter_service.calls == []  # the real API was never called

    completed = queue_service.get(item.id)
    assert completed.status == QueueStatus.COMPLETED

    db.refresh(draft)
    assert draft.status == ReplyDraftStatus.APPROVED  # nothing was actually posted

    assert get_worker_status().processed == 1

    events = WorkerActivityService(db).list_recent()
    assert ("post", "dry_run") in [(e.action, e.result) for e in events]
    assert all(e.mode == "dry_run" for e in events if e.action == "post")


def test_worker_rereads_config_every_cycle_without_restart(db: Session) -> None:
    """The config must be re-read fresh each `process_once()` call — not cached at
    construction — so a dashboard toggle takes effect on the very next tick."""
    config_service = WorkerConfigService(db)
    draft1 = _make_approved_draft(db, tweet_id="1")
    draft2 = _make_approved_draft(db, tweet_id="2")
    queue_service = QueueService(db)
    queue_service.enqueue(QueueType.OUTGOING, tweet_id=draft1.tweet_id, reply_id=draft1.id)
    twitter_service = _FakeTwitterService()
    worker = ReplyWorkerService(db=db, twitter_service=twitter_service)  # one instance, reused

    worker.process_once()  # live mode (default): should really call TwitterService
    assert len(twitter_service.calls) == 1

    config_service.set_dry_run(True, changed_by="test")
    queue_service.enqueue(QueueType.OUTGOING, tweet_id=draft2.tweet_id, reply_id=draft2.id)
    worker.process_once()  # now dry-run: should NOT call TwitterService again

    assert len(twitter_service.calls) == 1  # unchanged - the second item was a dry run


# --- emergency stop / pause -----------------------------------------------------------------


def test_paused_worker_skips_the_cycle_without_claiming_anything(db: Session) -> None:
    WorkerConfigService(db).pause(paused_by="test")
    draft = _make_approved_draft(db)
    queue_service = QueueService(db)
    item = queue_service.enqueue(QueueType.OUTGOING, tweet_id=draft.tweet_id, reply_id=draft.id)
    twitter_service = _FakeTwitterService()
    worker = ReplyWorkerService(db=db, twitter_service=twitter_service)

    result = worker.process_once()

    assert result == 0
    assert twitter_service.calls == []
    untouched = queue_service.get(item.id)
    assert untouched.status == QueueStatus.PENDING
    assert get_worker_status().processed == 0
    assert get_worker_status().running is True  # still "alive", just skipping


def test_resuming_after_pause_processes_normally(db: Session) -> None:
    config_service = WorkerConfigService(db)
    config_service.pause(paused_by="test")
    draft = _make_approved_draft(db)
    queue_service = QueueService(db)
    queue_service.enqueue(QueueType.OUTGOING, tweet_id=draft.tweet_id, reply_id=draft.id)
    twitter_service = _FakeTwitterService()
    worker = ReplyWorkerService(db=db, twitter_service=twitter_service)

    worker.process_once()
    assert twitter_service.calls == []

    config_service.resume(resumed_by="test")
    result = worker.process_once()

    assert result == 1
    assert len(twitter_service.calls) == 1
