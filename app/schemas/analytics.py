"""Pydantic schemas for the analytics dashboard's JSON endpoints."""

from datetime import datetime, timezone

from pydantic import BaseModel, field_serializer


def _serialize_utc(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class DashboardOverviewResponse(BaseModel):
    """Item 1: the always-today dashboard overview."""

    tweets_collected_today: int
    replies_generated_today: int
    replies_approved: int
    replies_posted: int
    failed_replies: int
    success_rate: float
    average_processing_time_seconds: float | None


class ClaudeAnalyticsResponse(BaseModel):
    """Item 2: Claude usage/cost metrics, scoped to the selected range."""

    total_requests: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    estimated_cost: float
    average_reply_length: float
    average_claude_latency_ms: float | None


class XApiAnalyticsResponse(BaseModel):
    """Item 3: X API activity and the last-observed rate-limit snapshot."""

    posts_created: int
    replies_posted: int
    api_calls_today: int
    remaining_rate_limit: int | None
    reset_time: datetime | None

    @field_serializer("reset_time")
    def _serialize_reset_time(self, value: datetime | None) -> str | None:
        return _serialize_utc(value)


class QueueAnalyticsResponse(BaseModel):
    """Item 4: queue engine state and throughput."""

    pending: int
    processing: int
    completed: int
    failed: int
    retry_count: int
    average_queue_time_seconds: float | None


class ChartPointResponse(BaseModel):
    """A single {label, value} chart point (hourly_replies)."""

    label: str
    value: int


class DailySeriesPointResponse(BaseModel):
    """A single day's value in a one-series daily chart (daily_posts)."""

    date: str
    value: int


class QueueThroughputPointResponse(BaseModel):
    """A single day's completed vs. failed queue item counts."""

    date: str
    completed: int
    failed: int


class TokenUsagePointResponse(BaseModel):
    """A single day's Claude prompt/completion token totals."""

    date: str
    prompt_tokens: int
    completion_tokens: int


class AnalyticsChartsResponse(BaseModel):
    """Item 5: the four required charts."""

    hourly_replies: list[ChartPointResponse]
    daily_posts: list[DailySeriesPointResponse]
    queue_throughput: list[QueueThroughputPointResponse]
    claude_token_usage: list[TokenUsagePointResponse]


class AnalyticsResponse(BaseModel):
    """GET /dashboard/analytics/data: every dashboard metric in one response."""

    range: str
    range_start: datetime
    range_end: datetime
    overview: DashboardOverviewResponse
    claude: ClaudeAnalyticsResponse
    x_api: XApiAnalyticsResponse
    queue: QueueAnalyticsResponse
    charts: AnalyticsChartsResponse

    @field_serializer("range_start", "range_end")
    def _serialize_range_bound(self, value: datetime) -> str | None:
        return _serialize_utc(value)
