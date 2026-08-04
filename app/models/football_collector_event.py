"""FootballCollectorEvent ORM model: an audit trail of the Tweet Collection
Engine's activity (Sprint 13A) - API calls, keyword matches, saved tweets,
queue injections, and errors - for the Football Monitoring dashboard's
stats (total collected today, keyword matches, last API call, etc.).

Deliberately separate from the existing `WorkerEvent` table (the reply
worker's own activity log) and from the existing `Tweet` table, so this
sprint's stats never need to guess which engine (this one, or the existing
MonitorService) produced a given `Tweet` row - fully additive, mirrors the
proven `WorkerEvent` pattern from Sprint 9.5.
"""

from datetime import datetime

from sqlalchemy import DateTime, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.database import Base


class FootballCollectorEvent(Base):
    """A single logged Tweet Collection Engine action, newest-first on the
    Football Monitoring page."""

    __tablename__ = "football_collector_events"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )
    # "api_call" | "tweet_saved" | "queue_injected" | "rate_limited" | "error"
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    account_username: Mapped[str | None] = mapped_column(String(50), nullable=True)
    tweet_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    matched_keywords: Mapped[str | None] = mapped_column(String(255), nullable=True)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)

    def __repr__(self) -> str:
        return f"FootballCollectorEvent(id={self.id!r}, action={self.action!r}, tweet_id={self.tweet_id!r})"
