"""Tweet monitoring control and inspection endpoints."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.models.tweet import Tweet
from app.schemas.monitor import MonitorDebugResponse, MonitoredTweet, MonitorStatusResponse, PollResponse
from app.services.monitor_service import MonitorController, get_monitor_controller
from app.services.token_manager import TokenManager, get_token_manager
from app.utils.datetime import ensure_utc

router = APIRouter(prefix="/monitor", tags=["monitor"])


def _to_status_response(controller: MonitorController) -> MonitorStatusResponse:
    stats = controller.status()
    return MonitorStatusResponse(
        running=stats.running,
        last_poll=stats.last_poll,
        tweets_collected=stats.tweets_collected,
        duplicates_skipped=stats.duplicates_skipped,
    )


@router.post("/start", response_model=MonitorStatusResponse)
async def start_monitoring(
    controller: Annotated[MonitorController, Depends(get_monitor_controller)],
) -> MonitorStatusResponse:
    """Enable tweet monitoring. The background scheduler polls every 60 seconds while running."""
    controller.start()
    return _to_status_response(controller)


@router.post("/stop", response_model=MonitorStatusResponse)
async def stop_monitoring(
    controller: Annotated[MonitorController, Depends(get_monitor_controller)],
) -> MonitorStatusResponse:
    """Disable tweet monitoring."""
    controller.stop()
    return _to_status_response(controller)


@router.post("/poll", response_model=PollResponse)
async def trigger_poll(
    controller: Annotated[MonitorController, Depends(get_monitor_controller)],
    db: Annotated[Session, Depends(get_db)],
    token_manager: Annotated[TokenManager, Depends(get_token_manager)],
) -> PollResponse:
    """Manually run one polling cycle immediately, regardless of the running/stopped state."""
    result = controller.poll_once(db=db, token_manager=token_manager)
    return PollResponse(success=result.success, tweets_found=result.tweets_found, tweets_saved=result.tweets_saved)


@router.get("/debug", response_model=MonitorDebugResponse)
async def debug_monitor_search(
    controller: Annotated[MonitorController, Depends(get_monitor_controller)],
    token_manager: Annotated[TokenManager, Depends(get_token_manager)],
) -> MonitorDebugResponse:
    """Run one raw, non-persisting search request and report the exact request/response."""
    result = controller.debug_search(token_manager=token_manager)
    return MonitorDebugResponse(
        endpoint=result.endpoint,
        query=result.query,
        http_status=result.http_status,
        response_body=result.response_body,
        authorization_header_present=result.authorization_header_present,
        rate_limit_limit=result.rate_limit_limit,
        rate_limit_remaining=result.rate_limit_remaining,
        rate_limit_reset=result.rate_limit_reset,
        error_body=result.error_body,
    )


@router.get("/status", response_model=MonitorStatusResponse)
async def get_monitor_status(
    controller: Annotated[MonitorController, Depends(get_monitor_controller)],
) -> MonitorStatusResponse:
    """Report whether monitoring is running and cumulative collection stats."""
    return _to_status_response(controller)


@router.get("/tweets", response_model=list[MonitoredTweet])
async def list_monitored_tweets(
    db: Annotated[Session, Depends(get_db)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[MonitoredTweet]:
    """Return the most recently ingested tweets."""
    tweets = db.scalars(select(Tweet).order_by(Tweet.created_at.desc()).limit(limit)).all()

    return [
        MonitoredTweet(
            tweet_id=tweet.tweet_id,
            author_id=tweet.author_id,
            author_username=tweet.author_username,
            text=tweet.text,
            language=tweet.language,
            conversation_id=tweet.conversation_id,
            created_at=ensure_utc(tweet.created_at),
            processed=tweet.processed,
        )
        for tweet in tweets
    ]
