"""X (Twitter) API endpoints."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status

from app.schemas.twitter import TwitterUser
from app.services.token_manager import AuthenticationRequiredException
from app.services.twitter_service import TwitterService, TwitterServiceError, get_twitter_service

router = APIRouter(prefix="/twitter", tags=["twitter"])


@router.get("/me", response_model=TwitterUser)
async def get_authenticated_user(
    twitter_service: Annotated[TwitterService, Depends(get_twitter_service)],
) -> TwitterUser:
    """Return the authenticated X user's id, username, and name."""
    try:
        user = twitter_service.get_my_user()
    except AuthenticationRequiredException as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="X authentication required; the stored OAuth2 token could not be refreshed",
        ) from exc
    except TwitterServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Unable to fetch authenticated X user",
        ) from exc

    return TwitterUser(**user)
