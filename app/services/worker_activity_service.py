"""WorkerActivityService: the reply worker's audit trail (`worker_events`).

Every worker action worth showing on `/dashboard/worker` — a claim, a post
(dry-run or live), a retry, a dead-letter, a mode change, an emergency stop/start,
or a bulk retry — is logged here in addition to the usual loguru logging, so the
Worker Activity page can show the last 100 events without scraping log files.
"""

from typing import Annotated

from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.models.worker_event import WorkerEvent

DEFAULT_ACTIVITY_LIMIT = 100


class WorkerActivityService:
    """Records and lists reply-worker activity events."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def log(
        self,
        *,
        action: str,
        result: str,
        mode: str,
        tweet_id: str | None = None,
        duration_ms: float | None = None,
        error: str | None = None,
        actor: str | None = None,
        detail: str | None = None,
    ) -> WorkerEvent:
        """Record a single worker (or worker-control) event."""
        event = WorkerEvent(
            action=action,
            tweet_id=tweet_id,
            result=result,
            duration_ms=duration_ms,
            mode=mode,
            error=error,
            actor=actor,
            detail=detail,
        )
        self._db.add(event)
        self._db.commit()
        self._db.refresh(event)
        return event

    def list_recent(self, limit: int = DEFAULT_ACTIVITY_LIMIT) -> list[WorkerEvent]:
        """Return the most recent worker events, newest first."""
        stmt = select(WorkerEvent).order_by(WorkerEvent.created_at.desc(), WorkerEvent.id.desc()).limit(limit)
        return list(self._db.scalars(stmt))


def get_worker_activity_service(db: Annotated[Session, Depends(get_db)]) -> WorkerActivityService:
    """FastAPI dependency that provides a request-scoped WorkerActivityService."""
    return WorkerActivityService(db=db)
