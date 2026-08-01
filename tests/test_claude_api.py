"""Tests for the GET /claude/debug endpoint."""

from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services.claude_service import ClaudeDebugResult, get_claude_service

client = TestClient(app)


class _FakeClaudeService:
    def __init__(self, result: ClaudeDebugResult) -> None:
        self._result = result

    def debug_complete(self, *, system_prompt: str, user_prompt: str, max_tokens: int = 150) -> ClaudeDebugResult:
        return self._result


@pytest.fixture(autouse=True)
def _cleanup() -> Generator[None, None, None]:
    yield
    app.dependency_overrides.pop(get_claude_service, None)


def test_debug_endpoint_returns_the_exact_contract_shape() -> None:
    fake_result = ClaudeDebugResult(
        endpoint="https://api.anthropic.com/v1/messages",
        model="claude-sonnet-5",
        http_status=200,
        response_body={"content": [{"type": "text", "text": "Nice signing!"}]},
        exception=None,
        headers_sent={"x-api-key": "sk-ant...abcd", "anthropic-version": "2023-06-01"},
        request_json={"model": "claude-sonnet-5"},
    )
    app.dependency_overrides[get_claude_service] = lambda: _FakeClaudeService(fake_result)

    response = client.get("/claude/debug")

    assert response.status_code == 200
    assert response.json() == {
        "endpoint": "https://api.anthropic.com/v1/messages",
        "model": "claude-sonnet-5",
        "status": 200,
        "response": {"content": [{"type": "text", "text": "Nice signing!"}]},
    }


def test_debug_endpoint_reports_error_response_body() -> None:
    fake_result = ClaudeDebugResult(
        endpoint="https://api.anthropic.com/v1/messages",
        model="claude-sonnet-5",
        http_status=400,
        response_body={"type": "error", "error": {"message": "credit balance too low"}},
        exception=None,
        headers_sent={},
        request_json={},
    )
    app.dependency_overrides[get_claude_service] = lambda: _FakeClaudeService(fake_result)

    response = client.get("/claude/debug")

    assert response.status_code == 200
    assert response.json()["status"] == 400
    assert response.json()["response"]["error"]["message"] == "credit balance too low"
