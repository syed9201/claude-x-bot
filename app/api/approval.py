"""Human approval workflow endpoints for reply drafts."""

from typing import Annotated

from fastapi import APIRouter, Body, Depends, HTTPException, status

from app.api.reply import draft_to_response
from app.schemas.approval import ApproveRequest, EditReplyRequest
from app.schemas.reply import ReplyDraftResponse
from app.services.approval_service import (
    ApprovalService,
    DraftNotFoundError,
    InvalidApprovalStateError,
    get_approval_service,
)

router = APIRouter(prefix="/approval", tags=["approval"])

DEFAULT_APPROVER = "unknown"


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
    """Approve a pending draft and move it into the post queue."""
    approved_by = (payload.approved_by if payload else None) or DEFAULT_APPROVER

    try:
        draft = approval_service.approve(draft_id, approved_by=approved_by)
    except DraftNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except InvalidApprovalStateError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return draft_to_response(draft)


@router.post("/{draft_id}/reject", response_model=ReplyDraftResponse)
async def reject_draft(
    draft_id: int,
    approval_service: Annotated[ApprovalService, Depends(get_approval_service)],
) -> ReplyDraftResponse:
    """Reject a pending draft."""
    try:
        draft = approval_service.reject(draft_id)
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
    try:
        draft = approval_service.edit(draft_id, new_reply=payload.reply)
    except DraftNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except InvalidApprovalStateError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return draft_to_response(draft)
