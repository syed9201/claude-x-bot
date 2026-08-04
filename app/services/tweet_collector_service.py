"""Football Tweet Collection Engine (Sprint 13A).

Every scheduler cycle: reads the monitored football accounts that are due for
polling, fetches each account's latest tweets from the X API v2 recent-search
endpoint (`from:{username}`), matches new tweets against the enabled keyword
list, saves matches as `Tweet` rows, and pushes them onto the existing
`QueueService` incoming lane - reusing the same `Tweet` model and
`QueueService.enqueue()` the existing `MonitorService` uses, without modifying
either.

Fully independent of `app.services.monitor_service`: separate HTTP retry/
backoff logic, separate audit trail (`FootballCollectorEvent`), separate
rate-limit tracking, separate incremental-fetch bookmark
(`MonitoredAccount.last_seen_tweet_id`, persisted in the database instead of
kept in memory). This means this sprint can never regress the existing
monitor, and the existing monitor's tests never need to know this exists.
"""

import time
from dataclasses import dataclass
from datetime import datetime, timezone

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.logger import logger
from app.models.football_collector_event import FootballCollectorEvent
from app.models.keyword import Keyword
from app.models.monitored_account import MonitoredAccount
from app.models.reply_queue import QueueType
from app.models.tweet import Tweet
from app.services.queue_service import QueueService
from app.services.token_manager import AuthenticationRequiredException, TokenManager
from app.utils.datetime import ensure_utc

X_SEARCH_RECENT_URL = "https://api.x.com/2/tweets/search/recent"

MAX_RESULTS_PER_REQUEST = 100
MAX_FETCH_RETRIES = 3
BASE_BACKOFF_SECONDS = 1.0
MAX_BACKOFF_SECONDS = 30.0
RATE_LIMIT_LOW_THRESHOLD = 5


class TweetCollectorError(Exception):
    """Raised when a single account's fetch cannot complete after retries."""


class TweetCollectorRateLimitedError(Exception):
    """Raised when the X API responds 429 - the caller should stop the cycle, not retry inline."""

    def __init__(self, retry_after: float) -> None:
        self.retry_after = retry_after
        super().__init__(f"Rate limited, resets in {retry_after:.0f}s")


@dataclass
class CollectionStats:
    """Outcome of a single collection cycle, as reported by the Football Monitoring dashboard."""

    accounts_polled: int = 0
    tweets_fetched: int = 0
    keyword_matches: int = 0
    tweets_saved: int = 0
    queue_injected: int = 0
    rate_limited: bool = False
    aborted: bool = False


def _parse_x_timestamp(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _seconds_until_rate_limit_reset(response: httpx.Response) -> float:
    retry_after = response.headers.get("retry-after")
    if retry_after is not None:
        try:
            return max(0.0, float(retry_after))
        except ValueError:
            pass

    reset = response.headers.get("x-rate-limit-reset")
    if reset is not None:
        try:
            return max(0.0, float(reset) - time.time())
        except ValueError:
            pass

    return 0.0


class TweetCollectorService:
    """Owns one collection cycle: due accounts -> fetch -> keyword match -> save -> enqueue."""

    def __init__(self, db: Session, token_manager: TokenManager, http_client: httpx.Client | None = None) -> None:
        self._db = db
        self._token_manager = token_manager
        self._http_client = http_client or httpx.Client(timeout=15.0)
        self._owns_http_client = http_client is None
        self.rate_limit_remaining: int | None = None
        self.rate_limit_limit: int | None = None

    def close(self) -> None:
        """Release the underlying HTTP client if this instance created it."""
        if self._owns_http_client:
            self._http_client.close()

    def run_cycle(self, *, force: bool = False) -> CollectionStats:
        """Run a single collection cycle over every due (or, if `force`, every enabled) account."""
        stats = CollectionStats()

        keywords = self._enabled_keywords()
        if not keywords:
            logger.warning("Football tweet collector: no enabled keywords configured, skipping cycle")
            return stats

        accounts = self._due_accounts(force=force)
        queue_service = QueueService(self._db)

        for account in accounts:
            if stats.rate_limited or stats.aborted:
                break
            self._poll_account(account, keywords, queue_service, stats)

        logger.info(
            f"Football tweet collector cycle: accounts_polled={stats.accounts_polled}, "
            f"tweets_fetched={stats.tweets_fetched}, keyword_matches={stats.keyword_matches}, "
            f"tweets_saved={stats.tweets_saved}, queue_injected={stats.queue_injected}, "
            f"rate_limited={stats.rate_limited}"
        )
        return stats

    def _due_accounts(self, *, force: bool) -> list[MonitoredAccount]:
        accounts = list(
            self._db.scalars(
                select(MonitoredAccount)
                .where(MonitoredAccount.enabled.is_(True))
                .order_by(MonitoredAccount.priority.desc())
            ).all()
        )
        if force:
            return accounts

        now = datetime.now(timezone.utc)
        return [
            account
            for account in accounts
            if (now - ensure_utc(account.updated_at)).total_seconds() >= account.polling_interval_seconds
        ]

    def _enabled_keywords(self) -> list[Keyword]:
        return list(self._db.scalars(select(Keyword).where(Keyword.enabled.is_(True))).all())

    @staticmethod
    def _match_keywords(text: str, keywords: list[Keyword]) -> list[str]:
        lowered = text.lower()
        return [k.keyword for k in keywords if k.keyword.lower() in lowered]

    def _poll_account(
        self,
        account: MonitoredAccount,
        keywords: list[Keyword],
        queue_service: QueueService,
        stats: CollectionStats,
    ) -> None:
        query = f"from:{account.username} -is:retweet"

        try:
            payload = self._fetch_with_retry(
                query=query, since_id=account.last_seen_tweet_id, account_username=account.username
            )
        except TweetCollectorRateLimitedError as exc:
            logger.warning(f"Football tweet collector: rate limited on @{account.username}, backing off cycle: {exc}")
            self._log_event(action="rate_limited", account_username=account.username, detail=str(exc))
            stats.rate_limited = True
            self._db.commit()
            return
        except AuthenticationRequiredException as exc:
            logger.error(f"Football tweet collector: X authentication required, aborting cycle: {exc}")
            self._log_event(action="error", account_username=account.username, detail=str(exc))
            stats.aborted = True
            self._db.commit()
            return
        except TweetCollectorError as exc:
            logger.error(f"Football tweet collector: fetch failed for @{account.username}: {exc}")
            self._log_event(action="error", account_username=account.username, detail=str(exc))
            account.updated_at = datetime.now(timezone.utc)
            self._db.commit()
            return

        stats.accounts_polled += 1
        items: list[dict[str, object]] = payload.get("data", [])  # type: ignore[assignment]
        stats.tweets_fetched += len(items)

        newest_id = payload.get("meta", {}).get("newest_id")  # type: ignore[union-attr]

        for item in sorted(items, key=lambda entry: int(entry["id"])):  # type: ignore[arg-type]
            tweet_id = str(item["id"])
            matched = self._match_keywords(str(item.get("text", "")), keywords)
            if not matched:
                continue
            stats.keyword_matches += 1
            self._log_event(
                action="keyword_matched",
                account_username=account.username,
                tweet_id=tweet_id,
                matched_keywords=", ".join(matched),
            )

            if self._db.scalar(select(Tweet.id).where(Tweet.tweet_id == tweet_id)) is not None:
                continue  # already ingested (by this engine or the existing monitor) - never duplicate

            tweet = Tweet(
                tweet_id=tweet_id,
                author_id=str(item.get("author_id", "")),
                author_username=account.username,
                text=str(item.get("text", "")),
                language=item.get("lang"),  # type: ignore[arg-type]
                conversation_id=item.get("conversation_id"),  # type: ignore[arg-type]
                created_at=_parse_x_timestamp(str(item["created_at"])),
                processed=False,
            )
            self._db.add(tweet)
            stats.tweets_saved += 1
            self._log_event(
                action="tweet_saved",
                account_username=account.username,
                tweet_id=tweet_id,
                matched_keywords=", ".join(matched),
            )

            queue_service.enqueue(QueueType.INCOMING, tweet_id=tweet_id)
            stats.queue_injected += 1
            self._log_event(action="queue_injected", account_username=account.username, tweet_id=tweet_id)

        if newest_id:
            account.last_seen_tweet_id = str(newest_id)
        account.updated_at = datetime.now(timezone.utc)
        self._db.commit()

        if self.rate_limit_remaining is not None and self.rate_limit_remaining <= RATE_LIMIT_LOW_THRESHOLD:
            logger.warning(
                f"Football tweet collector: rate limit low ({self.rate_limit_remaining} remaining), "
                "stopping cycle early"
            )
            stats.rate_limited = True

    def _fetch_with_retry(self, *, query: str, since_id: str | None, account_username: str) -> dict[str, object]:
        access_token = self._token_manager.get_valid_access_token()
        refreshed_once = False
        last_exc: Exception | None = None

        for attempt in range(1, MAX_FETCH_RETRIES + 1):
            request_start = time.perf_counter()
            try:
                response = self._http_client.get(
                    X_SEARCH_RECENT_URL,
                    params=self._build_params(query, since_id),
                    headers={"Authorization": f"Bearer {access_token}"},
                )
            except (httpx.TimeoutException, httpx.ConnectError) as exc:
                latency_ms = (time.perf_counter() - request_start) * 1000
                logger.warning(
                    f"Football tweet collector: network error on attempt {attempt}/{MAX_FETCH_RETRIES} "
                    f"({latency_ms:.0f}ms): {exc!r}"
                )
                last_exc = exc
                self._sleep_backoff(attempt)
                continue

            latency_ms = (time.perf_counter() - request_start) * 1000
            self._update_rate_limit(response)

            if response.status_code == 200:
                logger.info(f"Football tweet collector: request succeeded in {latency_ms:.0f}ms")
                rate_limit_display = (
                    f"{self.rate_limit_remaining}/{self.rate_limit_limit}"
                    if self.rate_limit_remaining is not None
                    else None
                )
                self._log_event(action="api_call", account_username=account_username, detail=rate_limit_display)
                return response.json()

            if response.status_code in (401, 403) and not refreshed_once:
                logger.warning(
                    f"Football tweet collector: unauthorized (status={response.status_code}); "
                    "forcing token refresh and retrying"
                )
                access_token = self._token_manager.get_valid_access_token(force=True)
                refreshed_once = True
                continue

            if response.status_code == 429:
                raise TweetCollectorRateLimitedError(_seconds_until_rate_limit_reset(response))

            if response.status_code >= 500:
                logger.warning(
                    f"Football tweet collector: status={response.status_code} on attempt "
                    f"{attempt}/{MAX_FETCH_RETRIES}, latency={latency_ms:.0f}ms"
                )
                last_exc = TweetCollectorError(f"X API returned status={response.status_code}")
                self._sleep_backoff(attempt)
                continue

            logger.error(f"Football tweet collector: non-retryable status={response.status_code}: {response.text}")
            raise TweetCollectorError(f"X API returned non-retryable status={response.status_code}")

        logger.error(f"Football tweet collector: fetch failed after {MAX_FETCH_RETRIES} attempts")
        raise TweetCollectorError("X API search request failed after retries") from last_exc

    @staticmethod
    def _build_params(query: str, since_id: str | None) -> dict[str, str]:
        params = {
            "query": query,
            "max_results": str(MAX_RESULTS_PER_REQUEST),
            "tweet.fields": "author_id,created_at,lang,conversation_id",
        }
        if since_id:
            params["since_id"] = since_id
        return params

    def _update_rate_limit(self, response: httpx.Response) -> None:
        remaining = response.headers.get("x-rate-limit-remaining")
        limit = response.headers.get("x-rate-limit-limit")
        if remaining is not None and remaining.isdigit():
            self.rate_limit_remaining = int(remaining)
        if limit is not None and limit.isdigit():
            self.rate_limit_limit = int(limit)

        if remaining is not None:
            message = f"Football tweet collector: X API rate limit remaining={remaining}/{limit}"
            if remaining.isdigit() and int(remaining) <= RATE_LIMIT_LOW_THRESHOLD:
                logger.warning(message)
            else:
                logger.info(message)

    @staticmethod
    def _sleep_backoff(attempt: int) -> None:
        delay = min(BASE_BACKOFF_SECONDS * (2 ** (attempt - 1)), MAX_BACKOFF_SECONDS)
        logger.info(f"Football tweet collector: backing off for {delay:.1f}s before retry")
        time.sleep(delay)

    def _log_event(
        self,
        *,
        action: str,
        account_username: str | None = None,
        tweet_id: str | None = None,
        matched_keywords: str | None = None,
        detail: str | None = None,
    ) -> None:
        self._db.add(
            FootballCollectorEvent(
                action=action,
                account_username=account_username,
                tweet_id=tweet_id,
                matched_keywords=matched_keywords,
                detail=detail,
            )
        )
