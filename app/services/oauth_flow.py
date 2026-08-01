"""X (Twitter) OAuth2 Authorization Code + PKCE login flow.

Handles the interactive, one-time (or re-run-when-revoked) authorization that
TokenManager's automatic refresh depends on: building the redirect to X's
consent screen, and exchanging the returned authorization code for the first
access/refresh token pair, which is persisted to `oauth_tokens`.
"""

import base64
import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.logger import logger
from app.models.oauth_token import OAuthToken
from app.services.token_manager import DEFAULT_TOKEN_TTL, X_PROVIDER, X_TOKEN_URL

X_AUTHORIZE_URL = "https://x.com/i/oauth2/authorize"
X_USERS_ME_URL = "https://api.x.com/2/users/me"
X_LOGIN_SCOPES = "tweet.read tweet.write users.read offline.access"

PENDING_AUTHORIZATION_TTL = timedelta(minutes=10)

# state -> (code_verifier, created_at). Kept in memory: the login round trip is a short,
# interactive redirect-to-X-and-back, not something that needs to survive a restart.
_pending_authorizations: dict[str, tuple[str, datetime]] = {}


class OAuthCallbackError(Exception):
    """Raised when the X OAuth2 authorization code callback cannot be completed."""


def _purge_expired_authorizations() -> None:
    now = datetime.now(timezone.utc)
    expired = [
        state
        for state, (_, created_at) in _pending_authorizations.items()
        if now - created_at > PENDING_AUTHORIZATION_TTL
    ]
    for state in expired:
        del _pending_authorizations[state]


def _generate_pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


def build_authorization_url() -> str:
    """Build the X OAuth2 consent-screen URL and remember this login attempt's PKCE verifier."""
    _purge_expired_authorizations()

    verifier, challenge = _generate_pkce_pair()
    state = secrets.token_urlsafe(32)
    _pending_authorizations[state] = (verifier, datetime.now(timezone.utc))

    params = {
        "response_type": "code",
        "client_id": settings.X_CLIENT_ID,
        "redirect_uri": settings.X_REDIRECT_URI,
        "scope": X_LOGIN_SCOPES,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    logger.info(f"Built X OAuth2 authorization URL for provider={X_PROVIDER}")
    return f"{X_AUTHORIZE_URL}?{urlencode(params)}"


def exchange_code_for_token(
    *, code: str, state: str, db: Session, http_client: httpx.Client | None = None
) -> OAuthToken:
    """Exchange an authorization code for tokens and persist them as the active provider token."""
    _purge_expired_authorizations()
    pending = _pending_authorizations.pop(state, None)
    if pending is None:
        logger.error("X OAuth2 callback received with an unknown or expired 'state'")
        raise OAuthCallbackError("Invalid or expired OAuth2 state; please restart the login flow")

    code_verifier, _ = pending
    client = http_client or httpx.Client(timeout=10.0)
    owns_client = http_client is None

    try:
        logger.info(f"Exchanging X OAuth2 authorization code for provider={X_PROVIDER}")
        try:
            response = client.post(
                X_TOKEN_URL,
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": settings.X_REDIRECT_URI,
                    "code_verifier": code_verifier,
                    "client_id": settings.X_CLIENT_ID,
                },
                auth=(settings.X_CLIENT_ID, settings.X_CLIENT_SECRET),
            )
        except httpx.HTTPError as exc:
            logger.error(f"X OAuth2 code exchange request failed: {exc!r}")
            raise OAuthCallbackError("Could not reach the X OAuth2 token endpoint") from exc

        if response.status_code >= 400:
            logger.error(f"X OAuth2 code exchange rejected with status={response.status_code}")
            raise OAuthCallbackError("X rejected the authorization code exchange")

        payload = response.json()
        user_id = _resolve_user_id(client, payload["access_token"])
    finally:
        if owns_client:
            client.close()

    expires_in = int(payload.get("expires_in", DEFAULT_TOKEN_TTL.total_seconds()))
    token = db.scalar(select(OAuthToken).where(OAuthToken.provider == X_PROVIDER))
    if token is None:
        token = OAuthToken(provider=X_PROVIDER)

    token.user_id = user_id
    token.access_token = payload["access_token"]
    token.refresh_token = payload.get("refresh_token", "")
    token.token_type = payload.get("token_type", "bearer")
    token.scope = payload.get("scope", X_LOGIN_SCOPES)
    token.expires_at = datetime.now(timezone.utc) + timedelta(seconds=expires_in)

    db.add(token)
    db.commit()
    db.refresh(token)

    logger.info(
        f"Persisted X OAuth2 token for provider={X_PROVIDER}, user_id={user_id}, "
        f"expires_at={token.expires_at.isoformat()}"
    )
    return token


def _resolve_user_id(client: httpx.Client, access_token: str) -> str | None:
    try:
        response = client.get(X_USERS_ME_URL, headers={"Authorization": f"Bearer {access_token}"})
    except httpx.HTTPError as exc:
        logger.warning(f"Could not resolve X user id after authorization: {exc!r}")
        return None

    if response.status_code >= 400:
        logger.warning(f"Could not resolve X user id after authorization: status={response.status_code}")
        return None

    return response.json().get("data", {}).get("id")
