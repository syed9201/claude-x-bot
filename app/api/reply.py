"""Reply generation and draft inspection endpoints."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.models.reply_draft import ReplyDraft
from app.schemas.reply import ReplyDraftResponse, ReplyGenerateRequest, ReplyGenerateResponse
from app.services.claude_service import ClaudeServiceError, TweetContext
from app.services.reply_service import ReplyService, UnsafeReplyError, get_reply_service
from app.utils.datetime import ensure_utc

router = APIRouter(prefix="/reply", tags=["reply"])


@router.post("/generate", response_model=ReplyGenerateResponse)
async def generate_reply(
    payload: ReplyGenerateRequest,
    reply_service: Annotated[ReplyService, Depends(get_reply_service)],
) -> ReplyGenerateResponse:
    """Generate a Claude reply for a tweet and persist the draft."""
    tweet = TweetContext(
        text=payload.tweet,
        author=payload.author,
        language=payload.language,
        conversation_context=payload.conversation_context,
        tweet_id=payload.tweet_id,
    )

    try:
        result = reply_service.generate_reply(tweet)
    except UnsafeReplyError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    except ClaudeServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail="Unable to generate a reply"
        ) from exc

    return ReplyGenerateResponse(reply=result.reply)


@router.get("/drafts", response_model=list[ReplyDraftResponse])
async def list_reply_drafts(
    db: Annotated[Session, Depends(get_db)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[ReplyDraftResponse]:
    """Return the most recently generated reply drafts."""
    drafts = db.scalars(
        select(ReplyDraft).order_by(ReplyDraft.created_at.desc(), ReplyDraft.id.desc()).limit(limit)
    ).all()

    return [draft_to_response(draft) for draft in drafts]


def draft_to_response(draft: ReplyDraft) -> ReplyDraftResponse:
    """Build the API response shape for a single ReplyDraft. Shared with the approval endpoints."""
    return ReplyDraftResponse(
        id=draft.id,
        tweet_id=draft.tweet_id,
        prompt=draft.prompt,
        reply=draft.reply,
        model=draft.model,
        tokens_input=draft.tokens_input,
        tokens_output=draft.tokens_output,
        cost_estimate=draft.cost_estimate,
        status=draft.status.value,
        approved_by=draft.approved_by,
        approved_at=ensure_utc(draft.approved_at) if draft.approved_at else None,
        rejection_reason=draft.rejection_reason,
        edited=draft.edited,
        edited_by=draft.edited_by,
        edited_at=ensure_utc(draft.edited_at) if draft.edited_at else None,
        created_at=ensure_utc(draft.created_at),
    )
