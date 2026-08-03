"""Unit tests for the tweet monitoring engine."""

from collections.abc import Generator
from datetime import datetime, timezone

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.database import Base
from app.models.reply_queue import QueueStatus, QueueType, ReplyQueueItem
from app.models.tweet import Tweet
from app.services import monitor_service
from app.services.monitor_service import (
    DEFAULT_RULES,
    MAX_QUERY_LENGTH,
    MonitorController,
    MonitorRule,
    MonitorRuleType,
    _build_query_chunks,
)
from app.services.token_manager import AuthenticationRequiredException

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
    monkeypatch.setattr(monitor_service.time, "sleep", lambda seconds: None)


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
    """Simulates a token that can never be refreshed (dead/revoked refresh token)."""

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
    request = httpx.Request("GET", monitor_service.X_SEARCH_RECENT_URL)
    return httpx.Response(status_code, json=json_data or {}, headers=headers or {}, request=request)


def _tweet_item(tweet_id: str, *, author_id: str = "1") -> dict:
    return {
        "id": tweet_id,
        "text": f"Tweet {tweet_id}",
        "author_id": author_id,
        "created_at": "2026-08-01T10:00:00.000Z",
        "lang": "en",
        "conversation_id": tweet_id,
    }


def test_build_query_chunks_combines_default_rules_into_a_single_chunk() -> None:
    chunks = _build_query_chunks(DEFAULT_RULES)

    assert len(chunks) == 1
    assert "from:FabrizioRomano" in chunks[0]
    assert "#EURO2028" in chunks[0]
    assert '"Mudryk"' in chunks[0]
    assert "-is:retweet" in chunks[0]


def test_build_query_chunks_splits_when_over_max_length() -> None:
    many_rules = [MonitorRule(MonitorRuleType.KEYWORD, f"keyword{i}" * 5) for i in range(30)]

    chunks = _build_query_chunks(many_rules)

    assert len(chunks) > 1
    for chunk in chunks:
        assert len(chunk) <= MAX_QUERY_LENGTH


def test_poll_once_ingests_tweets_and_updates_stats(db: Session) -> None:
    payload = {
        "data": [_tweet_item("1"), _tweet_item("2")],
        "includes": {"users": [{"id": "1", "username": "author1"}]},
        "meta": {"newest_id": "2", "result_count": 2},
    }
    fake_http = _FakeHttpClient(
        [_response(200, payload, {"x-rate-limit-remaining": "50", "x-rate-limit-limit": "60"})]
    )
    controller = MonitorController(rules=[MonitorRule(MonitorRuleType.KEYWORD, "Chelsea")], http_client=fake_http)

    result = controller.poll_once(db=db, token_manager=_FakeTokenManager())

    assert result.success is True
    assert result.tweets_found == 2
    assert result.tweets_saved == 2
    assert result.duplicates_skipped == 0

    stats = controller.status()
    assert stats.tweets_collected == 2
    assert stats.duplicates_skipped == 0
    assert stats.last_poll is not None

    queued = db.query(ReplyQueueItem).filter_by(queue_type=QueueType.INCOMING).all()
    assert {item.tweet_id for item in queued} == {"1", "2"}
    assert all(item.status == QueueStatus.PENDING for item in queued)
    assert db.query(Tweet).count() == 2


def test_poll_once_skips_duplicates_already_in_db(db: Session) -> None:
    db.add(
        Tweet(
            tweet_id="1",
            author_id="1",
            author_username="author1",
            text="Existing tweet",
            language="en",
            conversation_id="1",
            created_at=datetime.now(timezone.utc),
            processed=False,
        )
    )
    db.commit()

    payload = {
        "data": [_tweet_item("1"), _tweet_item("2")],
        "includes": {"users": [{"id": "1", "username": "author1"}]},
        "meta": {"newest_id": "2"},
    }
    fake_http = _FakeHttpClient([_response(200, payload)])
    controller = MonitorController(rules=[MonitorRule(MonitorRuleType.KEYWORD, "Chelsea")], http_client=fake_http)

    controller.poll_once(db=db, token_manager=_FakeTokenManager())

    stats = controller.status()
    assert stats.tweets_collected == 1
    assert stats.duplicates_skipped == 1
    assert db.query(Tweet).count() == 2


def test_search_retries_on_500_then_succeeds(db: Session) -> None:
    payload = {"data": [_tweet_item("5")], "includes": {}, "meta": {"newest_id": "5"}}
    fake_http = _FakeHttpClient([_response(500), _response(200, payload)])
    controller = MonitorController(rules=[MonitorRule(MonitorRuleType.KEYWORD, "Chelsea")], http_client=fake_http)

    controller.poll_once(db=db, token_manager=_FakeTokenManager())

    assert fake_http.calls == 2
    assert controller.status().tweets_collected == 1


def test_search_retries_on_429_then_succeeds(db: Session) -> None:
    payload = {"data": [], "includes": {}, "meta": {}}
    fake_http = _FakeHttpClient([_response(429, headers={"retry-after": "0"}), _response(200, payload)])
    controller = MonitorController(rules=[MonitorRule(MonitorRuleType.KEYWORD, "Chelsea")], http_client=fake_http)

    controller.poll_once(db=db, token_manager=_FakeTokenManager())

    assert fake_http.calls == 2


def test_search_forces_token_refresh_on_401(db: Session) -> None:
    payload = {"data": [], "includes": {}, "meta": {}}
    fake_http = _FakeHttpClient([_response(401), _response(200, payload)])
    controller = MonitorController(rules=[MonitorRule(MonitorRuleType.KEYWORD, "Chelsea")], http_client=fake_http)
    token_manager = _FakeTokenManager()

    controller.poll_once(db=db, token_manager=token_manager)

    assert token_manager.forced_calls == 1
    assert fake_http.calls == 2


def test_search_gives_up_after_max_retries_on_persistent_500(db: Session) -> None:
    fake_http = _FakeHttpClient([_response(500), _response(500), _response(500)])
    controller = MonitorController(rules=[MonitorRule(MonitorRuleType.KEYWORD, "Chelsea")], http_client=fake_http)

    controller.poll_once(db=db, token_manager=_FakeTokenManager())

    assert fake_http.calls == monitor_service.MAX_SEARCH_RETRIES
    assert controller.status().tweets_collected == 0


def test_poll_once_records_last_poll_even_when_authentication_fails(db: Session) -> None:
    controller = MonitorController(
        rules=[MonitorRule(MonitorRuleType.KEYWORD, "Chelsea")], http_client=_FakeHttpClient([])
    )

    result = controller.poll_once(db=db, token_manager=_FailingTokenManager())

    assert result.success is False
    assert result.tweets_found == 0
    assert result.tweets_saved == 0
    assert controller.status().last_poll is not None


def test_poll_once_success_false_after_exhausting_retries(db: Session) -> None:
    fake_http = _FakeHttpClient([_response(500), _response(500), _response(500)])
    controller = MonitorController(rules=[MonitorRule(MonitorRuleType.KEYWORD, "Chelsea")], http_client=fake_http)

    result = controller.poll_once(db=db, token_manager=_FakeTokenManager())

    assert result.success is False
    assert controller.status().last_poll is not None


def test_poll_once_reports_no_tweets_found_without_erroring(db: Session) -> None:
    payload = {"data": [], "includes": {}, "meta": {}}
    fake_http = _FakeHttpClient([_response(200, payload)])
    controller = MonitorController(rules=[MonitorRule(MonitorRuleType.KEYWORD, "Chelsea")], http_client=fake_http)

    result = controller.poll_once(db=db, token_manager=_FakeTokenManager())

    assert result.success is True
    assert result.tweets_found == 0
    assert result.tweets_saved == 0


def test_start_and_stop_toggle_running_state() -> None:
    controller = MonitorController(rules=DEFAULT_RULES, http_client=_FakeHttpClient([]))

    assert controller.is_running() is False
    controller.start()
    assert controller.is_running() is True
    controller.stop()
    assert controller.is_running() is False


def test_debug_search_reports_the_exact_request_and_response() -> None:
    payload = {"data": [_tweet_item("9")], "includes": {}, "meta": {"result_count": 1}}
    fake_http = _FakeHttpClient(
        [_response(200, payload, {"x-rate-limit-remaining": "42", "x-rate-limit-limit": "60"})]
    )
    controller = MonitorController(rules=[MonitorRule(MonitorRuleType.KEYWORD, "Chelsea")], http_client=fake_http)

    result = controller.debug_search(token_manager=_FakeTokenManager())

    assert result.endpoint == monitor_service.X_SEARCH_RECENT_URL
    assert result.query == '("Chelsea") -is:retweet'
    assert result.http_status == 200
    assert result.response_body == payload
    assert result.authorization_header_present is True
    assert result.rate_limit_remaining == "42"
    assert result.rate_limit_limit == "60"
    assert result.error_body is None
    assert fake_http.calls == 1


def test_debug_search_does_not_persist_or_retry(db: Session) -> None:
    fake_http = _FakeHttpClient([_response(500, {"title": "Internal error"})])
    controller = MonitorController(rules=[MonitorRule(MonitorRuleType.KEYWORD, "Chelsea")], http_client=fake_http)

    result = controller.debug_search(token_manager=_FakeTokenManager())

    assert result.http_status == 500
    assert result.error_body is not None
    assert fake_http.calls == 1  # no retries for a debug call
    assert controller.status().last_poll is None  # debug never touches poll stats


def test_debug_search_reports_missing_authorization_when_auth_fails() -> None:
    controller = MonitorController(rules=DEFAULT_RULES, http_client=_FakeHttpClient([]))

    result = controller.debug_search(token_manager=_FailingTokenManager())

    assert result.http_status == 0
    assert result.authorization_header_present is False
    assert result.error_body is not None
