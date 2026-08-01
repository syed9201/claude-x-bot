"""Tests for the GET /auth/status endpoint, including its automatic-refresh behavior."""

from collections.abc import Generator
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.database import Base
from app.main import app
from app.models.oauth_token import OAuthToken
from app.services.token_manager import TokenManager, get_token_manager

engine = create_engine(
    "sqlite:///:memory:",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestSessionLocal = sessionmaker(bind=engine)

client = TestClient(app)


class _FakeResponse:
    def __init__(self, status_code: int, json_data: dict | None = None) -> None:
        self.status_code = status_code
        self._json_data = json_data or {}

    def json(self) -> dict:
        return self._json_data

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            request = httpx.Request("POST", "https://api.x.com/2/oauth2/token")
            response = httpx.Response(self.status_code, request=request)
            raise httpx.HTTPStatusError("mock error", request=request, response=response)


class _FakeHttpClient:
    def __init__(self, response: _FakeResponse | None = None) -> None:
        self._response = response
        self.calls = 0

    def post(self, url: str, **kwargs: object) -> _FakeResponse:
        self.calls += 1
        assert self._response is not None, "unexpected network call: no fake response configured"
        return self._response


@pytest.fixture(autouse=True)
def _isolated_db() -> Generator[None, None, None]:
    Base.metadata.create_all(bind=engine)
    yield
    app.dependency_overrides.pop(get_token_manager, None)
    Base.metadata.drop_all(bind=engine)


def _override_token_manager(fake_http: _FakeHttpClient) -> None:
    def _factory() -> Generator[TokenManager, None, None]:
        db = TestSessionLocal()
        manager = TokenManager(db=db, http_client=fake_http)
        try:
            yield manager
        finally:
            db.close()

    app.dependency_overrides[get_token_manager] = _factory


def _seed_token(*, expires_at: datetime, refresh_token: str = "refresh-abc") -> None:
    session = TestSessionLocal()
    session.add(
        OAuthToken(
            provider="x",
            user_id="42",
            access_token="access-abc",
            refresh_token=refresh_token,
            token_type="bearer",
            scope="tweet.read offline.access",
            expires_at=expires_at,
        )
    )
    session.commit()
    session.close()


def test_auth_status_when_no_token_stored() -> None:
    _override_token_manager(_FakeHttpClient())

    response = client.get("/auth/status")

    assert response.status_code == 200
    assert response.json() == {
        "authenticated": False,
        "provider": "x",
        "token_expires_at": None,
        "refresh_available": False,
        "expires_in_seconds": 0,
    }


def test_auth_status_when_token_is_valid_does_not_refresh() -> None:
    _seed_token(expires_at=datetime.now(timezone.utc) + timedelta(hours=1))
    fake_http = _FakeHttpClient()
    _override_token_manager(fake_http)

    response = client.get("/auth/status")
    body = response.json()

    assert response.status_code == 200
    assert body["authenticated"] is True
    assert body["provider"] == "x"
    assert body["refresh_available"] is True
    assert body["expires_in_seconds"] > 0
    assert body["token_expires_at"].endswith("Z")
    assert fake_http.calls == 0


def test_auth_status_when_expired_triggers_automatic_refresh() -> None:
    _seed_token(expires_at=datetime.now(timezone.utc) - timedelta(minutes=5))
    fake_http = _FakeHttpClient(
        response=_FakeResponse(
            200,
            {
                "access_token": "new-access-token",
                "refresh_token": "new-refresh-token",
                "expires_in": 7200,
                "token_type": "bearer",
                "scope": "tweet.read offline.access",
            },
        )
    )
    _override_token_manager(fake_http)

    response = client.get("/auth/status")
    body = response.json()

    assert response.status_code == 200
    assert fake_http.calls == 1
    assert body["authenticated"] is True
    assert body["refresh_available"] is True
    assert body["expires_in_seconds"] > 7000


def test_auth_status_when_refresh_fails_reports_unauthenticated() -> None:
    _seed_token(expires_at=datetime.now(timezone.utc) - timedelta(minutes=5))
    fake_http = _FakeHttpClient(response=_FakeResponse(401, {"error": "invalid_grant"}))
    _override_token_manager(fake_http)

    response = client.get("/auth/status")

    assert response.status_code == 200
    assert response.json() == {
        "authenticated": False,
        "provider": "x",
        "token_expires_at": None,
        "refresh_available": False,
        "expires_in_seconds": 0,
    }
    assert fake_http.calls == 1
