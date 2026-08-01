"""Tests for the Tweet and Reply ORM models."""

from collections.abc import Generator
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.db.database import Base
from app.models import Reply, ReplyStatus, Tweet

engine = create_engine("sqlite:///:memory:")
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


def test_tweet_defaults_to_pending_and_unprocessed(db: Session) -> None:
    tweet = Tweet(
        tweet_id="1234567890",
        author_id="42",
        author_username="octocat",
        text="Hello from X",
        language="en",
        created_at=datetime.now(timezone.utc),
    )
    db.add(tweet)
    db.commit()
    db.refresh(tweet)

    assert tweet.id is not None
    assert tweet.processed is False
    assert tweet.reply_status is ReplyStatus.PENDING
    assert tweet.created_on is not None


def test_reply_links_back_to_its_tweet(db: Session) -> None:
    tweet = Tweet(
        tweet_id="999",
        author_id="7",
        author_username="ghost",
        text="Anyone using SQLAlchemy 2.0?",
        language="en",
        created_at=datetime.now(timezone.utc),
    )
    db.add(tweet)
    db.commit()
    db.refresh(tweet)

    reply = Reply(
        tweet_id=tweet.id,
        reply_text="Yes, it's great with typed mapped columns.",
        claude_model="claude-sonnet-5",
    )
    db.add(reply)
    db.commit()
    db.refresh(reply)

    assert reply.approved is False
    assert reply.posted is False
    assert reply.tweet is tweet
    assert tweet.replies == [reply]
