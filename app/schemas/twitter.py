"""Pydantic schemas for X (Twitter) API responses."""

from pydantic import BaseModel


class TwitterUser(BaseModel):
    """Authenticated X user details."""

    id: str
    username: str
    name: str
