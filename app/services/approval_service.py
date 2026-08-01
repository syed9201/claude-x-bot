"""Human approval workflow for Claude-generated reply drafts."""

from datetime import datetime, timezone
from typing import Annotated

from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.logger import logger
from app.db.database import get_db
from app.models.post_queue import PostQueue
from app.models.reply_draft import ReplyDraft, ReplyDraftStatus


class DraftNotFoundError(Exception):
    """Raised when a reply draft id does not exist."""


class InvalidApprovalStateError(Exception):
    """Raised when an approval action is attempted on a draft that isn't pending."""


class ApprovalService:
    """Reviews, approves, rejects, and edits reply drafts, and queues approved ones for posting."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def list_pending(self) -> list[ReplyDraft]:
        """Return all drafts currently awaiting human review, newest first."""
        return list(
            self._db.scalars(
                select(ReplyDraft)
                .where(ReplyDraft.status == ReplyDraftStatus.PENDING)
                .order_by(ReplyDraft.created_at.desc())
            )
        )

    def get(self, draft_id: int) -> ReplyDraft:
        """Return a single draft by id."""
        draft = self._db.get(ReplyDraft, draft_id)
        if draft is None:
            raise DraftNotFoundError(f"Reply draft {draft_id} not found")
        return draft

    def approve(self, draft_id: int, *, approved_by: str) -> ReplyDraft:
        """Approve a pending draft and move it into the post queue."""
        draft = self.get(draft_id)
        self._require_pending(draft)

        now = datetime.now(timezone.utc)
        draft.status = ReplyDraftStatus.APPROVED
        draft.approved_by = approved_by
        draft.approved_at = now

        queue_entry = PostQueue(draft_id=draft.id, tweet_id=draft.tweet_id, reply_text=draft.reply)
        self._db.add(queue_entry)
        self._db.commit()
        self._db.refresh(draft)

        logger.info(f"Reply draft {draft.id} approved by={approved_by!r}")
        logger.info(f"Reply draft {draft.id} queued for posting (post_queue_id={queue_entry.id})")
        return draft

    def reject(self, draft_id: int) -> ReplyDraft:
        """Reject a pending draft."""
        draft = self.get(draft_id)
        self._require_pending(draft)

        draft.status = ReplyDraftStatus.REJECTED
        self._db.commit()
        self._db.refresh(draft)

        logger.info(f"Reply draft {draft.id} rejected")
        return draft

    def edit(self, draft_id: int, *, new_reply: str) -> ReplyDraft:
        """Edit the text of a pending draft, ahead of approval."""
        draft = self.get(draft_id)
        self._require_pending(draft)

        draft.reply = new_reply
        draft.edited = True
        draft.edited_at = datetime.now(timezone.utc)
        self._db.commit()
        self._db.refresh(draft)

        logger.info(f"Reply draft {draft.id} edited")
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
