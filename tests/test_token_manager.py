"""Unit tests for TokenManager: validity checks and automatic OAuth2 refresh."""

from collections.abc import Generator
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.db.database import Base
from app.models.oauth_token import OAuthToken
from app.services.token_manager import AuthenticationRequiredException, TokenManager
from app.utils.datetime import ensure_utc

engine = create_engine("sqlite:///:memory:")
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


def _seed_token(db: Session, *, expires_at: datetime, refresh_token: str = "refresh-123") -> OAuthToken:
    token = OAuthToken(
        provider="x",
        user_id="42",
        access_token="access-abc",
        refresh_token=refresh_token,
        token_type="bearer",
        scope="tweet.read offline.access",
        expires_at=expires_at,
    )
    db.add(token)
    db.commit()
    db.refresh(token)
    return token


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
    def __init__(self, response: _FakeResponse | None = None, exc: Exception | None = None) -> None:
        self._response = response
        self._exc = exc
        self.calls = 0

    def post(self, url: str, **kwargs: object) -> _FakeResponse:
        self.calls += 1
        if self._exc is not None:
            raise self._exc
        assert self._response is not None
        return self._response


def test_valid_token_is_returned_without_calling_refresh(db: Session) -> None:
    _seed_token(db, expires_at=datetime.now(timezone.utc) + timedelta(hours=1))
    fake_http = _FakeHttpClient()
    manager = TokenManager(db=db, http_client=fake_http)

    access_token = manager.get_valid_access_token()

    assert access_token == "access-abc"
    assert fake_http.calls == 0


def test_expired_token_is_detected_and_triggers_refresh(db: Session) -> None:
    _seed_token(db, expires_at=datetime.now(timezone.utc) - timedelta(minutes=1))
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
    manager = TokenManager(db=db, http_client=fake_http)

    access_token = manager.get_valid_access_token()

    assert access_token == "new-access-token"
    assert fake_http.calls == 1


def test_successful_refresh_persists_new_tokens_to_the_database(db: Session) -> None:
    _seed_token(db, expires_at=datetime.now(timezone.utc) - timedelta(minutes=1))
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
    manager = TokenManager(db=db, http_client=fake_http)

    manager.get_valid_access_token()

    stored = db.query(OAuthToken).filter_by(provider="x").one()
    assert stored.access_token == "new-access-token"
    assert stored.refresh_token == "new-refresh-token"
    assert ensure_utc(stored.expires_at) > datetime.now(timezone.utc) + timedelta(hours=1)


def test_refresh_with_revoked_token_raises_authentication_required(db: Session) -> None:
    _seed_token(db, expires_at=datetime.now(timezone.utc) - timedelta(minutes=1))
    fake_http = _FakeHttpClient(response=_FakeResponse(401, {"error": "invalid_grant"}))
    manager = TokenManager(db=db, http_client=fake_http)

    with pytest.raises(AuthenticationRequiredException):
        manager.get_valid_access_token()

    stored = db.query(OAuthToken).filter_by(provider="x").one()
    assert stored.access_token == "access-abc"


def test_refresh_network_failure_retries_once_then_raises(db: Session) -> None:
    _seed_token(db, expires_at=datetime.now(timezone.utc) - timedelta(minutes=1))
    fake_http = _FakeHttpClient(exc=httpx.TimeoutException("timed out"))
    manager = TokenManager(db=db, http_client=fake_http)

    with pytest.raises(AuthenticationRequiredException):
        manager.get_valid_access_token()

    assert fake_http.calls == 2


def test_no_stored_token_raises_authentication_required(db: Session) -> None:
    fake_http = _FakeHttpClient()
    manager = TokenManager(db=db, http_client=fake_http)

    with pytest.raises(AuthenticationRequiredException):
        manager.get_valid_access_token()

    assert fake_http.calls == 0


def test_ensure_fresh_skips_refresh_when_token_not_close_to_expiring(db: Session) -> None:
    _seed_token(db, expires_at=datetime.now(timezone.utc) + timedelta(hours=1))
    fake_http = _FakeHttpClient()
    manager = TokenManager(db=db, http_client=fake_http)

    refreshed = manager.ensure_fresh(threshold=timedelta(minutes=15))

    assert refreshed is False
    assert fake_http.calls == 0


def test_ensure_fresh_refreshes_when_within_threshold(db: Session) -> None:
    _seed_token(db, expires_at=datetime.now(timezone.utc) + timedelta(minutes=5))
    fake_http = _FakeHttpClient(
        response=_FakeResponse(
            200,
            {"access_token": "new-access-token", "expires_in": 7200},
        )
    )
    manager = TokenManager(db=db, http_client=fake_http)

    refreshed = manager.ensure_fresh(threshold=timedelta(minutes=15))

    assert refreshed is True
    assert fake_http.calls == 1
