"""ReplyQueue ORM model: the queue engine backing all tweet processing.

Every tweet processed by this service moves through `reply_queue` rows rather
than being handled inline: an incoming tweet is queued for reply generation,
the generated draft is queued for human approval, and an approved draft is
queued for posting to X. `queue_type` identifies which of those lanes a row
belongs to; `status` tracks that row's own lifecycle within its lane.
"""

import enum
from datetime import datetime

from sqlalchemy import DateTime, Enum, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.database import Base


class QueueType(str, enum.Enum):
    """Which processing lane a queue item belongs to."""

    INCOMING = "incoming"
    APPROVAL = "approval"
    OUTGOING = "outgoing"
    FAILED = "failed"


class QueueStatus(str, enum.Enum):
    """Lifecycle status of a single queue item within its lane."""

    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class ReplyQueueItem(Base):
    """A single unit of queued work moving through the incoming -> approval -> outgoing pipeline."""

    __tablename__ = "reply_queue"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    queue_type: Mapped[QueueType] = mapped_column(
        Enum(QueueType, native_enum=False, length=20), nullable=False, index=True
    )
    tweet_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    reply_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    status: Mapped[QueueStatus] = mapped_column(
        Enum(QueueStatus, native_enum=False, length=20),
        default=QueueStatus.PENDING,
        nullable=False,
        index=True,
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    scheduled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    def __repr__(self) -> str:
        return (
            f"ReplyQueueItem(id={self.id!r}, queue_type={self.queue_type!r}, "
            f"status={self.status!r}, attempts={self.attempts!r})"
        )
