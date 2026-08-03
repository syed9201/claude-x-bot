"""Tweet monitoring engine: polls the X API v2 recent search endpoint for configured rules."""

import enum
import time
from dataclasses import dataclass, replace
from datetime import datetime, timezone

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.logger import logger
from app.models.reply_queue import QueueType
from app.models.tweet import Tweet
from app.services.queue_service import QueueService
from app.services.token_manager import AuthenticationRequiredException, TokenManager

X_SEARCH_RECENT_URL = "https://api.x.com/2/tweets/search/recent"

MAX_QUERY_LENGTH = 500
MAX_RESULTS_PER_REQUEST = 100
MAX_SEARCH_RETRIES = 3
BASE_BACKOFF_SECONDS = 1.0
MAX_BACKOFF_SECONDS = 30.0
RATE_LIMIT_WARN_THRESHOLD = 5


class MonitorServiceError(Exception):
    """Raised when a monitoring poll cycle cannot complete."""


class MonitorRuleType(str, enum.Enum):
    """The kind of X search rule a MonitorRule represents."""

    ACCOUNT = "account"
    KEYWORD = "keyword"
    HASHTAG = "hashtag"


@dataclass(frozen=True)
class MonitorRule:
    """A single thing to watch for: an account, a keyword, or a hashtag."""

    rule_type: MonitorRuleType
    value: str

    def to_query_term(self) -> str:
        """Render this rule as a term usable inside an X API v2 search query."""
        if self.rule_type is MonitorRuleType.ACCOUNT:
            return f"from:{self.value}"
        if self.rule_type is MonitorRuleType.HASHTAG:
            return f"#{self.value.lstrip('#')}"
        return f'"{self.value}"'


DEFAULT_RULES: list[MonitorRule] = [
    MonitorRule(MonitorRuleType.ACCOUNT, "FabrizioRomano"),
    MonitorRule(MonitorRuleType.ACCOUNT, "ChelseaFC"),
    MonitorRule(MonitorRuleType.ACCOUNT, "UEFA"),
    MonitorRule(MonitorRuleType.KEYWORD, "Mudryk"),
    MonitorRule(MonitorRuleType.KEYWORD, "Chelsea"),
    MonitorRule(MonitorRuleType.KEYWORD, "Transfer"),
    MonitorRule(MonitorRuleType.HASHTAG, "Chelsea"),
    MonitorRule(MonitorRuleType.HASHTAG, "UEFA"),
    MonitorRule(MonitorRuleType.HASHTAG, "EURO2028"),
]


def _build_query_chunks(rules: list[MonitorRule]) -> list[str]:
    """Group rule terms into OR-queries that each stay under MAX_QUERY_LENGTH."""
    chunks: list[str] = []
    current: list[str] = []

    for rule in rules:
        candidate = [*current, rule.to_query_term()]
        if current and len(_finalize_chunk(candidate)) > MAX_QUERY_LENGTH:
            chunks.append(_finalize_chunk(current))
            current = [rule.to_query_term()]
        else:
            current = candidate

    if current:
        chunks.append(_finalize_chunk(current))

    return chunks


def _finalize_chunk(terms: list[str]) -> str:
    return f"({' OR '.join(terms)}) -is:retweet"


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


@dataclass
class MonitorStats:
    """Runtime state of the tweet monitor, as reported by GET /monitor/status."""

    running: bool = False
    last_poll: datetime | None = None
    tweets_collected: int = 0
    duplicates_skipped: int = 0


@dataclass
class PollResult:
    """Outcome of a single monitoring poll cycle, as reported by POST /monitor/poll."""

    success: bool = True
    tweets_found: int = 0
    tweets_saved: int = 0
    duplicates_skipped: int = 0


@dataclass
class DebugSearchResult:
    """Full diagnostic detail for a single, non-retrying, non-persisting search request."""

    endpoint: str
    query: str
    http_status: int
    response_body: object
    authorization_header_present: bool
    rate_limit_limit: str | None = None
    rate_limit_remaining: str | None = None
    rate_limit_reset: str | None = None
    error_body: str | None = None


class MonitorController:
    """Owns the monitor's running state, cumulative stats, and the polling logic itself."""

    def __init__(self, rules: list[MonitorRule], http_client: httpx.Client | None = None) -> None:
        self._rules = list(rules)
        self._http_client = http_client or httpx.Client(timeout=15.0)
        self._owns_http_client = http_client is None
        self._stats = MonitorStats()
        self._since_ids: dict[int, str] = {}

    def close(self) -> None:
        """Release the underlying HTTP client if this instance created it."""
        if self._owns_http_client:
            self._http_client.close()

    def start(self) -> None:
        """Enable polling; the scheduler will pick it up on its next tick."""
        self._stats.running = True
        logger.info("Tweet monitoring started")

    def stop(self) -> None:
        """Disable polling; in-flight cycles finish, but no new ones begin."""
        self._stats.running = False
        logger.info("Tweet monitoring stopped")

    def is_running(self) -> bool:
        return self._stats.running

    def status(self) -> MonitorStats:
        """Return a snapshot copy of the current stats."""
        return replace(self._stats)

    def poll_once(self, *, db: Session, token_manager: TokenManager) -> PollResult:
        """Run a single monitoring cycle: search every rule chunk and persist new tweets.

        `last_poll` is recorded as soon as the cycle starts (not only on a clean finish) so
        `GET /monitor/status` can distinguish "never polled" from "polling but failing".
        """
        cycle_start = time.perf_counter()
        started_at = datetime.now(timezone.utc)
        self._stats.last_poll = started_at

        chunks = _build_query_chunks(self._rules)
        logger.info(f"Polling started at {started_at.isoformat()} ({len(self._rules)} rule(s), {len(chunks)} chunk(s))")

        result = PollResult()

        for chunk_index, query in enumerate(chunks):
            since_id = self._since_ids.get(chunk_index)
            try:
                payload = self._search_with_retry(token_manager=token_manager, query=query, since_id=since_id)
            except AuthenticationRequiredException as exc:
                logger.error(
                    f"Monitor poll: chunk {chunk_index + 1}/{len(chunks)} aborted, X authentication required: {exc}"
                )
                result.success = False
                break
            except MonitorServiceError as exc:
                logger.error(f"Monitor poll: query chunk {chunk_index + 1}/{len(chunks)} failed permanently: {exc}")
                result.success = False
                continue

            newest_id = payload.get("meta", {}).get("newest_id")
            if newest_id:
                self._since_ids[chunk_index] = newest_id

            items = payload.get("data", [])
            chunk_found = len(items)
            if chunk_found:
                logger.info(f"Monitor poll: chunk {chunk_index + 1}/{len(chunks)} fetched {chunk_found} tweet(s)")
            else:
                logger.info(f"Monitor poll: chunk {chunk_index + 1}/{len(chunks)} found no tweets")

            saved, duplicates = self._ingest(db, payload)
            result.tweets_found += chunk_found
            result.tweets_saved += saved
            result.duplicates_skipped += duplicates

            if duplicates:
                logger.info(
                    f"Monitor poll: chunk {chunk_index + 1}/{len(chunks)} skipped {duplicates} duplicate tweet(s)"
                )

        self._stats.tweets_collected += result.tweets_saved
        self._stats.duplicates_skipped += result.duplicates_skipped

        duration_ms = (time.perf_counter() - cycle_start) * 1000
        logger.info(
            f"Polling finished in {duration_ms:.0f}ms: {result.tweets_found} tweet(s) fetched, "
            f"{result.tweets_saved} new, {result.duplicates_skipped} duplicate(s) skipped, success={result.success}"
        )
        return result

    def debug_search(self, *, token_manager: TokenManager) -> DebugSearchResult:
        """Run a single, non-retrying, non-persisting search request for GET /monitor/debug.

        Unlike poll_once()/_search_with_retry(), this makes exactly one raw request and
        returns everything about it (URL, query, status, full body, rate-limit headers) so
        the actual request/response can be inspected directly instead of inferred from logs.
        """
        chunks = _build_query_chunks(self._rules)
        query = chunks[0] if chunks else ""

        try:
            access_token = token_manager.get_valid_access_token()
        except AuthenticationRequiredException as exc:
            logger.error(f"[monitor debug] cannot obtain an access token: {exc}")
            return DebugSearchResult(
                endpoint=X_SEARCH_RECENT_URL,
                query=query,
                http_status=0,
                response_body={},
                authorization_header_present=False,
                error_body=str(exc),
            )

        params = self._build_params(query, since_id=None)
        masked_token = f"{access_token[:6]}...{access_token[-4:]}" if len(access_token) > 12 else "***"
        logger.info(f"[monitor debug] GET {X_SEARCH_RECENT_URL}")
        logger.info(f"[monitor debug] query params: {params}")
        logger.info(f"[monitor debug] Authorization: Bearer {masked_token}")

        try:
            response = self._http_client.get(
                X_SEARCH_RECENT_URL,
                params=params,
                headers={"Authorization": f"Bearer {access_token}"},
            )
        except httpx.HTTPError as exc:
            logger.error(f"[monitor debug] request failed before a response was received: {exc!r}")
            return DebugSearchResult(
                endpoint=X_SEARCH_RECENT_URL,
                query=query,
                http_status=0,
                response_body={},
                authorization_header_present=True,
                error_body=repr(exc),
            )

        logger.info(f"[monitor debug] response status={response.status_code}")
        logger.info(f"[monitor debug] response body={response.text}")
        self._log_rate_limit(response)

        try:
            body: object = response.json()
        except ValueError:
            body = response.text

        return DebugSearchResult(
            endpoint=X_SEARCH_RECENT_URL,
            query=query,
            http_status=response.status_code,
            response_body=body,
            authorization_header_present=True,
            rate_limit_limit=response.headers.get("x-rate-limit-limit"),
            rate_limit_remaining=response.headers.get("x-rate-limit-remaining"),
            rate_limit_reset=response.headers.get("x-rate-limit-reset"),
            error_body=response.text if response.status_code >= 400 else None,
        )

    def _search_with_retry(
        self, *, token_manager: TokenManager, query: str, since_id: str | None
    ) -> dict[str, object]:
        access_token = token_manager.get_valid_access_token()
        refreshed_once = False
        last_exc: Exception | None = None

        for attempt in range(1, MAX_SEARCH_RETRIES + 1):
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
                    f"Monitor search network error on attempt {attempt}/{MAX_SEARCH_RETRIES} "
                    f"({latency_ms:.0f}ms): {exc!r}"
                )
                last_exc = exc
                self._sleep_backoff(attempt)
                continue

            latency_ms = (time.perf_counter() - request_start) * 1000
            self._log_rate_limit(response)

            if response.status_code == 200:
                logger.info(f"Monitor search request succeeded in {latency_ms:.0f}ms")
                return response.json()

            if response.status_code in (401, 403) and not refreshed_once:
                logger.warning(
                    f"Monitor search unauthorized (status={response.status_code}); "
                    "forcing token refresh and retrying"
                )
                access_token = token_manager.get_valid_access_token(force=True)
                refreshed_once = True
                continue

            if response.status_code == 429:
                retry_after = _seconds_until_rate_limit_reset(response)
                logger.warning(
                    f"Monitor search rate-limited (429) on attempt {attempt}/{MAX_SEARCH_RETRIES}, "
                    f"latency={latency_ms:.0f}ms, retry_after={retry_after:.0f}s"
                )
                last_exc = MonitorServiceError(f"Rate limited: {response.text}")
                self._sleep_backoff(attempt, minimum=retry_after)
                continue

            if response.status_code >= 500:
                logger.warning(
                    f"Monitor search failed with status={response.status_code} on attempt "
                    f"{attempt}/{MAX_SEARCH_RETRIES}, latency={latency_ms:.0f}ms"
                )
                last_exc = MonitorServiceError(f"X API returned status={response.status_code}")
                self._sleep_backoff(attempt)
                continue

            logger.error(f"Monitor search failed with non-retryable status={response.status_code}: {response.text}")
            raise MonitorServiceError(f"X API returned non-retryable status={response.status_code}")

        logger.error(f"Monitor search failed after {MAX_SEARCH_RETRIES} attempts")
        raise MonitorServiceError("X API search request failed after retries") from last_exc

    @staticmethod
    def _build_params(query: str, since_id: str | None) -> dict[str, str]:
        params = {
            "query": query,
            "max_results": str(MAX_RESULTS_PER_REQUEST),
            "tweet.fields": "author_id,created_at,lang,conversation_id",
            "expansions": "author_id",
            "user.fields": "username",
        }
        if since_id:
            params["since_id"] = since_id
        return params

    @staticmethod
    def _log_rate_limit(response: httpx.Response) -> None:
        limit = response.headers.get("x-rate-limit-limit")
        remaining = response.headers.get("x-rate-limit-remaining")
        reset = response.headers.get("x-rate-limit-reset")
        if limit is None and remaining is None:
            return

        message = f"X API rate limit: remaining={remaining}/{limit}, reset={reset}"
        if remaining is not None and remaining.isdigit() and int(remaining) <= RATE_LIMIT_WARN_THRESHOLD:
            logger.warning(message)
        else:
            logger.info(message)

    @staticmethod
    def _sleep_backoff(attempt: int, minimum: float = 0.0) -> None:
        delay = max(min(BASE_BACKOFF_SECONDS * (2 ** (attempt - 1)), MAX_BACKOFF_SECONDS), minimum)
        logger.info(f"Monitor search backing off for {delay:.1f}s before retry")
        time.sleep(delay)

    @staticmethod
    def _ingest(db: Session, payload: dict[str, object]) -> tuple[int, int]:
        items: list[dict[str, object]] = payload.get("data", [])  # type: ignore[assignment]
        if not items:
            return 0, 0

        includes = payload.get("includes", {})
        users_by_id = {u["id"]: u for u in includes.get("users", [])}  # type: ignore[union-attr]

        incoming_ids = [str(item["id"]) for item in items]
        existing_ids = set(db.scalars(select(Tweet.tweet_id).where(Tweet.tweet_id.in_(incoming_ids))))

        queue_service = QueueService(db)
        collected = 0
        duplicates = 0
        seen_in_batch: set[str] = set()

        for item in items:
            tweet_id = str(item["id"])
            if tweet_id in existing_ids or tweet_id in seen_in_batch:
                duplicates += 1
                continue
            seen_in_batch.add(tweet_id)

            author = users_by_id.get(item.get("author_id", ""), {})
            tweet = Tweet(
                tweet_id=tweet_id,
                author_id=str(item.get("author_id", "")),
                author_username=author.get("username", ""),
                text=item.get("text", ""),
                language=item.get("lang"),
                conversation_id=item.get("conversation_id"),
                created_at=_parse_x_timestamp(item["created_at"]),  # type: ignore[arg-type]
                processed=False,
            )
            db.add(tweet)
            collected += 1

            # All tweet processing goes through the queue engine, never handled inline here.
            queue_service.enqueue(QueueType.INCOMING, tweet_id=tweet_id)

        db.commit()
        return collected, duplicates


_controller = MonitorController(rules=DEFAULT_RULES)


def get_monitor_controller() -> MonitorController:
    """FastAPI dependency / accessor for the process-wide monitor controller singleton."""
    return _controller
