"""Read-only data aggregation for the admin dashboard: status cards, queue, logs, settings."""

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated

from fastapi import Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.database import get_db
from app.models.oauth_token import OAuthToken
from app.models.post_queue import PostQueue
from app.models.reply_draft import ReplyDraft, ReplyDraftStatus
from app.scheduler.scheduler import scheduler
from app.services.claude_service import DEFAULT_CLAUDE_MODEL
from app.services.monitor_service import DEFAULT_RULES, get_monitor_controller
from app.services.queue_service import QueueService
from app.services.token_manager import X_PROVIDER
from app.utils.datetime import ensure_utc

LOG_FILE_PATH = Path("logs") / "app.log"
LOG_TAIL_BYTES = 65_536
LOG_TAIL_LINES = 200

DISPLAY_TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M UTC"


@dataclass
class DashboardSummary:
    """Data behind the dashboard's status cards."""

    bot_running: bool
    scheduler_running: bool
    monitor_running: bool
    twitter_connected: bool
    twitter_expires_in_seconds: int | None
    claude_configured: bool
    claude_model: str
    queue_size: int
    pending_count: int
    approved_count: int
    rejected_count: int
    posted_count: int
    generated_today_count: int


@dataclass
class PendingDraftView:
    """A reply draft, projected for display in the Replies table, edit/reject/preview modals."""

    id: int
    tweet_text: str
    reply: str
    status: str
    created_at: str
    model: str = ""
    tokens_input: int = 0
    tokens_output: int = 0
    cost_estimate: float = 0.0
    approved_by: str | None = None
    approved_at: str | None = None
    rejection_reason: str | None = None
    edited: bool = False
    edited_by: str | None = None
    edited_at: str | None = None


@dataclass
class QueueItemView:
    """A post-queue entry, projected for display on the Reply Queue page."""

    id: int
    draft_id: int
    tweet_id: str | None
    reply_text: str
    queued_at: str


@dataclass
class ReplyQueueItemView:
    """A reply_queue engine entry, projected for display on the Queue page."""

    id: int
    queue_type: str
    tweet_id: str | None
    reply_id: int | None
    status: str
    priority: int
    attempts: int
    max_attempts: int
    scheduled_at: str
    last_error: str | None
    created_at: str


@dataclass
class ReplyStatusBreakdown:
    """Reply draft counts by status, for the Analytics page."""

    pending: int
    approved: int
    rejected: int
    posted: int


@dataclass
class AnalyticsView:
    """Aggregated, all-time reply and queue metrics for the Analytics page."""

    total_drafts: int
    status_breakdown: ReplyStatusBreakdown
    total_tokens_input: int
    total_tokens_output: int
    total_cost_estimate: float
    generated_today_count: int
    queue_stats: dict[str, int]


@dataclass
class MonitorRuleView:
    """A single monitor rule, projected for display on the Settings page."""

    rule_type: str
    value: str


@dataclass
class SettingsView:
    """Non-sensitive application configuration, projected for display on the Settings page."""

    app_name: str
    app_version: str
    environment: str
    debug: bool
    log_level: str
    claude_model: str
    claude_configured: bool
    x_redirect_uri: str
    x_client_configured: bool
    monitor_rules: list[MonitorRuleView]


def _extract_tweet_text(prompt: str) -> str:
    """Pull the original tweet text back out of a stored prompt (PromptBuilder always
    starts the user prompt with "Tweet: <text>"), avoiding a second query per draft."""
    marker = "Tweet: "
    idx = prompt.find(marker)
    if idx == -1:
        return ""
    return prompt[idx + len(marker) :].split("\n", 1)[0].strip()


def _format_timestamp(value: datetime) -> str:
    return ensure_utc(value).strftime(DISPLAY_TIMESTAMP_FORMAT)


class DashboardService:
    """Aggregates read-only data for the admin dashboard's pages and HTMX fragments."""

    def __init__(self, db: Session) -> None:
        self._db = db
        self._queue_service = QueueService(db)

    def get_summary(self) -> DashboardSummary:
        """Build the data behind the dashboard's status cards."""
        token = self._db.scalar(select(OAuthToken).where(OAuthToken.provider == X_PROVIDER))
        twitter_connected = False
        twitter_expires_in_seconds: int | None = None
        if token is not None and token.refresh_token:
            twitter_connected = True
            expires_at = ensure_utc(token.expires_at)
            twitter_expires_in_seconds = max(0, int((expires_at - datetime.now(timezone.utc)).total_seconds()))

        return DashboardSummary(
            bot_running=True,
            scheduler_running=scheduler.running,
            monitor_running=get_monitor_controller().is_running(),
            twitter_connected=twitter_connected,
            twitter_expires_in_seconds=twitter_expires_in_seconds,
            claude_configured=bool(settings.ANTHROPIC_API_KEY),
            claude_model=DEFAULT_CLAUDE_MODEL,
            queue_size=self._db.scalar(select(func.count()).select_from(PostQueue)) or 0,
            pending_count=self._count_drafts(ReplyDraftStatus.PENDING),
            approved_count=self._count_drafts(ReplyDraftStatus.APPROVED),
            rejected_count=self._count_drafts(ReplyDraftStatus.REJECTED),
            posted_count=self._count_drafts(ReplyDraftStatus.POSTED),
            generated_today_count=self._generated_today_count(),
        )

    def get_analytics(self) -> AnalyticsView:
        """Build aggregated, all-time reply and queue metrics for the Analytics page."""
        total_drafts, total_tokens_input, total_tokens_output, total_cost_estimate = self._db.execute(
            select(
                func.count(),
                func.coalesce(func.sum(ReplyDraft.tokens_input), 0),
                func.coalesce(func.sum(ReplyDraft.tokens_output), 0),
                func.coalesce(func.sum(ReplyDraft.cost_estimate), 0.0),
            ).select_from(ReplyDraft)
        ).one()

        return AnalyticsView(
            total_drafts=total_drafts,
            status_breakdown=ReplyStatusBreakdown(
                pending=self._count_drafts(ReplyDraftStatus.PENDING),
                approved=self._count_drafts(ReplyDraftStatus.APPROVED),
                rejected=self._count_drafts(ReplyDraftStatus.REJECTED),
                posted=self._count_drafts(ReplyDraftStatus.POSTED),
            ),
            total_tokens_input=int(total_tokens_input),
            total_tokens_output=int(total_tokens_output),
            total_cost_estimate=float(total_cost_estimate),
            generated_today_count=self._generated_today_count(),
            queue_stats=self._queue_service.stats(),
        )

    def _count_drafts(self, status: ReplyDraftStatus) -> int:
        return (
            self._db.scalar(select(func.count()).select_from(ReplyDraft).where(ReplyDraft.status == status)) or 0
        )

    def _generated_today_count(self) -> int:
        today_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        return (
            self._db.scalar(
                select(func.count()).select_from(ReplyDraft).where(ReplyDraft.created_at >= today_start)
            )
            or 0
        )

    @staticmethod
    def to_pending_view(drafts: list[ReplyDraft]) -> list[PendingDraftView]:
        """Project ReplyDraft rows into the dashboard's display model."""
        return [
            PendingDraftView(
                id=draft.id,
                tweet_text=_extract_tweet_text(draft.prompt) or (draft.tweet_id or "—"),
                reply=draft.reply,
                status=draft.status.value,
                created_at=_format_timestamp(draft.created_at),
                model=draft.model,
                tokens_input=draft.tokens_input,
                tokens_output=draft.tokens_output,
                cost_estimate=draft.cost_estimate,
                approved_by=draft.approved_by,
                approved_at=_format_timestamp(draft.approved_at) if draft.approved_at else None,
                rejection_reason=draft.rejection_reason,
                edited=draft.edited,
                edited_by=draft.edited_by,
                edited_at=_format_timestamp(draft.edited_at) if draft.edited_at else None,
            )
            for draft in drafts
        ]

    def list_queue_view(self, limit: int = 100) -> list[QueueItemView]:
        """Return the most recent post-queue entries, projected for display."""
        items = self._db.scalars(
            select(PostQueue).order_by(PostQueue.queued_at.desc(), PostQueue.id.desc()).limit(limit)
        )
        return [
            QueueItemView(
                id=item.id,
                draft_id=item.draft_id,
                tweet_id=item.tweet_id,
                reply_text=item.reply_text,
                queued_at=_format_timestamp(item.queued_at),
            )
            for item in items
        ]

    def list_recent_replies(self, limit: int = 20) -> list[PendingDraftView]:
        """Return the most recently generated reply drafts, any status, newest first."""
        drafts = self._db.scalars(
            select(ReplyDraft).order_by(ReplyDraft.created_at.desc(), ReplyDraft.id.desc()).limit(limit)
        )
        return self.to_pending_view(list(drafts))

    def list_reply_queue_view(self, limit: int = 100) -> list[ReplyQueueItemView]:
        """Return the most recent reply_queue engine entries, projected for display."""
        items = self._queue_service.list_items(limit=limit)
        return [
            ReplyQueueItemView(
                id=item.id,
                queue_type=item.queue_type.value,
                tweet_id=item.tweet_id,
                reply_id=item.reply_id,
                status=item.status.value,
                priority=item.priority,
                attempts=item.attempts,
                max_attempts=item.max_attempts,
                scheduled_at=_format_timestamp(item.scheduled_at),
                last_error=item.last_error,
                created_at=_format_timestamp(item.created_at),
            )
            for item in items
        ]

    @staticmethod
    def list_recent_logs(max_lines: int = LOG_TAIL_LINES) -> list[str]:
        """Return the last `max_lines` lines of the application log file."""
        if not LOG_FILE_PATH.exists():
            return []

        size = LOG_FILE_PATH.stat().st_size
        with LOG_FILE_PATH.open("rb") as log_file:
            if size > LOG_TAIL_BYTES:
                log_file.seek(size - LOG_TAIL_BYTES)
            raw = log_file.read()

        lines = raw.decode("utf-8", errors="replace").splitlines()
        return lines[-max_lines:]

    @staticmethod
    def get_settings_view() -> SettingsView:
        """Return non-sensitive configuration for display on the Settings page."""
        return SettingsView(
            app_name=settings.APP_NAME,
            app_version=settings.APP_VERSION,
            environment=settings.ENVIRONMENT,
            debug=settings.DEBUG,
            log_level=settings.LOG_LEVEL,
            claude_model=DEFAULT_CLAUDE_MODEL,
            claude_configured=bool(settings.ANTHROPIC_API_KEY),
            x_redirect_uri=settings.X_REDIRECT_URI,
            x_client_configured=bool(settings.X_CLIENT_ID),
            monitor_rules=[
                MonitorRuleView(rule_type=rule.rule_type.value, value=rule.value) for rule in DEFAULT_RULES
            ],
        )


def get_dashboard_service(db: Annotated[Session, Depends(get_db)]) -> DashboardService:
    """FastAPI dependency that provides a request-scoped DashboardService."""
    return DashboardService(db=db)
