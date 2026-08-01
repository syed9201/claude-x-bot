"""Tests for the top-level FastAPI routes."""

from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app

client = TestClient(app)


def test_root_returns_running_status() -> None:
    response = client.get("/")

    assert response.status_code == 200
    assert response.json() == {"status": "running", "project": "Claude X Bot"}


def test_health_returns_healthy_status() -> None:
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "healthy"}


def test_config_returns_app_name_and_debug() -> None:
    response = client.get("/config")

    assert response.status_code == 200
    assert response.json() == {"app_name": settings.APP_NAME, "debug": settings.DEBUG}
