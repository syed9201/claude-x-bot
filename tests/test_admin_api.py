"""Tests for the GET /admin/* backend API endpoints."""

from collections.abc import Generator
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.database import Base, get_db
from app.main import app
from app.models.oauth_token import OAuthToken
from app.models.reply_draft import ReplyDraft, ReplyDraftStatus
from app.scheduler.scheduler import get_scheduler
from app.services.token_manager import AuthenticationRequiredException, get_token_manager

engine = create_engine(
    "sqlite:///:memory:",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestSessionLocal = sessionmaker(bind=engine)

client = TestClient(app)


def _override_get_db() -> Generator[Session, None, None]:
    db = TestSessionLocal()
    try:
        yield db
    finally:
        db.close()


class _FakeJob:
    def __init__(self, job_id: str) -> None:
        self.id = job_id
        self.next_run_time = datetime.now(timezone.utc)


class _FakeScheduler:
    running = True

    def get_jobs(self) -> list[_FakeJob]:
        return [_FakeJob("process_reply_queues"), _FakeJob("poll_monitored_tweets")]


class _FakeTokenManager:
    def get_token_status(self) -> object:
        class _Token:
            refresh_token = "refresh-token"

        return _Token()


class _FailingFakeTokenManager:
    def get_token_status(self) -> object:
        raise AuthenticationRequiredException("no stored token")


@pytest.fixture(autouse=True)
def _isolated_db() -> Generator[None, None, None]:
    Base.metadata.create_all(bind=engine)
    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_scheduler] = lambda: _FakeScheduler()
    app.dependency_overrides[get_token_manager] = lambda: _FakeTokenManager()
    yield
    app.dependency_overrides.pop(get_db, None)
    app.dependency_overrides.pop(get_scheduler, None)
    app.dependency_overrides.pop(get_token_manager, None)
    Base.metadata.drop_all(bind=engine)


def _add_draft(*, status: ReplyDraftStatus = ReplyDraftStatus.PENDING, tweet_id: str | None = "123") -> int:
    session = TestSessionLocal()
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
    session.add(draft)
    session.commit()
    session.refresh(draft)
    draft_id = draft.id
    session.close()
    return draft_id


def test_get_admin_dashboard_returns_the_expected_shape() -> None:
    session = TestSessionLocal()
    session.add(
        OAuthToken(
            provider="x",
            access_token="access",
            refresh_token="refresh",
            token_type="bearer",
            scope="tweet.read",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        )
    )
    session.commit()
    session.close()
    _add_draft(status=ReplyDraftStatus.PENDING)
    _add_draft(status=ReplyDraftStatus.APPROVED)
    _add_draft(status=ReplyDraftStatus.REJECTED)
    _add_draft(status=ReplyDraftStatus.POSTED)

    response = client.get("/admin/dashboard")
    body = response.json()

    assert response.status_code == 200
    assert body["twitter_connected"] is True
    assert body["scheduler_running"] is True
    assert body["queue"] == {"pending": 0, "processing": 0, "completed": 0, "failed": 0}
    assert body["reply_stats"] == {"drafts": 1, "approved": 1, "rejected": 1, "posted": 1}
    assert set(body.keys()) == {
        "twitter_connected",
        "claude_connected",
        "scheduler_running",
        "queue",
        "reply_stats",
    }


def test_get_admin_dashboard_reports_twitter_disconnected_with_no_stored_token() -> None:
    # Dashboard twitter_connected reflects stored-token presence (DashboardService), not a
    # live health check — no OAuthToken row means disconnected regardless of TokenManager.
    response = client.get("/admin/dashboard")

    assert response.status_code == 200
    assert response.json()["twitter_connected"] is False


def test_get_admin_system_returns_app_database_scheduler_and_queue() -> None:
    response = client.get("/admin/system")
    body = response.json()

    assert response.status_code == 200
    assert body["app_name"]
    assert body["app_version"]
    assert body["environment"]
    assert body["database"] == {"connected": True, "dialect": "sqlite"}
    assert body["scheduler"]["running"] is True
    assert {job["id"] for job in body["scheduler"]["jobs"]} == {"process_reply_queues", "poll_monitored_tweets"}
    assert body["queue"] == {"pending": 0, "processing": 0, "completed": 0, "failed": 0}


def test_get_admin_health_reports_healthy_when_all_dependencies_are_up() -> None:
    response = client.get("/admin/health")
    body = response.json()

    assert response.status_code == 200
    assert body["database"] is True
    assert body["twitter"] is True
    assert body["healthy"] == (body["twitter"] and body["claude"] and body["database"])


def test_get_admin_health_reports_unhealthy_when_twitter_auth_fails() -> None:
    app.dependency_overrides[get_token_manager] = lambda: _FailingFakeTokenManager()

    response = client.get("/admin/health")
    body = response.json()

    assert response.status_code == 200
    assert body["twitter"] is False
    assert body["healthy"] is False


def test_get_admin_activity_returns_latest_oauth_replies_queue_and_scheduler(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Isolate from the real logs/app.log — otherwise ERROR lines from unrelated activity
    # (this process, other tests, a manually-run dev server) would leak into `errors`.
    monkeypatch.setattr("app.services.dashboard_service.LOG_FILE_PATH", tmp_path / "app.log")

    session = TestSessionLocal()
    session.add(
        OAuthToken(
            provider="x",
            access_token="access",
            refresh_token="refresh",
            token_type="bearer",
            scope="tweet.read",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        )
    )
    session.commit()
    session.close()
    _add_draft(status=ReplyDraftStatus.PENDING, tweet_id="1")

    response = client.get("/admin/activity")
    body = response.json()

    assert response.status_code == 200
    assert len(body["oauth"]) == 1
    assert body["oauth"][0]["provider"] == "x"
    assert body["oauth"][0]["connected"] is True
    assert len(body["replies"]) == 1
    assert body["replies"][0]["tweet_id"] == "1"
    assert {job["id"] for job in body["scheduler"]} == {"process_reply_queues", "poll_monitored_tweets"}
    assert body["errors"] == []


def test_get_admin_activity_respects_limit_query_param() -> None:
    for i in range(5):
        _add_draft(status=ReplyDraftStatus.PENDING, tweet_id=str(i))

    response = client.get("/admin/activity", params={"limit": 2})
    body = response.json()

    assert response.status_code == 200
    assert len(body["replies"]) == 2


def test_get_admin_activity_rejects_out_of_range_limit() -> None:
    response = client.get("/admin/activity", params={"limit": 0})

    assert response.status_code == 422
