"""Tweet ORM model: source tweets ingested for reply processing."""

import enum
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, DateTime, Enum, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.database import Base

if TYPE_CHECKING:
    from app.models.reply import Reply


class ReplyStatus(str, enum.Enum):
    """Lifecycle status of a tweet's reply processing."""

    PENDING = "pending"
    REPLIED = "replied"
    SKIPPED = "skipped"
    FAILED = "failed"


class Tweet(Base):
    """A tweet ingested from the X API and tracked for reply processing."""

    __tablename__ = "tweets"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    tweet_id: Mapped[str] = mapped_column(String(32), unique=True, index=True, nullable=False)
    author_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    author_username: Mapped[str] = mapped_column(String(255), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    language: Mapped[str | None] = mapped_column(String(8), nullable=True)
    conversation_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    processed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    reply_status: Mapped[ReplyStatus] = mapped_column(
        Enum(ReplyStatus, native_enum=False, length=20),
        default=ReplyStatus.PENDING,
        nullable=False,
    )
    created_on: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_on: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    replies: Mapped[list["Reply"]] = relationship(back_populates="tweet", cascade="all, delete-orphan")

    def __repr__(self) -> str:
        return f"Tweet(id={self.id!r}, tweet_id={self.tweet_id!r}, reply_status={self.reply_status!r})"
