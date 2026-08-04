"""Unit tests for TwitterService: posting replies, rate-limit detection, and auth retry."""

from collections.abc import Generator
from datetime import datetime, timezone

import pytest
import tweepy

import app.services.twitter_service as twitter_service_module
from app.services.twitter_service import (
    PostedTweet,
    RateLimitSnapshot,
    TwitterRateLimitError,
    TwitterService,
    TwitterServiceError,
    TwitterTelemetry,
    get_rate_limit_snapshot,
    get_twitter_telemetry,
)


@pytest.fixture(autouse=True)
def _reset_rate_limit_snapshot() -> Generator[None, None, None]:
    """Isolate the module-level rate-limit and telemetry singletons across tests."""
    twitter_service_module._rate_limit_snapshot = RateLimitSnapshot()
    twitter_service_module._twitter_telemetry = TwitterTelemetry()
    yield
    twitter_service_module._rate_limit_snapshot = RateLimitSnapshot()
    twitter_service_module._twitter_telemetry = TwitterTelemetry()


class _FakeTokenManager:
    def __init__(self, *, token: str = "access-token") -> None:
        self.token = token
        self.forced_calls = 0

    def get_valid_access_token(self, *, force: bool = False) -> str:
        if force:
            self.forced_calls += 1
        return self.token


class _FakeResponse:
    """Minimal stand-in for the `requests.Response` tweepy exceptions carry."""

    def __init__(self, status_code: int, *, headers: dict[str, str] | None = None, reason: str = "Error") -> None:
        self.status_code = status_code
        self.reason = reason
        self.headers = headers or {}

    def json(self) -> dict[str, object]:
        return {}


def test_post_reply_returns_the_posted_tweet(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_create_tweet(self: tweepy.Client, *, text: str, in_reply_to_tweet_id: str, user_auth: bool) -> object:
        class _Response:
            data = {"id": "999", "text": text}
            errors: list[object] = []

        return _Response()

    monkeypatch.setattr(tweepy.Client, "create_tweet", fake_create_tweet)

    service = TwitterService(token_manager=_FakeTokenManager())
    result = service.post_reply(tweet_id="123", text="Great signing!")

    assert result == PostedTweet(id="999", text="Great signing!")


def test_post_reply_records_telemetry_on_success(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_create_tweet(self: tweepy.Client, *, text: str, in_reply_to_tweet_id: str, user_auth: bool) -> object:
        class _Response:
            data = {"id": "999", "text": text}
            errors: list[object] = []

        return _Response()

    monkeypatch.setattr(tweepy.Client, "create_tweet", fake_create_tweet)
    service = TwitterService(token_manager=_FakeTokenManager())

    service.post_reply(tweet_id="123", text="Great signing!")

    telemetry = get_twitter_telemetry()
    assert telemetry.last_call_at is not None
    assert telemetry.last_error is None


def test_post_reply_raises_rate_limit_error_on_429(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_create_tweet(self: tweepy.Client, *, text: str, in_reply_to_tweet_id: str, user_auth: bool) -> object:
        raise tweepy.TooManyRequests(_FakeResponse(429, headers={"retry-after": "37"}))

    monkeypatch.setattr(tweepy.Client, "create_tweet", fake_create_tweet)

    service = TwitterService(token_manager=_FakeTokenManager())

    with pytest.raises(TwitterRateLimitError) as exc_info:
        service.post_reply(tweet_id="123", text="Great signing!")

    assert exc_info.value.retry_after_seconds == 37.0


def test_get_rate_limit_snapshot_defaults_to_unknown() -> None:
    snapshot = get_rate_limit_snapshot()

    assert snapshot.limit is None
    assert snapshot.remaining is None
    assert snapshot.reset_at is None
    assert snapshot.observed_at is None


def test_post_reply_429_updates_the_rate_limit_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    reset_epoch = int(datetime(2026, 8, 4, 12, 0, tzinfo=timezone.utc).timestamp())

    def fake_create_tweet(self: tweepy.Client, *, text: str, in_reply_to_tweet_id: str, user_auth: bool) -> object:
        raise tweepy.TooManyRequests(
            _FakeResponse(
                429,
                headers={
                    "retry-after": "37",
                    "x-rate-limit-limit": "300",
                    "x-rate-limit-remaining": "0",
                    "x-rate-limit-reset": str(reset_epoch),
                },
            )
        )

    monkeypatch.setattr(tweepy.Client, "create_tweet", fake_create_tweet)
    service = TwitterService(token_manager=_FakeTokenManager())

    with pytest.raises(TwitterRateLimitError):
        service.post_reply(tweet_id="123", text="Great signing!")

    snapshot = get_rate_limit_snapshot()
    assert snapshot.limit == 300
    assert snapshot.remaining == 0
    assert snapshot.reset_at == datetime.fromtimestamp(reset_epoch, tz=timezone.utc)
    assert snapshot.observed_at is not None


def test_post_reply_429_without_rate_limit_headers_leaves_snapshot_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_create_tweet(self: tweepy.Client, *, text: str, in_reply_to_tweet_id: str, user_auth: bool) -> object:
        raise tweepy.TooManyRequests(_FakeResponse(429, headers={}))

    monkeypatch.setattr(tweepy.Client, "create_tweet", fake_create_tweet)
    service = TwitterService(token_manager=_FakeTokenManager())

    with pytest.raises(TwitterRateLimitError):
        service.post_reply(tweet_id="123", text="Great signing!")

    assert get_rate_limit_snapshot().remaining is None


def test_post_reply_wraps_other_tweepy_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_create_tweet(self: tweepy.Client, *, text: str, in_reply_to_tweet_id: str, user_auth: bool) -> object:
        raise tweepy.HTTPException(_FakeResponse(500, reason="Internal Server Error"))

    monkeypatch.setattr(tweepy.Client, "create_tweet", fake_create_tweet)

    service = TwitterService(token_manager=_FakeTokenManager())

    with pytest.raises(TwitterServiceError) as exc_info:
        service.post_reply(tweet_id="123", text="Great signing!")

    assert not isinstance(exc_info.value, TwitterRateLimitError)


def test_post_reply_records_telemetry_on_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_create_tweet(self: tweepy.Client, *, text: str, in_reply_to_tweet_id: str, user_auth: bool) -> object:
        raise tweepy.HTTPException(_FakeResponse(500, reason="Internal Server Error"))

    monkeypatch.setattr(tweepy.Client, "create_tweet", fake_create_tweet)
    service = TwitterService(token_manager=_FakeTokenManager())

    with pytest.raises(TwitterServiceError):
        service.post_reply(tweet_id="123", text="Great signing!")

    telemetry = get_twitter_telemetry()
    assert telemetry.last_error is not None
    assert telemetry.last_error_at is not None


def test_post_reply_retries_once_after_forced_token_refresh_on_401(monkeypatch: pytest.MonkeyPatch) -> None:
    call_count = {"n": 0}

    def fake_create_tweet(self: tweepy.Client, *, text: str, in_reply_to_tweet_id: str, user_auth: bool) -> object:
        call_count["n"] += 1
        if call_count["n"] == 1:
            raise tweepy.Unauthorized(_FakeResponse(401))

        class _Response:
            data = {"id": "999", "text": text}
            errors: list[object] = []

        return _Response()

    monkeypatch.setattr(tweepy.Client, "create_tweet", fake_create_tweet)
    token_manager = _FakeTokenManager()

    service = TwitterService(token_manager=token_manager)
    result = service.post_reply(tweet_id="123", text="Great signing!")

    assert result.id == "999"
    assert token_manager.forced_calls == 1
