"""Claude (Anthropic) API client: prompt construction and reply generation."""

import time
from collections.abc import Generator
from dataclasses import dataclass, replace
from datetime import datetime, timezone

import httpx

from app.core.config import settings
from app.core.logger import logger

ANTHROPIC_MESSAGES_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_API_VERSION = "2023-06-01"

DEFAULT_CLAUDE_MODEL = "claude-sonnet-5"
DEFAULT_MAX_TOKENS = 150
CLAUDE_TIMEOUT_SECONDS = 20.0
CLAUDE_REQUEST_ATTEMPTS = 2  # initial attempt + one retry

MAX_REPLY_CHARACTERS = 260

# Approximate list pricing (USD per million tokens), used only for an internal cost
# estimate/observability field - not an authoritative billing figure.
CLAUDE_INPUT_COST_PER_MILLION_USD = 3.00
CLAUDE_OUTPUT_COST_PER_MILLION_USD = 15.00

SYSTEM_PROMPT = (
    "You are the official AI social media manager.\n"
    "Write engaging replies.\n"
    "Maximum 260 characters.\n"
    "Natural.\n"
    "Friendly.\n"
    "Professional.\n"
    "Avoid politics.\n"
    "Avoid offensive language.\n"
    "Avoid spam.\n"
    "Avoid hashtags unless useful.\n"
    "Never hallucinate facts."
)


class ClaudeServiceError(Exception):
    """Raised when the Claude API cannot fulfill a request."""


@dataclass(frozen=True)
class TweetContext:
    """Input to PromptBuilder / ReplyService.generate_reply()."""

    text: str
    author: str | None = None
    language: str | None = None
    conversation_context: str | None = None
    tweet_id: str | None = None


@dataclass
class ClaudeCompletion:
    """A single Claude completion, with usage/cost telemetry for persistence and logging."""

    text: str
    model: str
    tokens_input: int
    tokens_output: int
    cost_estimate: float
    latency_ms: float = 0.0


@dataclass
class ClaudeTelemetry:
    """The most recently observed Claude API activity, for the monitoring dashboard.

    Purely observational - recorded at each request's terminal outcome (success or
    final failure) alongside the existing logging, never read back by `ClaudeService`
    itself. `last_latency_ms` reflects whichever outcome happened last, success or not.
    """

    last_request_at: datetime | None = None
    last_latency_ms: float | None = None
    last_error: str | None = None
    last_error_at: datetime | None = None


_claude_telemetry = ClaudeTelemetry()


def get_claude_telemetry() -> ClaudeTelemetry:
    """Return a copy of the last-observed Claude API telemetry (never mutated in place)."""
    return replace(_claude_telemetry)


def _record_claude_success(latency_ms: float) -> None:
    global _claude_telemetry
    _claude_telemetry = replace(
        _claude_telemetry, last_request_at=datetime.now(timezone.utc), last_latency_ms=latency_ms
    )


def _record_claude_failure(latency_ms: float, error: str) -> None:
    global _claude_telemetry
    now = datetime.now(timezone.utc)
    _claude_telemetry = replace(
        _claude_telemetry, last_request_at=now, last_latency_ms=latency_ms, last_error=error, last_error_at=now
    )


@dataclass
class ClaudeDebugResult:
    """Full diagnostic detail for a single, non-retrying request, for GET /claude/debug."""

    endpoint: str
    model: str
    http_status: int
    response_body: object
    exception: str | None
    headers_sent: dict[str, str]
    request_json: dict[str, object]


def _mask_api_key(api_key: str) -> str:
    if len(api_key) <= 8:
        return "***"
    return f"{api_key[:6]}...{api_key[-4:]}"


class PromptBuilder:
    """Builds the system + user prompt sent to Claude for a single reply."""

    @staticmethod
    def build_system_prompt() -> str:
        return SYSTEM_PROMPT

    @staticmethod
    def build_user_prompt(tweet: TweetContext) -> str:
        lines = [f"Tweet: {tweet.text}"]
        if tweet.author:
            lines.append(f"Author: @{tweet.author}")
        if tweet.language:
            lines.append(f"Language: {tweet.language}")
        if tweet.conversation_context:
            lines.append(f"Conversation context: {tweet.conversation_context}")
        lines.append("Write a reply to this tweet.")
        return "\n".join(lines)


def _enforce_max_length(text: str) -> str:
    """Truncate `text` to MAX_REPLY_CHARACTERS at a word boundary, as a defense-in-depth
    backstop for the system prompt's own length instruction."""
    if len(text) <= MAX_REPLY_CHARACTERS:
        return text

    truncated = text[:MAX_REPLY_CHARACTERS]
    last_space = truncated.rfind(" ")
    if last_space > 0:
        truncated = truncated[:last_space]
    return truncated.rstrip(" ,;:") + "…"


class ClaudeService:
    """Thin wrapper around the Anthropic Messages API."""

    def __init__(
        self,
        api_key: str,
        http_client: httpx.Client | None = None,
        model: str = DEFAULT_CLAUDE_MODEL,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._http_client = http_client or httpx.Client(timeout=CLAUDE_TIMEOUT_SECONDS)
        self._owns_http_client = http_client is None

    def close(self) -> None:
        """Release the underlying HTTP client if this instance created it."""
        if self._owns_http_client:
            self._http_client.close()

    def complete(
        self, *, system_prompt: str, user_prompt: str, max_tokens: int = DEFAULT_MAX_TOKENS
    ) -> ClaudeCompletion:
        """Call Claude once, retrying at most once on a transient failure."""
        logger.info(f"Claude request: prompt_length={len(user_prompt)} chars, model={self._model}")

        last_exc: Exception | None = None

        for attempt in range(1, CLAUDE_REQUEST_ATTEMPTS + 1):
            request_start = time.perf_counter()
            try:
                response = self._http_client.post(
                    ANTHROPIC_MESSAGES_URL,
                    headers={
                        "x-api-key": self._api_key,
                        "anthropic-version": ANTHROPIC_API_VERSION,
                        "content-type": "application/json",
                    },
                    json={
                        "model": self._model,
                        "max_tokens": max_tokens,
                        "system": system_prompt,
                        "messages": [{"role": "user", "content": user_prompt}],
                    },
                )
            except (httpx.TimeoutException, httpx.ConnectError) as exc:
                latency_ms = (time.perf_counter() - request_start) * 1000
                logger.warning(
                    f"Claude request network error on attempt {attempt}/{CLAUDE_REQUEST_ATTEMPTS} "
                    f"({latency_ms:.0f}ms): {exc!r}"
                )
                last_exc = exc
                continue

            latency_ms = (time.perf_counter() - request_start) * 1000

            if response.status_code == 200:
                completion = self._parse_completion(response.json(), latency_ms=latency_ms)
                logger.info(
                    f"Claude request succeeded in {latency_ms:.0f}ms: "
                    f"tokens_input={completion.tokens_input}, tokens_output={completion.tokens_output}, "
                    f"cost_estimate=${completion.cost_estimate:.5f}"
                )
                _record_claude_success(latency_ms)
                return completion

            retryable = response.status_code == 429 or response.status_code >= 500
            if retryable and attempt < CLAUDE_REQUEST_ATTEMPTS:
                logger.warning(
                    f"Claude request failed with status={response.status_code} on attempt "
                    f"{attempt}/{CLAUDE_REQUEST_ATTEMPTS}, latency={latency_ms:.0f}ms; retrying once"
                )
                last_exc = ClaudeServiceError(f"Claude API returned status={response.status_code}")
                continue

            logger.error(f"Claude request failed with status={response.status_code}: {response.text}")
            error_message = f"Claude API returned status={response.status_code}: {response.text}"
            _record_claude_failure(latency_ms, error_message)
            raise ClaudeServiceError(error_message)

        logger.error("Claude request failed after retry")
        _record_claude_failure(latency_ms, "Claude API request failed after retry")
        raise ClaudeServiceError("Claude API request failed after retry") from last_exc

    def debug_complete(self, *, system_prompt: str, user_prompt: str, max_tokens: int = DEFAULT_MAX_TOKENS) -> ClaudeDebugResult:
        """Run a single, non-retrying request and return full diagnostic detail for GET /claude/debug.

        Unlike complete(), this never retries and never raises on a non-200 response - it
        exists purely to inspect exactly what was sent and what came back.
        """
        request_json: dict[str, object] = {
            "model": self._model,
            "max_tokens": max_tokens,
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_prompt}],
        }
        headers = {
            "x-api-key": self._api_key,
            "anthropic-version": ANTHROPIC_API_VERSION,
            "content-type": "application/json",
        }
        masked_headers = {**headers, "x-api-key": _mask_api_key(self._api_key)}

        logger.info(f"[claude debug] endpoint={ANTHROPIC_MESSAGES_URL}")
        logger.info(f"[claude debug] model={self._model}")
        logger.info(f"[claude debug] headers_sent={masked_headers}")
        logger.info(f"[claude debug] request_json={request_json}")

        try:
            response = self._http_client.post(ANTHROPIC_MESSAGES_URL, headers=headers, json=request_json)
        except httpx.HTTPError as exc:
            logger.error(f"[claude debug] exception={exc!r}")
            return ClaudeDebugResult(
                endpoint=ANTHROPIC_MESSAGES_URL,
                model=self._model,
                http_status=0,
                response_body={},
                exception=repr(exc),
                headers_sent=masked_headers,
                request_json=request_json,
            )

        logger.info(f"[claude debug] status={response.status_code}")
        logger.info(f"[claude debug] response_body={response.text}")

        try:
            body: object = response.json()
        except ValueError:
            body = response.text

        return ClaudeDebugResult(
            endpoint=ANTHROPIC_MESSAGES_URL,
            model=self._model,
            http_status=response.status_code,
            response_body=body,
            exception=None,
            headers_sent=masked_headers,
            request_json=request_json,
        )

    @staticmethod
    def _parse_completion(payload: dict[str, object], *, latency_ms: float = 0.0) -> ClaudeCompletion:
        content_blocks = payload.get("content", [])
        text = "".join(
            block.get("text", "")  # type: ignore[union-attr]
            for block in content_blocks  # type: ignore[union-attr]
            if isinstance(block, dict) and block.get("type") == "text"
        ).strip()
        text = _enforce_max_length(text)

        usage = payload.get("usage", {})
        tokens_input = int(usage.get("input_tokens", 0)) if isinstance(usage, dict) else 0  # type: ignore[union-attr]
        tokens_output = int(usage.get("output_tokens", 0)) if isinstance(usage, dict) else 0  # type: ignore[union-attr]
        cost_estimate = (
            tokens_input / 1_000_000 * CLAUDE_INPUT_COST_PER_MILLION_USD
            + tokens_output / 1_000_000 * CLAUDE_OUTPUT_COST_PER_MILLION_USD
        )

        return ClaudeCompletion(
            text=text,
            model=str(payload.get("model", "")),
            tokens_input=tokens_input,
            tokens_output=tokens_output,
            cost_estimate=cost_estimate,
            latency_ms=latency_ms,
        )


def get_claude_service() -> Generator[ClaudeService, None, None]:
    """FastAPI dependency that provides a request-scoped ClaudeService and closes its resources."""
    service = ClaudeService(api_key=settings.ANTHROPIC_API_KEY)
    try:
        yield service
    finally:
        service.close()
