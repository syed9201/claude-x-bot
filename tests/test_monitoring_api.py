"""Tests for the monitoring API: GET /monitoring/status, /monitoring/alerts, /monitoring/logs."""

from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.database import Base, get_db
from app.main import app
from app.models.reply_queue import QueueType
from app.services.queue_service import QueueService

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


def test_get_status_returns_every_required_field() -> None:
    response = client.get("/monitoring/status")
    body = response.json()

    assert response.status_code == 200
    for key in (
        "overall",
        "timestamp",
        "database",
        "worker",
        "scheduler",
        "twitter",
        "claude",
        "oauth",
        "queue",
        "memory",
        "cpu",
        "disk",
        "version",
        "uptime_seconds",
    ):
        assert key in body, f"missing top-level field: {key}"

    assert body["overall"] in ("healthy", "warning", "offline")
    for card_key in ("database", "worker", "scheduler", "twitter", "claude", "oauth", "queue"):
        card = body[card_key]
        assert set(card.keys()) == {"name", "status", "message", "last_checked", "response_time_ms"}
        assert card["status"] in ("healthy", "warning", "offline")

    assert "usage_mb" in body["memory"]
    assert "usage_percent" in body["cpu"]
    assert "database_size_bytes" in body["disk"]
    assert "log_directory_size_bytes" in body["disk"]


def test_get_status_includes_detailed_sections() -> None:
    response = client.get("/monitoring/status")
    body = response.json()

    assert response.status_code == 200
    assert set(body["worker_monitor"].keys()) == {
        "running",
        "current_job",
        "jobs_processed",
        "jobs_failed",
        "retries",
        "average_processing_time_ms",
        "last_successful_reply",
        "last_failed_reply",
        "current_queue_size",
    }
    assert set(body["claude_api"].keys()) == {"authenticated", "latency_ms", "last_request_at", "last_error"}
    assert set(body["twitter_api"].keys()) == {
        "authenticated",
        "rate_limit_remaining",
        "rate_limit_reset",
        "last_api_call_at",
        "last_error",
    }
    assert set(body["queue_health"].keys()) == {
        "pending",
        "processing",
        "completed",
        "failed",
        "dead_letter_queue",
        "retry_queue",
        "oldest_pending_item_at",
        "average_queue_wait_seconds",
    }
    assert set(body["system"].keys()) == {
        "uptime_seconds",
        "process_id",
        "version",
        "environment",
        "database_size_bytes",
        "log_directory_size_bytes",
        "memory_usage_mb",
        "cpu_usage_percent",
        "python_version",
        "operating_system",
    }


def test_get_alerts_returns_a_list() -> None:
    response = client.get("/monitoring/alerts")
    body = response.json()

    assert response.status_code == 200
    assert "alerts" in body
    assert isinstance(body["alerts"], list)
    for alert in body["alerts"]:
        assert set(alert.keys()) == {"severity", "time", "message", "resolution_hint"}


def test_get_alerts_flags_queue_backlog() -> None:
    session = TestSessionLocal()
    queue_service = QueueService(session)
    for i in range(30):
        queue_service.enqueue(QueueType.OUTGOING, tweet_id=str(i))
    session.close()

    response = client.get("/monitoring/alerts")
    body = response.json()

    assert response.status_code == 200
    assert any("Queue backlog" in a["message"] for a in body["alerts"])


def test_get_logs_returns_a_list() -> None:
    response = client.get("/monitoring/logs")
    body = response.json()

    assert response.status_code == 200
    assert "logs" in body
    assert isinstance(body["logs"], list)
    assert len(body["logs"]) <= 500
    for entry in body["logs"]:
        assert set(entry.keys()) == {"level", "category", "message"}


def test_get_logs_filters_by_level() -> None:
    response = client.get("/monitoring/logs", params={"level": "ERROR"})
    body = response.json()

    assert response.status_code == 200
    assert all(entry["level"] == "ERROR" for entry in body["logs"])


def test_get_logs_filters_by_category() -> None:
    response = client.get("/monitoring/logs", params={"category": "TWITTER"})
    body = response.json()

    assert response.status_code == 200
    assert all(entry["category"] == "TWITTER" for entry in body["logs"])


def test_get_logs_respects_limit() -> None:
    response = client.get("/monitoring/logs", params={"limit": 5})
    body = response.json()

    assert response.status_code == 200
    assert len(body["logs"]) <= 5


def test_get_logs_rejects_limit_over_max() -> None:
    response = client.get("/monitoring/logs", params={"limit": 501})

    assert response.status_code == 422
