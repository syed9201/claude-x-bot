"""Unit tests for ReplyService: generation, safety filtering, and persistence."""

from collections.abc import Generator

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.database import Base
from app.models.reply_draft import ReplyDraft, ReplyDraftStatus
from app.services.claude_service import ClaudeCompletion, ClaudeServiceError, TweetContext
from app.services.reply_service import ReplyService, UnsafeReplyError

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


class _FakeClaudeService:
    def __init__(
        self, text: str, *, tokens_input: int = 12, tokens_output: int = 24, latency_ms: float = 275.0
    ) -> None:
        self._text = text
        self._tokens_input = tokens_input
        self._tokens_output = tokens_output
        self._latency_ms = latency_ms
        self.calls = 0

    def complete(self, *, system_prompt: str, user_prompt: str, max_tokens: int = 150) -> ClaudeCompletion:
        self.calls += 1
        return ClaudeCompletion(
            text=self._text,
            model="claude-sonnet-5",
            tokens_input=self._tokens_input,
            tokens_output=self._tokens_output,
            cost_estimate=0.001,
            latency_ms=self._latency_ms,
        )


class _FailingClaudeService:
    def complete(self, *, system_prompt: str, user_prompt: str, max_tokens: int = 150) -> ClaudeCompletion:
        raise ClaudeServiceError("Claude API returned status=500")


def test_generate_reply_persists_a_generated_draft_and_returns_it(db: Session) -> None:
    claude = _FakeClaudeService("Great signing for the club!")
    service = ReplyService(db=db, claude_service=claude)

    result = service.generate_reply(TweetContext(text="Chelsea sign a new striker.", tweet_id="123"))

    assert result.reply == "Great signing for the club!"
    assert claude.calls == 1

    draft = db.query(ReplyDraft).filter_by(id=result.draft_id).one()
    assert draft.tweet_id == "123"
    assert draft.reply == "Great signing for the club!"
    assert draft.model == "claude-sonnet-5"
    assert draft.tokens_input == 12
    assert draft.tokens_output == 24
    assert draft.latency_ms == 275.0
    assert draft.status == ReplyDraftStatus.PENDING
    assert "Chelsea sign a new striker." in draft.prompt


def test_generate_reply_rejects_and_persists_unsafe_content(db: Session) -> None:
    claude = _FakeClaudeService("I will kill you if you say that again")
    service = ReplyService(db=db, claude_service=claude)

    with pytest.raises(UnsafeReplyError) as exc_info:
        service.generate_reply(TweetContext(text="Some tweet"))

    assert exc_info.value.category == "violence"

    drafts = db.query(ReplyDraft).all()
    assert len(drafts) == 1
    assert drafts[0].status == ReplyDraftStatus.REJECTED


def test_generate_reply_propagates_claude_service_errors_without_persisting(db: Session) -> None:
    service = ReplyService(db=db, claude_service=_FailingClaudeService())

    with pytest.raises(ClaudeServiceError):
        service.generate_reply(TweetContext(text="Some tweet"))

    assert db.query(ReplyDraft).count() == 0
