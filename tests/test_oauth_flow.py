"""Unit tests for the X OAuth2 login/callback flow (PKCE authorization code exchange)."""

from collections.abc import Generator
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.database import Base
from app.models.oauth_token import OAuthToken
from app.services.oauth_flow import (
    OAuthCallbackError,
    _pending_authorizations,
    build_authorization_url,
    exchange_code_for_token,
)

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
def _clear_pending_authorizations() -> Generator[None, None, None]:
    _pending_authorizations.clear()
    yield
    _pending_authorizations.clear()


class _FakeResponse:
    def __init__(self, status_code: int, json_data: dict | None = None) -> None:
        self.status_code = status_code
        self._json_data = json_data or {}

    def json(self) -> dict:
        return self._json_data


class _FakeHttpClient:
    def __init__(self, post_response: _FakeResponse, get_response: _FakeResponse | None = None) -> None:
        self._post_response = post_response
        self._get_response = get_response
        self.post_calls = 0
        self.get_calls = 0

    def post(self, url: str, **kwargs: object) -> _FakeResponse:
        self.post_calls += 1
        return self._post_response

    def get(self, url: str, **kwargs: object) -> _FakeResponse:
        self.get_calls += 1
        assert self._get_response is not None
        return self._get_response


def _start_login() -> str:
    url = build_authorization_url()
    return parse_qs(urlparse(url).query)["state"][0]


def test_build_authorization_url_includes_pkce_and_state() -> None:
    url = build_authorization_url()
    parsed = urlparse(url)
    params = parse_qs(parsed.query)

    assert parsed.scheme == "https"
    assert params["response_type"] == ["code"]
    assert params["code_challenge_method"] == ["S256"]
    assert "code_challenge" in params
    assert params["state"][0] in _pending_authorizations


def test_exchange_code_for_token_persists_all_required_fields(db: Session) -> None:
    state = _start_login()
    fake_http = _FakeHttpClient(
        post_response=_FakeResponse(
            200,
            {
                "access_token": "access-xyz",
                "refresh_token": "refresh-xyz",
                "expires_in": 7200,
                "token_type": "bearer",
                "scope": "tweet.read tweet.write users.read offline.access",
            },
        ),
        get_response=_FakeResponse(200, {"data": {"id": "42", "username": "bot", "name": "Bot"}}),
    )

    token = exchange_code_for_token(code="auth-code", state=state, db=db, http_client=fake_http)

    assert token.provider == "x"
    assert token.user_id == "42"
    assert token.access_token == "access-xyz"
    assert token.refresh_token == "refresh-xyz"
    assert token.token_type == "bearer"
    assert token.scope == "tweet.read tweet.write users.read offline.access"
    assert token.expires_at is not None
    assert fake_http.post_calls == 1
    assert fake_http.get_calls == 1

    stored = db.query(OAuthToken).filter_by(provider="x").one()
    assert stored.access_token == "access-xyz"


def test_exchange_code_for_token_rejects_unknown_state(db: Session) -> None:
    fake_http = _FakeHttpClient(post_response=_FakeResponse(200, {}))

    with pytest.raises(OAuthCallbackError):
        exchange_code_for_token(code="auth-code", state="not-a-real-state", db=db, http_client=fake_http)

    assert fake_http.post_calls == 0


def test_exchange_code_for_token_state_is_single_use(db: Session) -> None:
    state = _start_login()
    fake_http = _FakeHttpClient(
        post_response=_FakeResponse(
            200, {"access_token": "access-xyz", "refresh_token": "refresh-xyz", "expires_in": 7200}
        ),
        get_response=_FakeResponse(200, {"data": {"id": "42"}}),
    )

    exchange_code_for_token(code="auth-code", state=state, db=db, http_client=fake_http)

    with pytest.raises(OAuthCallbackError):
        exchange_code_for_token(code="auth-code", state=state, db=db, http_client=fake_http)


def test_exchange_code_for_token_raises_when_x_rejects_the_code(db: Session) -> None:
    state = _start_login()
    fake_http = _FakeHttpClient(post_response=_FakeResponse(400, {"error": "invalid_grant"}))

    with pytest.raises(OAuthCallbackError):
        exchange_code_for_token(code="bad-code", state=state, db=db, http_client=fake_http)


def test_exchange_code_for_token_persists_even_if_user_id_lookup_fails(db: Session) -> None:
    state = _start_login()
    fake_http = _FakeHttpClient(
        post_response=_FakeResponse(
            200, {"access_token": "access-xyz", "refresh_token": "refresh-xyz", "expires_in": 7200}
        ),
        get_response=_FakeResponse(500, {}),
    )

    token = exchange_code_for_token(code="auth-code", state=state, db=db, http_client=fake_http)

    assert token.user_id is None
    assert token.access_token == "access-xyz"


def test_exchange_code_for_token_updates_existing_row_instead_of_duplicating(db: Session) -> None:
    db.add(
        OAuthToken(
            provider="x",
            user_id="old-id",
            access_token="old-access",
            refresh_token="old-refresh",
            token_type="bearer",
            scope="tweet.read",
            expires_at=datetime.now(timezone.utc),
        )
    )
    db.commit()

    state = _start_login()
    fake_http = _FakeHttpClient(
        post_response=_FakeResponse(
            200, {"access_token": "new-access", "refresh_token": "new-refresh", "expires_in": 7200}
        ),
        get_response=_FakeResponse(200, {"data": {"id": "new-id"}}),
    )

    exchange_code_for_token(code="auth-code", state=state, db=db, http_client=fake_http)

    rows = db.query(OAuthToken).filter_by(provider="x").all()
    assert len(rows) == 1
    assert rows[0].access_token == "new-access"
    assert rows[0].user_id == "new-id"
