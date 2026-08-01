"""Pydantic schemas for tweet monitoring endpoints."""

from datetime import datetime, timezone

from pydantic import BaseModel, ConfigDict, field_serializer


class MonitorStatusResponse(BaseModel):
    """Current running state and cumulative stats of the tweet monitor."""

    running: bool
    last_poll: datetime | None
    tweets_collected: int
    duplicates_skipped: int

    @field_serializer("last_poll")
    def _serialize_last_poll(self, value: datetime | None) -> str | None:
        if value is None:
            return None
        return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class PollResponse(BaseModel):
    """Outcome of a manually triggered POST /monitor/poll cycle."""

    success: bool
    tweets_found: int
    tweets_saved: int


class MonitorDebugResponse(BaseModel):
    """Full diagnostic detail for a single manual GET /monitor/debug search request."""

    endpoint: str
    query: str
    http_status: int
    response_body: object
    authorization_header_present: bool
    rate_limit_limit: str | None
    rate_limit_remaining: str | None
    rate_limit_reset: str | None
    error_body: str | None


class MonitoredTweet(BaseModel):
    """A single ingested tweet, as returned by GET /monitor/tweets."""

    model_config = ConfigDict(from_attributes=True)

    tweet_id: str
    author_id: str
    author_username: str
    text: str
    language: str | None
    conversation_id: str | None
    created_at: datetime
    processed: bool

    @field_serializer("created_at")
    def _serialize_created_at(self, value: datetime) -> str:
        return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
