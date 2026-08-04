"""Unit tests for AnalyticsService: date-range resolution and every metric section."""

from collections.abc import Generator
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.database import Base
from app.models.reply_draft import ReplyDraft, ReplyDraftStatus
from app.models.reply_queue import QueueStatus, QueueType, ReplyQueueItem
from app.models.tweet import Tweet
from app.models.worker_event import WorkerEvent
from app.services.analytics_service import (
    RANGE_7D,
    RANGE_30D,
    RANGE_CUSTOM,
    RANGE_TODAY,
    AnalyticsService,
    InvalidDateRangeError,
    analytics_to_csv,
    resolve_date_window,
)
import app.services.twitter_service as twitter_service_module
from app.services.queue_service import QueueService
from app.services.twitter_service import RateLimitSnapshot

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
def _reset_rate_limit_snapshot() -> Generator[None, None, None]:
    """Isolate the module-level rate-limit singleton across tests."""
    twitter_service_module._rate_limit_snapshot = RateLimitSnapshot()
    yield
    twitter_service_module._rate_limit_snapshot = RateLimitSnapshot()


def _make_draft(
    db: Session,
    *,
    status: ReplyDraftStatus = ReplyDraftStatus.PENDING,
    tweet_id: str | None = "1",
    reply: str = "Great signing!",
    tokens_input: int = 10,
    tokens_output: int = 20,
    cost_estimate: float = 0.01,
    latency_ms: float | None = 300.0,
    created_at: datetime | None = None,
    approved_at: datetime | None = None,
    posted_at: datetime | None = None,
) -> ReplyDraft:
    draft = ReplyDraft(
        tweet_id=tweet_id,
        prompt="system\n\nuser",
        reply=reply,
        model="claude-sonnet-5",
        tokens_input=tokens_input,
        tokens_output=tokens_output,
        cost_estimate=cost_estimate,
        latency_ms=latency_ms,
        status=status,
        approved_at=approved_at,
        posted_at=posted_at,
    )
    db.add(draft)
    db.commit()
    db.refresh(draft)
    if created_at is not None:
        draft.created_at = created_at
        db.commit()
        db.refresh(draft)
    return draft


# --- resolve_date_window -----------------------------------------------------------------------


def test_resolve_date_window_today_is_a_24_hour_utc_window() -> None:
    window = resolve_date_window(RANGE_TODAY)

    assert window.range_key == "today"
    assert (window.end - window.start) == timedelta(days=1)


def test_resolve_date_window_7d_spans_seven_days_ending_today() -> None:
    today = resolve_date_window(RANGE_TODAY)
    window = resolve_date_window(RANGE_7D)

    assert window.end == today.end
    assert (window.end - window.start) == timedelta(days=7)


def test_resolve_date_window_30d_spans_thirty_days_ending_today() -> None:
    today = resolve_date_window(RANGE_TODAY)
    window = resolve_date_window(RANGE_30D)

    assert window.end == today.end
    assert (window.end - window.start) == timedelta(days=30)


def test_resolve_date_window_custom_is_inclusive_of_both_dates() -> None:
    window = resolve_date_window(RANGE_CUSTOM, date(2026, 7, 1), date(2026, 7, 3))

    assert window.start == datetime(2026, 7, 1, tzinfo=timezone.utc)
    assert window.end == datetime(2026, 7, 4, tzinfo=timezone.utc)  # exclusive upper bound


def test_resolve_date_window_custom_without_dates_raises() -> None:
    with pytest.raises(InvalidDateRangeError):
        resolve_date_window(RANGE_CUSTOM)


def test_resolve_date_window_custom_end_before_start_raises() -> None:
    with pytest.raises(InvalidDateRangeError):
        resolve_date_window(RANGE_CUSTOM, date(2026, 7, 5), date(2026, 7, 1))


def test_resolve_date_window_rejects_unknown_range() -> None:
    with pytest.raises(InvalidDateRangeError):
        resolve_date_window("this-week")


def test_resolve_date_window_defaults_to_today_when_range_is_empty() -> None:
    window = resolve_date_window("")

    assert window.range_key == "today"


# --- Dashboard Overview -------------------------------------------------------------------------


def test_overview_counts_tweets_collected_today(db: Session) -> None:
    # created_at is the tweet's own timestamp on X; created_on is when *we* ingested it -
    # "collected today" must key off ingestion time (created_on), not the tweet's age.
    now = datetime.now(timezone.utc)
    db.add(Tweet(tweet_id="1", author_id="a", author_username="x", text="hi", created_at=now))
    old = Tweet(tweet_id="2", author_id="a", author_username="x", text="hi", created_at=now)
    db.add(old)
    db.commit()
    old.created_on = now - timedelta(days=2)
    db.commit()

    overview = AnalyticsService(db).get_analytics().overview

    assert overview.tweets_collected_today == 1


def test_overview_counts_replies_generated_today(db: Session) -> None:
    _make_draft(db)
    _make_draft(db, created_at=datetime.now(timezone.utc) - timedelta(days=2))

    overview = AnalyticsService(db).get_analytics().overview

    assert overview.replies_generated_today == 1


def test_overview_replies_approved_counts_even_after_the_draft_is_later_posted(db: Session) -> None:
    """Regression: an approved draft that gets posted moves to POSTED status but must
    still count as "approved today" - it keeps its approved_at timestamp."""
    now = datetime.now(timezone.utc)
    _make_draft(db, status=ReplyDraftStatus.POSTED, approved_at=now, posted_at=now)
    _make_draft(db, status=ReplyDraftStatus.APPROVED, approved_at=now)

    overview = AnalyticsService(db).get_analytics().overview

    assert overview.replies_approved == 2


def test_overview_counts_replies_posted_today(db: Session) -> None:
    now = datetime.now(timezone.utc)
    _make_draft(db, status=ReplyDraftStatus.POSTED, posted_at=now)
    _make_draft(db, status=ReplyDraftStatus.POSTED, posted_at=now - timedelta(days=3))

    overview = AnalyticsService(db).get_analytics().overview

    assert overview.replies_posted == 1


def test_overview_counts_failed_replies_from_dead_lettered_outgoing_items(db: Session) -> None:
    queue_service = QueueService(db)
    item = queue_service.enqueue(QueueType.OUTGOING, tweet_id="1", max_attempts=1)
    queue_service.dequeue(QueueType.OUTGOING, limit=10)
    queue_service.fail(item.id, "boom")

    overview = AnalyticsService(db).get_analytics().overview

    assert overview.failed_replies == 1


def test_overview_success_rate_is_posted_over_posted_plus_failed(db: Session) -> None:
    now = datetime.now(timezone.utc)
    _make_draft(db, status=ReplyDraftStatus.POSTED, posted_at=now)
    _make_draft(db, status=ReplyDraftStatus.POSTED, posted_at=now)
    _make_draft(db, status=ReplyDraftStatus.POSTED, posted_at=now)
    queue_service = QueueService(db)
    item = queue_service.enqueue(QueueType.OUTGOING, tweet_id="1", max_attempts=1)
    queue_service.dequeue(QueueType.OUTGOING, limit=10)
    queue_service.fail(item.id, "boom")

    overview = AnalyticsService(db).get_analytics().overview

    assert overview.success_rate == 75.0


def test_overview_success_rate_is_zero_when_nothing_attempted(db: Session) -> None:
    overview = AnalyticsService(db).get_analytics().overview

    assert overview.success_rate == 0.0


def test_overview_average_processing_time_averages_created_to_posted_duration(db: Session) -> None:
    now = datetime.now(timezone.utc)
    _make_draft(db, status=ReplyDraftStatus.POSTED, created_at=now - timedelta(seconds=10), posted_at=now)

    overview = AnalyticsService(db).get_analytics().overview

    assert overview.average_processing_time_seconds == pytest.approx(10.0, abs=1.0)


def test_overview_average_processing_time_is_none_with_no_posted_replies(db: Session) -> None:
    overview = AnalyticsService(db).get_analytics().overview

    assert overview.average_processing_time_seconds is None


# --- Claude Analytics ----------------------------------------------------------------------------


def test_claude_analytics_aggregates_tokens_cost_and_latency(db: Session) -> None:
    _make_draft(db, tokens_input=10, tokens_output=20, cost_estimate=0.01, latency_ms=200.0, reply="12345678901234")
    _make_draft(db, tokens_input=5, tokens_output=15, cost_estimate=0.02, latency_ms=400.0, reply="1234567890")

    claude = AnalyticsService(db).get_analytics(RANGE_TODAY).claude

    assert claude.total_requests == 2
    assert claude.prompt_tokens == 15
    assert claude.completion_tokens == 35
    assert claude.total_tokens == 50
    assert claude.estimated_cost == pytest.approx(0.03)
    assert claude.average_reply_length == pytest.approx(12.0)
    assert claude.average_claude_latency_ms == pytest.approx(300.0)


def test_claude_analytics_excludes_drafts_outside_the_range(db: Session) -> None:
    _make_draft(db, created_at=datetime.now(timezone.utc) - timedelta(days=10))

    claude = AnalyticsService(db).get_analytics(RANGE_TODAY).claude

    assert claude.total_requests == 0
    assert claude.average_claude_latency_ms is None


def test_claude_analytics_handles_no_drafts(db: Session) -> None:
    claude = AnalyticsService(db).get_analytics(RANGE_TODAY).claude

    assert claude.total_requests == 0
    assert claude.prompt_tokens == 0
    assert claude.estimated_cost == 0.0


# --- X API Analytics -------------------------------------------------------------------------


def test_x_api_analytics_counts_posted_drafts_as_posts_and_replies(db: Session) -> None:
    now = datetime.now(timezone.utc)
    _make_draft(db, status=ReplyDraftStatus.POSTED, posted_at=now)
    _make_draft(db, status=ReplyDraftStatus.POSTED, posted_at=now)

    x_api = AnalyticsService(db).get_analytics(RANGE_TODAY).x_api

    assert x_api.posts_created == 2
    assert x_api.replies_posted == 2


def test_x_api_analytics_api_calls_today_counts_only_real_x_api_activity(db: Session) -> None:
    db.add(WorkerEvent(action="post", result="success", mode="live", tweet_id="1"))
    db.add(WorkerEvent(action="post", result="failed", mode="live", tweet_id="2"))
    db.add(WorkerEvent(action="post", result="retry", mode="live", tweet_id="3"))
    db.add(WorkerEvent(action="post", result="dry_run", mode="dry_run", tweet_id="4"))  # never hit the X API
    db.add(WorkerEvent(action="claim", result="info", mode="live", tweet_id="5"))  # not a post attempt
    db.commit()

    x_api = AnalyticsService(db).get_analytics(RANGE_TODAY).x_api

    assert x_api.api_calls_today == 3


def test_x_api_analytics_rate_limit_defaults_to_unknown(db: Session) -> None:
    x_api = AnalyticsService(db).get_analytics(RANGE_TODAY).x_api

    assert x_api.remaining_rate_limit is None
    assert x_api.reset_time is None


def test_x_api_analytics_surfaces_the_last_observed_rate_limit_snapshot(db: Session) -> None:
    reset_at = datetime.now(timezone.utc) + timedelta(minutes=15)
    twitter_service_module._rate_limit_snapshot = RateLimitSnapshot(
        limit=100, remaining=7, reset_at=reset_at, observed_at=datetime.now(timezone.utc)
    )

    x_api = AnalyticsService(db).get_analytics(RANGE_TODAY).x_api

    assert x_api.remaining_rate_limit == 7
    assert x_api.reset_time == reset_at


# --- Queue Analytics -------------------------------------------------------------------------


def test_queue_analytics_reflects_live_stats_snapshot(db: Session) -> None:
    queue_service = QueueService(db)
    queue_service.enqueue(QueueType.INCOMING, tweet_id="1")
    outgoing = queue_service.enqueue(QueueType.OUTGOING, tweet_id="2")
    queue_service.dequeue(QueueType.OUTGOING, limit=10)
    queue_service.complete(outgoing.id)

    queue = AnalyticsService(db).get_analytics(RANGE_TODAY).queue

    assert queue.pending == 1
    assert queue.completed == 1
    assert queue.processing == 0
    assert queue.failed == 0


def test_queue_analytics_counts_retries_from_worker_events_in_range(db: Session) -> None:
    db.add(WorkerEvent(action="post", result="retry", mode="live", tweet_id="1"))
    db.add(WorkerEvent(action="post", result="retry", mode="live", tweet_id="2"))
    db.add(WorkerEvent(action="post", result="success", mode="live", tweet_id="3"))
    db.commit()

    queue = AnalyticsService(db).get_analytics(RANGE_TODAY).queue

    assert queue.retry_count == 2


def test_queue_analytics_average_queue_time_averages_created_to_completed(db: Session) -> None:
    now = datetime.now(timezone.utc)
    item = ReplyQueueItem(
        queue_type=QueueType.OUTGOING,
        tweet_id="1",
        status=QueueStatus.COMPLETED,
        scheduled_at=now,
        completed_at=now,
    )
    db.add(item)
    db.commit()
    item.created_at = now - timedelta(seconds=20)
    db.commit()

    queue = AnalyticsService(db).get_analytics(RANGE_TODAY).queue

    assert queue.average_queue_time_seconds == pytest.approx(20.0, abs=1.0)


def test_queue_analytics_average_queue_time_is_none_with_no_completed_items(db: Session) -> None:
    queue = AnalyticsService(db).get_analytics(RANGE_TODAY).queue

    assert queue.average_queue_time_seconds is None


# --- Charts ----------------------------------------------------------------------------------


def test_hourly_replies_chart_has_24_buckets_summing_to_the_total(db: Session) -> None:
    _make_draft(db)
    _make_draft(db)

    charts = AnalyticsService(db).get_analytics(RANGE_TODAY).charts

    assert len(charts.hourly_replies) == 24
    assert sum(point.value for point in charts.hourly_replies) == 2


def test_daily_posts_chart_has_one_point_per_day_in_range(db: Session) -> None:
    charts = AnalyticsService(db).get_analytics(RANGE_7D).charts

    assert len(charts.daily_posts) == 7


def test_daily_posts_chart_counts_posted_drafts_on_the_right_day(db: Session) -> None:
    now = datetime.now(timezone.utc)
    _make_draft(db, status=ReplyDraftStatus.POSTED, posted_at=now)

    charts = AnalyticsService(db).get_analytics(RANGE_TODAY).charts

    assert charts.daily_posts[0].date == now.date().isoformat()
    assert charts.daily_posts[0].value == 1


def test_queue_throughput_chart_separates_completed_and_failed(db: Session) -> None:
    queue_service = QueueService(db)
    completed_item = queue_service.enqueue(QueueType.OUTGOING, tweet_id="1")
    failed_item = queue_service.enqueue(QueueType.OUTGOING, tweet_id="2", max_attempts=1)
    queue_service.dequeue(QueueType.OUTGOING, limit=10)
    queue_service.complete(completed_item.id)
    queue_service.fail(failed_item.id, "boom")

    charts = AnalyticsService(db).get_analytics(RANGE_TODAY).charts

    assert charts.queue_throughput[0].completed == 1
    assert charts.queue_throughput[0].failed == 1


def test_claude_token_usage_chart_sums_tokens_per_day(db: Session) -> None:
    _make_draft(db, tokens_input=10, tokens_output=20)
    _make_draft(db, tokens_input=5, tokens_output=15)

    charts = AnalyticsService(db).get_analytics(RANGE_TODAY).charts

    assert charts.claude_token_usage[0].prompt_tokens == 15
    assert charts.claude_token_usage[0].completion_tokens == 35


# --- CSV export --------------------------------------------------------------------------------


def test_analytics_to_csv_includes_every_section(db: Session) -> None:
    _make_draft(db, status=ReplyDraftStatus.POSTED, posted_at=datetime.now(timezone.utc))

    response = AnalyticsService(db).get_analytics(RANGE_TODAY)
    csv_text = analytics_to_csv(response)

    assert "overview" in csv_text
    assert "claude" in csv_text
    assert "x_api" in csv_text
    assert "queue" in csv_text
    assert "hourly_replies" in csv_text
    assert "daily_posts" in csv_text
    assert "queue_throughput" in csv_text
    assert "claude_token_usage" in csv_text
