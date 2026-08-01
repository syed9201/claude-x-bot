"""Reply ORM model: Claude-generated replies to ingested tweets."""

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, DateTime, ForeignKey, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.database import Base

if TYPE_CHECKING:
    from app.models.tweet import Tweet


class Reply(Base):
    """A Claude-generated reply drafted for a tweet, pending approval and posting."""

    __tablename__ = "replies"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    tweet_id: Mapped[int] = mapped_column(
        ForeignKey("tweets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    reply_text: Mapped[str] = mapped_column(Text, nullable=False)
    claude_model: Mapped[str] = mapped_column(String(64), nullable=False)
    approved: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    posted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    reply_tweet_id: Mapped[str | None] = mapped_column(String(32), unique=True, nullable=True)
    created_on: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_on: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    tweet: Mapped["Tweet"] = relationship(back_populates="replies")

    def __repr__(self) -> str:
        return f"Reply(id={self.id!r}, tweet_id={self.tweet_id!r}, posted={self.posted!r})"
