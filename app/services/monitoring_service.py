"""MonitoringService: production health, live worker, API, queue, and system monitoring.

Read-only. Composes existing services (QueueService, TokenManager, WorkerConfigService,
DashboardService, the process-wide scheduler, get_worker_status()) plus the new
observational telemetry singletons added in ClaudeService/TwitterService - nothing here
mutates worker, queue, or scheduler state, and no live external API calls are made
except the already-existing token refresh path inside TokenManager.get_token_status()
(the same call AdminService's health check already makes).
"""

import os
import platform
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated

import psutil
from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import Depends
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.database import get_db
from app.models.reply_queue import QueueStatus, QueueType, ReplyQueueItem
from app.models.worker_config import WorkerConfig
from app.models.worker_event import WorkerEvent
from app.scheduler.scheduler import get_scheduler
from app.services.claude_service import ClaudeTelemetry, get_claude_telemetry
from app.services.dashboard_service import DashboardService, get_dashboard_service
from app.services.queue_service import QueueService, get_queue_service
from app.services.reply_worker_service import ReplyWorkerStats, get_worker_status
from app.services.token_manager import AuthenticationRequiredException, TokenManager, get_token_manager
from app.services.twitter_service import RateLimitSnapshot, TwitterTelemetry, get_rate_limit_snapshot, get_twitter_telemetry
from app.services.worker_config_service import WorkerConfigService, get_worker_config_service
from app.utils.datetime import ensure_utc

STATUS_HEALTHY = "healthy"
STATUS_WARNING = "warning"
STATUS_OFFLINE = "offline"
_STATUS_RANK = {STATUS_HEALTHY: 0, STATUS_WARNING: 1, STATUS_OFFLINE: 2}

# Thresholds - all in one place so they're easy to retune without hunting through logic.
WORKER_STALE_WARNING_SECONDS = 30  # ~2 missed scheduler ticks (ticks every 15s)
WORKER_STALE_OFFLINE_SECONDS = 90  # ~6 missed ticks
QUEUE_BACKLOG_WARNING = 25
QUEUE_BACKLOG_OFFLINE = 100
CLAUDE_LATENCY_WARNING_MS = 5_000.0
CLAUDE_LATENCY_OFFLINE_MS = 15_000.0
RATE_LIMIT_WARNING_REMAINING = 10
RATE_LIMIT_OFFLINE_REMAINING = 0
OAUTH_EXPIRY_WARNING = timedelta(hours=1)
RECENT_ERROR_WINDOW = timedelta(minutes=5)
WORKER_MONITOR_ROLLING_WINDOW = 20  # recent WorkerEvents averaged for "processing time"
QUEUE_WAIT_ROLLING_WINDOW = 50  # recent completed queue items averaged for "queue wait"

LOG_LEVELS = ("INFO", "WARNING", "ERROR")
LOG_CATEGORIES = ("WORKER", "CLAUDE", "TWITTER", "SYSTEM")
MAX_LOG_ENTRIES = 500

_process_start_time = datetime.now(timezone.utc)


@dataclass
class HealthCard:
    """One Part-1 status card: Database / Scheduler / Reply Worker / Claude API /
    Twitter API / OAuth / Queue Engine."""

    name: str
    status: str  # healthy | warning | offline
    message: str
    last_checked: datetime
    response_time_ms: float | None


@dataclass
class LastReplyEvent:
    """A single worker-event timestamp, for "Last Successful Reply" / "Last Failed Reply"."""

    at: datetime
    tweet_id: str | None
    detail: str | None


@dataclass
class WorkerMonitor:
    """Part 2: the live worker monitor panel."""

    running: bool
    current_job: str | None
    jobs_processed: int
    jobs_failed: int
    retries: int
    average_processing_time_ms: float | None
    last_successful_reply: LastReplyEvent | None
    last_failed_reply: LastReplyEvent | None
    current_queue_size: int


@dataclass
class ClaudeApiHealth:
    """Part 3: Claude API health."""

    authenticated: bool
    latency_ms: float | None
    last_request_at: datetime | None
    last_error: str | None


@dataclass
class TwitterApiHealth:
    """Part 3: X (Twitter) API health."""

    authenticated: bool
    rate_limit_remaining: int | None
    rate_limit_reset: datetime | None
    last_api_call_at: datetime | None
    last_error: str | None


@dataclass
class QueueHealth:
    """Part 4: queue health."""

    pending: int
    processing: int
    completed: int
    failed: int
    dead_letter_queue: int
    retry_queue: int
    oldest_pending_item_at: datetime | None
    average_queue_wait_seconds: float | None


@dataclass
class SystemHealth:
    """Part 5: system health."""

    uptime_seconds: float
    process_id: int
    version: str
    environment: str
    database_size_bytes: int
    log_directory_size_bytes: int
    memory_usage_mb: float
    cpu_usage_percent: float
    python_version: str
    operating_system: str


@dataclass
class Alert:
    """Part 6: a single generated alert."""

    severity: str  # critical | warning | info
    time: datetime
    message: str
    resolution_hint: str


@dataclass
class LogEntry:
    """Part 7: a single filtered log line."""

    level: str
    category: str
    message: str


@dataclass
class MonitoringStatus:
    """The full payload behind GET /monitoring/status and the Monitoring page."""

    overall: str
    checked_at: datetime
    cards: list[HealthCard]
    worker: WorkerMonitor
    claude: ClaudeApiHealth
    twitter: TwitterApiHealth
    queue: QueueHealth
    system: SystemHealth


def _average_seconds(pairs: list[tuple[datetime | None, datetime | None]]) -> float | None:
    usable = [(s, e) for s, e in pairs if s is not None and e is not None]
    if not usable:
        return None
    total = sum((ensure_utc(e) - ensure_utc(s)).total_seconds() for s, e in usable)
    return total / len(usable)


def _database_file_size_bytes(db: Session) -> int:
    try:
        database_path = db.get_bind().url.database
        if not database_path or database_path == ":memory:":
            return 0
        path = Path(database_path)
        return path.stat().st_size if path.exists() else 0
    except OSError:
        return 0


def _log_directory_size_bytes() -> int:
    log_dir = Path("logs")
    if not log_dir.exists():
        return 0
    return sum(f.stat().st_size for f in log_dir.rglob("*") if f.is_file())


def _categorize_log_line(line: str) -> str:
    if any(name in line for name in ("reply_worker_service", "worker_config_service", "worker_activity_service", "queue_service")):
        return "WORKER"
    if "claude_service" in line:
        return "CLAUDE"
    if any(name in line for name in ("twitter_service", "token_manager")):
        return "TWITTER"
    return "SYSTEM"


def _log_level(line: str) -> str:
    for level in ("ERROR", "CRITICAL", "WARNING", "INFO", "DEBUG"):
        if f"| {level}" in line:
            return "ERROR" if level == "CRITICAL" else level
    return "INFO"


class MonitoringService:
    """Aggregates every metric behind the Monitoring dashboard. Never mutates state."""

    def __init__(
        self,
        db: Session,
        queue_service: QueueService,
        token_manager: TokenManager,
        config_service: WorkerConfigService,
        dashboard_service: DashboardService,
        scheduler: BackgroundScheduler,
    ) -> None:
        self._db = db
        self._queue_service = queue_service
        self._token_manager = token_manager
        self._config_service = config_service
        self._dashboard_service = dashboard_service
        self._scheduler = scheduler

    def get_status(self) -> MonitoringStatus:
        """Build the full monitoring payload: health cards + every detail section."""
        now = datetime.now(timezone.utc)
        queue_stats = self._queue_service.stats()
        worker_stats = get_worker_status()
        claude_telemetry = get_claude_telemetry()
        twitter_telemetry = get_twitter_telemetry()
        rate_limit = get_rate_limit_snapshot()
        claude_configured = bool(settings.ANTHROPIC_API_KEY)
        cards, oauth_authenticated = self._build_cards(now, queue_stats, worker_stats)

        return MonitoringStatus(
            overall=_overall_status(cards),
            checked_at=now,
            cards=cards,
            worker=self._get_worker_monitor(worker_stats),
            claude=ClaudeApiHealth(
                authenticated=claude_configured,
                latency_ms=claude_telemetry.last_latency_ms,
                last_request_at=claude_telemetry.last_request_at,
                last_error=claude_telemetry.last_error,
            ),
            twitter=TwitterApiHealth(
                authenticated=oauth_authenticated,
                rate_limit_remaining=rate_limit.remaining,
                rate_limit_reset=rate_limit.reset_at,
                last_api_call_at=twitter_telemetry.last_call_at,
                last_error=twitter_telemetry.last_error,
            ),
            queue=self._get_queue_health(queue_stats),
            system=self._get_system_health(),
        )

    def get_overall_health(self) -> str:
        """A lightweight Green/Yellow/Red rollup for the main dashboard's link-out card.

        Runs the same 7 health checks as `get_status()` but skips the heavier detail
        sections (no psutil sampling, no worker/queue rolling-average queries) - cheap
        enough to sit on the main dashboard's existing 15s auto-refresh alongside it.
        """
        now = datetime.now(timezone.utc)
        queue_stats = self._queue_service.stats()
        worker_stats = get_worker_status()
        cards, _ = self._build_cards(now, queue_stats, worker_stats)
        return _overall_status(cards)

    def _build_cards(
        self, now: datetime, queue_stats: dict[str, int], worker_stats: ReplyWorkerStats
    ) -> tuple[list[HealthCard], bool]:
        """Build all 7 Part-1 health cards. Returns (cards, oauth_authenticated)."""
        worker_config = self._config_service.get_config()
        claude_telemetry = get_claude_telemetry()
        twitter_telemetry = get_twitter_telemetry()
        rate_limit = get_rate_limit_snapshot()
        claude_configured = bool(settings.ANTHROPIC_API_KEY)
        oauth_card, oauth_authenticated = self._check_oauth(now)

        cards = [
            self._check_database(now),
            self._check_scheduler(now),
            self._check_worker(now, worker_stats, worker_config),
            self._check_claude(now, claude_configured, claude_telemetry),
            self._check_twitter(now, rate_limit, twitter_telemetry),
            oauth_card,
            self._check_queue(now, queue_stats),
        ]
        return cards, oauth_authenticated

    def list_alerts(self) -> list[Alert]:
        """Derive the current alert list from a freshly computed status snapshot."""
        return _generate_alerts(self.get_status())

    @staticmethod
    def list_logs(*, level: str | None = None, category: str | None = None, limit: int = MAX_LOG_ENTRIES) -> list[LogEntry]:
        """Return the last `limit` log lines, newest first, optionally filtered."""
        lines = DashboardService.list_recent_logs(max_lines=MAX_LOG_ENTRIES)
        level_filter = level.upper() if level else None
        category_filter = category.upper() if category else None

        entries: list[LogEntry] = []
        for line in lines:
            line_level = _log_level(line)
            line_category = _categorize_log_line(line)
            if level_filter and line_level != level_filter:
                continue
            if category_filter and line_category != category_filter:
                continue
            entries.append(LogEntry(level=line_level, category=line_category, message=line))

        entries.reverse()  # list_recent_logs() is oldest-first; the log viewer wants newest-first
        return entries[:limit]

    # --- Part 1: health cards --------------------------------------------------------------

    def _check_database(self, now: datetime) -> HealthCard:
        start = time.perf_counter()
        try:
            self._db.execute(select(1))
            elapsed_ms = (time.perf_counter() - start) * 1000
            return HealthCard("Database", STATUS_HEALTHY, "Connected", now, elapsed_ms)
        except SQLAlchemyError as exc:
            elapsed_ms = (time.perf_counter() - start) * 1000
            return HealthCard("Database", STATUS_OFFLINE, f"Connectivity check failed: {exc}", now, elapsed_ms)

    def _check_scheduler(self, now: datetime) -> HealthCard:
        start = time.perf_counter()
        running = self._scheduler.running
        elapsed_ms = (time.perf_counter() - start) * 1000
        if running:
            return HealthCard("Scheduler", STATUS_HEALTHY, "Background scheduler is running", now, elapsed_ms)
        return HealthCard("Scheduler", STATUS_OFFLINE, "Background scheduler is not running", now, elapsed_ms)

    def _check_worker(self, now: datetime, stats: ReplyWorkerStats, config: WorkerConfig) -> HealthCard:
        start = time.perf_counter()
        if stats.last_run is None:
            elapsed_ms = (time.perf_counter() - start) * 1000
            return HealthCard("Reply Worker", STATUS_OFFLINE, "Worker has not run yet", now, elapsed_ms)

        age_seconds = (now - ensure_utc(stats.last_run)).total_seconds()
        elapsed_ms = (time.perf_counter() - start) * 1000

        if age_seconds > WORKER_STALE_OFFLINE_SECONDS:
            message = f"No worker tick in {age_seconds:.0f}s - scheduler may be stuck"
            return HealthCard("Reply Worker", STATUS_OFFLINE, message, now, elapsed_ms)
        if config.paused:
            return HealthCard("Reply Worker", STATUS_WARNING, "Paused (emergency stop active)", now, elapsed_ms)
        if age_seconds > WORKER_STALE_WARNING_SECONDS:
            message = f"Last tick {age_seconds:.0f}s ago (expected every ~15s)"
            return HealthCard("Reply Worker", STATUS_WARNING, message, now, elapsed_ms)
        return HealthCard("Reply Worker", STATUS_HEALTHY, "Processing on schedule", now, elapsed_ms)

    def _check_claude(self, now: datetime, configured: bool, telemetry: ClaudeTelemetry) -> HealthCard:
        if not configured:
            return HealthCard("Claude API", STATUS_OFFLINE, "ANTHROPIC_API_KEY is not configured", now, None)

        if telemetry.last_error_at is not None and (now - ensure_utc(telemetry.last_error_at)) <= RECENT_ERROR_WINDOW:
            return HealthCard("Claude API", STATUS_WARNING, f"Recent error: {telemetry.last_error}", now, telemetry.last_latency_ms)

        if telemetry.last_latency_ms is not None and telemetry.last_latency_ms > CLAUDE_LATENCY_OFFLINE_MS:
            message = f"Last request took {telemetry.last_latency_ms:.0f}ms"
            return HealthCard("Claude API", STATUS_OFFLINE, message, now, telemetry.last_latency_ms)
        if telemetry.last_latency_ms is not None and telemetry.last_latency_ms > CLAUDE_LATENCY_WARNING_MS:
            message = f"Elevated latency: {telemetry.last_latency_ms:.0f}ms"
            return HealthCard("Claude API", STATUS_WARNING, message, now, telemetry.last_latency_ms)

        message = "Responding normally" if telemetry.last_request_at else "Configured; no requests observed yet"
        return HealthCard("Claude API", STATUS_HEALTHY, message, now, telemetry.last_latency_ms)

    def _check_twitter(self, now: datetime, rate_limit: RateLimitSnapshot, telemetry: TwitterTelemetry) -> HealthCard:
        if telemetry.last_error_at is not None and (now - ensure_utc(telemetry.last_error_at)) <= RECENT_ERROR_WINDOW:
            return HealthCard("Twitter API", STATUS_WARNING, f"Recent error: {telemetry.last_error}", now, None)

        if rate_limit.remaining is not None and rate_limit.remaining <= RATE_LIMIT_OFFLINE_REMAINING:
            return HealthCard("Twitter API", STATUS_OFFLINE, "Rate limit exhausted", now, None)
        if rate_limit.remaining is not None and rate_limit.remaining <= RATE_LIMIT_WARNING_REMAINING:
            message = f"Rate limit low: {rate_limit.remaining} remaining"
            return HealthCard("Twitter API", STATUS_WARNING, message, now, None)

        message = "Responding normally" if telemetry.last_call_at else "No API calls observed yet"
        return HealthCard("Twitter API", STATUS_HEALTHY, message, now, None)

    def _check_oauth(self, now: datetime) -> tuple[HealthCard, bool]:
        start = time.perf_counter()
        try:
            token = self._token_manager.get_token_status()
        except AuthenticationRequiredException as exc:
            elapsed_ms = (time.perf_counter() - start) * 1000
            card = HealthCard("OAuth", STATUS_OFFLINE, f"Authentication required: {exc}", now, elapsed_ms)
            return card, False

        elapsed_ms = (time.perf_counter() - start) * 1000
        expires_at = ensure_utc(token.expires_at)
        remaining = expires_at - now

        if remaining <= timedelta(0):
            card = HealthCard("OAuth", STATUS_OFFLINE, "Stored token has expired", now, elapsed_ms)
            return card, False
        if remaining <= OAUTH_EXPIRY_WARNING:
            message = f"Token expires in {int(remaining.total_seconds() // 60)} min"
            card = HealthCard("OAuth", STATUS_WARNING, message, now, elapsed_ms)
            return card, True

        message = f"Token valid, expires {expires_at.strftime('%Y-%m-%d %H:%M UTC')}"
        return HealthCard("OAuth", STATUS_HEALTHY, message, now, elapsed_ms), True

    def _check_queue(self, now: datetime, stats: dict[str, int]) -> HealthCard:
        pending = stats.get("pending", 0)
        failed = stats.get("failed", 0)
        if pending >= QUEUE_BACKLOG_OFFLINE:
            return HealthCard("Queue Engine", STATUS_OFFLINE, f"Severe backlog: {pending} pending", now, None)
        if pending >= QUEUE_BACKLOG_WARNING or failed > 0:
            message = f"{pending} pending, {failed} failed"
            return HealthCard("Queue Engine", STATUS_WARNING, message, now, None)
        message = f"{pending} pending, {stats.get('processing', 0)} processing"
        return HealthCard("Queue Engine", STATUS_HEALTHY, message, now, None)

    # --- Part 2: worker monitor --------------------------------------------------------------

    def _get_worker_monitor(self, stats: ReplyWorkerStats) -> WorkerMonitor:
        recent_durations = list(
            self._db.scalars(
                select(WorkerEvent.duration_ms)
                .where(WorkerEvent.action == "post", WorkerEvent.duration_ms.is_not(None))
                .order_by(WorkerEvent.created_at.desc(), WorkerEvent.id.desc())
                .limit(WORKER_MONITOR_ROLLING_WINDOW)
            )
        )
        average_ms = sum(recent_durations) / len(recent_durations) if recent_durations else None

        last_success = self._db.scalar(
            select(WorkerEvent)
            .where(WorkerEvent.action == "post", WorkerEvent.result == "success")
            .order_by(WorkerEvent.created_at.desc(), WorkerEvent.id.desc())
            .limit(1)
        )
        last_failed = self._db.scalar(
            select(WorkerEvent)
            .where(WorkerEvent.action == "post", WorkerEvent.result == "failed")
            .order_by(WorkerEvent.created_at.desc(), WorkerEvent.id.desc())
            .limit(1)
        )

        current_queue_size = (
            self._db.scalar(
                select(func.count())
                .select_from(ReplyQueueItem)
                .where(
                    ReplyQueueItem.queue_type == QueueType.OUTGOING,
                    ReplyQueueItem.status.in_([QueueStatus.PENDING, QueueStatus.PROCESSING]),
                )
            )
            or 0
        )

        return WorkerMonitor(
            running=stats.running,
            current_job=stats.current_job,
            jobs_processed=stats.processed,
            jobs_failed=stats.failed,
            retries=stats.retries,
            average_processing_time_ms=average_ms,
            last_successful_reply=_to_last_reply_event(last_success),
            last_failed_reply=_to_last_reply_event(last_failed),
            current_queue_size=current_queue_size,
        )

    # --- Part 4: queue health ----------------------------------------------------------------

    def _get_queue_health(self, stats: dict[str, int]) -> QueueHealth:
        retry_queue = (
            self._db.scalar(
                select(func.count())
                .select_from(ReplyQueueItem)
                .where(ReplyQueueItem.status == QueueStatus.PENDING, ReplyQueueItem.attempts > 0)
            )
            or 0
        )
        oldest_pending = self._db.scalar(
            select(func.min(ReplyQueueItem.created_at)).where(ReplyQueueItem.status == QueueStatus.PENDING)
        )
        recent_completed = self._db.execute(
            select(ReplyQueueItem.created_at, ReplyQueueItem.completed_at)
            .where(ReplyQueueItem.status == QueueStatus.COMPLETED, ReplyQueueItem.completed_at.is_not(None))
            .order_by(ReplyQueueItem.completed_at.desc())
            .limit(QUEUE_WAIT_ROLLING_WINDOW)
        ).all()
        average_wait = _average_seconds([(row.created_at, row.completed_at) for row in recent_completed])

        return QueueHealth(
            pending=stats.get("pending", 0),
            processing=stats.get("processing", 0),
            completed=stats.get("completed", 0),
            failed=stats.get("failed", 0),
            dead_letter_queue=stats.get("failed", 0),
            retry_queue=retry_queue,
            oldest_pending_item_at=ensure_utc(oldest_pending) if oldest_pending is not None else None,
            average_queue_wait_seconds=average_wait,
        )

    # --- Part 5: system health ---------------------------------------------------------------

    def _get_system_health(self) -> SystemHealth:
        process = psutil.Process(os.getpid())
        return SystemHealth(
            uptime_seconds=(datetime.now(timezone.utc) - _process_start_time).total_seconds(),
            process_id=os.getpid(),
            version=settings.APP_VERSION,
            environment=settings.ENVIRONMENT,
            database_size_bytes=_database_file_size_bytes(self._db),
            log_directory_size_bytes=_log_directory_size_bytes(),
            memory_usage_mb=process.memory_info().rss / (1024 * 1024),
            cpu_usage_percent=process.cpu_percent(interval=None),
            python_version=platform.python_version(),
            operating_system=f"{platform.system()} {platform.release()}",
        )


def _to_last_reply_event(event: WorkerEvent | None) -> LastReplyEvent | None:
    if event is None:
        return None
    return LastReplyEvent(at=ensure_utc(event.created_at), tweet_id=event.tweet_id, detail=event.detail)


def _overall_status(cards: list[HealthCard]) -> str:
    worst = max(cards, key=lambda card: _STATUS_RANK[card.status])
    return worst.status


def _generate_alerts(status: MonitoringStatus) -> list[Alert]:
    """Part 6: derive the current alert list from an already-computed status snapshot."""
    alerts: list[Alert] = []
    now = status.checked_at
    cards_by_name = {card.name: card for card in status.cards}

    def _severity(card_status: str) -> str:
        return "critical" if card_status == STATUS_OFFLINE else "warning"

    claude_card = cards_by_name["Claude API"]
    if claude_card.status != STATUS_HEALTHY:
        alerts.append(
            Alert(
                severity=_severity(claude_card.status),
                time=now,
                message=f"Claude unavailable: {claude_card.message}",
                resolution_hint="Verify ANTHROPIC_API_KEY is set and check recent Claude errors in the logs.",
            )
        )

    twitter_card = cards_by_name["Twitter API"]
    if twitter_card.status != STATUS_HEALTHY:
        alerts.append(
            Alert(
                severity=_severity(twitter_card.status),
                time=now,
                message=f"Twitter disconnected: {twitter_card.message}",
                resolution_hint="Check the X OAuth connection and recent Twitter API errors in the logs.",
            )
        )

    oauth_card = cards_by_name["OAuth"]
    if oauth_card.status != STATUS_HEALTHY:
        alerts.append(
            Alert(
                severity=_severity(oauth_card.status),
                time=now,
                message=f"OAuth expired or expiring: {oauth_card.message}",
                resolution_hint="Re-authorize the X OAuth connection from Settings before the token expires.",
            )
        )

    if status.queue.pending >= QUEUE_BACKLOG_WARNING:
        alerts.append(
            Alert(
                severity="critical" if status.queue.pending >= QUEUE_BACKLOG_OFFLINE else "warning",
                time=now,
                message=f"Queue backlog: {status.queue.pending} items pending",
                resolution_hint="Confirm the Reply Worker is running and not paused; retry failed items if needed.",
            )
        )

    worker_card = cards_by_name["Reply Worker"]
    if worker_card.status != STATUS_HEALTHY:
        alerts.append(
            Alert(
                severity=_severity(worker_card.status),
                time=now,
                message=f"Worker stopped: {worker_card.message}",
                resolution_hint="Check Reply Worker Controls on the Settings page and resume if paused.",
            )
        )

    scheduler_card = cards_by_name["Scheduler"]
    if scheduler_card.status != STATUS_HEALTHY:
        alerts.append(
            Alert(
                severity="critical",
                time=now,
                message=f"Scheduler stopped: {scheduler_card.message}",
                resolution_hint="Restart the application process; the background scheduler is not running.",
            )
        )

    if status.claude.latency_ms is not None and status.claude.latency_ms > CLAUDE_LATENCY_WARNING_MS:
        alerts.append(
            Alert(
                severity="critical" if status.claude.latency_ms > CLAUDE_LATENCY_OFFLINE_MS else "warning",
                time=now,
                message=f"High Claude API latency: {status.claude.latency_ms:.0f}ms",
                resolution_hint="Check the Anthropic status page; consider lowering max_tokens if this persists.",
            )
        )

    remaining = status.twitter.rate_limit_remaining
    if remaining is not None and remaining <= RATE_LIMIT_WARNING_REMAINING:
        reset_note = f" (resets {status.twitter.rate_limit_reset.strftime('%H:%M UTC')})" if status.twitter.rate_limit_reset else ""
        alerts.append(
            Alert(
                severity="critical" if remaining <= RATE_LIMIT_OFFLINE_REMAINING else "warning",
                time=now,
                message=f"X API rate limit almost exhausted: {remaining} remaining{reset_note}",
                resolution_hint="Wait for the rate limit window to reset, or reduce posting frequency.",
            )
        )

    return alerts


def get_monitoring_service(
    db: Annotated[Session, Depends(get_db)],
    queue_service: Annotated[QueueService, Depends(get_queue_service)],
    token_manager: Annotated[TokenManager, Depends(get_token_manager)],
    config_service: Annotated[WorkerConfigService, Depends(get_worker_config_service)],
    dashboard_service: Annotated[DashboardService, Depends(get_dashboard_service)],
    scheduler: Annotated[BackgroundScheduler, Depends(get_scheduler)],
) -> MonitoringService:
    """FastAPI dependency that provides a request-scoped MonitoringService."""
    return MonitoringService(
        db=db,
        queue_service=queue_service,
        token_manager=token_manager,
        config_service=config_service,
        dashboard_service=dashboard_service,
        scheduler=scheduler,
    )
