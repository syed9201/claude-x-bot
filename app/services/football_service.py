"""Football service: CRUD for monitored accounts/keywords and the aggregated
stats behind the Football Monitoring dashboard (Sprint 13A Part 7).

Read/write-only against the new Sprint 13A tables - never touches `Tweet`
except to look up display text for the "last collected tweet" stat, and never
touches the queue engine.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Annotated

from fastapi import Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.models.football_collector_event import FootballCollectorEvent
from app.models.keyword import Keyword, KeywordCategory
from app.models.monitored_account import MonitoredAccount
from app.models.tweet import Tweet
from app.utils.datetime import ensure_utc


class AccountNotFoundError(Exception):
    """Raised when a `monitored_accounts` id does not exist."""


class DuplicateAccountError(Exception):
    """Raised when creating a monitored account whose username already exists."""


class KeywordNotFoundError(Exception):
    """Raised when a `keywords` id does not exist."""


class DuplicateKeywordError(Exception):
    """Raised when creating a keyword that already exists."""


@dataclass
class LastCollectedTweet:
    """The most recently saved football tweet, for the dashboard's summary card."""

    tweet_id: str
    account_username: str | None
    matched_keywords: str | None
    text: str | None
    collected_at: datetime


@dataclass
class FootballStats:
    """Everything Sprint 13A Part 7's Football Monitoring dashboard page shows."""

    total_monitored_accounts: int
    online_accounts: int
    tweets_collected_today: int
    keyword_matches_today: int
    queue_injected_today: int
    last_api_call_at: datetime | None
    rate_limit: str | None
    last_collected_tweet: LastCollectedTweet | None


class FootballService:
    """CRUD for monitored accounts/keywords, plus the dashboard's aggregated stats."""

    def __init__(self, db: Session) -> None:
        self._db = db

    # -- monitored accounts --------------------------------------------------

    def list_accounts(self) -> list[MonitoredAccount]:
        return list(
            self._db.scalars(
                select(MonitoredAccount).order_by(MonitoredAccount.priority.desc(), MonitoredAccount.username)
            ).all()
        )

    def create_account(
        self,
        *,
        username: str,
        display_name: str,
        enabled: bool = True,
        polling_interval_seconds: int | None = None,
        priority: int | None = None,
    ) -> MonitoredAccount:
        if self._db.scalar(select(MonitoredAccount).where(MonitoredAccount.username == username)) is not None:
            raise DuplicateAccountError(f"Monitored account already exists: {username}")

        account = MonitoredAccount(username=username, display_name=display_name, enabled=enabled)
        if polling_interval_seconds is not None:
            account.polling_interval_seconds = polling_interval_seconds
        if priority is not None:
            account.priority = priority

        self._db.add(account)
        self._db.commit()
        self._db.refresh(account)
        return account

    def update_account(
        self,
        account_id: int,
        *,
        display_name: str | None = None,
        enabled: bool | None = None,
        polling_interval_seconds: int | None = None,
        priority: int | None = None,
    ) -> MonitoredAccount:
        account = self._db.get(MonitoredAccount, account_id)
        if account is None:
            raise AccountNotFoundError(f"Monitored account not found: id={account_id}")

        if display_name is not None:
            account.display_name = display_name
        if enabled is not None:
            account.enabled = enabled
        if polling_interval_seconds is not None:
            account.polling_interval_seconds = polling_interval_seconds
        if priority is not None:
            account.priority = priority

        self._db.commit()
        self._db.refresh(account)
        return account

    def delete_account(self, account_id: int) -> None:
        account = self._db.get(MonitoredAccount, account_id)
        if account is None:
            raise AccountNotFoundError(f"Monitored account not found: id={account_id}")
        self._db.delete(account)
        self._db.commit()

    # -- keywords --------------------------------------------------------------

    def list_keywords(self) -> list[Keyword]:
        return list(self._db.scalars(select(Keyword).order_by(Keyword.category, Keyword.keyword)).all())

    def create_keyword(
        self, *, keyword: str, category: KeywordCategory, enabled: bool = True, priority: int | None = None
    ) -> Keyword:
        if self._db.scalar(select(Keyword).where(Keyword.keyword == keyword)) is not None:
            raise DuplicateKeywordError(f"Keyword already exists: {keyword}")

        kw = Keyword(keyword=keyword, category=category, enabled=enabled)
        if priority is not None:
            kw.priority = priority

        self._db.add(kw)
        self._db.commit()
        self._db.refresh(kw)
        return kw

    def update_keyword(
        self, keyword_id: int, *, enabled: bool | None = None, priority: int | None = None
    ) -> Keyword:
        kw = self._db.get(Keyword, keyword_id)
        if kw is None:
            raise KeywordNotFoundError(f"Keyword not found: id={keyword_id}")

        if enabled is not None:
            kw.enabled = enabled
        if priority is not None:
            kw.priority = priority

        self._db.commit()
        self._db.refresh(kw)
        return kw

    def delete_keyword(self, keyword_id: int) -> None:
        kw = self._db.get(Keyword, keyword_id)
        if kw is None:
            raise KeywordNotFoundError(f"Keyword not found: id={keyword_id}")
        self._db.delete(kw)
        self._db.commit()

    # -- dashboard stats ---------------------------------------------------

    def get_stats(self) -> FootballStats:
        today_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)

        total_accounts = self._db.scalar(select(func.count()).select_from(MonitoredAccount)) or 0
        online_accounts = (
            self._db.scalar(
                select(func.count()).select_from(MonitoredAccount).where(MonitoredAccount.enabled.is_(True))
            )
            or 0
        )

        tweets_collected_today = self._count_events_today("tweet_saved", today_start)
        keyword_matches_today = self._count_events_today("keyword_matched", today_start)
        queue_injected_today = self._count_events_today("queue_injected", today_start)

        last_api_call = self._latest_event("api_call")
        last_saved_event = self._latest_event("tweet_saved")

        last_collected_tweet = None
        if last_saved_event is not None:
            tweet = (
                self._db.scalar(select(Tweet).where(Tweet.tweet_id == last_saved_event.tweet_id))
                if last_saved_event.tweet_id
                else None
            )
            last_collected_tweet = LastCollectedTweet(
                tweet_id=last_saved_event.tweet_id or "",
                account_username=last_saved_event.account_username,
                matched_keywords=last_saved_event.matched_keywords,
                text=tweet.text if tweet is not None else None,
                collected_at=ensure_utc(last_saved_event.created_at),
            )

        return FootballStats(
            total_monitored_accounts=total_accounts,
            online_accounts=online_accounts,
            tweets_collected_today=tweets_collected_today,
            keyword_matches_today=keyword_matches_today,
            queue_injected_today=queue_injected_today,
            last_api_call_at=ensure_utc(last_api_call.created_at) if last_api_call is not None else None,
            rate_limit=last_api_call.detail if last_api_call is not None else None,
            last_collected_tweet=last_collected_tweet,
        )

    def _count_events_today(self, action: str, today_start: datetime) -> int:
        return (
            self._db.scalar(
                select(func.count())
                .select_from(FootballCollectorEvent)
                .where(FootballCollectorEvent.action == action, FootballCollectorEvent.created_at >= today_start)
            )
            or 0
        )

    def _latest_event(self, action: str) -> FootballCollectorEvent | None:
        return self._db.scalar(
            select(FootballCollectorEvent)
            .where(FootballCollectorEvent.action == action)
            .order_by(FootballCollectorEvent.created_at.desc())
            .limit(1)
        )


def get_football_service(db: Annotated[Session, Depends(get_db)]) -> FootballService:
    """FastAPI dependency: a request-scoped FootballService."""
    return FootballService(db)
