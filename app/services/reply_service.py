"""Reply generation orchestration: prompt building, Claude call, safety check, persistence."""

from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends
from sqlalchemy.orm import Session

from app.core.logger import logger
from app.db.database import get_db
from app.models.reply_draft import ReplyDraft, ReplyDraftStatus
from app.services.claude_service import ClaudeService, PromptBuilder, TweetContext, get_claude_service
from app.services.safety_filter import find_safety_violation


class UnsafeReplyError(Exception):
    """Raised when a generated reply is blocked by the content safety filter."""

    def __init__(self, category: str) -> None:
        self.category = category
        super().__init__(f"Generated reply blocked by safety filter: category={category}")


@dataclass
class GeneratedReply:
    """A generated reply that passed the safety filter, with its persisted draft id."""

    reply: str
    draft_id: int


class ReplyService:
    """Generates, safety-checks, and persists Claude replies for tweets."""

    def __init__(self, db: Session, claude_service: ClaudeService) -> None:
        self._db = db
        self._claude_service = claude_service

    def generate_reply(self, tweet: TweetContext) -> GeneratedReply:
        """Generate a reply for `tweet`. The attempt is persisted regardless of outcome."""
        system_prompt = PromptBuilder.build_system_prompt()
        user_prompt = PromptBuilder.build_user_prompt(tweet)

        completion = self._claude_service.complete(system_prompt=system_prompt, user_prompt=user_prompt)

        violation = find_safety_violation(completion.text)
        status = ReplyDraftStatus.REJECTED if violation else ReplyDraftStatus.PENDING

        draft = ReplyDraft(
            tweet_id=tweet.tweet_id,
            prompt=f"{system_prompt}\n\n{user_prompt}",
            reply=completion.text,
            model=completion.model,
            tokens_input=completion.tokens_input,
            tokens_output=completion.tokens_output,
            cost_estimate=completion.cost_estimate,
            latency_ms=completion.latency_ms,
            status=status,
        )
        self._db.add(draft)
        self._db.commit()
        self._db.refresh(draft)

        if violation:
            logger.warning(
                f"Generated reply blocked by safety filter (category={violation}), draft_id={draft.id}"
            )
            raise UnsafeReplyError(violation)

        logger.info(f"Generated reply persisted as draft_id={draft.id}")
        return GeneratedReply(reply=completion.text, draft_id=draft.id)


def get_reply_service(
    db: Annotated[Session, Depends(get_db)],
    claude_service: Annotated[ClaudeService, Depends(get_claude_service)],
) -> ReplyService:
    """FastAPI dependency that provides a request-scoped ReplyService."""
    return ReplyService(db=db, claude_service=claude_service)
