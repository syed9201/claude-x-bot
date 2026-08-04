"""X (Twitter) API service built on Tweepy, authenticated via TokenManager."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Annotated, TypedDict, TypeVar

import tweepy
from fastapi import Depends

from app.core.logger import logger
from app.services.token_manager import TokenManager, get_token_manager
from app.utils.rate_limit import seconds_until_rate_limit_reset

T = TypeVar("T")


class TwitterUserData(TypedDict):
    """Authenticated X user details returned by the service layer."""

    id: str
    username: str
    name: str


@dataclass
class PostedTweet:
    """The tweet created by a successful `post_reply()` call."""

    id: str
    text: str | None


@dataclass
class RateLimitSnapshot:
    """The most recently observed X API rate-limit state, for the analytics dashboard.

    X only sends `x-rate-limit-*` headers alongside a response; the only place this
    service currently has reliable access to them is a 429 response (see
    `_call_with_retry`'s `TooManyRequests` branch). Until the first rate-limit signal
    is observed, every field stays `None` — an honest "unknown" rather than a guess.
    """

    limit: int | None = None
    remaining: int | None = None
    reset_at: datetime | None = None
    observed_at: datetime | None = None


_rate_limit_snapshot = RateLimitSnapshot()


def get_rate_limit_snapshot() -> RateLimitSnapshot:
    """Return the last-observed X API rate-limit snapshot (a copy; never mutated in place)."""
    return replace(_rate_limit_snapshot)


def _parse_int_header(headers: Mapping[str, str], key: str) -> int | None:
    value = headers.get(key)
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _update_rate_limit_snapshot(headers: Mapping[str, str]) -> None:
    global _rate_limit_snapshot
    limit = _parse_int_header(headers, "x-rate-limit-limit")
    remaining = _parse_int_header(headers, "x-rate-limit-remaining")
    reset_raw = headers.get("x-rate-limit-reset")
    reset_at = None
    if reset_raw is not None:
        try:
            reset_at = datetime.fromtimestamp(float(reset_raw), tz=timezone.utc)
        except ValueError:
            reset_at = None

    if limit is None and remaining is None and reset_at is None:
        return  # no rate-limit headers on this response; leave the last-known snapshot alone

    _rate_limit_snapshot = RateLimitSnapshot(
        limit=limit, remaining=remaining, reset_at=reset_at, observed_at=datetime.now(timezone.utc)
    )


@dataclass
class TwitterTelemetry:
    """The most recently observed X API call outcome, for the monitoring dashboard.

    Purely observational, recorded alongside the existing logging at every resolution
    point in `_call_with_retry` - never read back by `TwitterService` itself.
    """

    last_call_at: datetime | None = None
    last_error: str | None = None
    last_error_at: datetime | None = None


_twitter_telemetry = TwitterTelemetry()


def get_twitter_telemetry() -> TwitterTelemetry:
    """Return a copy of the last-observed X API call telemetry (never mutated in place)."""
    return replace(_twitter_telemetry)


def _record_twitter_call(*, error: str | None = None) -> None:
    global _twitter_telemetry
    now = datetime.now(timezone.utc)
    if error is None:
        _twitter_telemetry = replace(_twitter_telemetry, last_call_at=now)
    else:
        _twitter_telemetry = replace(_twitter_telemetry, last_call_at=now, last_error=error, last_error_at=now)


class TwitterServiceError(Exception):
    """Raised when the X API cannot fulfill a request for reasons other than authentication."""


class TwitterRateLimitError(TwitterServiceError):
    """Raised when the X API rejects a request with 429 Too Many Requests."""

    def __init__(self, retry_after_seconds: float) -> None:
        self.retry_after_seconds = retry_after_seconds
        super().__init__(f"X API rate limit exceeded; retry after {retry_after_seconds:.0f}s")


class TwitterService:
    """X API operations. Always requests a fresh, valid access token via TokenManager."""

    def __init__(self, token_manager: TokenManager) -> None:
        self._token_manager = token_manager

    def get_my_user(self) -> TwitterUserData:
        """Return the authenticated user's id, username, and name."""
        return self._call_with_retry(self._fetch_me)

    def post_reply(self, *, tweet_id: str, text: str) -> PostedTweet:
        """Post `text` to X as a reply to `tweet_id`. Returns the newly created tweet."""
        return self._call_with_retry(lambda client: self._create_reply(client, tweet_id, text))

    def _call_with_retry(self, action: Callable[[tweepy.Client], T]) -> T:
        access_token = self._token_manager.get_valid_access_token()
        client = tweepy.Client(bearer_token=access_token)

        try:
            result = action(client)
            _record_twitter_call()
            return result
        except tweepy.TooManyRequests as exc:
            _update_rate_limit_snapshot(exc.response.headers)
            retry_after = seconds_until_rate_limit_reset(exc.response.headers)
            logger.warning(f"X API rate limit exceeded (429): retry_after={retry_after:.0f}s")
            _record_twitter_call(error=f"Rate limited (429): retry after {retry_after:.0f}s")
            raise TwitterRateLimitError(retry_after) from exc
        except (tweepy.Unauthorized, tweepy.Forbidden) as exc:
            logger.warning(f"X API request unauthorized, retrying once after forced token refresh: {exc}")
            access_token = self._token_manager.get_valid_access_token(force=True)
            client = tweepy.Client(bearer_token=access_token)
            try:
                result = action(client)
                _record_twitter_call()
                return result
            except tweepy.TweepyException as retry_exc:
                logger.error(f"X API retry failed: {retry_exc}")
                _record_twitter_call(error="Unable to authenticate with the X API after token refresh")
                raise TwitterServiceError(
                    "Unable to authenticate with the X API after token refresh"
                ) from retry_exc
        except tweepy.TweepyException as exc:
            logger.error(f"X API request failed: {exc}")
            _record_twitter_call(error=str(exc))
            raise TwitterServiceError("X API request failed") from exc

    @staticmethod
    def _fetch_me(client: tweepy.Client) -> TwitterUserData:
        response = client.get_me(user_auth=False)
        user = response.data
        if user is None:
            logger.error(f"X API returned no user data for get_me(): errors={response.errors}")
            raise TwitterServiceError("X API returned no user data")

        logger.info(f"Fetched authenticated X user @{user.username} (id={user.id})")
        return {"id": str(user.id), "username": user.username, "name": user.name}

    @staticmethod
    def _create_reply(client: tweepy.Client, tweet_id: str, text: str) -> PostedTweet:
        response = client.create_tweet(text=text, in_reply_to_tweet_id=tweet_id, user_auth=False)
        data = response.data
        if not data or "id" not in data:
            logger.error(f"X API returned no data when posting reply to tweet {tweet_id}: errors={response.errors}")
            raise TwitterServiceError("X API returned no data when posting reply")

        posted_id = str(data["id"])
        logger.info(f"Posted reply to tweet {tweet_id} as new tweet {posted_id}")
        return PostedTweet(id=posted_id, text=data.get("text"))


def get_twitter_service(
    token_manager: Annotated[TokenManager, Depends(get_token_manager)],
) -> TwitterService:
    """FastAPI dependency that provides a request-scoped TwitterService."""
    return TwitterService(token_manager=token_manager)
