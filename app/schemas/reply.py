"""Pydantic schemas for reply generation endpoints."""

from datetime import datetime, timezone

from pydantic import BaseModel, field_serializer


class ReplyGenerateRequest(BaseModel):
    """Input to POST /reply/generate."""

    tweet: str
    author: str | None = None
    language: str | None = None
    conversation_context: str | None = None
    tweet_id: str | None = None


class ReplyGenerateResponse(BaseModel):
    """Output of POST /reply/generate."""

    reply: str


class ReplyDraftResponse(BaseModel):
    """A single stored reply draft, as returned by GET /reply/drafts and the approval endpoints."""

    id: int
    tweet_id: str | None
    prompt: str
    reply: str
    model: str
    tokens_input: int
    tokens_output: int
    cost_estimate: float
    status: str
    approved_by: str | None
    approved_at: datetime | None
    rejection_reason: str | None
    edited: bool
    edited_by: str | None
    edited_at: datetime | None
    created_at: datetime

    @field_serializer("approved_at", "edited_at", "created_at")
    def _serialize_timestamp(self, value: datetime | None) -> str | None:
        if value is None:
            return None
        return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
