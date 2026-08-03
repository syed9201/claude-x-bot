"""Unit tests for AdminService: dashboard, system, health, and activity aggregation."""

from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.db.database import Base
from app.models.oauth_token import OAuthToken
from app.models.reply_draft import ReplyDraft, ReplyDraftStatus
from app.models.reply_queue import QueueType
from app.services.admin_service import AdminService
from app.services.dashboard_service import DashboardService
from app.services.queue_service import QueueService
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


class _FakeJob:
    def __init__(self, job_id: str, next_run_time: datetime | None = None) -> None:
        self.id = job_id
        self.next_run_time = next_run_time


class _FakeScheduler:
    def __init__(self, *, running: bool = True, jobs: list[_FakeJob] | None = None) -> None:
        self.running = running
        self._jobs = jobs or []

    def get_jobs(self) -> list[_FakeJob]:
        return self._jobs


class _FakeTokenManager:
    def __init__(self, *, connected: bool = True, raise_auth_required: bool = False) -> None:
        self._connected = connected
        self._raise = raise_auth_required

    def get_token_status(self) -> SimpleNamespace:
        if self._raise:
            raise AuthenticationRequiredException("no stored token")
        return SimpleNamespace(refresh_token="refresh-token" if self._connected else "")


def _make_service(
    db: Session, *, token_manager: object | None = None, scheduler: object | None = None
) -> AdminService:
    return AdminService(
        db=db,
        dashboard_service=DashboardService(db=db),
        queue_service=QueueService(db),
        token_manager=token_manager or _FakeTokenManager(),
        scheduler=scheduler or _FakeScheduler(),
    )


def _make_draft(db: Session, *, status: ReplyDraftStatus, tweet_id: str | None = "123") -> ReplyDraft:
    draft = ReplyDraft(
        tweet_id=tweet_id,
        prompt="system\n\nuser",
        reply="Nice signing!",
        model="claude-sonnet-5",
        tokens_input=10,
        tokens_output=20,
        cost_estimate=0.001,
        status=status,
    )
    db.add(draft)
    db.commit()
    db.refresh(draft)
    return draft


# --- get_dashboard -----------------------------------------------------------------------


def test_get_dashboard_aggregates_connections_queue_and_reply_stats(db: Session) -> None:
    db.add(
        OAuthToken(
            provider="x",
            access_token="access",
            refresh_token="refresh",
            token_type="bearer",
            scope="tweet.read",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        )
    )
    _make_draft(db, status=ReplyDraftStatus.PENDING)
    _make_draft(db, status=ReplyDraftStatus.PENDING)
    _make_draft(db, status=ReplyDraftStatus.APPROVED)
    _make_draft(db, status=ReplyDraftStatus.REJECTED)
    _make_draft(db, status=ReplyDraftStatus.POSTED)
    db.commit()

    queue_service = QueueService(db)
    queue_service.enqueue(QueueType.INCOMING, tweet_id="1")
    completed = queue_service.enqueue(QueueType.OUTGOING, tweet_id="2")
    queue_service.dequeue(QueueType.OUTGOING, limit=10)
    queue_service.complete(completed.id)

    service = _make_service(db, scheduler=_FakeScheduler(running=True))

    dashboard = service.get_dashboard()

    assert dashboard.twitter_connected is True
    assert dashboard.claude_connected == bool(settings.ANTHROPIC_API_KEY)
    assert dashboard.scheduler_running is True
    assert dashboard.queue == {"pending": 1, "processing": 0, "completed": 1, "failed": 0}
    assert dashboard.reply_stats.drafts == 2
    assert dashboard.reply_stats.approved == 1
    assert dashboard.reply_stats.rejected == 1
    assert dashboard.reply_stats.posted == 1


def test_get_dashboard_reports_twitter_disconnected_with_no_token(db: Session) -> None:
    service = _make_service(db)

    dashboard = service.get_dashboard()

    assert dashboard.twitter_connected is False


# --- get_system ----------------------------------------------------------------------------


def test_get_system_reports_app_identity_database_scheduler_and_queue(db: Session) -> None:
    job = _FakeJob("process_reply_queues", next_run_time=datetime.now(timezone.utc))
    service = _make_service(db, scheduler=_FakeScheduler(running=True, jobs=[job]))

    system = service.get_system()

    assert system.app_name == settings.APP_NAME
    assert system.app_version == settings.APP_VERSION
    assert system.environment == settings.ENVIRONMENT
    assert system.database.connected is True
    assert system.database.dialect == "sqlite"
    assert system.scheduler.running is True
    assert [j.id for j in system.scheduler.jobs] == ["process_reply_queues"]
    assert system.queue == {"pending": 0, "processing": 0, "completed": 0, "failed": 0}


# --- get_health ------------------------------------------------------------------------------


def test_get_health_is_healthy_when_all_dependencies_are_up(db: Session) -> None:
    service = _make_service(db, token_manager=_FakeTokenManager(connected=True))

    health = service.get_health()

    assert health.database is True
    assert health.twitter is True
    assert health.claude == bool(settings.ANTHROPIC_API_KEY)
    assert health.healthy == (health.twitter and health.claude and health.database)


def test_get_health_is_unhealthy_when_twitter_auth_is_unavailable(db: Session) -> None:
    service = _make_service(db, token_manager=_FakeTokenManager(raise_auth_required=True))

    health = service.get_health()

    assert health.twitter is False
    assert health.healthy is False


def test_get_health_is_unhealthy_when_twitter_token_has_no_refresh_token(db: Session) -> None:
    service = _make_service(db, token_manager=_FakeTokenManager(connected=False))

    health = service.get_health()

    assert health.twitter is False
    assert health.healthy is False


# --- get_activity --------------------------------------------------------------------------


def test_get_activity_returns_latest_oauth_replies_and_queue(db: Session) -> None:
    db.add(
        OAuthToken(
            provider="x",
            access_token="access",
            refresh_token="refresh",
            token_type="bearer",
            scope="tweet.read",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        )
    )
    draft = _make_draft(db, status=ReplyDraftStatus.PENDING, tweet_id="42")
    db.commit()

    queue_service = QueueService(db)
    queue_service.enqueue(QueueType.APPROVAL, tweet_id="42", reply_id=draft.id)

    job = _FakeJob("poll_monitored_tweets", next_run_time=datetime.now(timezone.utc))
    service = _make_service(db, scheduler=_FakeScheduler(jobs=[job]))

    activity = service.get_activity(limit=5)

    assert len(activity.oauth) == 1
    assert activity.oauth[0].provider == "x"
    assert activity.oauth[0].connected is True

    assert len(activity.replies) == 1
    assert activity.replies[0].id == draft.id
    assert activity.replies[0].status == "pending"

    assert len(activity.queue) == 1
    assert activity.queue[0].queue_type == "approval"
    assert activity.queue[0].status == "pending"

    assert [j.id for j in activity.scheduler] == ["poll_monitored_tweets"]


def test_get_activity_respects_limit(db: Session) -> None:
    for i in range(5):
        _make_draft(db, status=ReplyDraftStatus.PENDING, tweet_id=str(i))

    service = _make_service(db)

    activity = service.get_activity(limit=2)

    assert len(activity.replies) == 2


def test_get_activity_filters_error_lines_from_the_log(db: Session, tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    log_file = tmp_path / "app.log"
    log_file.write_text(
        "2026-08-03 12:00:00 | INFO     | app.x:y:1 - all good\n"
        "2026-08-03 12:00:01 | ERROR    | app.x:y:2 - something broke\n"
        "2026-08-03 12:00:02 | WARNING  | app.x:y:3 - hmm\n"
        "2026-08-03 12:00:03 | CRITICAL | app.x:y:4 - on fire\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("app.services.dashboard_service.LOG_FILE_PATH", log_file)

    service = _make_service(db)

    activity = service.get_activity()

    assert len(activity.errors) == 2
    assert "something broke" in activity.errors[0].message
    assert "on fire" in activity.errors[1].message
