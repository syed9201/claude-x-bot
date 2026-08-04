"""Pydantic schemas for development-only utility endpoints."""

from pydantic import BaseModel


class SeedReplyResponse(BaseModel):
    """Output of POST /dev/seed-reply."""

    draft_id: int
    queue_item_id: int
    tweet_id: str
    status: str
