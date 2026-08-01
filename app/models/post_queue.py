"""PostQueue ORM model: approved replies staged for posting to X.

Entries land here the moment a reply draft is approved. Nothing in this codebase
posts to X from this queue yet — a future posting worker consumes it.
"""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.database import Base


class PostQueue(Base):
    """An approved reply staged for posting."""

    __tablename__ = "post_queue"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    draft_id: Mapped[int] = mapped_column(
        ForeignKey("reply_drafts.id", ondelete="CASCADE"), nullable=False, unique=True, index=True
    )
    tweet_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    reply_text: Mapped[str] = mapped_column(Text, nullable=False)
    queued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    def __repr__(self) -> str:
        return f"PostQueue(id={self.id!r}, draft_id={self.draft_id!r})"
