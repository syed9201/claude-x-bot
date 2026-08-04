"""Development-only utility endpoints.

Mounted only when `ENVIRONMENT == "development"` (see `app/api/router.py`); the
handler below also refuses to run if reached any other way, so there's no path
by which this can mutate a production database.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.logger import logger
from app.db.database import get_db
from app.models.reply_draft import ReplyDraft, ReplyDraftStatus
from app.models.reply_queue import QueueType
from app.schemas.dev import SeedReplyResponse
from app.services.claude_service import DEFAULT_CLAUDE_MODEL, PromptBuilder, TweetContext
from app.services.queue_service import QueueService

router = APIRouter(prefix="/dev", tags=["dev"])

SEED_TWEET_ID = "test-123"
SEED_TWEET_TEXT = "Chelsea sign a new striker."
SEED_REPLY_TEXT = "Exciting signing! Looking forward to seeing him in action."


@router.post("/seed-reply", response_model=SeedReplyResponse)
async def seed_reply(db: Annotated[Session, Depends(get_db)]) -> SeedReplyResponse:
    """Create one pending ReplyDraft, plus its approval-queue entry, for manual testing."""
    if settings.ENVIRONMENT != "development":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")

    tweet = TweetContext(text=SEED_TWEET_TEXT, tweet_id=SEED_TWEET_ID)
    prompt = f"{PromptBuilder.build_system_prompt()}\n\n{PromptBuilder.build_user_prompt(tweet)}"

    draft = ReplyDraft(
        tweet_id=SEED_TWEET_ID,
        prompt=prompt,
        reply=SEED_REPLY_TEXT,
        model=DEFAULT_CLAUDE_MODEL,
        tokens_input=0,
        tokens_output=0,
        cost_estimate=0.0,
        status=ReplyDraftStatus.PENDING,
    )
    db.add(draft)
    db.commit()
    db.refresh(draft)

    queue_item = QueueService(db).enqueue(QueueType.APPROVAL, tweet_id=SEED_TWEET_ID, reply_id=draft.id)

    logger.warning(
        f"[dev] Seeded test reply draft_id={draft.id} tweet_id={SEED_TWEET_ID!r} "
        f"(approval queue_item_id={queue_item.id})"
    )
    return SeedReplyResponse(
        draft_id=draft.id,
        queue_item_id=queue_item.id,
        tweet_id=SEED_TWEET_ID,
        status=draft.status.value,
    )
