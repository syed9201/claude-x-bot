"""AnalyticsService: date-range-aware aggregation for the production analytics dashboard.

Read-only. Built entirely on existing tables (ReplyDraft, ReplyQueueItem, Tweet,
WorkerEvent) plus the existing QueueService.stats() snapshot - no worker or queue
engine behavior is touched here, only queried.
"""

import csv
import io
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Annotated

from fastapi import Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.models.reply_draft import ReplyDraft, ReplyDraftStatus
from app.models.reply_queue import QueueStatus, QueueType, ReplyQueueItem
from app.models.tweet import Tweet
from app.models.worker_event import WorkerEvent
from app.services.queue_service import QueueService
from app.services.twitter_service import get_rate_limit_snapshot
from app.utils.datetime import ensure_utc

RANGE_TODAY = "today"
RANGE_7D = "7d"
RANGE_30D = "30d"
RANGE_CUSTOM = "custom"
VALID_RANGES = {RANGE_TODAY, RANGE_7D, RANGE_30D, RANGE_CUSTOM}

# X API activity events that represent a genuine call to the X API (excludes
# result="dry_run", which never leaves the process).
_REAL_X_API_RESULTS = ("success", "failed", "retry")


class InvalidDateRangeError(ValueError):
    """Raised when a `range`/`start`/`end` combination can't be resolved to a window."""


@dataclass(frozen=True)
class DateWindow:
    """A resolved, UTC, half-open [start, end) window plus the range key that produced it."""

    range_key: str
    start: datetime
    end: datetime


def _today_window() -> tuple[datetime, datetime]:
    now = datetime.now(timezone.utc)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return start, start + timedelta(days=1)


def resolve_date_window(range_key: str, start: date | None = None, end: date | None = None) -> DateWindow:
    """Resolve a `range` query param (+ optional custom `start`/`end`) into a UTC window."""
    range_key = (range_key or RANGE_TODAY).lower()
    if range_key not in VALID_RANGES:
        raise InvalidDateRangeError(f"Unknown range {range_key!r}; expected one of {sorted(VALID_RANGES)}")

    today_start, today_end = _today_window()

    if range_key == RANGE_TODAY:
        return DateWindow(range_key, today_start, today_end)
    if range_key == RANGE_7D:
        return DateWindow(range_key, today_end - timedelta(days=7), today_end)
    if range_key == RANGE_30D:
        return DateWindow(range_key, today_end - timedelta(days=30), today_end)

    if start is None or end is None:
        raise InvalidDateRangeError("range=custom requires both start and end dates")
    if end < start:
        raise InvalidDateRangeError("end date must not be before start date")
    window_start = datetime.combine(start, time.min, tzinfo=timezone.utc)
    window_end = datetime.combine(end, time.min, tzinfo=timezone.utc) + timedelta(days=1)
    return DateWindow(range_key, window_start, window_end)


@dataclass
class DashboardOverview:
    """The "how's today going" snapshot: always the current UTC calendar day,
    independent of the selected analytics range filter."""

    tweets_collected_today: int
    replies_generated_today: int
    replies_approved: int
    replies_posted: int
    failed_replies: int
    success_rate: float
    average_processing_time_seconds: float | None


@dataclass
class ClaudeAnalytics:
    """Claude usage/cost metrics, scoped to the selected analytics range."""

    total_requests: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    estimated_cost: float
    average_reply_length: float
    average_claude_latency_ms: float | None


@dataclass
class XApiAnalytics:
    """X API activity, scoped to the selected range except `api_calls_today` and the
    rate-limit snapshot, which are both always "right now" by nature."""

    posts_created: int
    replies_posted: int
    api_calls_today: int
    remaining_rate_limit: int | None
    reset_time: datetime | None


@dataclass
class QueueAnalytics:
    """Queue engine state: pending/processing/completed/failed are a live snapshot
    (matching QueueService.stats() elsewhere in the app); retry_count and
    average_queue_time are historical, scoped to the selected range."""

    pending: int
    processing: int
    completed: int
    failed: int
    retry_count: int
    average_queue_time_seconds: float | None


@dataclass
class ChartPoint:
    """A single {label, value} point, e.g. one hour-of-day bucket."""

    label: str
    value: int


@dataclass
class DailySeriesPoint:
    """A single day's value in a one-series daily chart."""

    date: str
    value: int


@dataclass
class QueueThroughputPoint:
    """A single day's completed vs. failed queue item counts."""

    date: str
    completed: int
    failed: int


@dataclass
class TokenUsagePoint:
    """A single day's Claude prompt/completion token totals."""

    date: str
    prompt_tokens: int
    completion_tokens: int


@dataclass
class AnalyticsCharts:
    """The four required charts. hourly_replies buckets by hour-of-day across the whole
    selected range (24 points); the rest bucket one point per calendar day in range."""

    hourly_replies: list[ChartPoint]
    daily_posts: list[DailySeriesPoint]
    queue_throughput: list[QueueThroughputPoint]
    claude_token_usage: list[TokenUsagePoint]


@dataclass
class AnalyticsResponse:
    """Every dashboard metric in one response - the payload behind GET /dashboard/analytics/data."""

    range: str
    range_start: datetime
    range_end: datetime
    overview: DashboardOverview
    claude: ClaudeAnalytics
    x_api: XApiAnalytics
    queue: QueueAnalytics
    charts: AnalyticsCharts


class AnalyticsService:
    """Aggregates every metric behind the analytics dashboard for a given date range."""

    def __init__(self, db: Session) -> None:
        self._db = db
        self._queue_service = QueueService(db)

    def get_analytics(
        self, range_key: str = RANGE_TODAY, start: date | None = None, end: date | None = None
    ) -> AnalyticsResponse:
        window = resolve_date_window(range_key, start, end)
        return AnalyticsResponse(
            range=window.range_key,
            range_start=window.start,
            range_end=window.end,
            overview=self._get_overview(),
            claude=self._get_claude_analytics(window),
            x_api=self._get_x_api_analytics(window),
            queue=self._get_queue_analytics(window),
            charts=self._get_charts(window),
        )

    def _count_in_range(self, model: type, column: object, start: datetime, end: datetime) -> int:
        return self._db.scalar(select(func.count()).select_from(model).where(column >= start, column < end)) or 0

    @staticmethod
    def _average_seconds(pairs: list[tuple[datetime | None, datetime | None]]) -> float | None:
        usable = [(s, e) for s, e in pairs if s is not None and e is not None]
        if not usable:
            return None
        total = sum((ensure_utc(e) - ensure_utc(s)).total_seconds() for s, e in usable)
        return total / len(usable)

    def _get_overview(self) -> DashboardOverview:
        today_start, today_end = _today_window()

        tweets_collected_today = self._count_in_range(Tweet, Tweet.created_on, today_start, today_end)
        replies_generated_today = self._count_in_range(ReplyDraft, ReplyDraft.created_at, today_start, today_end)

        # Not filtered by status==APPROVED: an approved draft that later gets posted
        # moves to POSTED but keeps its approved_at, and still counts as "approved today".
        replies_approved = (
            self._db.scalar(
                select(func.count())
                .select_from(ReplyDraft)
                .where(
                    ReplyDraft.approved_at >= today_start,
                    ReplyDraft.approved_at < today_end,
                )
            )
            or 0
        )

        replies_posted = (
            self._db.scalar(
                select(func.count())
                .select_from(ReplyDraft)
                .where(
                    ReplyDraft.status == ReplyDraftStatus.POSTED,
                    ReplyDraft.posted_at >= today_start,
                    ReplyDraft.posted_at < today_end,
                )
            )
            or 0
        )

        # "Failed" means the pipeline reached the posting stage and the post itself
        # failed (dead-lettered outgoing queue item) - not a human rejection.
        failed_replies = (
            self._db.scalar(
                select(func.count())
                .select_from(ReplyQueueItem)
                .where(
                    ReplyQueueItem.queue_type == QueueType.OUTGOING,
                    ReplyQueueItem.status == QueueStatus.FAILED,
                    ReplyQueueItem.updated_at >= today_start,
                    ReplyQueueItem.updated_at < today_end,
                )
            )
            or 0
        )

        attempted = replies_posted + failed_replies
        success_rate = (replies_posted / attempted * 100) if attempted else 0.0

        posted_rows = self._db.execute(
            select(ReplyDraft.created_at, ReplyDraft.posted_at).where(
                ReplyDraft.status == ReplyDraftStatus.POSTED,
                ReplyDraft.posted_at >= today_start,
                ReplyDraft.posted_at < today_end,
            )
        ).all()
        average_processing_time_seconds = self._average_seconds(
            [(row.created_at, row.posted_at) for row in posted_rows]
        )

        return DashboardOverview(
            tweets_collected_today=tweets_collected_today,
            replies_generated_today=replies_generated_today,
            replies_approved=replies_approved,
            replies_posted=replies_posted,
            failed_replies=failed_replies,
            success_rate=round(success_rate, 1),
            average_processing_time_seconds=average_processing_time_seconds,
        )

    def _get_claude_analytics(self, window: DateWindow) -> ClaudeAnalytics:
        total_requests, prompt_tokens, completion_tokens, cost, avg_len, avg_latency = self._db.execute(
            select(
                func.count(),
                func.coalesce(func.sum(ReplyDraft.tokens_input), 0),
                func.coalesce(func.sum(ReplyDraft.tokens_output), 0),
                func.coalesce(func.sum(ReplyDraft.cost_estimate), 0.0),
                func.coalesce(func.avg(func.length(ReplyDraft.reply)), 0.0),
                func.avg(ReplyDraft.latency_ms),
            ).where(ReplyDraft.created_at >= window.start, ReplyDraft.created_at < window.end)
        ).one()

        prompt_tokens = int(prompt_tokens)
        completion_tokens = int(completion_tokens)
        return ClaudeAnalytics(
            total_requests=total_requests,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=prompt_tokens + completion_tokens,
            estimated_cost=float(cost),
            average_reply_length=float(avg_len),
            average_claude_latency_ms=float(avg_latency) if avg_latency is not None else None,
        )

    def _count_posted_in_window(self, window: DateWindow) -> int:
        return (
            self._db.scalar(
                select(func.count())
                .select_from(ReplyDraft)
                .where(
                    ReplyDraft.status == ReplyDraftStatus.POSTED,
                    ReplyDraft.posted_at >= window.start,
                    ReplyDraft.posted_at < window.end,
                )
            )
            or 0
        )

    def _get_x_api_analytics(self, window: DateWindow) -> XApiAnalytics:
        # This bot only ever posts replies, so "posts created" and "replies posted"
        # are the same underlying event in this app.
        posts_created = self._count_posted_in_window(window)

        today_start, today_end = _today_window()
        api_calls_today = (
            self._db.scalar(
                select(func.count())
                .select_from(WorkerEvent)
                .where(
                    WorkerEvent.action == "post",
                    WorkerEvent.result.in_(_REAL_X_API_RESULTS),
                    WorkerEvent.created_at >= today_start,
                    WorkerEvent.created_at < today_end,
                )
            )
            or 0
        )

        snapshot = get_rate_limit_snapshot()
        return XApiAnalytics(
            posts_created=posts_created,
            replies_posted=posts_created,
            api_calls_today=api_calls_today,
            remaining_rate_limit=snapshot.remaining,
            reset_time=snapshot.reset_at,
        )

    def _get_queue_analytics(self, window: DateWindow) -> QueueAnalytics:
        stats = self._queue_service.stats()

        retry_count = (
            self._db.scalar(
                select(func.count())
                .select_from(WorkerEvent)
                .where(
                    WorkerEvent.result == "retry",
                    WorkerEvent.created_at >= window.start,
                    WorkerEvent.created_at < window.end,
                )
            )
            or 0
        )

        completed_rows = self._db.execute(
            select(ReplyQueueItem.created_at, ReplyQueueItem.completed_at).where(
                ReplyQueueItem.status == QueueStatus.COMPLETED,
                ReplyQueueItem.completed_at.is_not(None),
                ReplyQueueItem.completed_at >= window.start,
                ReplyQueueItem.completed_at < window.end,
            )
        ).all()
        average_queue_time_seconds = self._average_seconds(
            [(row.created_at, row.completed_at) for row in completed_rows]
        )

        return QueueAnalytics(
            pending=stats["pending"],
            processing=stats["processing"],
            completed=stats["completed"],
            failed=stats["failed"],
            retry_count=retry_count,
            average_queue_time_seconds=average_queue_time_seconds,
        )

    @staticmethod
    def _days_in_window(window: DateWindow) -> list[date]:
        days = []
        current = window.start.date()
        end_date = window.end.date()
        while current < end_date:
            days.append(current)
            current += timedelta(days=1)
        return days

    def _hourly_replies(self, window: DateWindow) -> list[ChartPoint]:
        """Replies generated per hour-of-day, summed across every day in the range."""
        timestamps = self._db.scalars(
            select(ReplyDraft.created_at).where(
                ReplyDraft.created_at >= window.start, ReplyDraft.created_at < window.end
            )
        ).all()
        buckets = [0] * 24
        for created_at in timestamps:
            buckets[ensure_utc(created_at).hour] += 1
        return [ChartPoint(label=f"{hour:02d}:00", value=count) for hour, count in enumerate(buckets)]

    def _daily_posts(self, window: DateWindow, days: list[date]) -> list[DailySeriesPoint]:
        timestamps = self._db.scalars(
            select(ReplyDraft.posted_at).where(
                ReplyDraft.status == ReplyDraftStatus.POSTED,
                ReplyDraft.posted_at >= window.start,
                ReplyDraft.posted_at < window.end,
            )
        ).all()
        counts: dict[date, int] = {}
        for posted_at in timestamps:
            d = ensure_utc(posted_at).date()
            counts[d] = counts.get(d, 0) + 1
        return [DailySeriesPoint(date=d.isoformat(), value=counts.get(d, 0)) for d in days]

    def _queue_throughput(self, window: DateWindow, days: list[date]) -> list[QueueThroughputPoint]:
        completed_timestamps = self._db.scalars(
            select(ReplyQueueItem.completed_at).where(
                ReplyQueueItem.status == QueueStatus.COMPLETED,
                ReplyQueueItem.completed_at.is_not(None),
                ReplyQueueItem.completed_at >= window.start,
                ReplyQueueItem.completed_at < window.end,
            )
        ).all()
        failed_timestamps = self._db.scalars(
            select(ReplyQueueItem.updated_at).where(
                ReplyQueueItem.status == QueueStatus.FAILED,
                ReplyQueueItem.updated_at >= window.start,
                ReplyQueueItem.updated_at < window.end,
            )
        ).all()

        completed_counts: dict[date, int] = {}
        for ts in completed_timestamps:
            d = ensure_utc(ts).date()
            completed_counts[d] = completed_counts.get(d, 0) + 1
        failed_counts: dict[date, int] = {}
        for ts in failed_timestamps:
            d = ensure_utc(ts).date()
            failed_counts[d] = failed_counts.get(d, 0) + 1

        return [
            QueueThroughputPoint(
                date=d.isoformat(), completed=completed_counts.get(d, 0), failed=failed_counts.get(d, 0)
            )
            for d in days
        ]

    def _claude_token_usage(self, window: DateWindow, days: list[date]) -> list[TokenUsagePoint]:
        rows = self._db.execute(
            select(ReplyDraft.created_at, ReplyDraft.tokens_input, ReplyDraft.tokens_output).where(
                ReplyDraft.created_at >= window.start, ReplyDraft.created_at < window.end
            )
        ).all()
        prompt: dict[date, int] = {}
        completion: dict[date, int] = {}
        for created_at, tokens_input, tokens_output in rows:
            d = ensure_utc(created_at).date()
            prompt[d] = prompt.get(d, 0) + tokens_input
            completion[d] = completion.get(d, 0) + tokens_output
        return [
            TokenUsagePoint(date=d.isoformat(), prompt_tokens=prompt.get(d, 0), completion_tokens=completion.get(d, 0))
            for d in days
        ]

    def _get_charts(self, window: DateWindow) -> AnalyticsCharts:
        days = self._days_in_window(window)
        return AnalyticsCharts(
            hourly_replies=self._hourly_replies(window),
            daily_posts=self._daily_posts(window, days),
            queue_throughput=self._queue_throughput(window, days),
            claude_token_usage=self._claude_token_usage(window, days),
        )


def _fmt_ts(value: datetime | None) -> str:
    return ensure_utc(value).isoformat().replace("+00:00", "Z") if value is not None else ""


def analytics_to_csv(response: AnalyticsResponse) -> str:
    """Flatten an AnalyticsResponse into a CSV export: summary metrics as key/value
    rows, then one section per chart series."""
    buffer = io.StringIO()
    writer = csv.writer(buffer)

    writer.writerow(["section", "metric", "value"])
    writer.writerow(["range", "range", response.range])
    writer.writerow(["range", "range_start", _fmt_ts(response.range_start)])
    writer.writerow(["range", "range_end", _fmt_ts(response.range_end)])

    for field_name, value in response.overview.__dict__.items():
        writer.writerow(["overview", field_name, value])
    for field_name, value in response.claude.__dict__.items():
        writer.writerow(["claude", field_name, value])
    for field_name, value in response.x_api.__dict__.items():
        writer.writerow(["x_api", field_name, _fmt_ts(value) if isinstance(value, datetime) else value])
    for field_name, value in response.queue.__dict__.items():
        writer.writerow(["queue", field_name, value])

    writer.writerow([])
    writer.writerow(["chart", "label", "value"])
    for point in response.charts.hourly_replies:
        writer.writerow(["hourly_replies", point.label, point.value])
    for point in response.charts.daily_posts:
        writer.writerow(["daily_posts", point.date, point.value])
    for point in response.charts.queue_throughput:
        writer.writerow(["queue_throughput", point.date, f"completed={point.completed} failed={point.failed}"])
    for point in response.charts.claude_token_usage:
        writer.writerow(
            ["claude_token_usage", point.date, f"prompt={point.prompt_tokens} completion={point.completion_tokens}"]
        )

    return buffer.getvalue()


def get_analytics_service(db: Annotated[Session, Depends(get_db)]) -> AnalyticsService:
    """FastAPI dependency that provides a request-scoped AnalyticsService."""
    return AnalyticsService(db=db)
