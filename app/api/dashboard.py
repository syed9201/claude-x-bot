"""Admin dashboard: server-rendered HTML pages using Jinja2 + HTMX + Bootstrap 5."""

from typing import Annotated

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse

from app.core.logger import logger
from app.core.templates import templates
from app.models.reply_draft import ReplyDraftStatus
from app.services.admin_service import AdminService, get_admin_service
from app.services.approval_service import (
    ApprovalService,
    DraftNotFoundError,
    InvalidApprovalStateError,
    ReplyTooLongError,
    get_approval_service,
)
from app.services.dashboard_service import DashboardService, get_dashboard_service

router = APIRouter(prefix="/dashboard", tags=["dashboard"])

DEFAULT_APPROVER = "dashboard"
DEFAULT_EDITOR = "dashboard"


def _parse_status(status: str | None) -> ReplyDraftStatus | None:
    """Parse a status filter query/form value, treating anything unrecognized as "all"."""
    if not status:
        return None
    try:
        return ReplyDraftStatus(status)
    except ValueError:
        return None


@router.get("", response_class=HTMLResponse)
@router.get("/", response_class=HTMLResponse, include_in_schema=False)
async def dashboard_page(
    request: Request,
    admin_service: Annotated[AdminService, Depends(get_admin_service)],
    dashboard_service: Annotated[DashboardService, Depends(get_dashboard_service)],
) -> HTMLResponse:
    """Main dashboard: status/statistics cards + a read-only Recent Replies table."""
    return templates.TemplateResponse(
        request=request,
        name="dashboard.html",
        context={
            "active_page": "dashboard",
            "admin_dashboard": admin_service.get_dashboard(),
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
    dashboard_service: Annotated[DashboardService, Depends(get_dashboard_service)],
) -> HTMLResponse:
    """Analytics: aggregated, all-time reply and queue metrics."""
    return templates.TemplateResponse(
        request=request,
        name="analytics.html",
        context={"active_page": "analytics", "analytics": dashboard_service.get_analytics()},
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
async def settings_page(request: Request) -> HTMLResponse:
    """Non-sensitive configuration overview."""
    return templates.TemplateResponse(
        request=request,
        name="settings.html",
        context={"active_page": "settings", "settings": DashboardService.get_settings_view()},
    )


@router.get("/fragments/cards", response_class=HTMLResponse)
async def cards_fragment(
    request: Request,
    admin_service: Annotated[AdminService, Depends(get_admin_service)],
) -> HTMLResponse:
    """HTMX polling target: the dashboard's status and statistics cards."""
    return templates.TemplateResponse(
        request=request, name="partials/cards.html", context={"admin_dashboard": admin_service.get_dashboard()}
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
    dashboard_service: Annotated[DashboardService, Depends(get_dashboard_service)],
) -> HTMLResponse:
    """HTMX polling target: the Analytics page's cards and breakdowns."""
    return templates.TemplateResponse(
        request=request,
        name="partials/analytics_cards.html",
        context={"analytics": dashboard_service.get_analytics()},
    )


@router.get("/fragments/logs", response_class=HTMLResponse)
async def logs_fragment(request: Request) -> HTMLResponse:
    """HTMX polling target: the log tail."""
    return templates.TemplateResponse(
        request=request, name="partials/log_lines.html", context={"lines": DashboardService.list_recent_logs()}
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
