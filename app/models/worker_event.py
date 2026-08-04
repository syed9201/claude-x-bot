"""WorkerEvent ORM model: an audit trail of everything the reply worker (and its
control panel) does — claims, posts, retries, dead-letters, mode changes, and
emergency stop/start — for the Worker Activity page (`/dashboard/worker`).
"""

from datetime import datetime

from sqlalchemy import DateTime, Float, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.database import Base


class WorkerEvent(Base):
    """A single logged worker or worker-control action, newest-first on the activity page."""

    __tablename__ = "worker_events"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    tweet_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    result: Mapped[str] = mapped_column(String(16), nullable=False)
    duration_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    mode: Mapped[str] = mapped_column(String(16), nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    actor: Mapped[str | None] = mapped_column(String(255), nullable=True)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)

    def __repr__(self) -> str:
        return f"WorkerEvent(id={self.id!r}, action={self.action!r}, result={self.result!r})"
