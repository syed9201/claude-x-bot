"""Pydantic schemas for authentication status responses."""

from datetime import datetime, timezone

from pydantic import BaseModel, field_serializer


class AuthStatus(BaseModel):
    """Current OAuth2 authentication state for an external provider."""

    authenticated: bool
    provider: str
    token_expires_at: datetime | None
    refresh_available: bool
    expires_in_seconds: int

    @field_serializer("token_expires_at")
    def _serialize_token_expires_at(self, value: datetime | None) -> str | None:
        if value is None:
            return None
        return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
