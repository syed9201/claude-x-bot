"""Authentication endpoints: X OAuth2 login, callback, and status."""

from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.core.logger import logger
from app.db.database import get_db
from app.schemas.auth import AuthStatus
from app.services.oauth_flow import OAuthCallbackError, build_authorization_url, exchange_code_for_token
from app.services.token_manager import (
    X_PROVIDER,
    AuthenticationRequiredException,
    TokenManager,
    get_token_manager,
)
from app.utils.datetime import ensure_utc

router = APIRouter(prefix="/auth", tags=["auth"])


@router.get("/login")
async def start_x_login() -> RedirectResponse:
    """Redirect to X's OAuth2 consent screen to (re)authenticate the bot account."""
    return RedirectResponse(build_authorization_url())


@router.get("/callback")
async def x_oauth_callback(
    db: Annotated[Session, Depends(get_db)],
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> dict[str, str]:
    """Handle X's OAuth2 redirect: exchange the authorization code and persist the token."""
    if error is not None:
        logger.error(f"X OAuth2 authorization was denied or failed: error={error}")
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"X authorization failed: {error}")

    if code is None or state is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing 'code' or 'state' query parameter",
        )

    try:
        token = exchange_code_for_token(code=code, state=state, db=db)
    except OAuthCallbackError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return {"status": "authenticated", "provider": token.provider, "user_id": token.user_id or ""}


@router.get("/status", response_model=AuthStatus)
async def get_auth_status(
    token_manager: Annotated[TokenManager, Depends(get_token_manager)],
) -> AuthStatus:
    """Report the current X OAuth2 authentication state, refreshing the token first if expired."""
    try:
        token = token_manager.get_token_status()
    except AuthenticationRequiredException:
        return AuthStatus(
            authenticated=False,
            provider=X_PROVIDER,
            token_expires_at=None,
            refresh_available=False,
            expires_in_seconds=0,
        )

    expires_at = ensure_utc(token.expires_at)
    now = datetime.now(timezone.utc)
    expires_in_seconds = max(0, int((expires_at - now).total_seconds()))

    return AuthStatus(
        authenticated=bool(token.refresh_token),
        provider=token.provider,
        token_expires_at=expires_at,
        refresh_available=bool(token.refresh_token),
        expires_in_seconds=expires_in_seconds,
    )
