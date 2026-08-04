"""WorkerConfig ORM model: the runtime, DB-persisted configuration for the reply worker.

A single row (like `OAuthToken`'s one-row-per-provider pattern, but here just one row,
period). Replaces the static `DRY_RUN` environment variable — `ReplyWorkerService`
re-reads this row every processing cycle, so an operator can flip dry-run/live mode or
hit emergency stop without restarting the server.
"""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.database import Base


class WorkerConfig(Base):
    """The reply worker's current mode and pause state. Exactly one row ever exists."""

    __tablename__ = "worker_config"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    dry_run: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    paused: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    updated_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    paused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    paused_by: Mapped[str | None] = mapped_column(String(255), nullable=True)

    def __repr__(self) -> str:
        return f"WorkerConfig(id={self.id!r}, dry_run={self.dry_run!r}, paused={self.paused!r})"
