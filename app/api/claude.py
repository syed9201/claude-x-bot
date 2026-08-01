"""Claude API debug endpoint."""

from typing import Annotated

from fastapi import APIRouter, Depends

from app.services.claude_service import ClaudeService, PromptBuilder, TweetContext, get_claude_service

router = APIRouter(prefix="/claude", tags=["claude"])


@router.get("/debug")
async def debug_claude_request(
    claude_service: Annotated[ClaudeService, Depends(get_claude_service)],
) -> dict[str, object]:
    """Run a single, non-retrying Claude request and report the exact request/response."""
    tweet = TweetContext(text="Chelsea sign a new striker.")
    system_prompt = PromptBuilder.build_system_prompt()
    user_prompt = PromptBuilder.build_user_prompt(tweet)

    result = claude_service.debug_complete(system_prompt=system_prompt, user_prompt=user_prompt)

    return {
        "endpoint": result.endpoint,
        "model": result.model,
        "status": result.http_status,
        "response": result.response_body,
    }
