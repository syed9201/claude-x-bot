"""Keyword ORM model: a term the Tweet Collection Engine matches monitored
accounts' tweets against before saving/queuing them (Sprint 13A). Fully
additive - unrelated to any existing model.
"""

import enum
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Enum, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.database import Base

DEFAULT_PRIORITY = 5


class KeywordCategory(str, enum.Enum):
    """Which part of Sprint 13A's spec a seeded keyword came from - purely
    informational (grouping in the dashboard/API), never used to change
    matching behavior - every enabled keyword is matched the same way
    regardless of category."""

    TRANSFER = "transfer"
    COMPETITION = "competition"
    PLAYER = "player"
    CLUB = "club"


class Keyword(Base):
    """A single keyword/phrase; a tweet matching any enabled keyword (case-
    insensitive substring) is considered relevant and gets saved + queued."""

    __tablename__ = "keywords"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    keyword: Mapped[str] = mapped_column(String(100), unique=True, nullable=False, index=True)
    category: Mapped[KeywordCategory] = mapped_column(
        Enum(KeywordCategory, native_enum=False, length=20), nullable=False
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=DEFAULT_PRIORITY)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    def __repr__(self) -> str:
        return f"Keyword(id={self.id!r}, keyword={self.keyword!r}, category={self.category!r})"
