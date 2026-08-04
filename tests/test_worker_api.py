"""Tests for the reply worker status and control-panel endpoints (/worker/*)."""

from collections.abc import Generator
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.database import Base, get_db
from app.main import app
from app.models.reply_queue import QueueType
from app.services import reply_worker_service
from app.services.queue_service import QueueService
from app.services.reply_worker_service import ReplyWorkerStats
from app.services.worker_activity_service import WorkerActivityService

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


@pytest.fixture(autouse=True)
def _isolated_db() -> Generator[None, None, None]:
    Base.metadata.create_all(bind=engine)
    app.dependency_overrides[get_db] = _override_get_db
    yield
    app.dependency_overrides.pop(get_db, None)
    Base.metadata.drop_all(bind=engine)


@pytest.fixture(autouse=True)
def _isolated_stats(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reset the process-wide worker stats singleton so tests can't leak state into each other."""
    monkeypatch.setattr(reply_worker_service, "_stats", ReplyWorkerStats())


def test_worker_status_reports_defaults_before_any_run() -> None:
    response = client.get("/worker/status")
    body = response.json()

    assert response.status_code == 200
    assert body == {"running": False, "last_run": None, "processed": 0, "failed": 0, "retries": 0}


def test_worker_status_reports_updated_stats() -> None:
    now = datetime(2026, 8, 3, 12, 0, 0, tzinfo=timezone.utc)
    reply_worker_service._stats.running = True
    reply_worker_service._stats.last_run = now
    reply_worker_service._stats.processed = 18
    reply_worker_service._stats.failed = 1
    reply_worker_service._stats.retries = 2

    response = client.get("/worker/status")
    body = response.json()

    assert response.status_code == 200
    assert body["running"] is True
    assert body["last_run"] == "2026-08-03T12:00:00Z"
    assert body["processed"] == 18
    assert body["failed"] == 1
    assert body["retries"] == 2


def test_worker_status_response_matches_documented_shape() -> None:
    response = client.get("/worker/status")

    assert set(response.json().keys()) == {"running", "last_run", "processed", "failed", "retries"}


# --- GET /worker/config -----------------------------------------------------------------------


def test_get_config_seeds_and_returns_the_safe_default() -> None:
    response = client.get("/worker/config")
    body = response.json()

    assert response.status_code == 200
    assert body["dry_run"] is True
    assert body["paused"] is False
    assert body["updated_by"] is None


def test_get_config_is_stable_across_repeated_calls() -> None:
    first = client.get("/worker/config").json()
    second = client.get("/worker/config").json()

    assert first["updated_at"] == second["updated_at"]


# --- POST /worker/config -----------------------------------------------------------------------


def test_update_config_toggles_dry_run_and_records_who_changed_it() -> None:
    response = client.post("/worker/config", json={"dry_run": False, "changed_by": "alice"})
    body = response.json()

    assert response.status_code == 200
    assert body["dry_run"] is False
    assert body["updated_by"] == "alice"


def test_update_config_defaults_actor_when_not_provided() -> None:
    response = client.post("/worker/config", json={"dry_run": False})
    body = response.json()

    assert response.status_code == 200
    assert body["updated_by"] == "api"


def test_update_config_logs_a_mode_change_activity_event_only_when_it_actually_changes() -> None:
    client.post("/worker/config", json={"dry_run": True, "changed_by": "alice"})  # no-op, already default
    client.post("/worker/config", json={"dry_run": False, "changed_by": "bob"})  # real change

    session = TestSessionLocal()
    events = WorkerActivityService(session).list_recent()
    session.close()

    mode_changes = [e for e in events if e.action == "mode_change"]
    assert len(mode_changes) == 1
    assert mode_changes[0].actor == "bob"


# --- POST /worker/stop and /worker/start ------------------------------------------------------


def test_stop_worker_pauses_and_records_who_stopped_it() -> None:
    response = client.post("/worker/stop", json={"actor": "alice"})
    body = response.json()

    assert response.status_code == 200
    assert body["paused"] is True
    assert body["paused_by"] == "alice"
    assert body["paused_at"] is not None


def test_stop_worker_defaults_actor_when_no_body_sent() -> None:
    response = client.post("/worker/stop")
    body = response.json()

    assert response.status_code == 200
    assert body["paused"] is True
    assert body["paused_by"] == "api"


def test_start_worker_resumes_after_a_stop() -> None:
    client.post("/worker/stop", json={"actor": "alice"})

    response = client.post("/worker/start", json={"actor": "bob"})
    body = response.json()

    assert response.status_code == 200
    assert body["paused"] is False


def test_stop_then_start_logs_both_activity_events() -> None:
    client.post("/worker/stop", json={"actor": "alice"})
    client.post("/worker/start", json={"actor": "bob"})

    session = TestSessionLocal()
    events = WorkerActivityService(session).list_recent()
    session.close()

    actions = [e.action for e in events]
    assert "stop" in actions
    assert "start" in actions


# --- POST /worker/retry-failed -----------------------------------------------------------------


def _seed_failed_outgoing_item(*, max_attempts: int = 1) -> int:
    session = TestSessionLocal()
    queue_service = QueueService(session)
    item = queue_service.enqueue(QueueType.OUTGOING, tweet_id="1", max_attempts=max_attempts)
    queue_service.dequeue(QueueType.OUTGOING, limit=10)
    failed = queue_service.fail(item.id, "boom")
    item_id = failed.id
    session.close()
    return item_id


def test_retry_failed_resets_failed_items_to_pending_and_preserves_attempts() -> None:
    _seed_failed_outgoing_item(max_attempts=1)

    response = client.post("/worker/retry-failed", json={"actor": "alice"})
    body = response.json()

    assert response.status_code == 200
    assert body["retried"] == 1

    session = TestSessionLocal()
    item = QueueService(session).list_items(queue_type=QueueType.OUTGOING)[0]
    session.close()
    assert item.status.value == "pending"
    assert item.attempts == 1  # preserved, unlike the single-item retry() which resets to 0


def test_retry_failed_returns_zero_when_nothing_failed() -> None:
    response = client.post("/worker/retry-failed")
    body = response.json()

    assert response.status_code == 200
    assert body["retried"] == 0


def test_retry_failed_logs_who_initiated_it() -> None:
    _seed_failed_outgoing_item()

    client.post("/worker/retry-failed", json={"actor": "alice"})

    session = TestSessionLocal()
    events = WorkerActivityService(session).list_recent()
    session.close()

    retry_events = [e for e in events if e.action == "retry_failed"]
    assert len(retry_events) == 1
    assert retry_events[0].actor == "alice"
