"""MonitoredAccount ORM model: a football X account the Tweet Collection Engine
watches (Sprint 13A). Fully additive - independent of the existing `Tweet`
model and the existing `MonitorService`/`MonitorRule` engine, which this does
not modify or replace.
"""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.database import Base

DEFAULT_POLLING_INTERVAL_SECONDS = 60
DEFAULT_PRIORITY = 5


class MonitoredAccount(Base):
    """A single X account the football Tweet Collector polls for new tweets."""

    __tablename__ = "monitored_accounts"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(50), unique=True, nullable=False, index=True)
    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    polling_interval_seconds: Mapped[int] = mapped_column(
        Integer, nullable=False, default=DEFAULT_POLLING_INTERVAL_SECONDS
    )
    last_seen_tweet_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=DEFAULT_PRIORITY)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    def __repr__(self) -> str:
        return f"MonitoredAccount(id={self.id!r}, username={self.username!r}, enabled={self.enabled!r})"
