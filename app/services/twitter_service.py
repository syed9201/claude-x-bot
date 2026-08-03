"""X (Twitter) API service built on Tweepy, authenticated via TokenManager."""

from collections.abc import Callable
from typing import Annotated, TypedDict, TypeVar

import tweepy
from fastapi import Depends

from app.core.logger import logger
from app.services.token_manager import TokenManager, get_token_manager

T = TypeVar("T")


class TwitterUserData(TypedDict):
    """Authenticated X user details returned by the service layer."""

    id: str
    username: str
    name: str


class TwitterServiceError(Exception):
    """Raised when the X API cannot fulfill a request for reasons other than authentication."""


class TwitterService:
    """X API operations. Always requests a fresh, valid access token via TokenManager."""

    def __init__(self, token_manager: TokenManager) -> None:
        self._token_manager = token_manager

    def get_my_user(self) -> TwitterUserData:
        """Return the authenticated user's id, username, and name."""
        return self._call_with_retry(self._fetch_me)

    def post_reply(self, *, tweet_id: str, text: str) -> str:
        """Post `text` to X as a reply to `tweet_id`. Returns the id of the newly created tweet."""
        return self._call_with_retry(lambda client: self._create_reply(client, tweet_id, text))

    def _call_with_retry(self, action: Callable[[tweepy.Client], T]) -> T:
        access_token = self._token_manager.get_valid_access_token()
        client = tweepy.Client(bearer_token=access_token)

        try:
            return action(client)
        except (tweepy.Unauthorized, tweepy.Forbidden) as exc:
            logger.warning(f"X API request unauthorized, retrying once after forced token refresh: {exc}")
            access_token = self._token_manager.get_valid_access_token(force=True)
            client = tweepy.Client(bearer_token=access_token)
            try:
                return action(client)
            except tweepy.TweepyException as retry_exc:
                logger.error(f"X API retry failed: {retry_exc}")
                raise TwitterServiceError(
                    "Unable to authenticate with the X API after token refresh"
                ) from retry_exc
        except tweepy.TweepyException as exc:
            logger.error(f"X API request failed: {exc}")
            raise TwitterServiceError("X API request failed") from exc

    @staticmethod
    def _fetch_me(client: tweepy.Client) -> TwitterUserData:
        response = client.get_me(user_auth=False)
        user = response.data
        if user is None:
            logger.error(f"X API returned no user data for get_me(): errors={response.errors}")
            raise TwitterServiceError("X API returned no user data")

        logger.info(f"Fetched authenticated X user @{user.username} (id={user.id})")
        return {"id": str(user.id), "username": user.username, "name": user.name}

    @staticmethod
    def _create_reply(client: tweepy.Client, tweet_id: str, text: str) -> str:
        response = client.create_tweet(text=text, in_reply_to_tweet_id=tweet_id, user_auth=False)
        data = response.data
        if not data or "id" not in data:
            logger.error(f"X API returned no data when posting reply to tweet {tweet_id}: errors={response.errors}")
            raise TwitterServiceError("X API returned no data when posting reply")

        posted_id = str(data["id"])
        logger.info(f"Posted reply to tweet {tweet_id} as new tweet {posted_id}")
        return posted_id


def get_twitter_service(
    token_manager: Annotated[TokenManager, Depends(get_token_manager)],
) -> TwitterService:
    """FastAPI dependency that provides a request-scoped TwitterService."""
    return TwitterService(token_manager=token_manager)
