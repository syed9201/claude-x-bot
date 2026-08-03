"""Human approval workflow endpoints for reply drafts."""

from typing import Annotated

from fastapi import APIRouter, Body, Depends, HTTPException, status

from app.api.reply import draft_to_response
from app.schemas.approval import ApproveRequest, EditReplyRequest, RejectRequest
from app.schemas.reply import ReplyDraftResponse
from app.services.approval_service import (
    ApprovalService,
    DraftNotFoundError,
    InvalidApprovalStateError,
    ReplyTooLongError,
    get_approval_service,
)

router = APIRouter(prefix="/approval", tags=["approval"])

DEFAULT_APPROVER = "unknown"
DEFAULT_EDITOR = "unknown"


@router.get("/pending", response_model=list[ReplyDraftResponse])
async def list_pending_drafts(
    approval_service: Annotated[ApprovalService, Depends(get_approval_service)],
) -> list[ReplyDraftResponse]:
    """Return all drafts currently awaiting human review."""
    return [draft_to_response(draft) for draft in approval_service.list_pending()]


@router.get("/{draft_id}", response_model=ReplyDraftResponse)
async def get_draft(
    draft_id: int,
    approval_service: Annotated[ApprovalService, Depends(get_approval_service)],
) -> ReplyDraftResponse:
    """Return a single reply draft by id."""
    try:
        draft = approval_service.get(draft_id)
    except DraftNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return draft_to_response(draft)


@router.post("/{draft_id}/approve", response_model=ReplyDraftResponse)
async def approve_draft(
    draft_id: int,
    approval_service: Annotated[ApprovalService, Depends(get_approval_service)],
    payload: Annotated[ApproveRequest | None, Body()] = None,
) -> ReplyDraftResponse:
    """Approve a pending draft and move it into the post/outgoing queues."""
    approved_by = (payload.approved_by if payload else None) or DEFAULT_APPROVER

    try:
        draft = approval_service.approve_reply(draft_id, approved_by=approved_by)
    except DraftNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except InvalidApprovalStateError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return draft_to_response(draft)


@router.post("/{draft_id}/reject", response_model=ReplyDraftResponse)
async def reject_draft(
    draft_id: int,
    payload: RejectRequest,
    approval_service: Annotated[ApprovalService, Depends(get_approval_service)],
) -> ReplyDraftResponse:
    """Reject a pending draft, recording why."""
    try:
        draft = approval_service.reject_reply(draft_id, reason=payload.reason)
    except DraftNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except InvalidApprovalStateError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return draft_to_response(draft)


@router.post("/{draft_id}/edit", response_model=ReplyDraftResponse)
async def edit_draft(
    draft_id: int,
    payload: EditReplyRequest,
    approval_service: Annotated[ApprovalService, Depends(get_approval_service)],
) -> ReplyDraftResponse:
    """Edit the text of a pending draft, ahead of approval."""
    edited_by = payload.edited_by or DEFAULT_EDITOR

    try:
        draft = approval_service.edit_reply(draft_id, new_text=payload.reply, edited_by=edited_by)
    except DraftNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except InvalidApprovalStateError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ReplyTooLongError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    return draft_to_response(draft)
