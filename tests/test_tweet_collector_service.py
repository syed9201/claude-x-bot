"""Unit tests for the Football Tweet Collection Engine (Sprint 13A)."""

from collections.abc import Generator
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.database import Base
from app.models.football_collector_event import FootballCollectorEvent
from app.models.keyword import Keyword, KeywordCategory
from app.models.monitored_account import MonitoredAccount
from app.models.reply_queue import QueueStatus, QueueType, ReplyQueueItem
from app.models.tweet import Tweet
from app.services import tweet_collector_service
from app.services.token_manager import AuthenticationRequiredException
from app.services.tweet_collector_service import (
    RATE_LIMIT_LOW_THRESHOLD,
    TweetCollectorService,
    X_SEARCH_RECENT_URL,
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


@pytest.fixture(autouse=True)
def _no_real_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tweet_collector_service.time, "sleep", lambda seconds: None)


class _FakeTokenManager:
    def __init__(self, token: str = "access-token") -> None:
        self.token = token
        self.calls = 0
        self.forced_calls = 0

    def get_valid_access_token(self, *, force: bool = False) -> str:
        self.calls += 1
        if force:
            self.forced_calls += 1
        return self.token


class _FailingTokenManager:
    def get_valid_access_token(self, *, force: bool = False) -> str:
        raise AuthenticationRequiredException("X refresh token is invalid or has been revoked")


class _FakeHttpClient:
    def __init__(self, responses: list[httpx.Response]) -> None:
        self._responses = list(responses)
        self.calls = 0

    def get(self, url: str, **kwargs: object) -> httpx.Response:
        self.calls += 1
        if not self._responses:
            raise AssertionError("no more fake responses configured")
        return self._responses.pop(0)


def _response(status_code: int, json_data: dict | None = None, headers: dict | None = None) -> httpx.Response:
    request = httpx.Request("GET", X_SEARCH_RECENT_URL)
    return httpx.Response(status_code, json=json_data or {}, headers=headers or {}, request=request)


def _tweet_item(tweet_id: str, text: str, *, author_id: str = "1") -> dict:
    return {
        "id": tweet_id,
        "text": text,
        "author_id": author_id,
        "created_at": "2026-08-01T10:00:00.000Z",
        "lang": "en",
        "conversation_id": tweet_id,
    }


def _add_account(db: Session, username: str = "FabrizioRomano", **kwargs: object) -> MonitoredAccount:
    account = MonitoredAccount(username=username, display_name=username, **kwargs)
    db.add(account)
    db.commit()
    db.refresh(account)
    return account


def _add_keyword(db: Session, keyword: str = "Transfer", category: KeywordCategory = KeywordCategory.TRANSFER) -> Keyword:
    kw = Keyword(keyword=keyword, category=category)
    db.add(kw)
    db.commit()
    db.refresh(kw)
    return kw


def test_run_cycle_with_no_keywords_does_nothing(db: Session) -> None:
    _add_account(db)
    service = TweetCollectorService(db=db, token_manager=_FakeTokenManager(), http_client=_FakeHttpClient([]))

    stats = service.run_cycle(force=True)

    assert stats.accounts_polled == 0
    assert stats.tweets_saved == 0


def test_run_cycle_saves_matching_tweet_and_injects_queue(db: Session) -> None:
    _add_account(db)
    _add_keyword(db, "Chelsea", KeywordCategory.CLUB)
    payload = {
        "data": [_tweet_item("1", "Chelsea have submitted a bid"), _tweet_item("2", "Unrelated cricket news")],
        "meta": {"newest_id": "2"},
    }
    fake_http = _FakeHttpClient(
        [_response(200, payload, {"x-rate-limit-remaining": "50", "x-rate-limit-limit": "60"})]
    )
    service = TweetCollectorService(db=db, token_manager=_FakeTokenManager(), http_client=fake_http)

    stats = service.run_cycle(force=True)

    assert stats.accounts_polled == 1
    assert stats.tweets_fetched == 2
    assert stats.keyword_matches == 1
    assert stats.tweets_saved == 1
    assert stats.queue_injected == 1

    saved_tweet = db.scalar(select(Tweet).where(Tweet.tweet_id == "1"))
    assert saved_tweet is not None
    assert saved_tweet.author_username == "FabrizioRomano"

    assert db.scalar(select(Tweet).where(Tweet.tweet_id == "2")) is None

    queued = db.scalars(select(ReplyQueueItem).where(ReplyQueueItem.queue_type == QueueType.INCOMING)).all()
    assert {item.tweet_id for item in queued} == {"1"}
    assert queued[0].status == QueueStatus.PENDING


def test_run_cycle_advances_last_seen_tweet_id_and_updated_at(db: Session) -> None:
    account = _add_account(db)
    original_updated_at = account.updated_at
    _add_keyword(db)
    payload = {"data": [], "meta": {"newest_id": "999"}}
    fake_http = _FakeHttpClient([_response(200, payload)])
    service = TweetCollectorService(db=db, token_manager=_FakeTokenManager(), http_client=fake_http)

    service.run_cycle(force=True)

    db.refresh(account)
    assert account.last_seen_tweet_id == "999"
    assert account.updated_at >= original_updated_at


def test_run_cycle_never_duplicates_an_already_ingested_tweet(db: Session) -> None:
    _add_account(db)
    _add_keyword(db, "Chelsea", KeywordCategory.CLUB)
    db.add(
        Tweet(
            tweet_id="1",
            author_id="1",
            author_username="someone",
            text="Existing tweet",
            language="en",
            created_at=datetime.now(timezone.utc),
            processed=False,
        )
    )
    db.commit()

    payload = {"data": [_tweet_item("1", "Chelsea agree fee")], "meta": {"newest_id": "1"}}
    fake_http = _FakeHttpClient([_response(200, payload)])
    service = TweetCollectorService(db=db, token_manager=_FakeTokenManager(), http_client=fake_http)

    stats = service.run_cycle(force=True)

    assert stats.keyword_matches == 1
    assert stats.tweets_saved == 0
    assert stats.queue_injected == 0
    assert db.query(Tweet).count() == 1


def test_keyword_match_is_case_insensitive_substring(db: Session) -> None:
    _add_account(db)
    _add_keyword(db, "here we go", KeywordCategory.TRANSFER)
    payload = {"data": [_tweet_item("1", "HERE WE GO! Done deal confirmed")], "meta": {"newest_id": "1"}}
    fake_http = _FakeHttpClient([_response(200, payload)])
    service = TweetCollectorService(db=db, token_manager=_FakeTokenManager(), http_client=fake_http)

    stats = service.run_cycle(force=True)

    assert stats.tweets_saved == 1


def test_disabled_keywords_are_never_matched(db: Session) -> None:
    _add_account(db)
    _add_keyword(db, "Chelsea", KeywordCategory.CLUB)
    disabled = Keyword(keyword="Arsenal", category=KeywordCategory.CLUB, enabled=False)
    db.add(disabled)
    db.commit()

    payload = {"data": [_tweet_item("1", "Arsenal transfer news")], "meta": {"newest_id": "1"}}
    fake_http = _FakeHttpClient([_response(200, payload)])
    service = TweetCollectorService(db=db, token_manager=_FakeTokenManager(), http_client=fake_http)

    stats = service.run_cycle(force=True)

    assert stats.keyword_matches == 0
    assert stats.tweets_saved == 0


def test_disabled_accounts_are_never_polled(db: Session) -> None:
    _add_account(db, enabled=False)
    _add_keyword(db)
    fake_http = _FakeHttpClient([])
    service = TweetCollectorService(db=db, token_manager=_FakeTokenManager(), http_client=fake_http)

    stats = service.run_cycle(force=True)

    assert stats.accounts_polled == 0
    assert fake_http.calls == 0


def test_due_accounts_respects_polling_interval_without_force(db: Session) -> None:
    _add_account(db, polling_interval_seconds=3600)
    _add_keyword(db)
    fake_http = _FakeHttpClient([])
    service = TweetCollectorService(db=db, token_manager=_FakeTokenManager(), http_client=fake_http)

    stats = service.run_cycle(force=False)

    assert stats.accounts_polled == 0
    assert fake_http.calls == 0


def test_due_accounts_polls_when_interval_elapsed(db: Session) -> None:
    account = _add_account(db, polling_interval_seconds=60)
    account.updated_at = datetime.now(timezone.utc) - timedelta(seconds=120)
    db.commit()
    _add_keyword(db)
    payload = {"data": [], "meta": {}}
    fake_http = _FakeHttpClient([_response(200, payload)])
    service = TweetCollectorService(db=db, token_manager=_FakeTokenManager(), http_client=fake_http)

    stats = service.run_cycle(force=False)

    assert stats.accounts_polled == 1


def test_rate_limited_response_stops_the_cycle_without_raising(db: Session) -> None:
    _add_account(db, username="Account1")
    _add_account(db, username="Account2")
    _add_keyword(db)
    fake_http = _FakeHttpClient([_response(429, headers={"retry-after": "5"})])
    service = TweetCollectorService(db=db, token_manager=_FakeTokenManager(), http_client=fake_http)

    stats = service.run_cycle(force=True)

    assert stats.rate_limited is True
    assert fake_http.calls == 1  # cycle stopped, second account never attempted

    events = db.scalars(select(FootballCollectorEvent).where(FootballCollectorEvent.action == "rate_limited")).all()
    assert len(events) == 1


def test_low_remaining_rate_limit_stops_cycle_after_current_account(db: Session) -> None:
    _add_account(db, username="Account1")
    _add_account(db, username="Account2")
    _add_keyword(db)
    payload = {"data": [], "meta": {}}
    fake_http = _FakeHttpClient(
        [_response(200, payload, {"x-rate-limit-remaining": str(RATE_LIMIT_LOW_THRESHOLD), "x-rate-limit-limit": "450"})]
    )
    service = TweetCollectorService(db=db, token_manager=_FakeTokenManager(), http_client=fake_http)

    stats = service.run_cycle(force=True)

    assert stats.accounts_polled == 1
    assert stats.rate_limited is True
    assert fake_http.calls == 1


def test_authentication_required_aborts_cycle(db: Session) -> None:
    _add_account(db, username="Account1")
    _add_account(db, username="Account2")
    _add_keyword(db)
    service = TweetCollectorService(db=db, token_manager=_FailingTokenManager(), http_client=_FakeHttpClient([]))

    stats = service.run_cycle(force=True)

    assert stats.aborted is True
    assert stats.accounts_polled == 0

    events = db.scalars(select(FootballCollectorEvent).where(FootballCollectorEvent.action == "error")).all()
    assert len(events) == 1


def test_search_retries_on_500_then_succeeds(db: Session) -> None:
    _add_account(db)
    _add_keyword(db, "Chelsea", KeywordCategory.CLUB)
    payload = {"data": [_tweet_item("5", "Chelsea complete signing")], "meta": {"newest_id": "5"}}
    fake_http = _FakeHttpClient([_response(500), _response(200, payload)])
    service = TweetCollectorService(db=db, token_manager=_FakeTokenManager(), http_client=fake_http)

    stats = service.run_cycle(force=True)

    assert fake_http.calls == 2
    assert stats.tweets_saved == 1


def test_search_forces_token_refresh_on_401(db: Session) -> None:
    _add_account(db)
    _add_keyword(db)
    payload = {"data": [], "meta": {}}
    fake_http = _FakeHttpClient([_response(401), _response(200, payload)])
    token_manager = _FakeTokenManager()
    service = TweetCollectorService(db=db, token_manager=token_manager, http_client=fake_http)

    service.run_cycle(force=True)

    assert token_manager.forced_calls == 1
    assert fake_http.calls == 2


def test_search_gives_up_after_max_retries_and_logs_error_without_raising(db: Session) -> None:
    _add_account(db)
    _add_keyword(db)
    fake_http = _FakeHttpClient([_response(500), _response(500), _response(500)])
    service = TweetCollectorService(db=db, token_manager=_FakeTokenManager(), http_client=fake_http)

    stats = service.run_cycle(force=True)

    assert stats.accounts_polled == 0
    events = db.scalars(select(FootballCollectorEvent).where(FootballCollectorEvent.action == "error")).all()
    assert len(events) == 1


def test_non_retryable_status_raises_tweet_collector_error_internally_and_is_handled(db: Session) -> None:
    _add_account(db)
    _add_keyword(db)
    fake_http = _FakeHttpClient([_response(404)])
    service = TweetCollectorService(db=db, token_manager=_FakeTokenManager(), http_client=fake_http)

    # run_cycle itself must never raise, even on a non-retryable HTTP status.
    stats = service.run_cycle(force=True)
    assert stats.accounts_polled == 0


def test_priority_ordering_polls_higher_priority_accounts_first(db: Session) -> None:
    _add_account(db, username="LowPriority", priority=1)
    _add_account(db, username="HighPriority", priority=10)
    _add_keyword(db)
    payload = {"data": [], "meta": {}}
    fake_http = _FakeHttpClient([_response(200, payload), _response(200, payload)])
    service = TweetCollectorService(db=db, token_manager=_FakeTokenManager(), http_client=fake_http)

    service.run_cycle(force=True)

    api_call_events = db.scalars(
        select(FootballCollectorEvent)
        .where(FootballCollectorEvent.action == "api_call")
        .order_by(FootballCollectorEvent.id)
    ).all()
    assert [e.account_username for e in api_call_events] == ["HighPriority", "LowPriority"]


def test_close_releases_owned_http_client() -> None:
    service = TweetCollectorService(db=TestSessionLocal(), token_manager=_FakeTokenManager())
    service.close()  # must not raise
