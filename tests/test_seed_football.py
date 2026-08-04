"""Tests for the Sprint 13A default account/keyword seed data."""

from collections.abc import Generator

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.db.database import Base
from app.db.seed_football import (
    CLUB_KEYWORDS,
    COMPETITION_KEYWORDS,
    DEFAULT_ACCOUNTS,
    PLAYER_KEYWORDS,
    TRANSFER_KEYWORDS,
    seed_keywords,
    seed_monitored_accounts,
)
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


def test_default_accounts_list_has_exactly_20_unique_usernames() -> None:
    usernames = [username for username, _ in DEFAULT_ACCOUNTS]
    assert len(usernames) == 20
    assert len(set(usernames)) == 20


def test_seed_monitored_accounts_inserts_all_20(db: Session) -> None:
    seed_monitored_accounts(db)

    accounts = db.query(MonitoredAccount).all()
    assert len(accounts) == 20
    assert {a.username for a in accounts} == {u for u, _ in DEFAULT_ACCOUNTS}
    assert all(a.enabled for a in accounts)


def test_seed_monitored_accounts_is_idempotent(db: Session) -> None:
    seed_monitored_accounts(db)
    seed_monitored_accounts(db)

    assert db.query(MonitoredAccount).count() == 20


def test_seed_monitored_accounts_does_not_touch_existing_rows(db: Session) -> None:
    seed_monitored_accounts(db)
    account = db.query(MonitoredAccount).filter_by(username="FabrizioRomano").one()
    account.polling_interval_seconds = 999
    db.commit()

    seed_monitored_accounts(db)

    account = db.query(MonitoredAccount).filter_by(username="FabrizioRomano").one()
    assert account.polling_interval_seconds == 999


def test_seed_keywords_inserts_every_category(db: Session) -> None:
    seed_keywords(db)

    keywords = db.query(Keyword).all()
    assert len(keywords) == len(TRANSFER_KEYWORDS) + len(COMPETITION_KEYWORDS) + len(PLAYER_KEYWORDS) + len(
        CLUB_KEYWORDS
    )

    by_category: dict[KeywordCategory, int] = {}
    for kw in keywords:
        by_category[kw.category] = by_category.get(kw.category, 0) + 1

    assert by_category[KeywordCategory.TRANSFER] == len(TRANSFER_KEYWORDS) == 14
    assert by_category[KeywordCategory.COMPETITION] == len(COMPETITION_KEYWORDS) == 8
    assert by_category[KeywordCategory.PLAYER] == len(PLAYER_KEYWORDS) == 30
    assert by_category[KeywordCategory.CLUB] == len(CLUB_KEYWORDS) == 15


def test_seed_keywords_is_idempotent(db: Session) -> None:
    seed_keywords(db)
    seed_keywords(db)

    assert db.query(Keyword).count() == 67


@pytest.mark.parametrize(
    "keyword",
    ["Transfer", "Medical", "Official", "Done Deal", "Here We Go", "Agreement", "Exclusive", "Bid"],
)
def test_seed_keywords_includes_required_transfer_terms(db: Session, keyword: str) -> None:
    seed_keywords(db)
    assert db.query(Keyword).filter_by(keyword=keyword, category=KeywordCategory.TRANSFER).count() == 1


@pytest.mark.parametrize("player", ["Cole Palmer", "Erling Haaland", "Lionel Messi", "Cristiano Ronaldo"])
def test_seed_keywords_includes_required_players(db: Session, player: str) -> None:
    seed_keywords(db)
    assert db.query(Keyword).filter_by(keyword=player, category=KeywordCategory.PLAYER).count() == 1


@pytest.mark.parametrize("club", ["Chelsea", "Real Madrid", "Manchester City", "Borussia Dortmund"])
def test_seed_keywords_includes_required_clubs(db: Session, club: str) -> None:
    seed_keywords(db)
    assert db.query(Keyword).filter_by(keyword=club, category=KeywordCategory.CLUB).count() == 1
