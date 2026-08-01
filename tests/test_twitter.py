"""Tests for the /twitter/me endpoint, using dependency overrides to avoid real API calls."""

from app.main import app
from app.services.twitter_service import TwitterService, TwitterServiceError, get_twitter_service
from fastapi.testclient import TestClient

client = TestClient(app)


class _FakeTwitterService:
    def __init__(self, *, raise_error: bool = False) -> None:
        self._raise_error = raise_error

    def get_my_user(self) -> dict[str, str]:
        if self._raise_error:
            raise TwitterServiceError("Unable to fetch authenticated X user")
        return {"id": "123456789", "username": "claude_x_bot", "name": "Claude X Bot"}


def test_get_me_returns_authenticated_user() -> None:
    app.dependency_overrides[get_twitter_service] = lambda: _FakeTwitterService()
    try:
        response = client.get("/twitter/me")
    finally:
        app.dependency_overrides.pop(get_twitter_service, None)

    assert response.status_code == 200
    assert response.json() == {"id": "123456789", "username": "claude_x_bot", "name": "Claude X Bot"}


def test_get_me_returns_502_on_service_error() -> None:
    app.dependency_overrides[get_twitter_service] = lambda: _FakeTwitterService(raise_error=True)
    try:
        response = client.get("/twitter/me")
    finally:
        app.dependency_overrides.pop(get_twitter_service, None)

    assert response.status_code == 502
    assert response.json() == {"detail": "Unable to fetch authenticated X user"}


def test_twitter_service_is_a_real_dependency() -> None:
    class _FakeTokenManager:
        def get_valid_access_token(self, *, force: bool = False) -> str:
            return "fake-access-token"

    assert isinstance(get_twitter_service(token_manager=_FakeTokenManager()), TwitterService)
