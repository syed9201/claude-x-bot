"""Football Tweet Collection Engine control and inspection endpoints (Sprint 13A)."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.schemas.football import (
    CollectionCycleResponse,
    CreateKeywordRequest,
    CreateMonitoredAccountRequest,
    FootballStatsResponse,
    KeywordResponse,
    LastCollectedTweetResponse,
    MonitoredAccountResponse,
    UpdateKeywordRequest,
    UpdateMonitoredAccountRequest,
)
from app.services.football_service import (
    AccountNotFoundError,
    DuplicateAccountError,
    DuplicateKeywordError,
    FootballService,
    KeywordNotFoundError,
    get_football_service,
)
from app.services.token_manager import TokenManager, get_token_manager
from app.services.tweet_collector_service import TweetCollectorService

router = APIRouter(prefix="/football", tags=["football"])


@router.get("/accounts", response_model=list[MonitoredAccountResponse])
async def list_accounts(
    football_service: Annotated[FootballService, Depends(get_football_service)],
) -> list[MonitoredAccountResponse]:
    """List every monitored football account."""
    return [MonitoredAccountResponse.model_validate(a) for a in football_service.list_accounts()]


@router.post("/accounts", response_model=MonitoredAccountResponse, status_code=status.HTTP_201_CREATED)
async def create_account(
    payload: CreateMonitoredAccountRequest,
    football_service: Annotated[FootballService, Depends(get_football_service)],
) -> MonitoredAccountResponse:
    """Add a new monitored football account."""
    try:
        account = football_service.create_account(
            username=payload.username,
            display_name=payload.display_name,
            enabled=payload.enabled,
            polling_interval_seconds=payload.polling_interval_seconds,
            priority=payload.priority,
        )
    except DuplicateAccountError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return MonitoredAccountResponse.model_validate(account)


@router.patch("/accounts/{account_id}", response_model=MonitoredAccountResponse)
async def update_account(
    account_id: int,
    payload: UpdateMonitoredAccountRequest,
    football_service: Annotated[FootballService, Depends(get_football_service)],
) -> MonitoredAccountResponse:
    """Edit a monitored account: enable/disable, change its polling interval, priority, or display name."""
    try:
        account = football_service.update_account(
            account_id,
            display_name=payload.display_name,
            enabled=payload.enabled,
            polling_interval_seconds=payload.polling_interval_seconds,
            priority=payload.priority,
        )
    except AccountNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return MonitoredAccountResponse.model_validate(account)


@router.delete("/accounts/{account_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_account(
    account_id: int,
    football_service: Annotated[FootballService, Depends(get_football_service)],
) -> None:
    """Remove a monitored football account."""
    try:
        football_service.delete_account(account_id)
    except AccountNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/keywords", response_model=list[KeywordResponse])
async def list_keywords(
    football_service: Annotated[FootballService, Depends(get_football_service)],
) -> list[KeywordResponse]:
    """List every keyword the collector matches tweets against."""
    return [KeywordResponse.model_validate(k) for k in football_service.list_keywords()]


@router.post("/keywords", response_model=KeywordResponse, status_code=status.HTTP_201_CREATED)
async def create_keyword(
    payload: CreateKeywordRequest,
    football_service: Annotated[FootballService, Depends(get_football_service)],
) -> KeywordResponse:
    """Add a new keyword."""
    try:
        keyword = football_service.create_keyword(
            keyword=payload.keyword, category=payload.category, enabled=payload.enabled, priority=payload.priority
        )
    except DuplicateKeywordError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return KeywordResponse.model_validate(keyword)


@router.patch("/keywords/{keyword_id}", response_model=KeywordResponse)
async def update_keyword(
    keyword_id: int,
    payload: UpdateKeywordRequest,
    football_service: Annotated[FootballService, Depends(get_football_service)],
) -> KeywordResponse:
    """Enable/disable a keyword or change its priority."""
    try:
        keyword = football_service.update_keyword(keyword_id, enabled=payload.enabled, priority=payload.priority)
    except KeywordNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return KeywordResponse.model_validate(keyword)


@router.delete("/keywords/{keyword_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_keyword(
    keyword_id: int,
    football_service: Annotated[FootballService, Depends(get_football_service)],
) -> None:
    """Remove a keyword."""
    try:
        football_service.delete_keyword(keyword_id)
    except KeywordNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/stats", response_model=FootballStatsResponse)
async def get_stats(
    football_service: Annotated[FootballService, Depends(get_football_service)],
) -> FootballStatsResponse:
    """Return the Football Monitoring dashboard's summary stats."""
    stats = football_service.get_stats()
    return FootballStatsResponse(
        total_monitored_accounts=stats.total_monitored_accounts,
        online_accounts=stats.online_accounts,
        tweets_collected_today=stats.tweets_collected_today,
        keyword_matches_today=stats.keyword_matches_today,
        queue_injected_today=stats.queue_injected_today,
        last_api_call_at=stats.last_api_call_at,
        rate_limit=stats.rate_limit,
        last_collected_tweet=(
            LastCollectedTweetResponse(
                tweet_id=stats.last_collected_tweet.tweet_id,
                account_username=stats.last_collected_tweet.account_username,
                matched_keywords=stats.last_collected_tweet.matched_keywords,
                text=stats.last_collected_tweet.text,
                collected_at=stats.last_collected_tweet.collected_at,
            )
            if stats.last_collected_tweet is not None
            else None
        ),
    )


@router.post("/collect", response_model=CollectionCycleResponse)
async def trigger_collection(
    db: Annotated[Session, Depends(get_db)],
    token_manager: Annotated[TokenManager, Depends(get_token_manager)],
    force: Annotated[bool, Query(description="Poll every enabled account, ignoring each account's due-time")] = True,
) -> CollectionCycleResponse:
    """Manually run one football tweet collection cycle immediately."""
    service = TweetCollectorService(db=db, token_manager=token_manager)
    try:
        stats = service.run_cycle(force=force)
    finally:
        service.close()

    return CollectionCycleResponse(
        accounts_polled=stats.accounts_polled,
        tweets_fetched=stats.tweets_fetched,
        keyword_matches=stats.keyword_matches,
        tweets_saved=stats.tweets_saved,
        queue_injected=stats.queue_injected,
        rate_limited=stats.rate_limited,
        aborted=stats.aborted,
    )
