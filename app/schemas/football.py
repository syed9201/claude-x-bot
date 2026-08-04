"""Pydantic schemas for the Football Tweet Collection Engine endpoints (Sprint 13A)."""

from datetime import datetime, timezone

from pydantic import BaseModel, ConfigDict, Field, field_serializer

from app.models.keyword import KeywordCategory


def _serialize_dt(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class MonitoredAccountResponse(BaseModel):
    """A single monitored football X account."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    display_name: str
    enabled: bool
    polling_interval_seconds: int
    last_seen_tweet_id: str | None
    priority: int
    created_at: datetime
    updated_at: datetime

    @field_serializer("created_at", "updated_at")
    def _serialize_timestamps(self, value: datetime) -> str:
        return _serialize_dt(value)


class CreateMonitoredAccountRequest(BaseModel):
    """POST /football/accounts body."""

    username: str = Field(min_length=1, max_length=50)
    display_name: str = Field(min_length=1, max_length=255)
    enabled: bool = True
    polling_interval_seconds: int | None = Field(default=None, ge=5)
    priority: int | None = None


class UpdateMonitoredAccountRequest(BaseModel):
    """PATCH /football/accounts/{id} body - every field is optional (partial update)."""

    display_name: str | None = Field(default=None, min_length=1, max_length=255)
    enabled: bool | None = None
    polling_interval_seconds: int | None = Field(default=None, ge=5)
    priority: int | None = None


class KeywordResponse(BaseModel):
    """A single keyword the collector matches tweets against."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    keyword: str
    category: KeywordCategory
    enabled: bool
    priority: int
    created_at: datetime

    @field_serializer("created_at")
    def _serialize_created_at(self, value: datetime) -> str:
        return _serialize_dt(value)


class CreateKeywordRequest(BaseModel):
    """POST /football/keywords body."""

    keyword: str = Field(min_length=1, max_length=100)
    category: KeywordCategory
    enabled: bool = True
    priority: int | None = None


class UpdateKeywordRequest(BaseModel):
    """PATCH /football/keywords/{id} body - every field is optional (partial update)."""

    enabled: bool | None = None
    priority: int | None = None


class LastCollectedTweetResponse(BaseModel):
    """Summary of the most recently saved football tweet."""

    tweet_id: str
    account_username: str | None
    matched_keywords: str | None
    text: str | None
    collected_at: datetime

    @field_serializer("collected_at")
    def _serialize_collected_at(self, value: datetime) -> str:
        return _serialize_dt(value)


class FootballStatsResponse(BaseModel):
    """GET /football/stats - the Football Monitoring dashboard's summary cards."""

    total_monitored_accounts: int
    online_accounts: int
    tweets_collected_today: int
    keyword_matches_today: int
    queue_injected_today: int
    last_api_call_at: datetime | None
    rate_limit: str | None
    last_collected_tweet: LastCollectedTweetResponse | None

    @field_serializer("last_api_call_at")
    def _serialize_last_api_call_at(self, value: datetime | None) -> str | None:
        return _serialize_dt(value) if value is not None else None


class CollectionCycleResponse(BaseModel):
    """POST /football/collect - outcome of a manually triggered collection cycle."""

    accounts_polled: int
    tweets_fetched: int
    keyword_matches: int
    tweets_saved: int
    queue_injected: int
    rate_limited: bool
    aborted: bool
