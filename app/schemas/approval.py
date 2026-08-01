"""Pydantic schemas for the human approval workflow endpoints."""

from pydantic import BaseModel


class ApproveRequest(BaseModel):
    """Optional input to POST /approval/{id}/approve."""

    approved_by: str | None = None


class EditReplyRequest(BaseModel):
    """Input to POST /approval/{id}/edit."""

    reply: str
