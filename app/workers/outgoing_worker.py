"""Outgoing worker: posts approved reply drafts to X.

Consumes QueueType.OUTGOING (populated by ApprovalService when a draft is
approved). For each claimed item: look up the approved ReplyDraft, post it as
a reply to its source tweet via TwitterService, and mark the draft POSTED.
Transient failures (rate limits, network errors, X API 5xx) are retried by
the queue with backoff; a missing/unapproved draft is a permanent failure.
"""

import time

from sqlalchemy.orm import Session

from app.core.logger import logger
from app.db.database import SessionLocal
from app.models.reply_draft import ReplyDraft, ReplyDraftStatus
from app.models.reply_queue import QueueType, ReplyQueueItem
from app.services.queue_service import QueueService
from app.services.token_manager import TokenManager
from app.services.twitter_service import TwitterService, TwitterServiceError

DEFAULT_BATCH_SIZE = 5


def process_outgoing_queue(*, batch_size: int = DEFAULT_BATCH_SIZE) -> int:
    """Run one processing cycle over the outgoing queue. Returns the number of items claimed."""
    db = SessionLocal()
    token_manager = TokenManager(db=db)
    twitter_service = TwitterService(token_manager=token_manager)
    queue_service = QueueService(db)

    try:
        items = queue_service.dequeue(QueueType.OUTGOING, limit=batch_size)
        for item in items:
            _process_item(item, db=db, queue_service=queue_service, twitter_service=twitter_service)
        return len(items)
    finally:
        token_manager.close()
        db.close()


def _process_item(
    item: ReplyQueueItem, *, db: Session, queue_service: QueueService, twitter_service: TwitterService
) -> None:
    start = time.perf_counter()

    if item.reply_id is None:
        queue_service.fail(item.id, "Outgoing queue item is missing reply_id")
        return

    draft = db.get(ReplyDraft, item.reply_id)
    if draft is None:
        queue_service.fail(item.id, f"Reply draft {item.reply_id} not found")
        return

    if draft.status != ReplyDraftStatus.APPROVED:
        queue_service.fail(item.id, f"Reply draft {draft.id} is {draft.status.value}, expected approved")
        return

    if not item.tweet_id:
        queue_service.fail(item.id, f"Reply draft {draft.id} has no source tweet_id to reply to")
        return

    try:
        posted_id = twitter_service.post_reply(tweet_id=item.tweet_id, text=draft.reply)
    except TwitterServiceError as exc:
        queue_service.fail(item.id, str(exc))
        return

    draft.status = ReplyDraftStatus.POSTED
    db.commit()
    queue_service.complete(item.id)

    latency_ms = (time.perf_counter() - start) * 1000
    logger.info(
        f"Outgoing worker: posted draft_id={draft.id} as tweet {posted_id} "
        f"in reply to {item.tweet_id} in {latency_ms:.0f}ms"
    )
