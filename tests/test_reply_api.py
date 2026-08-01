"""Tests for the POST /reply/generate and GET /reply/drafts endpoints."""

from collections.abc import Generator
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.database import Base, get_db
from app.main import app
from app.models.reply_draft import ReplyDraft, ReplyDraftStatus
from app.services.claude_service import ClaudeCompletion, ClaudeServiceError, get_claude_service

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
    app.dependency_overrides.pop(get_claude_service, None)
    Base.metadata.drop_all(bind=engine)


class _FakeClaudeService:
    def __init__(self, text: str) -> None:
        self._text = text

    def complete(self, *, system_prompt: str, user_prompt: str, max_tokens: int = 150) -> ClaudeCompletion:
        return ClaudeCompletion(
            text=self._text, model="claude-sonnet-5", tokens_input=10, tokens_output=20, cost_estimate=0.001
        )


class _FailingClaudeService:
    def complete(self, *, system_prompt: str, user_prompt: str, max_tokens: int = 150) -> ClaudeCompletion:
        raise ClaudeServiceError("Claude API returned status=500: server error")


def test_generate_reply_returns_the_reply_text() -> None:
    app.dependency_overrides[get_claude_service] = lambda: _FakeClaudeService(
        "Interesting signing. It'll be exciting to see how quickly he adapts."
    )

    response = client.post("/reply/generate", json={"tweet": "Chelsea sign a new striker."})

    assert response.status_code == 200
    assert response.json() == {"reply": "Interesting signing. It'll be exciting to see how quickly he adapts."}


def test_generate_reply_persists_a_draft() -> None:
    app.dependency_overrides[get_claude_service] = lambda: _FakeClaudeService("Nice one!")

    client.post("/reply/generate", json={"tweet": "Chelsea sign a new striker.", "tweet_id": "555"})

    session = TestSessionLocal()
    draft = session.query(ReplyDraft).filter_by(tweet_id="555").one()
    session.close()

    assert draft.reply == "Nice one!"
    assert draft.status == ReplyDraftStatus.PENDING


def test_generate_reply_returns_422_for_unsafe_content() -> None:
    app.dependency_overrides[get_claude_service] = lambda: _FakeClaudeService(
        "I will kill you if you say that again"
    )

    response = client.post("/reply/generate", json={"tweet": "Some tweet"})

    assert response.status_code == 422

    session = TestSessionLocal()
    draft = session.query(ReplyDraft).one()
    session.close()
    assert draft.status == ReplyDraftStatus.REJECTED


def test_generate_reply_returns_502_on_claude_failure() -> None:
    app.dependency_overrides[get_claude_service] = lambda: _FailingClaudeService()

    response = client.post("/reply/generate", json={"tweet": "Chelsea sign a new striker."})

    assert response.status_code == 502


def test_list_drafts_returns_recent_drafts_newest_first() -> None:
    session = TestSessionLocal()
    session.add_all(
        [
            ReplyDraft(
                tweet_id="1",
                prompt="system\n\nuser 1",
                reply="Older reply",
                model="claude-sonnet-5",
                tokens_input=10,
                tokens_output=20,
                cost_estimate=0.001,
                status=ReplyDraftStatus.PENDING,
                created_at=datetime(2026, 8, 1, 10, 0, 0, tzinfo=timezone.utc),
            ),
            ReplyDraft(
                tweet_id="2",
                prompt="system\n\nuser 2",
                reply="Newer reply",
                model="claude-sonnet-5",
                tokens_input=11,
                tokens_output=21,
                cost_estimate=0.002,
                status=ReplyDraftStatus.PENDING,
                created_at=datetime(2026, 8, 1, 11, 0, 0, tzinfo=timezone.utc),
            ),
        ]
    )
    session.commit()
    session.close()

    response = client.get("/reply/drafts")
    body = response.json()

    assert response.status_code == 200
    assert len(body) == 2
    assert body[0]["reply"] == "Newer reply"
    assert body[1]["reply"] == "Older reply"
    assert body[0]["status"] == "pending"
