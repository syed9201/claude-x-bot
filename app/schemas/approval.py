"""Pydantic schemas for the human approval workflow endpoints."""

from pydantic import BaseModel, Field


class ApproveRequest(BaseModel):
    """Optional input to POST /approval/{id}/approve."""

    approved_by: str | None = None


class RejectRequest(BaseModel):
    """Input to POST /approval/{id}/reject."""

    reason: str = Field(min_length=1)


class EditReplyRequest(BaseModel):
    """Input to POST /approval/{id}/edit."""

    reply: str
    edited_by: str | None = None
