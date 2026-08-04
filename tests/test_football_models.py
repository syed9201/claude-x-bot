"""Tests for the Sprint 13A ORM models: MonitoredAccount, Keyword, FootballCollectorEvent."""

from collections.abc import Generator

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.db.database import Base
from app.models.football_collector_event import FootballCollectorEvent
from app.models.keyword import Keyword, KeywordCategory
from app.models.monitored_account import MonitoredAccount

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


def test_monitored_account_defaults(db: Session) -> None:
    account = MonitoredAccount(username="FabrizioRomano", display_name="Fabrizio Romano")
    db.add(account)
    db.commit()
    db.refresh(account)

    assert account.enabled is True
    assert account.polling_interval_seconds == 60
    assert account.priority == 5
    assert account.last_seen_tweet_id is None
    assert account.created_at is not None
    assert account.updated_at is not None


def test_monitored_account_username_is_unique(db: Session) -> None:
    db.add(MonitoredAccount(username="FabrizioRomano", display_name="Fabrizio Romano"))
    db.commit()

    db.add(MonitoredAccount(username="FabrizioRomano", display_name="Duplicate"))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_keyword_defaults(db: Session) -> None:
    keyword = Keyword(keyword="Transfer", category=KeywordCategory.TRANSFER)
    db.add(keyword)
    db.commit()
    db.refresh(keyword)

    assert keyword.enabled is True
    assert keyword.priority == 5
    assert keyword.created_at is not None


def test_keyword_is_unique(db: Session) -> None:
    db.add(Keyword(keyword="Transfer", category=KeywordCategory.TRANSFER))
    db.commit()

    db.add(Keyword(keyword="Transfer", category=KeywordCategory.CLUB))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


@pytest.mark.parametrize("category", list(KeywordCategory))
def test_keyword_supports_every_category(db: Session, category: KeywordCategory) -> None:
    keyword = Keyword(keyword=f"kw-{category.value}", category=category)
    db.add(keyword)
    db.commit()
    db.refresh(keyword)

    assert keyword.category == category


def test_football_collector_event_stores_all_fields(db: Session) -> None:
    event = FootballCollectorEvent(
        action="tweet_saved",
        account_username="FabrizioRomano",
        tweet_id="123",
        matched_keywords="Transfer, Here We Go",
        detail="saved",
    )
    db.add(event)
    db.commit()
    db.refresh(event)

    assert event.created_at is not None
    assert event.action == "tweet_saved"
    assert event.account_username == "FabrizioRomano"
    assert event.tweet_id == "123"
    assert event.matched_keywords == "Transfer, Here We Go"


def test_football_collector_event_optional_fields_default_to_none(db: Session) -> None:
    event = FootballCollectorEvent(action="api_call")
    db.add(event)
    db.commit()
    db.refresh(event)

    assert event.account_username is None
    assert event.tweet_id is None
    assert event.matched_keywords is None
    assert event.detail is None
