"""Unit tests for MonitoringService: health cards, worker monitor, API/queue/system
health, alerts, and log filtering."""

from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import app.services.claude_service as claude_service_module
import app.services.reply_worker_service as reply_worker_service_module
import app.services.twitter_service as twitter_service_module
from app.db.database import Base
from app.models.reply_queue import QueueStatus, QueueType, ReplyQueueItem
from app.models.worker_event import WorkerEvent
from app.services.claude_service import ClaudeTelemetry
from app.services.dashboard_service import DashboardService
from app.services.monitoring_service import (
    QUEUE_BACKLOG_OFFLINE,
    QUEUE_BACKLOG_WARNING,
    STATUS_HEALTHY,
    STATUS_OFFLINE,
    STATUS_WARNING,
    WORKER_STALE_OFFLINE_SECONDS,
    WORKER_STALE_WARNING_SECONDS,
    MonitoringService,
)
from app.services.queue_service import QueueService
from app.services.reply_worker_service import ReplyWorkerStats
from app.services.token_manager import AuthenticationRequiredException
from app.services.twitter_service import RateLimitSnapshot, TwitterTelemetry
from app.services.worker_config_service import WorkerConfigService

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
def _isolated_singletons(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reset every module-level telemetry/stats singleton so tests can't leak state."""
    monkeypatch.setattr(claude_service_module, "_claude_telemetry", ClaudeTelemetry())
    monkeypatch.setattr(twitter_service_module, "_twitter_telemetry", TwitterTelemetry())
    monkeypatch.setattr(twitter_service_module, "_rate_limit_snapshot", RateLimitSnapshot())
    monkeypatch.setattr(reply_worker_service_module, "_stats", ReplyWorkerStats())


class _FakeScheduler:
    def __init__(self, *, running: bool = True) -> None:
        self.running = running


class _FakeTokenManager:
    def __init__(self, *, expires_at: datetime | None = None, raise_auth_required: bool = False) -> None:
        self._expires_at = expires_at or (datetime.now(timezone.utc) + timedelta(hours=2))
        self._raise = raise_auth_required

    def get_token_status(self) -> SimpleNamespace:
        if self._raise:
            raise AuthenticationRequiredException("no stored token")
        return SimpleNamespace(expires_at=self._expires_at)


def _make_service(
    db: Session,
    *,
    token_manager: object | None = None,
    scheduler: object | None = None,
) -> MonitoringService:
    return MonitoringService(
        db=db,
        queue_service=QueueService(db),
        token_manager=token_manager or _FakeTokenManager(),
        config_service=WorkerConfigService(db),
        dashboard_service=DashboardService(db),
        scheduler=scheduler or _FakeScheduler(),
    )


def _card(status_obj, name: str):
    return next(c for c in status_obj.cards if c.name == name)


# --- Part 1: health cards ----------------------------------------------------------------------


def test_database_card_is_healthy_against_a_working_session(db: Session) -> None:
    status = _make_service(db).get_status()

    card = _card(status, "Database")
    assert card.status == STATUS_HEALTHY
    assert card.response_time_ms is not None


def test_scheduler_card_reflects_running_state(db: Session) -> None:
    healthy = _make_service(db, scheduler=_FakeScheduler(running=True)).get_status()
    offline = _make_service(db, scheduler=_FakeScheduler(running=False)).get_status()

    assert _card(healthy, "Scheduler").status == STATUS_HEALTHY
    assert _card(offline, "Scheduler").status == STATUS_OFFLINE


def test_worker_card_is_offline_when_worker_has_never_run(db: Session) -> None:
    status = _make_service(db).get_status()

    assert _card(status, "Reply Worker").status == STATUS_OFFLINE


def test_worker_card_is_healthy_when_tick_is_recent(db: Session) -> None:
    reply_worker_service_module._stats.last_run = datetime.now(timezone.utc)

    status = _make_service(db).get_status()

    assert _card(status, "Reply Worker").status == STATUS_HEALTHY


def test_worker_card_is_warning_when_paused(db: Session) -> None:
    reply_worker_service_module._stats.last_run = datetime.now(timezone.utc)
    WorkerConfigService(db).pause(paused_by="test")

    status = _make_service(db).get_status()

    assert _card(status, "Reply Worker").status == STATUS_WARNING


def test_worker_card_is_warning_when_stale(db: Session) -> None:
    reply_worker_service_module._stats.last_run = datetime.now(timezone.utc) - timedelta(
        seconds=WORKER_STALE_WARNING_SECONDS + 5
    )

    status = _make_service(db).get_status()

    assert _card(status, "Reply Worker").status == STATUS_WARNING


def test_worker_card_is_offline_when_severely_stale(db: Session) -> None:
    reply_worker_service_module._stats.last_run = datetime.now(timezone.utc) - timedelta(
        seconds=WORKER_STALE_OFFLINE_SECONDS + 5
    )

    status = _make_service(db).get_status()

    assert _card(status, "Reply Worker").status == STATUS_OFFLINE


def test_claude_card_is_offline_when_not_configured(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.monitoring_service.settings.ANTHROPIC_API_KEY", "")

    status = _make_service(db).get_status()

    assert _card(status, "Claude API").status == STATUS_OFFLINE


def test_claude_card_is_warning_on_a_recent_error(db: Session) -> None:
    claude_service_module._claude_telemetry = ClaudeTelemetry(
        last_error="boom", last_error_at=datetime.now(timezone.utc)
    )

    status = _make_service(db).get_status()

    assert _card(status, "Claude API").status == STATUS_WARNING


def test_claude_card_is_healthy_with_no_errors(db: Session) -> None:
    claude_service_module._claude_telemetry = ClaudeTelemetry(
        last_request_at=datetime.now(timezone.utc), last_latency_ms=200.0
    )

    status = _make_service(db).get_status()

    assert _card(status, "Claude API").status == STATUS_HEALTHY


def test_twitter_card_is_warning_on_low_rate_limit(db: Session) -> None:
    twitter_service_module._rate_limit_snapshot = RateLimitSnapshot(remaining=5, limit=300)

    status = _make_service(db).get_status()

    assert _card(status, "Twitter API").status == STATUS_WARNING


def test_twitter_card_is_offline_when_rate_limit_exhausted(db: Session) -> None:
    twitter_service_module._rate_limit_snapshot = RateLimitSnapshot(remaining=0, limit=300)

    status = _make_service(db).get_status()

    assert _card(status, "Twitter API").status == STATUS_OFFLINE


def test_oauth_card_is_offline_when_no_token_stored(db: Session) -> None:
    status = _make_service(db, token_manager=_FakeTokenManager(raise_auth_required=True)).get_status()

    assert _card(status, "OAuth").status == STATUS_OFFLINE


def test_oauth_card_is_warning_when_expiring_soon(db: Session) -> None:
    token_manager = _FakeTokenManager(expires_at=datetime.now(timezone.utc) + timedelta(minutes=10))

    status = _make_service(db, token_manager=token_manager).get_status()

    assert _card(status, "OAuth").status == STATUS_WARNING


def test_oauth_card_is_healthy_when_valid(db: Session) -> None:
    token_manager = _FakeTokenManager(expires_at=datetime.now(timezone.utc) + timedelta(hours=2))

    status = _make_service(db, token_manager=token_manager).get_status()

    assert _card(status, "OAuth").status == STATUS_HEALTHY


def test_queue_card_is_warning_at_backlog_threshold(db: Session) -> None:
    queue_service = QueueService(db)
    for i in range(QUEUE_BACKLOG_WARNING):
        queue_service.enqueue(QueueType.OUTGOING, tweet_id=str(i))

    status = _make_service(db).get_status()

    assert _card(status, "Queue Engine").status == STATUS_WARNING


def test_queue_card_is_offline_at_severe_backlog_threshold(db: Session) -> None:
    queue_service = QueueService(db)
    for i in range(QUEUE_BACKLOG_OFFLINE):
        queue_service.enqueue(QueueType.OUTGOING, tweet_id=str(i))

    status = _make_service(db).get_status()

    assert _card(status, "Queue Engine").status == STATUS_OFFLINE


def test_overall_status_is_the_worst_of_all_cards(db: Session) -> None:
    status = _make_service(db, scheduler=_FakeScheduler(running=False)).get_status()

    assert status.overall == STATUS_OFFLINE


def test_get_overall_health_matches_get_status_overall(db: Session) -> None:
    service = _make_service(db)

    assert service.get_overall_health() == service.get_status().overall


# --- Part 2: worker monitor --------------------------------------------------------------------


def test_worker_monitor_reports_live_stats_and_current_job(db: Session) -> None:
    reply_worker_service_module._stats.running = True
    reply_worker_service_module._stats.current_job = "posting reply to tweet 123"
    reply_worker_service_module._stats.processed = 5
    reply_worker_service_module._stats.failed = 1
    reply_worker_service_module._stats.retries = 2

    status = _make_service(db).get_status()

    assert status.worker.running is True
    assert status.worker.current_job == "posting reply to tweet 123"
    assert status.worker.jobs_processed == 5
    assert status.worker.jobs_failed == 1
    assert status.worker.retries == 2


def test_worker_monitor_averages_recent_post_durations(db: Session) -> None:
    db.add(WorkerEvent(action="post", result="success", mode="live", duration_ms=100.0))
    db.add(WorkerEvent(action="post", result="failed", mode="live", duration_ms=300.0))
    db.commit()

    status = _make_service(db).get_status()

    assert status.worker.average_processing_time_ms == pytest.approx(200.0)


def test_worker_monitor_finds_last_successful_and_failed_reply(db: Session) -> None:
    db.add(WorkerEvent(action="post", result="success", mode="live", tweet_id="1"))
    db.add(WorkerEvent(action="post", result="failed", mode="live", tweet_id="2"))
    db.commit()

    status = _make_service(db).get_status()

    assert status.worker.last_successful_reply.tweet_id == "1"
    assert status.worker.last_failed_reply.tweet_id == "2"


def test_worker_monitor_current_queue_size_counts_only_active_outgoing_items(db: Session) -> None:
    queue_service = QueueService(db)
    queue_service.enqueue(QueueType.OUTGOING, tweet_id="1")
    queue_service.enqueue(QueueType.INCOMING, tweet_id="2")  # different lane, not counted
    completed = queue_service.enqueue(QueueType.OUTGOING, tweet_id="3")
    queue_service.dequeue(QueueType.OUTGOING, limit=10)
    queue_service.complete(completed.id)

    status = _make_service(db).get_status()

    assert status.worker.current_queue_size == 1


# --- Part 3: API health ------------------------------------------------------------------------


def test_claude_api_health_reflects_telemetry(db: Session) -> None:
    now = datetime.now(timezone.utc)
    claude_service_module._claude_telemetry = ClaudeTelemetry(
        last_request_at=now, last_latency_ms=450.0, last_error="oops", last_error_at=now
    )

    status = _make_service(db).get_status()

    assert status.claude.latency_ms == 450.0
    assert status.claude.last_request_at == now
    assert status.claude.last_error == "oops"


def test_twitter_api_health_reflects_rate_limit_and_telemetry(db: Session) -> None:
    reset_at = datetime.now(timezone.utc) + timedelta(minutes=30)
    twitter_service_module._rate_limit_snapshot = RateLimitSnapshot(remaining=42, limit=300, reset_at=reset_at)
    twitter_service_module._twitter_telemetry = TwitterTelemetry(last_call_at=datetime.now(timezone.utc))

    status = _make_service(db).get_status()

    assert status.twitter.rate_limit_remaining == 42
    assert status.twitter.rate_limit_reset == reset_at
    assert status.twitter.last_api_call_at is not None


def test_twitter_api_health_authenticated_reflects_oauth_state(db: Session) -> None:
    connected = _make_service(db, token_manager=_FakeTokenManager()).get_status()
    disconnected = _make_service(db, token_manager=_FakeTokenManager(raise_auth_required=True)).get_status()

    assert connected.twitter.authenticated is True
    assert disconnected.twitter.authenticated is False


# --- Part 4: queue health ----------------------------------------------------------------------


def test_queue_health_dead_letter_queue_matches_failed_count(db: Session) -> None:
    queue_service = QueueService(db)
    item = queue_service.enqueue(QueueType.OUTGOING, tweet_id="1", max_attempts=1)
    queue_service.dequeue(QueueType.OUTGOING, limit=10)
    queue_service.fail(item.id, "boom")

    status = _make_service(db).get_status()

    assert status.queue.failed == 1
    assert status.queue.dead_letter_queue == 1


def test_queue_health_retry_queue_counts_pending_items_with_attempts(db: Session) -> None:
    queue_service = QueueService(db)
    item = queue_service.enqueue(QueueType.OUTGOING, tweet_id="1", max_attempts=3)
    queue_service.dequeue(QueueType.OUTGOING, limit=10)
    queue_service.fail(item.id, "transient error")  # attempts=1, still under max -> back to PENDING

    status = _make_service(db).get_status()

    assert status.queue.retry_queue == 1


def test_queue_health_oldest_pending_item_reports_the_earliest_created_at(db: Session) -> None:
    queue_service = QueueService(db)
    older = queue_service.enqueue(QueueType.OUTGOING, tweet_id="1")
    queue_service.enqueue(QueueType.OUTGOING, tweet_id="2")

    status = _make_service(db).get_status()

    assert status.queue.oldest_pending_item_at is not None
    assert abs((status.queue.oldest_pending_item_at - older.created_at.replace(tzinfo=timezone.utc)).total_seconds()) < 2


def test_queue_health_average_wait_time_averages_created_to_completed(db: Session) -> None:
    now = datetime.now(timezone.utc)
    item = ReplyQueueItem(
        queue_type=QueueType.OUTGOING, tweet_id="1", status=QueueStatus.COMPLETED, scheduled_at=now, completed_at=now
    )
    db.add(item)
    db.commit()
    item.created_at = now - timedelta(seconds=15)
    db.commit()

    status = _make_service(db).get_status()

    assert status.queue.average_queue_wait_seconds == pytest.approx(15.0, abs=1.0)


# --- Part 5: system health ---------------------------------------------------------------------


def test_system_health_reports_process_and_environment_identity(db: Session) -> None:
    import os
    import platform

    status = _make_service(db).get_status()

    assert status.system.process_id == os.getpid()
    assert status.system.python_version == platform.python_version()
    assert status.system.environment
    assert status.system.version
    assert status.system.uptime_seconds >= 0
    assert status.system.memory_usage_mb > 0


# --- Part 6: alerts ------------------------------------------------------------------------------


def test_alerts_include_scheduler_stopped(db: Session) -> None:
    alerts = _make_service(db, scheduler=_FakeScheduler(running=False)).list_alerts()

    assert any("Scheduler stopped" in a.message for a in alerts)
    assert all(a.severity == "critical" for a in alerts if "Scheduler stopped" in a.message)


def test_alerts_include_queue_backlog(db: Session) -> None:
    queue_service = QueueService(db)
    for i in range(QUEUE_BACKLOG_WARNING):
        queue_service.enqueue(QueueType.OUTGOING, tweet_id=str(i))

    alerts = _make_service(db).list_alerts()

    assert any("Queue backlog" in a.message for a in alerts)


def test_alerts_include_rate_limit_almost_exhausted(db: Session) -> None:
    twitter_service_module._rate_limit_snapshot = RateLimitSnapshot(remaining=3, limit=300)

    alerts = _make_service(db).list_alerts()

    assert any("rate limit almost exhausted" in a.message.lower() for a in alerts)


def test_alerts_include_oauth_expired(db: Session) -> None:
    alerts = _make_service(db, token_manager=_FakeTokenManager(raise_auth_required=True)).list_alerts()

    assert any("OAuth expired" in a.message for a in alerts)


def test_alerts_empty_when_everything_healthy(db: Session) -> None:
    reply_worker_service_module._stats.last_run = datetime.now(timezone.utc)
    claude_service_module._claude_telemetry = ClaudeTelemetry(last_request_at=datetime.now(timezone.utc))

    alerts = _make_service(db).list_alerts()

    assert alerts == []


def test_every_alert_has_severity_time_message_and_resolution_hint(db: Session) -> None:
    alerts = _make_service(db, scheduler=_FakeScheduler(running=False)).list_alerts()

    assert len(alerts) > 0
    for alert in alerts:
        assert alert.severity in ("critical", "warning", "info")
        assert alert.time is not None
        assert alert.message
        assert alert.resolution_hint


# --- Part 7: live logs -------------------------------------------------------------------------


def test_list_logs_filters_by_level() -> None:
    error_logs = MonitoringService.list_logs(level="ERROR", limit=500)

    assert all(entry.level == "ERROR" for entry in error_logs)


def test_list_logs_filters_by_category() -> None:
    worker_logs = MonitoringService.list_logs(category="WORKER", limit=500)

    assert all(entry.category == "WORKER" for entry in worker_logs)


def test_list_logs_respects_limit() -> None:
    logs = MonitoringService.list_logs(limit=3)

    assert len(logs) <= 3


def test_list_logs_is_newest_first() -> None:
    from app.services.dashboard_service import DashboardService as DS

    raw_lines = DS.list_recent_logs(max_lines=500)
    if len(raw_lines) < 2:
        pytest.skip("not enough log history to assert ordering")

    logs = MonitoringService.list_logs(limit=500)
    assert logs[0].message == raw_lines[-1]
