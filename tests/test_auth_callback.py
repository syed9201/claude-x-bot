"""Tests for the GET /auth/login and GET /auth/callback endpoints."""

from collections.abc import Generator
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import app.api.auth as auth_module
from app.db.database import Base, get_db
from app.main import app
from app.services.oauth_flow import OAuthCallbackError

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


def test_login_redirects_to_x_authorize_url() -> None:
    response = client.get("/auth/login", follow_redirects=False)

    assert response.status_code in (302, 307)
    assert response.headers["location"].startswith("https://x.com/i/oauth2/authorize")


def test_callback_persists_token_and_returns_status(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_token = SimpleNamespace(provider="x", user_id="42")

    def _fake_exchange(*, code: str, state: str, db: Session) -> SimpleNamespace:
        assert code == "auth-code"
        assert state == "some-state"
        return fake_token

    monkeypatch.setattr(auth_module, "exchange_code_for_token", _fake_exchange)

    response = client.get("/auth/callback", params={"code": "auth-code", "state": "some-state"})

    assert response.status_code == 200
    assert response.json() == {"status": "authenticated", "provider": "x", "user_id": "42"}


def test_callback_returns_400_when_x_reports_an_error() -> None:
    response = client.get("/auth/callback", params={"error": "access_denied"})

    assert response.status_code == 400


def test_callback_returns_400_when_code_or_state_missing() -> None:
    response = client.get("/auth/callback", params={"state": "some-state"})

    assert response.status_code == 400


def test_callback_returns_400_when_exchange_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fake_exchange(*, code: str, state: str, db: Session) -> None:
        raise OAuthCallbackError("Invalid or expired OAuth2 state; please restart the login flow")

    monkeypatch.setattr(auth_module, "exchange_code_for_token", _fake_exchange)

    response = client.get("/auth/callback", params={"code": "auth-code", "state": "bad-state"})

    assert response.status_code == 400
