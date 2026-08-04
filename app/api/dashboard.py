"""Admin dashboard: server-rendered HTML pages using Jinja2 + HTMX + Bootstrap 5."""

import dataclasses
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.core.logger import logger
from app.core.templates import templates
from app.db.database import get_db
from app.models.keyword import KeywordCategory
from app.models.reply_draft import ReplyDraftStatus
from app.services.admin_service import AdminService, get_admin_service
from app.services.analytics_service import (
    RANGE_TODAY,
    AnalyticsService,
    InvalidDateRangeError,
    analytics_to_csv,
    get_analytics_service,
)
from app.services.approval_service import (
    ApprovalService,
    DraftNotFoundError,
    InvalidApprovalStateError,
    ReplyTooLongError,
    get_approval_service,
)
from app.models.reply_queue import QueueType
from app.schemas.analytics import AnalyticsResponse
from app.services.dashboard_service import DashboardService, get_dashboard_service
from app.services.football_service import (
    AccountNotFoundError,
    DuplicateAccountError,
    DuplicateKeywordError,
    FootballService,
    KeywordNotFoundError,
    get_football_service,
)
from app.services.monitoring_service import (
    LOG_CATEGORIES,
    LOG_LEVELS,
    MonitoringService,
    get_monitoring_service,
)
from app.services.queue_service import QueueService, get_queue_service
from app.services.reply_worker_service import get_worker_status
from app.services.token_manager import TokenManager, get_token_manager
from app.services.tweet_collector_service import TweetCollectorService
from app.services.worker_activity_service import WorkerActivityService, get_worker_activity_service
from app.services.worker_config_service import WorkerConfigService, get_worker_config_service

router = APIRouter(prefix="/dashboard", tags=["dashboard"])

DEFAULT_APPROVER = "dashboard"
DEFAULT_EDITOR = "dashboard"
DEFAULT_OPERATOR = "dashboard"


def _parse_status(status: str | None) -> ReplyDraftStatus | None:
    """Parse a status filter query/form value, treating anything unrecognized as "all"."""
    if not status:
        return None
    try:
        return ReplyDraftStatus(status)
    except ValueError:
        return None


def _parse_iso_date(value: str | None, *, field_name: str) -> date | None:
    """Parse a `YYYY-MM-DD` query param, raising a 400 on anything unparseable."""
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid {field_name!r}: expected YYYY-MM-DD") from exc


def _get_analytics_or_400(
    analytics_service: AnalyticsService, range_key: str | None, start: str | None, end: str | None
):
    """Shared range/start/end resolution for every analytics route (page, fragment, JSON, export)."""
    start_date = _parse_iso_date(start, field_name="start")
    end_date = _parse_iso_date(end, field_name="end")
    try:
        return analytics_service.get_analytics(range_key or RANGE_TODAY, start_date, end_date)
    except InvalidDateRangeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _charts_payload(analytics: object) -> dict:
    """Plain-dict chart series for `tojson` - Chart.js's data source in the template."""
    return dataclasses.asdict(analytics.charts)


@router.get("", response_class=HTMLResponse)
@router.get("/", response_class=HTMLResponse, include_in_schema=False)
async def dashboard_page(
    request: Request,
    admin_service: Annotated[AdminService, Depends(get_admin_service)],
    dashboard_service: Annotated[DashboardService, Depends(get_dashboard_service)],
    monitoring_service: Annotated[MonitoringService, Depends(get_monitoring_service)],
) -> HTMLResponse:
    """Main dashboard: status/statistics cards + a read-only Recent Replies table."""
    return templates.TemplateResponse(
        request=request,
        name="dashboard.html",
        context={
            "active_page": "dashboard",
            "admin_dashboard": admin_service.get_dashboard(),
            "worker_status": get_worker_status(),
            "overall_health": monitoring_service.get_overall_health(),
            "replies": dashboard_service.list_recent_replies(),
        },
    )


@router.get("/replies", response_class=HTMLResponse)
async def replies_page(
    request: Request,
    dashboard_service: Annotated[DashboardService, Depends(get_dashboard_service)],
    approval_service: Annotated[ApprovalService, Depends(get_approval_service)],
    status: str | None = None,
    search: str | None = None,
) -> HTMLResponse:
    """Replies: search, filter by status, preview, edit, approve, and reject drafts."""
    drafts = approval_service.list_drafts(status=_parse_status(status), search=search)
    return templates.TemplateResponse(
        request=request,
        name="replies.html",
        context={
            "active_page": "replies",
            "drafts": dashboard_service.to_pending_view(drafts),
            "current_status": status or "",
            "current_search": search or "",
            "history": dashboard_service.to_pending_view(approval_service.list_history()),
        },
    )


@router.get("/queue", response_class=HTMLResponse)
async def queue_page(
    request: Request,
    dashboard_service: Annotated[DashboardService, Depends(get_dashboard_service)],
) -> HTMLResponse:
    """Queue: a live view of the reply_queue engine's incoming/approval/outgoing lanes."""
    return templates.TemplateResponse(
        request=request,
        name="queue.html",
        context={"active_page": "queue", "items": dashboard_service.list_reply_queue_view()},
    )


@router.get("/analytics", response_class=HTMLResponse)
async def analytics_page(
    request: Request,
    analytics_service: Annotated[AnalyticsService, Depends(get_analytics_service)],
    range: Annotated[str | None, Query()] = None,
    start: Annotated[str | None, Query()] = None,
    end: Annotated[str | None, Query()] = None,
) -> HTMLResponse:
    """Analytics: the production analytics dashboard - overview, Claude/X API/queue
    metrics, and charts, filterable by Today / 7 Days / 30 Days / a custom range."""
    analytics = _get_analytics_or_400(analytics_service, range, start, end)
    return templates.TemplateResponse(
        request=request,
        name="analytics.html",
        context={
            "active_page": "analytics",
            "analytics": analytics,
            "charts_data": _charts_payload(analytics),
            "range": analytics.range,
            "start": start or "",
            "end": end or "",
        },
    )


@router.get("/worker", response_class=HTMLResponse)
async def worker_activity_page(
    request: Request,
    dashboard_service: Annotated[DashboardService, Depends(get_dashboard_service)],
) -> HTMLResponse:
    """Worker Activity: the last 100 reply-worker events."""
    return templates.TemplateResponse(
        request=request,
        name="worker_activity.html",
        context={"active_page": "worker", "events": dashboard_service.list_worker_events_view()},
    )


@router.get("/monitoring", response_class=HTMLResponse)
async def monitoring_page(
    request: Request,
    monitoring_service: Annotated[MonitoringService, Depends(get_monitoring_service)],
) -> HTMLResponse:
    """Monitoring: live health cards, worker monitor, API/queue/system health, alerts, and logs."""
    status = monitoring_service.get_status()
    return templates.TemplateResponse(
        request=request,
        name="monitoring.html",
        context={
            "active_page": "monitoring",
            "status": status,
            "alerts": monitoring_service.list_alerts(),
            "logs": MonitoringService.list_logs(),
            "log_levels": LOG_LEVELS,
            "log_categories": LOG_CATEGORIES,
            "selected_level": "",
            "selected_category": "",
        },
    )


@router.get("/logs", response_class=HTMLResponse)
async def logs_page(request: Request) -> HTMLResponse:
    """Tail of the application log file."""
    return templates.TemplateResponse(
        request=request,
        name="logs.html",
        context={"active_page": "logs", "lines": DashboardService.list_recent_logs()},
    )


@router.get("/settings", response_class=HTMLResponse)
async def settings_page(
    request: Request,
    dashboard_service: Annotated[DashboardService, Depends(get_dashboard_service)],
) -> HTMLResponse:
    """Non-sensitive configuration overview, plus the Reply Worker Controls panel."""
    return templates.TemplateResponse(
        request=request,
        name="settings.html",
        context={
            "active_page": "settings",
            "settings": DashboardService.get_settings_view(),
            "worker_control": dashboard_service.get_worker_control_view(),
        },
    )


@router.get("/fragments/safety-banner", response_class=HTMLResponse)
async def safety_banner_fragment(
    request: Request,
    config_service: Annotated[WorkerConfigService, Depends(get_worker_config_service)],
) -> HTMLResponse:
    """HTMX polling target: the site-wide SAFE MODE / LIVE MODE banner."""
    config = config_service.get_config()
    return templates.TemplateResponse(
        request=request, name="partials/safety_banner.html", context={"dry_run": config.dry_run}
    )


@router.get("/fragments/cards", response_class=HTMLResponse)
async def cards_fragment(
    request: Request,
    admin_service: Annotated[AdminService, Depends(get_admin_service)],
    monitoring_service: Annotated[MonitoringService, Depends(get_monitoring_service)],
) -> HTMLResponse:
    """HTMX polling target: the dashboard's status and statistics cards."""
    return templates.TemplateResponse(
        request=request,
        name="partials/cards.html",
        context={
            "admin_dashboard": admin_service.get_dashboard(),
            "worker_status": get_worker_status(),
            "overall_health": monitoring_service.get_overall_health(),
        },
    )


@router.get("/fragments/recent-replies", response_class=HTMLResponse)
async def recent_replies_fragment(
    request: Request,
    dashboard_service: Annotated[DashboardService, Depends(get_dashboard_service)],
) -> HTMLResponse:
    """HTMX polling target: the dashboard's read-only Recent Replies table."""
    return templates.TemplateResponse(
        request=request,
        name="partials/recent_replies_table.html",
        context={"replies": dashboard_service.list_recent_replies()},
    )


@router.get("/fragments/pending", response_class=HTMLResponse)
async def pending_fragment(
    request: Request,
    approval_service: Annotated[ApprovalService, Depends(get_approval_service)],
    dashboard_service: Annotated[DashboardService, Depends(get_dashboard_service)],
    status: Annotated[str | None, Query()] = None,
    search: Annotated[str | None, Query()] = None,
) -> HTMLResponse:
    """HTMX polling/search/filter target: the Replies page's table."""
    drafts = approval_service.list_drafts(status=_parse_status(status), search=search)
    return templates.TemplateResponse(
        request=request,
        name="partials/pending_table.html",
        context={"drafts": dashboard_service.to_pending_view(drafts)},
    )


@router.get("/fragments/approval-history", response_class=HTMLResponse)
async def approval_history_fragment(
    request: Request,
    approval_service: Annotated[ApprovalService, Depends(get_approval_service)],
    dashboard_service: Annotated[DashboardService, Depends(get_dashboard_service)],
) -> HTMLResponse:
    """HTMX polling target: the Replies page's Recent Approval History table."""
    return templates.TemplateResponse(
        request=request,
        name="partials/approval_history_table.html",
        context={"history": dashboard_service.to_pending_view(approval_service.list_history())},
    )


@router.get("/fragments/queue", response_class=HTMLResponse)
async def queue_fragment(
    request: Request,
    dashboard_service: Annotated[DashboardService, Depends(get_dashboard_service)],
) -> HTMLResponse:
    """HTMX polling target: the Queue page's reply_queue table."""
    return templates.TemplateResponse(
        request=request,
        name="partials/queue_table.html",
        context={"items": dashboard_service.list_reply_queue_view()},
    )


@router.get("/fragments/analytics", response_class=HTMLResponse)
async def analytics_fragment(
    request: Request,
    analytics_service: Annotated[AnalyticsService, Depends(get_analytics_service)],
    range: Annotated[str | None, Query()] = None,
    start: Annotated[str | None, Query()] = None,
    end: Annotated[str | None, Query()] = None,
) -> HTMLResponse:
    """HTMX polling/filter target: the Analytics page's full metrics + charts panel."""
    analytics = _get_analytics_or_400(analytics_service, range, start, end)
    return templates.TemplateResponse(
        request=request,
        name="partials/analytics_dashboard.html",
        context={
            "analytics": analytics,
            "charts_data": _charts_payload(analytics),
            "range": analytics.range,
            "start": start or "",
            "end": end or "",
        },
    )


@router.get("/analytics/data", response_model=AnalyticsResponse)
async def analytics_data(
    analytics_service: Annotated[AnalyticsService, Depends(get_analytics_service)],
    range: Annotated[str | None, Query()] = None,
    start: Annotated[str | None, Query()] = None,
    end: Annotated[str | None, Query()] = None,
) -> AnalyticsResponse:
    """Every dashboard metric in one response: overview, Claude, X API, queue, and charts."""
    analytics = _get_analytics_or_400(analytics_service, range, start, end)
    return AnalyticsResponse.model_validate(analytics, from_attributes=True)


@router.get("/analytics/export")
async def analytics_export(
    analytics_service: Annotated[AnalyticsService, Depends(get_analytics_service)],
    range: Annotated[str | None, Query()] = None,
    start: Annotated[str | None, Query()] = None,
    end: Annotated[str | None, Query()] = None,
    format: Annotated[str, Query()] = "json",
) -> Response:
    """Export the current analytics range as a CSV or JSON file download."""
    if format not in ("csv", "json"):
        raise HTTPException(status_code=400, detail="format must be 'csv' or 'json'")

    analytics = _get_analytics_or_400(analytics_service, range, start, end)
    filename = f"analytics_{analytics.range}"

    if format == "csv":
        return Response(
            content=analytics_to_csv(analytics),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{filename}.csv"'},
        )

    payload = AnalyticsResponse.model_validate(analytics, from_attributes=True)
    return Response(
        content=payload.model_dump_json(indent=2),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}.json"'},
    )


@router.get("/fragments/logs", response_class=HTMLResponse)
async def logs_fragment(request: Request) -> HTMLResponse:
    """HTMX polling target: the log tail."""
    return templates.TemplateResponse(
        request=request, name="partials/log_lines.html", context={"lines": DashboardService.list_recent_logs()}
    )


@router.get("/fragments/worker-events", response_class=HTMLResponse)
async def worker_events_fragment(
    request: Request,
    dashboard_service: Annotated[DashboardService, Depends(get_dashboard_service)],
) -> HTMLResponse:
    """HTMX polling target: the Worker Activity page's events table."""
    return templates.TemplateResponse(
        request=request,
        name="partials/worker_events_table.html",
        context={"events": dashboard_service.list_worker_events_view()},
    )


@router.get("/fragments/worker-controls", response_class=HTMLResponse)
async def worker_controls_fragment(
    request: Request,
    dashboard_service: Annotated[DashboardService, Depends(get_dashboard_service)],
) -> HTMLResponse:
    """HTMX polling/refresh target: the Settings page's Reply Worker Controls panel."""
    return templates.TemplateResponse(
        request=request,
        name="partials/worker_controls.html",
        context={"worker_control": dashboard_service.get_worker_control_view()},
    )


@router.get("/fragments/monitoring", response_class=HTMLResponse)
async def monitoring_fragment(
    request: Request,
    monitoring_service: Annotated[MonitoringService, Depends(get_monitoring_service)],
) -> HTMLResponse:
    """HTMX auto-refresh target (every 10s): health cards, worker monitor, API/queue/system health."""
    return templates.TemplateResponse(
        request=request,
        name="partials/monitoring_dashboard.html",
        context={"status": monitoring_service.get_status()},
    )


@router.get("/fragments/monitoring-alerts", response_class=HTMLResponse)
async def monitoring_alerts_fragment(
    request: Request,
    monitoring_service: Annotated[MonitoringService, Depends(get_monitoring_service)],
) -> HTMLResponse:
    """HTMX auto-refresh target (every 10s): the Alert Center."""
    return templates.TemplateResponse(
        request=request,
        name="partials/monitoring_alerts.html",
        context={"alerts": monitoring_service.list_alerts()},
    )


@router.get("/fragments/monitoring-logs", response_class=HTMLResponse)
async def monitoring_logs_fragment(
    request: Request,
    level: Annotated[str | None, Query()] = None,
    category: Annotated[str | None, Query()] = None,
) -> HTMLResponse:
    """HTMX auto-refresh target (every 10s): the live log viewer, filterable by level/category."""
    logs = MonitoringService.list_logs(level=level, category=category)
    return templates.TemplateResponse(
        request=request,
        name="partials/monitoring_logs.html",
        context={
            "logs": logs,
            "log_levels": LOG_LEVELS,
            "log_categories": LOG_CATEGORIES,
            "selected_level": level or "",
            "selected_category": category or "",
        },
    )


@router.post("/worker/toggle-mode", response_class=HTMLResponse)
async def worker_toggle_mode(
    request: Request,
    dashboard_service: Annotated[DashboardService, Depends(get_dashboard_service)],
    config_service: Annotated[WorkerConfigService, Depends(get_worker_config_service)],
) -> HTMLResponse:
    """Flip dry-run/live mode from the Settings page, then re-render the controls panel."""
    current = config_service.get_config()
    config_service.set_dry_run(not current.dry_run, changed_by=DEFAULT_OPERATOR)
    return templates.TemplateResponse(
        request=request,
        name="partials/worker_controls.html",
        context={"worker_control": dashboard_service.get_worker_control_view()},
    )


@router.post("/worker/stop", response_class=HTMLResponse)
async def worker_stop(
    request: Request,
    dashboard_service: Annotated[DashboardService, Depends(get_dashboard_service)],
    config_service: Annotated[WorkerConfigService, Depends(get_worker_config_service)],
) -> HTMLResponse:
    """Emergency stop from the Settings page, then re-render the controls panel."""
    config_service.pause(paused_by=DEFAULT_OPERATOR)
    return templates.TemplateResponse(
        request=request,
        name="partials/worker_controls.html",
        context={"worker_control": dashboard_service.get_worker_control_view()},
    )


@router.post("/worker/start", response_class=HTMLResponse)
async def worker_start(
    request: Request,
    dashboard_service: Annotated[DashboardService, Depends(get_dashboard_service)],
    config_service: Annotated[WorkerConfigService, Depends(get_worker_config_service)],
) -> HTMLResponse:
    """Resume the worker from the Settings page, then re-render the controls panel."""
    config_service.resume(resumed_by=DEFAULT_OPERATOR)
    return templates.TemplateResponse(
        request=request,
        name="partials/worker_controls.html",
        context={"worker_control": dashboard_service.get_worker_control_view()},
    )


@router.post("/worker/retry-failed", response_class=HTMLResponse)
async def worker_retry_failed(
    request: Request,
    dashboard_service: Annotated[DashboardService, Depends(get_dashboard_service)],
    queue_service: Annotated[QueueService, Depends(get_queue_service)],
    config_service: Annotated[WorkerConfigService, Depends(get_worker_config_service)],
    activity_service: Annotated[WorkerActivityService, Depends(get_worker_activity_service)],
) -> HTMLResponse:
    """Bulk-retry failed outgoing items from the Settings page, then re-render the controls panel."""
    retried = queue_service.retry_all_failed(queue_type=QueueType.OUTGOING)
    logger.info(f"Worker retry-failed: {retried} item(s) reset to pending, initiated by {DEFAULT_OPERATOR!r}")
    activity_service.log(
        action="retry_failed",
        result="info",
        mode=WorkerConfigService.mode_label(config_service.get_config()),
        actor=DEFAULT_OPERATOR,
        detail=f"{retried} item(s) reset to pending",
    )
    return templates.TemplateResponse(
        request=request,
        name="partials/worker_controls.html",
        context={"worker_control": dashboard_service.get_worker_control_view()},
    )


@router.get("/pending/{draft_id}/preview", response_class=HTMLResponse)
async def pending_preview(
    draft_id: int,
    request: Request,
    approval_service: Annotated[ApprovalService, Depends(get_approval_service)],
) -> HTMLResponse:
    """Load a read-only preview into the preview modal body."""
    try:
        draft = approval_service.get(draft_id)
    except DraftNotFoundError:
        return templates.TemplateResponse(
            request=request,
            name="partials/error_message.html",
            context={"message": f"Reply draft {draft_id} not found."},
            status_code=404,
        )
    return templates.TemplateResponse(
        request=request,
        name="partials/preview_body.html",
        context={"draft": DashboardService.to_pending_view([draft])[0]},
    )


@router.get("/pending/{draft_id}/edit-form", response_class=HTMLResponse)
async def pending_edit_form(
    draft_id: int,
    request: Request,
    approval_service: Annotated[ApprovalService, Depends(get_approval_service)],
) -> HTMLResponse:
    """Load the edit form into the Bootstrap modal body."""
    try:
        draft = approval_service.get(draft_id)
    except DraftNotFoundError:
        return templates.TemplateResponse(
            request=request,
            name="partials/error_message.html",
            context={"message": f"Reply draft {draft_id} not found."},
            status_code=404,
        )
    return templates.TemplateResponse(
        request=request,
        name="partials/edit_form.html",
        context={"draft": DashboardService.to_pending_view([draft])[0]},
    )


@router.get("/pending/{draft_id}/reject-form", response_class=HTMLResponse)
async def pending_reject_form(
    draft_id: int,
    request: Request,
    approval_service: Annotated[ApprovalService, Depends(get_approval_service)],
) -> HTMLResponse:
    """Load the rejection-reason form into the Bootstrap modal body."""
    try:
        draft = approval_service.get(draft_id)
    except DraftNotFoundError:
        return templates.TemplateResponse(
            request=request,
            name="partials/error_message.html",
            context={"message": f"Reply draft {draft_id} not found."},
            status_code=404,
        )
    return templates.TemplateResponse(
        request=request,
        name="partials/reject_form.html",
        context={"draft": DashboardService.to_pending_view([draft])[0]},
    )


@router.post("/pending/{draft_id}/approve", response_class=HTMLResponse)
async def pending_approve(
    draft_id: int,
    request: Request,
    approval_service: Annotated[ApprovalService, Depends(get_approval_service)],
    dashboard_service: Annotated[DashboardService, Depends(get_dashboard_service)],
    status: Annotated[str | None, Form()] = None,
    search: Annotated[str | None, Form()] = None,
) -> HTMLResponse:
    """Approve a pending draft from the dashboard, then re-render the (filtered) table."""
    try:
        approval_service.approve_reply(draft_id, approved_by=DEFAULT_APPROVER)
    except (DraftNotFoundError, InvalidApprovalStateError) as exc:
        logger.warning(f"Dashboard approve action failed for draft {draft_id}: {exc}")
    drafts = approval_service.list_drafts(status=_parse_status(status), search=search)
    return templates.TemplateResponse(
        request=request,
        name="partials/pending_table.html",
        context={"drafts": dashboard_service.to_pending_view(drafts)},
    )


@router.post("/pending/{draft_id}/reject", response_class=HTMLResponse)
async def pending_reject(
    draft_id: int,
    request: Request,
    reason: Annotated[str, Form()],
    approval_service: Annotated[ApprovalService, Depends(get_approval_service)],
    dashboard_service: Annotated[DashboardService, Depends(get_dashboard_service)],
    status: Annotated[str | None, Form()] = None,
    search: Annotated[str | None, Form()] = None,
) -> HTMLResponse:
    """Reject a pending draft from the dashboard, then re-render the (filtered) table."""
    try:
        approval_service.reject_reply(draft_id, reason=reason)
    except (DraftNotFoundError, InvalidApprovalStateError) as exc:
        logger.warning(f"Dashboard reject action failed for draft {draft_id}: {exc}")
    drafts = approval_service.list_drafts(status=_parse_status(status), search=search)
    return templates.TemplateResponse(
        request=request,
        name="partials/pending_table.html",
        context={"drafts": dashboard_service.to_pending_view(drafts)},
    )


@router.post("/pending/{draft_id}/edit", response_class=HTMLResponse)
async def pending_edit(
    draft_id: int,
    request: Request,
    reply: Annotated[str, Form()],
    approval_service: Annotated[ApprovalService, Depends(get_approval_service)],
    dashboard_service: Annotated[DashboardService, Depends(get_dashboard_service)],
    status: Annotated[str | None, Form()] = None,
    search: Annotated[str | None, Form()] = None,
) -> HTMLResponse:
    """Save an edited reply from the modal, then re-render the (filtered) table."""
    try:
        approval_service.edit_reply(draft_id, new_text=reply, edited_by=DEFAULT_EDITOR)
    except (DraftNotFoundError, InvalidApprovalStateError, ReplyTooLongError) as exc:
        logger.warning(f"Dashboard edit action failed for draft {draft_id}: {exc}")
    drafts = approval_service.list_drafts(status=_parse_status(status), search=search)
    return templates.TemplateResponse(
        request=request,
        name="partials/pending_table.html",
        context={"drafts": dashboard_service.to_pending_view(drafts)},
    )


@router.get("/football", response_class=HTMLResponse)
async def football_page(
    request: Request,
    football_service: Annotated[FootballService, Depends(get_football_service)],
) -> HTMLResponse:
    """Football Monitoring: collection stats, monitored accounts, and keyword management (Sprint 13A)."""
    return templates.TemplateResponse(
        request=request,
        name="football_monitoring.html",
        context={
            "active_page": "football",
            "stats": football_service.get_stats(),
            "accounts": football_service.list_accounts(),
            "keywords": football_service.list_keywords(),
        },
    )


@router.get("/football/fragments/stats", response_class=HTMLResponse)
async def football_stats_fragment(
    request: Request,
    football_service: Annotated[FootballService, Depends(get_football_service)],
) -> HTMLResponse:
    """HTMX polling target: the Football Monitoring page's summary cards."""
    return templates.TemplateResponse(
        request=request, name="partials/football_stats.html", context={"stats": football_service.get_stats()}
    )


@router.get("/football/fragments/accounts", response_class=HTMLResponse)
async def football_accounts_fragment(
    request: Request,
    football_service: Annotated[FootballService, Depends(get_football_service)],
) -> HTMLResponse:
    """HTMX polling/refresh target: the Football Monitoring page's accounts table."""
    return templates.TemplateResponse(
        request=request,
        name="partials/football_accounts_table.html",
        context={"accounts": football_service.list_accounts()},
    )


@router.get("/football/fragments/keywords", response_class=HTMLResponse)
async def football_keywords_fragment(
    request: Request,
    football_service: Annotated[FootballService, Depends(get_football_service)],
) -> HTMLResponse:
    """HTMX polling/refresh target: the Football Monitoring page's keywords table."""
    return templates.TemplateResponse(
        request=request,
        name="partials/football_keywords_table.html",
        context={"keywords": football_service.list_keywords()},
    )


@router.post("/football/accounts/add", response_class=HTMLResponse)
async def football_add_account(
    request: Request,
    football_service: Annotated[FootballService, Depends(get_football_service)],
    username: Annotated[str, Form()],
    display_name: Annotated[str, Form()],
    polling_interval_seconds: Annotated[int | None, Form()] = None,
) -> HTMLResponse:
    """Add a monitored football account from the dashboard, then re-render the accounts table."""
    try:
        football_service.create_account(
            username=username.lstrip("@").strip(),
            display_name=display_name.strip(),
            polling_interval_seconds=polling_interval_seconds,
        )
    except DuplicateAccountError as exc:
        logger.warning(f"Dashboard add football account failed: {exc}")
    return templates.TemplateResponse(
        request=request,
        name="partials/football_accounts_table.html",
        context={"accounts": football_service.list_accounts()},
    )


@router.post("/football/accounts/{account_id}/toggle", response_class=HTMLResponse)
async def football_toggle_account(
    account_id: int,
    request: Request,
    football_service: Annotated[FootballService, Depends(get_football_service)],
) -> HTMLResponse:
    """Enable/disable a monitored account from the dashboard, then re-render the accounts table."""
    try:
        accounts = {a.id: a for a in football_service.list_accounts()}
        current = accounts.get(account_id)
        if current is not None:
            football_service.update_account(account_id, enabled=not current.enabled)
    except AccountNotFoundError as exc:
        logger.warning(f"Dashboard toggle football account failed: {exc}")
    return templates.TemplateResponse(
        request=request,
        name="partials/football_accounts_table.html",
        context={"accounts": football_service.list_accounts()},
    )


@router.post("/football/accounts/{account_id}/interval", response_class=HTMLResponse)
async def football_update_account_interval(
    account_id: int,
    request: Request,
    football_service: Annotated[FootballService, Depends(get_football_service)],
    polling_interval_seconds: Annotated[int, Form(ge=5)],
) -> HTMLResponse:
    """Change a monitored account's polling interval from the dashboard, then re-render the table."""
    try:
        football_service.update_account(account_id, polling_interval_seconds=polling_interval_seconds)
    except AccountNotFoundError as exc:
        logger.warning(f"Dashboard update football account interval failed: {exc}")
    return templates.TemplateResponse(
        request=request,
        name="partials/football_accounts_table.html",
        context={"accounts": football_service.list_accounts()},
    )


@router.post("/football/accounts/{account_id}/delete", response_class=HTMLResponse)
async def football_delete_account(
    account_id: int,
    request: Request,
    football_service: Annotated[FootballService, Depends(get_football_service)],
) -> HTMLResponse:
    """Remove a monitored account from the dashboard, then re-render the accounts table."""
    try:
        football_service.delete_account(account_id)
    except AccountNotFoundError as exc:
        logger.warning(f"Dashboard delete football account failed: {exc}")
    return templates.TemplateResponse(
        request=request,
        name="partials/football_accounts_table.html",
        context={"accounts": football_service.list_accounts()},
    )


@router.post("/football/keywords/add", response_class=HTMLResponse)
async def football_add_keyword(
    request: Request,
    football_service: Annotated[FootballService, Depends(get_football_service)],
    keyword: Annotated[str, Form()],
    category: Annotated[KeywordCategory, Form()],
) -> HTMLResponse:
    """Add a keyword from the dashboard, then re-render the keywords table."""
    try:
        football_service.create_keyword(keyword=keyword.strip(), category=category)
    except DuplicateKeywordError as exc:
        logger.warning(f"Dashboard add football keyword failed: {exc}")
    return templates.TemplateResponse(
        request=request,
        name="partials/football_keywords_table.html",
        context={"keywords": football_service.list_keywords()},
    )


@router.post("/football/keywords/{keyword_id}/toggle", response_class=HTMLResponse)
async def football_toggle_keyword(
    keyword_id: int,
    request: Request,
    football_service: Annotated[FootballService, Depends(get_football_service)],
) -> HTMLResponse:
    """Enable/disable a keyword from the dashboard, then re-render the keywords table."""
    try:
        keywords = {k.id: k for k in football_service.list_keywords()}
        current = keywords.get(keyword_id)
        if current is not None:
            football_service.update_keyword(keyword_id, enabled=not current.enabled)
    except KeywordNotFoundError as exc:
        logger.warning(f"Dashboard toggle football keyword failed: {exc}")
    return templates.TemplateResponse(
        request=request,
        name="partials/football_keywords_table.html",
        context={"keywords": football_service.list_keywords()},
    )


@router.post("/football/keywords/{keyword_id}/delete", response_class=HTMLResponse)
async def football_delete_keyword(
    keyword_id: int,
    request: Request,
    football_service: Annotated[FootballService, Depends(get_football_service)],
) -> HTMLResponse:
    """Remove a keyword from the dashboard, then re-render the keywords table."""
    try:
        football_service.delete_keyword(keyword_id)
    except KeywordNotFoundError as exc:
        logger.warning(f"Dashboard delete football keyword failed: {exc}")
    return templates.TemplateResponse(
        request=request,
        name="partials/football_keywords_table.html",
        context={"keywords": football_service.list_keywords()},
    )


@router.post("/football/collect", response_class=HTMLResponse)
async def football_trigger_collection(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    token_manager: Annotated[TokenManager, Depends(get_token_manager)],
    football_service: Annotated[FootballService, Depends(get_football_service)],
) -> HTMLResponse:
    """Manually run one football tweet collection cycle from the dashboard, then re-render the stats cards."""
    service = TweetCollectorService(db=db, token_manager=token_manager)
    try:
        service.run_cycle(force=True)
    finally:
        service.close()
    return templates.TemplateResponse(
        request=request, name="partials/football_stats.html", context={"stats": football_service.get_stats()}
    )
