"""Unit tests for PromptBuilder and ClaudeService."""

from collections.abc import Generator

import httpx
import pytest

import app.services.claude_service as claude_service_module
from app.services.claude_service import (
    ANTHROPIC_MESSAGES_URL,
    MAX_REPLY_CHARACTERS,
    ClaudeService,
    ClaudeServiceError,
    ClaudeTelemetry,
    PromptBuilder,
    TweetContext,
    get_claude_telemetry,
)


@pytest.fixture(autouse=True)
def _reset_claude_telemetry() -> Generator[None, None, None]:
    """Isolate the module-level Claude telemetry singleton across tests."""
    claude_service_module._claude_telemetry = ClaudeTelemetry()
    yield
    claude_service_module._claude_telemetry = ClaudeTelemetry()


class _FakeResponse:
    def __init__(self, status_code: int, json_data: dict | None = None, text: str = "") -> None:
        self.status_code = status_code
        self._json_data = json_data or {}
        self.text = text or str(json_data or {})

    def json(self) -> dict:
        return self._json_data


class _FakeHttpClient:
    def __init__(self, responses: list[_FakeResponse | Exception]) -> None:
        self._responses = list(responses)
        self.calls: list[dict] = []

    def post(self, url: str, **kwargs: object) -> _FakeResponse:
        self.calls.append({"url": url, **kwargs})
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _claude_response(text: str, *, input_tokens: int = 10, output_tokens: int = 20) -> _FakeResponse:
    return _FakeResponse(
        200,
        {
            "content": [{"type": "text", "text": text}],
            "model": "claude-sonnet-5",
            "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens},
        },
    )


def test_system_prompt_matches_spec_exactly() -> None:
    prompt = PromptBuilder.build_system_prompt()

    assert "official AI social media manager" in prompt
    assert "Maximum 260 characters" in prompt
    assert "Never hallucinate facts." in prompt
    assert "Avoid politics." in prompt


def test_user_prompt_includes_all_provided_fields() -> None:
    tweet = TweetContext(
        text="Chelsea sign a new striker.",
        author="ChelseaFC",
        language="en",
        conversation_context="Fans are excited about the transfer window.",
    )

    prompt = PromptBuilder.build_user_prompt(tweet)

    assert "Chelsea sign a new striker." in prompt
    assert "@ChelseaFC" in prompt
    assert "en" in prompt
    assert "Fans are excited" in prompt


def test_user_prompt_omits_missing_optional_fields() -> None:
    tweet = TweetContext(text="Chelsea sign a new striker.")

    prompt = PromptBuilder.build_user_prompt(tweet)

    assert "Author:" not in prompt
    assert "Language:" not in prompt
    assert "Conversation context:" not in prompt


def test_complete_returns_parsed_completion_on_success() -> None:
    fake_http = _FakeHttpClient([_claude_response("Great signing for the club!")])
    service = ClaudeService(api_key="test-key", http_client=fake_http)

    completion = service.complete(system_prompt="system", user_prompt="user")

    assert completion.text == "Great signing for the club!"
    assert completion.model == "claude-sonnet-5"
    assert completion.tokens_input == 10
    assert completion.tokens_output == 20
    assert completion.cost_estimate > 0
    assert completion.latency_ms > 0
    assert len(fake_http.calls) == 1
    assert fake_http.calls[0]["url"] == ANTHROPIC_MESSAGES_URL
    assert fake_http.calls[0]["headers"]["x-api-key"] == "test-key"


def test_complete_truncates_replies_over_max_length() -> None:
    long_text = "word " * 100  # far over 260 characters
    fake_http = _FakeHttpClient([_claude_response(long_text)])
    service = ClaudeService(api_key="test-key", http_client=fake_http)

    completion = service.complete(system_prompt="system", user_prompt="user")

    assert len(completion.text) <= MAX_REPLY_CHARACTERS


def test_complete_records_telemetry_on_success() -> None:
    fake_http = _FakeHttpClient([_claude_response("Great signing for the club!")])
    service = ClaudeService(api_key="test-key", http_client=fake_http)

    service.complete(system_prompt="system", user_prompt="user")

    telemetry = get_claude_telemetry()
    assert telemetry.last_request_at is not None
    assert telemetry.last_latency_ms is not None and telemetry.last_latency_ms > 0
    assert telemetry.last_error is None


def test_complete_records_telemetry_on_final_failure() -> None:
    fake_http = _FakeHttpClient([_FakeResponse(400, text="bad request")])
    service = ClaudeService(api_key="test-key", http_client=fake_http)

    with pytest.raises(ClaudeServiceError):
        service.complete(system_prompt="system", user_prompt="user")

    telemetry = get_claude_telemetry()
    assert telemetry.last_error is not None
    assert telemetry.last_error_at is not None


def test_complete_retries_once_on_500_then_succeeds() -> None:
    fake_http = _FakeHttpClient([_FakeResponse(500, text="server error"), _claude_response("ok")])
    service = ClaudeService(api_key="test-key", http_client=fake_http)

    completion = service.complete(system_prompt="system", user_prompt="user")

    assert completion.text == "ok"
    assert len(fake_http.calls) == 2


def test_complete_raises_after_exhausting_the_single_retry() -> None:
    fake_http = _FakeHttpClient([_FakeResponse(500, text="err1"), _FakeResponse(500, text="err2")])
    service = ClaudeService(api_key="test-key", http_client=fake_http)

    with pytest.raises(ClaudeServiceError):
        service.complete(system_prompt="system", user_prompt="user")

    assert len(fake_http.calls) == 2


def test_complete_does_not_retry_on_non_retryable_400() -> None:
    fake_http = _FakeHttpClient([_FakeResponse(400, text="bad request")])
    service = ClaudeService(api_key="test-key", http_client=fake_http)

    with pytest.raises(ClaudeServiceError):
        service.complete(system_prompt="system", user_prompt="user")

    assert len(fake_http.calls) == 1


def test_complete_retries_once_on_network_error() -> None:
    fake_http = _FakeHttpClient([httpx.ConnectError("boom"), _claude_response("ok")])
    service = ClaudeService(api_key="test-key", http_client=fake_http)

    completion = service.complete(system_prompt="system", user_prompt="user")

    assert completion.text == "ok"
    assert len(fake_http.calls) == 2


def test_debug_complete_reports_exact_request_and_response_and_masks_key() -> None:
    fake_http = _FakeHttpClient([_claude_response("Interesting signing!")])
    service = ClaudeService(api_key="sk-ant-api03-secretvalue1234", http_client=fake_http)

    result = service.debug_complete(system_prompt="system prompt", user_prompt="user prompt")

    assert result.endpoint == ANTHROPIC_MESSAGES_URL
    assert result.model == "claude-sonnet-5"
    assert result.http_status == 200
    assert result.exception is None
    assert result.response_body["content"][0]["text"] == "Interesting signing!"
    assert result.request_json["system"] == "system prompt"
    assert result.request_json["messages"] == [{"role": "user", "content": "user prompt"}]
    assert "secretvalue1234" not in result.headers_sent["x-api-key"]
    assert result.headers_sent["x-api-key"].startswith("sk-ant")
    assert result.headers_sent["anthropic-version"] == "2023-06-01"
    assert len(fake_http.calls) == 1


def test_debug_complete_does_not_retry_on_failure() -> None:
    fake_http = _FakeHttpClient(
        [_FakeResponse(400, {"type": "error", "error": {"message": "credit balance too low"}})]
    )
    service = ClaudeService(api_key="test-key", http_client=fake_http)

    result = service.debug_complete(system_prompt="system", user_prompt="user")

    assert result.http_status == 400
    assert result.response_body["error"]["message"] == "credit balance too low"
    assert len(fake_http.calls) == 1


def test_debug_complete_reports_network_exceptions() -> None:
    fake_http = _FakeHttpClient([httpx.ConnectError("boom")])
    service = ClaudeService(api_key="test-key", http_client=fake_http)

    result = service.debug_complete(system_prompt="system", user_prompt="user")

    assert result.http_status == 0
    assert result.exception is not None
    assert "boom" in result.exception
