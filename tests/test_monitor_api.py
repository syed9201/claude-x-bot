"""Tests for the GET/POST /monitor/* endpoints."""

from collections.abc import Generator
from datetime import datetime, timezone

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.database import Base, get_db
from app.main import app
from app.models.tweet import Tweet
from app.services.monitor_service import MonitorController, MonitorRule, MonitorRuleType, get_monitor_controller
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


@pytest.fixture
def isolated_controller() -> Generator[MonitorController, None, None]:
    controller = MonitorController(rules=[MonitorRule(MonitorRuleType.KEYWORD, "Chelsea")])
    app.dependency_overrides[get_monitor_controller] = lambda: controller
    yield controller
    app.dependency_overrides.pop(get_monitor_controller, None)
    controller.close()


@pytest.fixture(autouse=True)
def _isolated_db() -> Generator[None, None, None]:
    Base.metadata.create_all(bind=engine)
    app.dependency_overrides[get_db] = _override_get_db
    yield
    app.dependency_overrides.pop(get_db, None)
    app.dependency_overrides.pop(get_token_manager, None)
    Base.metadata.drop_all(bind=engine)


class _FakeTokenManager:
    def get_valid_access_token(self, *, force: bool = False) -> str:
        return "access-token"


class _FailingTokenManager:
    def get_valid_access_token(self, *, force: bool = False) -> str:
        raise AuthenticationRequiredException("X refresh token is invalid or has been revoked")


class _FakeHttpClient:
    def __init__(self, response: httpx.Response) -> None:
        self._response = response

    def get(self, url: str, **kwargs: object) -> httpx.Response:
        return self._response


def _search_response(json_data: dict) -> httpx.Response:
    request = httpx.Request("GET", "https://api.x.com/2/tweets/search/recent")
    return httpx.Response(200, json=json_data, request=request)


def test_status_defaults_to_not_running(isolated_controller: MonitorController) -> None:
    response = client.get("/monitor/status")

    assert response.status_code == 200
    assert response.json() == {
        "running": False,
        "last_poll": None,
        "tweets_collected": 0,
        "duplicates_skipped": 0,
    }


def test_start_sets_running_true(isolated_controller: MonitorController) -> None:
    response = client.post("/monitor/start")

    assert response.status_code == 200
    assert response.json()["running"] is True
    assert isolated_controller.is_running() is True


def test_stop_sets_running_false(isolated_controller: MonitorController) -> None:
    isolated_controller.start()

    response = client.post("/monitor/stop")

    assert response.status_code == 200
    assert response.json()["running"] is False


def test_status_reflects_stats_after_a_poll(isolated_controller: MonitorController) -> None:
    isolated_controller._stats.tweets_collected = 125
    isolated_controller._stats.duplicates_skipped = 31
    isolated_controller._stats.last_poll = datetime(2026, 8, 1, 15, 32, 0, tzinfo=timezone.utc)

    response = client.get("/monitor/status")
    body = response.json()

    assert body["tweets_collected"] == 125
    assert body["duplicates_skipped"] == 31
    assert body["last_poll"] == "2026-08-01T15:32:00Z"


def test_list_tweets_returns_recent_tweets_newest_first() -> None:
    session = TestSessionLocal()
    session.add_all(
        [
            Tweet(
                tweet_id="1",
                author_id="1",
                author_username="author1",
                text="Older tweet",
                language="en",
                conversation_id="1",
                created_at=datetime(2026, 8, 1, 10, 0, 0, tzinfo=timezone.utc),
                processed=False,
            ),
            Tweet(
                tweet_id="2",
                author_id="1",
                author_username="author1",
                text="Newer tweet",
                language="en",
                conversation_id="2",
                created_at=datetime(2026, 8, 1, 11, 0, 0, tzinfo=timezone.utc),
                processed=False,
            ),
        ]
    )
    session.commit()
    session.close()

    response = client.get("/monitor/tweets")
    body = response.json()

    assert response.status_code == 200
    assert len(body) == 2
    assert body[0]["tweet_id"] == "2"
    assert body[1]["tweet_id"] == "1"


def test_list_tweets_respects_limit() -> None:
    session = TestSessionLocal()
    session.add_all(
        [
            Tweet(
                tweet_id=str(i),
                author_id="1",
                author_username="author1",
                text=f"Tweet {i}",
                language="en",
                conversation_id=str(i),
                created_at=datetime(2026, 8, 1, 10, i, 0, tzinfo=timezone.utc),
                processed=False,
            )
            for i in range(5)
        ]
    )
    session.commit()
    session.close()

    response = client.get("/monitor/tweets", params={"limit": 2})

    assert response.status_code == 200
    assert len(response.json()) == 2


def test_poll_endpoint_runs_immediately_and_returns_counts() -> None:
    payload = {
        "data": [
            {
                "id": "1",
                "text": "Chelsea news",
                "author_id": "1",
                "created_at": "2026-08-01T10:00:00.000Z",
                "lang": "en",
                "conversation_id": "1",
            }
        ],
        "includes": {"users": [{"id": "1", "username": "author1"}]},
        "meta": {"newest_id": "1"},
    }
    controller = MonitorController(
        rules=[MonitorRule(MonitorRuleType.KEYWORD, "Chelsea")],
        http_client=_FakeHttpClient(_search_response(payload)),
    )
    app.dependency_overrides[get_monitor_controller] = lambda: controller
    app.dependency_overrides[get_token_manager] = lambda: _FakeTokenManager()

    try:
        response = client.post("/monitor/poll")
        status_response = client.get("/monitor/status")
    finally:
        app.dependency_overrides.pop(get_monitor_controller, None)
        controller.close()

    assert response.status_code == 200
    assert response.json() == {"success": True, "tweets_found": 1, "tweets_saved": 1}
    assert status_response.json()["last_poll"] is not None


def test_poll_endpoint_does_not_require_monitoring_to_be_started() -> None:
    payload = {"data": [], "includes": {}, "meta": {}}
    controller = MonitorController(
        rules=[MonitorRule(MonitorRuleType.KEYWORD, "Chelsea")],
        http_client=_FakeHttpClient(_search_response(payload)),
    )
    app.dependency_overrides[get_monitor_controller] = lambda: controller
    app.dependency_overrides[get_token_manager] = lambda: _FakeTokenManager()

    try:
        assert controller.is_running() is False
        response = client.post("/monitor/poll")
    finally:
        app.dependency_overrides.pop(get_monitor_controller, None)
        controller.close()

    assert response.status_code == 200
    assert response.json() == {"success": True, "tweets_found": 0, "tweets_saved": 0}


def test_poll_endpoint_reports_failure_when_authentication_required() -> None:
    controller = MonitorController(
        rules=[MonitorRule(MonitorRuleType.KEYWORD, "Chelsea")], http_client=_FakeHttpClient(_search_response({}))
    )
    app.dependency_overrides[get_monitor_controller] = lambda: controller
    app.dependency_overrides[get_token_manager] = lambda: _FailingTokenManager()

    try:
        response = client.post("/monitor/poll")
    finally:
        app.dependency_overrides.pop(get_monitor_controller, None)
        controller.close()

    assert response.status_code == 200
    assert response.json() == {"success": False, "tweets_found": 0, "tweets_saved": 0}


def test_debug_endpoint_reports_full_request_and_response_detail() -> None:
    payload = {
        "data": [
            {
                "id": "9",
                "text": "Chelsea transfer news",
                "author_id": "1",
                "created_at": "2026-08-01T10:00:00.000Z",
                "lang": "en",
                "conversation_id": "9",
            }
        ],
        "includes": {},
        "meta": {"result_count": 1},
    }
    request = httpx.Request("GET", "https://api.x.com/2/tweets/search/recent")
    response = httpx.Response(
        200, json=payload, headers={"x-rate-limit-remaining": "42", "x-rate-limit-limit": "60"}, request=request
    )
    controller = MonitorController(
        rules=[MonitorRule(MonitorRuleType.KEYWORD, "Chelsea")], http_client=_FakeHttpClient(response)
    )
    app.dependency_overrides[get_monitor_controller] = lambda: controller
    app.dependency_overrides[get_token_manager] = lambda: _FakeTokenManager()

    try:
        api_response = client.get("/monitor/debug")
    finally:
        app.dependency_overrides.pop(get_monitor_controller, None)
        controller.close()

    assert api_response.status_code == 200
    body = api_response.json()
    assert body["endpoint"] == "https://api.x.com/2/tweets/search/recent"
    assert body["query"] == '("Chelsea") -is:retweet'
    assert body["http_status"] == 200
    assert body["response_body"] == payload
    assert body["authorization_header_present"] is True
    assert body["rate_limit_remaining"] == "42"
    assert body["error_body"] is None


def test_debug_endpoint_reports_error_body_on_failure() -> None:
    controller = MonitorController(
        rules=[MonitorRule(MonitorRuleType.KEYWORD, "Chelsea")],
        http_client=_FakeHttpClient(_search_response({"title": "Unauthorized"})),
    )
    app.dependency_overrides[get_monitor_controller] = lambda: controller
    app.dependency_overrides[get_token_manager] = lambda: _FailingTokenManager()

    try:
        api_response = client.get("/monitor/debug")
    finally:
        app.dependency_overrides.pop(get_monitor_controller, None)
        controller.close()

    assert api_response.status_code == 200
    body = api_response.json()
    assert body["authorization_header_present"] is False
    assert body["error_body"] is not None
