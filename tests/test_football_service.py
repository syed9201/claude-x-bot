"""Unit tests for FootballService: monitored account/keyword CRUD and dashboard stats."""

from collections.abc import Generator
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.db.database import Base
from app.models.football_collector_event import FootballCollectorEvent
from app.models.keyword import KeywordCategory
from app.models.tweet import Tweet
from app.services.football_service import (
    AccountNotFoundError,
    DuplicateAccountError,
    DuplicateKeywordError,
    FootballService,
    KeywordNotFoundError,
)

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


@pytest.fixture
def service(db: Session) -> FootballService:
    return FootballService(db)


# -- accounts ------------------------------------------------------------


def test_create_and_list_account(service: FootballService) -> None:
    account = service.create_account(username="FabrizioRomano", display_name="Fabrizio Romano")

    assert account.id is not None
    assert account.enabled is True
    assert [a.username for a in service.list_accounts()] == ["FabrizioRomano"]


def test_create_account_rejects_duplicate_username(service: FootballService) -> None:
    service.create_account(username="FabrizioRomano", display_name="Fabrizio Romano")

    with pytest.raises(DuplicateAccountError):
        service.create_account(username="FabrizioRomano", display_name="Duplicate")


def test_update_account_partial_fields(service: FootballService) -> None:
    account = service.create_account(username="FabrizioRomano", display_name="Fabrizio Romano")

    updated = service.update_account(account.id, enabled=False, polling_interval_seconds=120)

    assert updated.enabled is False
    assert updated.polling_interval_seconds == 120
    assert updated.display_name == "Fabrizio Romano"  # untouched


def test_update_account_raises_when_not_found(service: FootballService) -> None:
    with pytest.raises(AccountNotFoundError):
        service.update_account(999, enabled=False)


def test_delete_account_removes_it(service: FootballService) -> None:
    account = service.create_account(username="FabrizioRomano", display_name="Fabrizio Romano")

    service.delete_account(account.id)

    assert service.list_accounts() == []


def test_delete_account_raises_when_not_found(service: FootballService) -> None:
    with pytest.raises(AccountNotFoundError):
        service.delete_account(999)


# -- keywords --------------------------------------------------------------


def test_create_and_list_keyword(service: FootballService) -> None:
    keyword = service.create_keyword(keyword="Transfer", category=KeywordCategory.TRANSFER)

    assert keyword.id is not None
    assert keyword.enabled is True
    assert [k.keyword for k in service.list_keywords()] == ["Transfer"]


def test_create_keyword_rejects_duplicate(service: FootballService) -> None:
    service.create_keyword(keyword="Transfer", category=KeywordCategory.TRANSFER)

    with pytest.raises(DuplicateKeywordError):
        service.create_keyword(keyword="Transfer", category=KeywordCategory.CLUB)


def test_update_keyword_partial_fields(service: FootballService) -> None:
    keyword = service.create_keyword(keyword="Transfer", category=KeywordCategory.TRANSFER)

    updated = service.update_keyword(keyword.id, enabled=False)

    assert updated.enabled is False
    assert updated.priority == 5  # untouched


def test_update_keyword_raises_when_not_found(service: FootballService) -> None:
    with pytest.raises(KeywordNotFoundError):
        service.update_keyword(999, enabled=False)


def test_delete_keyword_removes_it(service: FootballService) -> None:
    keyword = service.create_keyword(keyword="Transfer", category=KeywordCategory.TRANSFER)

    service.delete_keyword(keyword.id)

    assert service.list_keywords() == []


def test_delete_keyword_raises_when_not_found(service: FootballService) -> None:
    with pytest.raises(KeywordNotFoundError):
        service.delete_keyword(999)


# -- stats -------------------------------------------------------------


def test_stats_on_empty_database(service: FootballService) -> None:
    stats = service.get_stats()

    assert stats.total_monitored_accounts == 0
    assert stats.online_accounts == 0
    assert stats.tweets_collected_today == 0
    assert stats.keyword_matches_today == 0
    assert stats.queue_injected_today == 0
    assert stats.last_api_call_at is None
    assert stats.rate_limit is None
    assert stats.last_collected_tweet is None


def test_stats_counts_accounts_total_and_online(service: FootballService) -> None:
    service.create_account(username="Account1", display_name="Account1", enabled=True)
    service.create_account(username="Account2", display_name="Account2", enabled=False)

    stats = service.get_stats()

    assert stats.total_monitored_accounts == 2
    assert stats.online_accounts == 1


def test_stats_counts_todays_events_only(db: Session, service: FootballService) -> None:
    now = datetime.now(timezone.utc)
    yesterday = now - timedelta(days=1)

    db.add_all(
        [
            FootballCollectorEvent(action="tweet_saved", created_at=now, tweet_id="1"),
            FootballCollectorEvent(action="tweet_saved", created_at=yesterday, tweet_id="2"),
            FootballCollectorEvent(action="keyword_matched", created_at=now),
            FootballCollectorEvent(action="keyword_matched", created_at=yesterday),
            FootballCollectorEvent(action="queue_injected", created_at=now, tweet_id="1"),
        ]
    )
    db.commit()

    stats = service.get_stats()

    assert stats.tweets_collected_today == 1
    assert stats.keyword_matches_today == 1
    assert stats.queue_injected_today == 1


def test_stats_reports_last_api_call_and_rate_limit(db: Session, service: FootballService) -> None:
    db.add(FootballCollectorEvent(action="api_call", account_username="FabrizioRomano", detail="180/450"))
    db.commit()

    stats = service.get_stats()

    assert stats.last_api_call_at is not None
    assert stats.rate_limit == "180/450"


def test_stats_reports_last_collected_tweet_with_text_lookup(db: Session, service: FootballService) -> None:
    db.add(
        Tweet(
            tweet_id="42",
            author_id="1",
            author_username="FabrizioRomano",
            text="HERE WE GO! Deal confirmed",
            language="en",
            created_at=datetime.now(timezone.utc),
            processed=False,
        )
    )
    db.commit()
    db.add(
        FootballCollectorEvent(
            action="tweet_saved",
            account_username="FabrizioRomano",
            tweet_id="42",
            matched_keywords="Here We Go",
        )
    )
    db.commit()

    stats = service.get_stats()

    assert stats.last_collected_tweet is not None
    assert stats.last_collected_tweet.tweet_id == "42"
    assert stats.last_collected_tweet.text == "HERE WE GO! Deal confirmed"
    assert stats.last_collected_tweet.matched_keywords == "Here We Go"


def test_stats_uses_most_recent_event_when_multiple_exist(db: Session, service: FootballService) -> None:
    now = datetime.now(timezone.utc)
    db.add_all(
        [
            FootballCollectorEvent(action="tweet_saved", tweet_id="1", created_at=now - timedelta(minutes=10)),
            FootballCollectorEvent(action="tweet_saved", tweet_id="2", created_at=now),
        ]
    )
    db.commit()

    stats = service.get_stats()

    assert stats.last_collected_tweet.tweet_id == "2"
