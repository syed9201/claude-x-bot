"""OAuth2 token management for the X (Twitter) API: validation and automatic refresh."""

from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from typing import Annotated

import httpx
from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.logger import logger
from app.db.database import get_db
from app.models.oauth_token import OAuthToken
from app.utils.datetime import ensure_utc

X_PROVIDER = "x"
X_TOKEN_URL = "https://api.x.com/2/oauth2/token"

REFRESH_LEEWAY = timedelta(seconds=30)
REFRESH_NETWORK_RETRIES = 2
DEFAULT_TOKEN_TTL = timedelta(seconds=7200)


class AuthenticationRequiredException(Exception):
    """Raised when the stored X OAuth2 credentials can no longer be refreshed automatically."""


class TokenManager:
    """Loads, validates, and automatically refreshes the stored X OAuth2 access token."""

    def __init__(self, db: Session, http_client: httpx.Client | None = None) -> None:
        self._db = db
        self._http_client = http_client or httpx.Client(timeout=10.0)
        self._owns_http_client = http_client is None

    def close(self) -> None:
        """Release the underlying HTTP client if this instance created it."""
        if self._owns_http_client:
            self._http_client.close()

    def get_valid_access_token(self, *, force: bool = False) -> str:
        """Return a currently valid access token, refreshing it first if necessary."""
        token = self._load_token()
        expires_at = ensure_utc(token.expires_at)
        logger.info(f"Access token loaded for provider={token.provider} (expires_at={expires_at.isoformat()})")

        if not force and self._is_valid(expires_at):
            return token.access_token

        if force:
            logger.warning(f"Forcing token refresh for provider={token.provider}")
        else:
            logger.warning(f"Access token expired for provider={token.provider} at {expires_at.isoformat()}")

        return self._refresh(token)

    def get_token_status(self) -> OAuthToken:
        """Return the current token, automatically refreshing it first if already expired.

        Unlike `get_valid_access_token()`, this applies no leeway: it refreshes exactly when
        `expires_in_seconds <= 0`, since it exists to answer "is this token valid right now"
        for the `/auth/status` endpoint.
        """
        token = self._load_token()

        now = datetime.now(timezone.utc)
        expires_at = ensure_utc(token.expires_at)
        expires_in_seconds = int((expires_at - now).total_seconds())

        logger.info(
            f"Token status check for provider={token.provider}: "
            f"current_utc={now.isoformat()}"
        )
        logger.info(
            f"Token status check for provider={token.provider}: "
            f"stored_expires_at={expires_at.isoformat()}, expires_in_seconds={expires_in_seconds}"
        )

        if expires_in_seconds > 0:
            logger.info(
                f"Token status check for provider={token.provider}: "
                f"token is still valid; no refresh needed"
            )
            return token

        logger.warning(
            f"Token status check for provider={token.provider}: "
            f"expires_in_seconds={expires_in_seconds} <= 0; refresh started"
        )
        try:
            self._refresh(token)
        except AuthenticationRequiredException:
            logger.error(
                f"Token status check for provider={token.provider}: "
                f"refresh failed; returning unauthenticated status"
            )
            raise

        logger.info(
            f"Token status check for provider={token.provider}: "
            f"refresh completed and token state updated"
        )
        return token

    def ensure_fresh(self, threshold: timedelta) -> bool:
        """Proactively refresh the token if it expires within ``threshold``.

        Returns True if a refresh was performed, False if the token is not yet close to expiry.
        """
        token = self._load_token()
        remaining = ensure_utc(token.expires_at) - datetime.now(timezone.utc)

        if remaining > threshold:
            logger.debug(
                f"Token for provider={token.provider} still fresh "
                f"({remaining.total_seconds():.0f}s remaining, threshold={threshold.total_seconds():.0f}s)"
            )
            return False

        logger.info(
            f"Proactive refresh triggered for provider={token.provider} "
            f"({remaining.total_seconds():.0f}s remaining, threshold={threshold.total_seconds():.0f}s)"
        )
        self._refresh(token)
        return True

    def _load_token(self) -> OAuthToken:
        token = self._db.scalar(select(OAuthToken).where(OAuthToken.provider == X_PROVIDER))
        if token is None:
            raise AuthenticationRequiredException(f"No stored OAuth2 token for provider={X_PROVIDER}")
        return token

    @staticmethod
    def _is_valid(expires_at: datetime) -> bool:
        return expires_at > datetime.now(timezone.utc) + REFRESH_LEEWAY

    def _refresh(self, token: OAuthToken) -> str:
        logger.info(f"X OAuth2 token refresh started for provider={token.provider}")

        try:
            payload = self._request_refresh(token.refresh_token)
        except AuthenticationRequiredException:
            logger.error(
                f"X OAuth2 token refresh failed for provider={token.provider}: "
                "refresh request rejected or revoked"
            )
            raise

        expires_in = int(payload.get("expires_in", DEFAULT_TOKEN_TTL.total_seconds()))
        token.access_token = payload["access_token"]
        token.refresh_token = payload.get("refresh_token", token.refresh_token)
        token.token_type = payload.get("token_type", token.token_type)
        token.scope = payload.get("scope", token.scope)
        token.expires_at = datetime.now(timezone.utc) + timedelta(seconds=expires_in)

        self._db.add(token)
        self._db.commit()
        self._db.refresh(token)

        logger.info(
            f"X OAuth2 token refresh completed for provider={token.provider}, "
            f"new access token persisted, new expiry={token.expires_at.isoformat()}"
        )
        return token.access_token

    def _request_refresh(self, refresh_token: str) -> dict[str, str]:
        response = self._post_with_retry(refresh_token)

        if response.status_code in (400, 401, 403):
            logger.error(
                f"X OAuth2 token endpoint rejected the refresh request with status={response.status_code}; "
                "the refresh token is invalid or has been revoked"
            )
            raise AuthenticationRequiredException("X refresh token is invalid or has been revoked")

        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            logger.error(f"X OAuth2 token endpoint returned an unexpected status={response.status_code}")
            raise AuthenticationRequiredException(
                "X OAuth2 token endpoint returned an unexpected error"
            ) from exc

        return response.json()

    def _post_with_retry(self, refresh_token: str) -> httpx.Response:
        last_exc: Exception | None = None

        for attempt in range(1, REFRESH_NETWORK_RETRIES + 1):
            try:
                return self._http_client.post(
                    X_TOKEN_URL,
                    data={
                        "grant_type": "refresh_token",
                        "refresh_token": refresh_token,
                        "client_id": settings.X_CLIENT_ID,
                    },
                    auth=(settings.X_CLIENT_ID, settings.X_CLIENT_SECRET),
                )
            except (httpx.TimeoutException, httpx.ConnectError) as exc:
                last_exc = exc
                logger.warning(
                    f"X OAuth2 token endpoint network error on attempt "
                    f"{attempt}/{REFRESH_NETWORK_RETRIES}: {exc!r}"
                )

        logger.error("X OAuth2 token endpoint unreachable after retry")
        raise AuthenticationRequiredException("X OAuth2 token endpoint is unreachable") from last_exc


def seed_initial_token_from_settings(db: Session) -> None:
    """Bootstrap the oauth_tokens table from application settings on first run.

    The current X OAuth2 access/refresh token pair lives in `.env` because it was obtained
    via a manual OAuth2 authorization performed outside this service. This seeds it into the
    database exactly once so the database becomes the source of truth and TokenManager can
    take over automatic refresh from here on.
    """
    existing = db.scalar(select(OAuthToken).where(OAuthToken.provider == X_PROVIDER))
    if existing is not None:
        return

    token = OAuthToken(
        provider=X_PROVIDER,
        user_id=None,
        access_token=settings.X_ACCESS_TOKEN,
        refresh_token=settings.X_REFRESH_TOKEN,
        token_type="bearer",
        scope="tweet.read users.read offline.access",
        expires_at=datetime.now(timezone.utc),
    )
    db.add(token)
    db.commit()
    logger.info(f"Seeded initial OAuth2 token for provider={X_PROVIDER} from application settings")


def get_token_manager(db: Annotated[Session, Depends(get_db)]) -> Generator[TokenManager, None, None]:
    """FastAPI dependency that provides a request-scoped TokenManager and closes its resources."""
    manager = TokenManager(db=db)
    try:
        yield manager
    finally:
        manager.close()
