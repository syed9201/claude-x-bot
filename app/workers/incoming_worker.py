"""Incoming worker: turns queued tweets into Claude reply drafts awaiting approval.

Consumes QueueType.INCOMING. For each claimed item: generate a Claude reply for
the referenced tweet, persist it as a ReplyDraft (handled by ReplyService), and
enqueue it onto QueueType.APPROVAL for human review. Transient failures (a
Claude API error) are retried by the queue with backoff; a tweet blocked by
the safety filter is a final outcome, not a retryable failure.
"""

import time

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.logger import logger
from app.db.database import SessionLocal
from app.models.reply_queue import QueueType, ReplyQueueItem
from app.models.tweet import Tweet
from app.services.claude_service import ClaudeService, ClaudeServiceError, TweetContext
from app.services.queue_service import QueueService
from app.services.reply_service import ReplyService, UnsafeReplyError

DEFAULT_BATCH_SIZE = 5


def process_incoming_queue(*, batch_size: int = DEFAULT_BATCH_SIZE) -> int:
    """Run one processing cycle over the incoming queue. Returns the number of items claimed."""
    db = SessionLocal()
    claude_service = ClaudeService(api_key=settings.ANTHROPIC_API_KEY)
    queue_service = QueueService(db)
    reply_service = ReplyService(db=db, claude_service=claude_service)

    try:
        items = queue_service.dequeue(QueueType.INCOMING, limit=batch_size)
        for item in items:
            _process_item(item, db=db, queue_service=queue_service, reply_service=reply_service)
        return len(items)
    finally:
        claude_service.close()
        db.close()


def _process_item(
    item: ReplyQueueItem, *, db: Session, queue_service: QueueService, reply_service: ReplyService
) -> None:
    start = time.perf_counter()

    if not item.tweet_id:
        queue_service.fail(item.id, "Incoming queue item is missing tweet_id")
        return

    tweet = db.scalar(select(Tweet).where(Tweet.tweet_id == item.tweet_id))
    if tweet is None:
        queue_service.fail(item.id, f"Tweet {item.tweet_id} not found")
        return

    tweet_context = TweetContext(
        text=tweet.text,
        author=tweet.author_username or None,
        language=tweet.language,
        tweet_id=tweet.tweet_id,
    )

    try:
        result = reply_service.generate_reply(tweet_context)
    except UnsafeReplyError as exc:
        latency_ms = (time.perf_counter() - start) * 1000
        logger.info(
            f"Incoming worker: draft for tweet {tweet.tweet_id} blocked by safety filter "
            f"({exc}), latency={latency_ms:.0f}ms"
        )
        tweet.processed = True
        db.commit()
        queue_service.complete(item.id)
        return
    except ClaudeServiceError as exc:
        queue_service.fail(item.id, str(exc))
        return

    queue_service.enqueue(QueueType.APPROVAL, tweet_id=tweet.tweet_id, reply_id=result.draft_id)

    tweet.processed = True
    db.commit()
    queue_service.complete(item.id)

    latency_ms = (time.perf_counter() - start) * 1000
    logger.info(
        f"Incoming worker: generated draft_id={result.draft_id} for tweet {tweet.tweet_id} "
        f"in {latency_ms:.0f}ms"
    )
