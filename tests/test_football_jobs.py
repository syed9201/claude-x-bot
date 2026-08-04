"""Tests for the `collect_football_tweets` scheduled job (Sprint 13A Part 8: never crash)."""

from collections.abc import Generator

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.database import Base
from app.scheduler import jobs as jobs_module
from app.scheduler.jobs import collect_football_tweets
from app.scheduler.scheduler import FOOTBALL_COLLECTOR_INTERVAL_SECONDS
from app.services.token_manager import AuthenticationRequiredException
from app.services.tweet_collector_service import TweetCollectorService

engine = create_engine(
    "sqlite:///:memory:",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestSessionLocal = sessionmaker(bind=engine)


@pytest.fixture(autouse=True)
def _isolated_db(monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
    Base.metadata.create_all(bind=engine)
    monkeypatch.setattr(jobs_module, "SessionLocal", TestSessionLocal)
    yield
    Base.metadata.drop_all(bind=engine)


class _FailingTokenManager:
    def __init__(self, db: Session) -> None:
        pass

    def get_valid_access_token(self, *, force: bool = False) -> str:
        raise AuthenticationRequiredException("X refresh token is invalid or has been revoked")

    def close(self) -> None:
        pass


def test_collect_football_tweets_runs_cleanly_with_no_data() -> None:
    collect_football_tweets()  # must not raise


def test_collect_football_tweets_never_crashes_when_authentication_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(jobs_module, "TokenManager", _FailingTokenManager)

    collect_football_tweets()  # must not raise even though every account fetch will fail


def test_collect_football_tweets_never_crashes_on_unexpected_exception(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(self: TweetCollectorService, *, force: bool = False) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(TweetCollectorService, "run_cycle", _boom)

    collect_football_tweets()  # Part 8: a collection cycle must never crash the scheduler


def test_football_collector_interval_is_configured() -> None:
    assert FOOTBALL_COLLECTOR_INTERVAL_SECONDS > 0
