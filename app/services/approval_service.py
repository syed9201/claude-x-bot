"""Human approval workflow for Claude-generated reply drafts."""

from datetime import datetime, timezone
from typing import Annotated

from fastapi import Depends
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.logger import logger
from app.db.database import get_db
from app.models.post_queue import PostQueue
from app.models.reply_draft import ReplyDraft, ReplyDraftStatus
from app.models.reply_queue import QueueStatus, QueueType
from app.services.queue_service import QueueService

MAX_REPLY_LENGTH = 280


class DraftNotFoundError(Exception):
    """Raised when a reply draft id does not exist."""


class InvalidApprovalStateError(Exception):
    """Raised when an approval action is attempted on a draft that isn't pending."""


class ReplyTooLongError(Exception):
    """Raised when an edited reply exceeds the platform's character limit."""

    def __init__(self, length: int) -> None:
        self.length = length
        super().__init__(f"Reply is {length} characters, exceeding the {MAX_REPLY_LENGTH}-character limit")


class ApprovalService:
    """Reviews, approves, rejects, and edits reply drafts, and queues approved ones for posting."""

    def __init__(self, db: Session) -> None:
        self._db = db
        self._queue_service = QueueService(db)

    def list_pending(self) -> list[ReplyDraft]:
        """Return all drafts currently awaiting human review, newest first."""
        return list(
            self._db.scalars(
                select(ReplyDraft)
                .where(ReplyDraft.status == ReplyDraftStatus.PENDING)
                .order_by(ReplyDraft.created_at.desc(), ReplyDraft.id.desc())
            )
        )

    def list_drafts(
        self, *, status: ReplyDraftStatus | None = None, search: str | None = None, limit: int = 100
    ) -> list[ReplyDraft]:
        """Return reply drafts, newest first, optionally filtered by status and/or a text search
        against the reply text or the original tweet context embedded in the stored prompt."""
        stmt = select(ReplyDraft).order_by(ReplyDraft.created_at.desc(), ReplyDraft.id.desc())
        if status is not None:
            stmt = stmt.where(ReplyDraft.status == status)
        if search:
            pattern = f"%{search}%"
            stmt = stmt.where(or_(ReplyDraft.reply.ilike(pattern), ReplyDraft.prompt.ilike(pattern)))
        return list(self._db.scalars(stmt.limit(limit)))

    def list_history(self, *, limit: int = 20) -> list[ReplyDraft]:
        """Return drafts already acted on (approved, rejected, or posted), most recently
        actioned first. Falls back to `created_at` for rejected drafts, which don't carry
        their own action timestamp."""
        stmt = (
            select(ReplyDraft)
            .where(ReplyDraft.status != ReplyDraftStatus.PENDING)
            .order_by(func.coalesce(ReplyDraft.approved_at, ReplyDraft.created_at).desc(), ReplyDraft.id.desc())
            .limit(limit)
        )
        return list(self._db.scalars(stmt))

    def get(self, draft_id: int) -> ReplyDraft:
        """Return a single draft by id."""
        draft = self._db.get(ReplyDraft, draft_id)
        if draft is None:
            raise DraftNotFoundError(f"Reply draft {draft_id} not found")
        return draft

    def approve_reply(self, reply_id: int, *, approved_by: str) -> ReplyDraft:
        """Approve a pending draft and move it into the post/outgoing queues."""
        draft = self.get(reply_id)
        self._require_pending(draft)

        now = datetime.now(timezone.utc)
        draft.status = ReplyDraftStatus.APPROVED
        draft.approved_by = approved_by
        draft.approved_at = now

        queue_entry = PostQueue(draft_id=draft.id, tweet_id=draft.tweet_id, reply_text=draft.reply)
        self._db.add(queue_entry)
        self._db.commit()
        self._db.refresh(draft)

        self._resolve_approval_queue_entry(draft.id)
        self._queue_service.enqueue(QueueType.OUTGOING, tweet_id=draft.tweet_id, reply_id=draft.id)

        logger.info(f"Reply draft {draft.id} approved by={approved_by!r}")
        logger.info(f"Reply draft {draft.id} queued for posting (post_queue_id={queue_entry.id})")
        return draft

    def reject_reply(self, reply_id: int, *, reason: str) -> ReplyDraft:
        """Reject a pending draft, recording why."""
        draft = self.get(reply_id)
        self._require_pending(draft)

        draft.status = ReplyDraftStatus.REJECTED
        draft.rejection_reason = reason
        self._db.commit()
        self._db.refresh(draft)

        self._resolve_approval_queue_entry(draft.id)

        logger.info(f"Reply draft {draft.id} rejected: {reason!r}")
        return draft

    def _resolve_approval_queue_entry(self, draft_id: int) -> None:
        """Mark the pending approval-queue entry for this draft (if any) as completed."""
        approval_item = self._queue_service.find_latest_by_reply(QueueType.APPROVAL, draft_id)
        if approval_item is not None and approval_item.status != QueueStatus.COMPLETED:
            self._queue_service.complete(approval_item.id)

    def edit_reply(self, reply_id: int, *, new_text: str, edited_by: str) -> ReplyDraft:
        """Edit the text of a pending draft, ahead of approval."""
        if len(new_text) > MAX_REPLY_LENGTH:
            raise ReplyTooLongError(len(new_text))

        draft = self.get(reply_id)
        self._require_pending(draft)

        draft.reply = new_text
        draft.edited = True
        draft.edited_by = edited_by
        draft.edited_at = datetime.now(timezone.utc)
        self._db.commit()
        self._db.refresh(draft)

        logger.info(f"Reply draft {draft.id} edited by={edited_by!r}")
        return draft

    @staticmethod
    def _require_pending(draft: ReplyDraft) -> None:
        if draft.status != ReplyDraftStatus.PENDING:
            raise InvalidApprovalStateError(
                f"Reply draft {draft.id} is {draft.status.value}, expected pending"
            )


def get_approval_service(db: Annotated[Session, Depends(get_db)]) -> ApprovalService:
    """FastAPI dependency that provides a request-scoped ApprovalService."""
    return ApprovalService(db=db)
