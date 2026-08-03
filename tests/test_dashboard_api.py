"""Tests for the admin dashboard HTML pages, HTMX fragments, and actions."""

from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.database import Base, get_db
from app.main import app
from app.models.reply_draft import ReplyDraft, ReplyDraftStatus
from app.models.reply_queue import QueueType
from app.services.approval_service import MAX_REPLY_LENGTH
from app.services.queue_service import QueueService

engine = create_engine(
    "sqlite:///:memory:",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestSessionLocal = sessionmaker(bind=engine)

client = TestClient(app)


def _override_get_db() -> Generator[Session, None, None]:
    db = TestSessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(autouse=True)
def _isolated_db() -> Generator[None, None, None]:
    Base.metadata.create_all(bind=engine)
    app.dependency_overrides[get_db] = _override_get_db
    yield
    app.dependency_overrides.pop(get_db, None)
    Base.metadata.drop_all(bind=engine)


def _create_draft(
    *,
    reply: str = "Nice signing!",
    status: ReplyDraftStatus = ReplyDraftStatus.PENDING,
    tweet_prompt_suffix: str = "Chelsea sign a new striker.",
) -> int:
    session = TestSessionLocal()
    draft = ReplyDraft(
        tweet_id=None,
        prompt=f"system\n\nTweet: {tweet_prompt_suffix}\nWrite a reply to this tweet.",
        reply=reply,
        model="claude-sonnet-5",
        tokens_input=10,
        tokens_output=20,
        cost_estimate=0.001,
        status=status,
    )
    session.add(draft)
    session.commit()
    session.refresh(draft)
    draft_id = draft.id
    session.close()
    return draft_id


def _create_queue_item(*, queue_type: QueueType = QueueType.INCOMING, tweet_id: str = "123") -> int:
    session = TestSessionLocal()
    item = QueueService(session).enqueue(queue_type, tweet_id=tweet_id)
    item_id = item.id
    session.close()
    return item_id


def test_dashboard_page_renders() -> None:
    _create_draft()

    response = client.get("/dashboard")

    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    # Sidebar nav
    assert "Dashboard" in response.text
    assert "Queue" in response.text
    assert "Replies" in response.text
    assert "Analytics" in response.text
    assert "Logs" in response.text
    assert "Settings" in response.text
    # Status cards
    assert "Twitter" in response.text
    assert "Claude" in response.text
    assert "Scheduler" in response.text
    assert "Queue Pending" in response.text
    # Statistics cards
    assert "Pending" in response.text
    assert "Approved" in response.text
    assert "Rejected" in response.text
    assert "Posted" in response.text
    # Recent Replies
    assert "Recent Replies" in response.text
    assert "Chelsea sign a new striker." in response.text


def test_dashboard_page_without_trailing_slash_and_with_both_work() -> None:
    assert client.get("/dashboard").status_code == 200
    assert client.get("/dashboard/").status_code == 200


def test_replies_page_renders() -> None:
    _create_draft()

    response = client.get("/dashboard/replies")

    assert response.status_code == 200
    assert 'id="replySearch"' in response.text
    assert 'id="statusFilter"' in response.text
    assert "Chelsea sign a new striker." in response.text


def test_replies_page_filters_by_status_query_param() -> None:
    _create_draft(tweet_prompt_suffix="pending one", status=ReplyDraftStatus.PENDING)
    _create_draft(tweet_prompt_suffix="approved one", status=ReplyDraftStatus.APPROVED)

    response = client.get("/dashboard/replies", params={"status": "approved"})

    assert response.status_code == 200
    assert "approved one" in response.text
    assert "pending one" not in response.text
    assert 'value="approved" selected' in response.text


def test_replies_page_includes_approval_history_section() -> None:
    approved_id = _create_draft(reply="Great signing!", tweet_prompt_suffix="1")
    session = TestSessionLocal()
    draft = session.get(ReplyDraft, approved_id)
    draft.status = ReplyDraftStatus.APPROVED
    draft.approved_by = "alice"
    session.commit()
    session.close()

    response = client.get("/dashboard/replies")

    assert response.status_code == 200
    assert "Recent Approval History" in response.text
    assert "Great signing!" in response.text
    assert "alice" in response.text


def test_replies_page_searches_by_query_param() -> None:
    _create_draft(reply="Great signing for the club", tweet_prompt_suffix="1")
    _create_draft(reply="Congrats to the team", tweet_prompt_suffix="2")

    response = client.get("/dashboard/replies", params={"search": "Congrats"})

    assert response.status_code == 200
    assert "Congrats to the team" in response.text
    assert "Great signing for the club" not in response.text


def test_queue_page_renders() -> None:
    _create_queue_item(tweet_id="42")

    response = client.get("/dashboard/queue")

    assert response.status_code == 200
    assert "reply_queue" in response.text
    assert "incoming" in response.text
    assert "42" in response.text


def test_analytics_page_renders() -> None:
    _create_draft()

    response = client.get("/dashboard/analytics")

    assert response.status_code == 200
    assert "Total Replies Generated" in response.text
    assert "Estimated Claude Cost" in response.text
    assert "Reply Status Breakdown" in response.text
    assert "Queue Throughput" in response.text


def test_logs_page_renders() -> None:
    response = client.get("/dashboard/logs")

    assert response.status_code == 200
    assert "Logs" in response.text


def test_settings_page_renders_without_secrets() -> None:
    response = client.get("/dashboard/settings")

    assert response.status_code == 200
    assert "Settings" in response.text
    assert "ANTHROPIC_API_KEY" not in response.text


def test_cards_fragment_returns_html_only() -> None:
    response = client.get("/dashboard/fragments/cards")

    assert response.status_code == 200
    assert "Twitter" in response.text
    assert "Claude" in response.text
    assert "Scheduler" in response.text
    assert "Queue Pending" in response.text
    assert "<html" not in response.text.lower()


def test_recent_replies_fragment_returns_html_only() -> None:
    _create_draft()

    response = client.get("/dashboard/fragments/recent-replies")

    assert response.status_code == 200
    assert "Chelsea sign a new striker." in response.text
    assert "<html" not in response.text.lower()


def test_pending_fragment_returns_html_only() -> None:
    _create_draft()

    response = client.get("/dashboard/fragments/pending")

    assert response.status_code == 200
    assert "Chelsea sign a new striker." in response.text
    assert "<html" not in response.text.lower()


def test_pending_fragment_filters_by_status_and_search() -> None:
    _create_draft(reply="Great signing!", status=ReplyDraftStatus.PENDING, tweet_prompt_suffix="1")
    _create_draft(reply="Congrats team", status=ReplyDraftStatus.REJECTED, tweet_prompt_suffix="2")

    response = client.get("/dashboard/fragments/pending", params={"status": "rejected"})

    assert response.status_code == 200
    assert "Congrats team" in response.text
    assert "Great signing!" not in response.text


def _row_html(response_text: str, marker: str) -> str:
    start = response_text.index(marker)
    return response_text[start : start + 2000]


def test_action_buttons_are_enabled_for_pending_drafts() -> None:
    _create_draft(status=ReplyDraftStatus.PENDING)

    response = client.get("/dashboard/fragments/pending")
    row = _row_html(response.text, "Chelsea sign a new striker.")

    assert "disabled" not in row
    assert 'title="Preview"' in row
    assert 'title="Approve"' in row
    assert 'title="Edit"' in row
    assert 'title="Reject"' in row
    assert 'hx-post="' in row  # Approve still calls the real endpoint
    assert "hx-confirm=" in row  # confirmation dialog before approve


@pytest.mark.parametrize("status", [ReplyDraftStatus.APPROVED, ReplyDraftStatus.POSTED])
def test_approve_and_edit_buttons_are_disabled_when_approved_or_posted(status: ReplyDraftStatus) -> None:
    _create_draft(status=status)

    response = client.get("/dashboard/fragments/pending")
    row = _row_html(response.text, "Chelsea sign a new striker.")

    # Preview always stays enabled; Approve/Edit/Reject are all disabled once a draft
    # has left the pending state, since ApprovalService only accepts actions on pending
    # drafts — a disabled-but-still-real button here is safer than one that silently 404s.
    assert row.count("disabled") == 3
    assert 'title="Preview"' in row
    assert 'title="Approve"' in row
    assert 'title="Edit"' in row
    assert 'title="Reject"' in row


def test_reject_button_is_disabled_when_already_rejected() -> None:
    _create_draft(status=ReplyDraftStatus.REJECTED)

    response = client.get("/dashboard/fragments/pending")
    row = _row_html(response.text, "Chelsea sign a new striker.")

    assert row.count("disabled") == 3
    assert 'title="Reject"' in row


def test_all_action_buttons_carry_a_tooltip_regardless_of_status() -> None:
    _create_draft(status=ReplyDraftStatus.PENDING, tweet_prompt_suffix="1")
    _create_draft(status=ReplyDraftStatus.APPROVED, tweet_prompt_suffix="2")
    _create_draft(status=ReplyDraftStatus.REJECTED, tweet_prompt_suffix="3")
    _create_draft(status=ReplyDraftStatus.POSTED, tweet_prompt_suffix="4")

    response = client.get("/dashboard/fragments/pending")

    assert response.text.count('title="Preview"') == 4
    assert response.text.count('title="Approve"') == 4
    assert response.text.count('title="Edit"') == 4
    assert response.text.count('title="Reject"') == 4


def test_approval_history_fragment_shows_only_resolved_drafts() -> None:
    _create_draft(reply="Still pending", tweet_prompt_suffix="1")
    rejected_id = _create_draft(reply="Rejected reply", tweet_prompt_suffix="2")
    session = TestSessionLocal()
    rejected = session.get(ReplyDraft, rejected_id)
    rejected.status = ReplyDraftStatus.REJECTED
    rejected.rejection_reason = "Off-brand tone"
    session.commit()
    session.close()

    response = client.get("/dashboard/fragments/approval-history")

    assert response.status_code == 200
    assert "Rejected reply" in response.text
    assert "Off-brand tone" in response.text
    assert "Still pending" not in response.text
    assert "<html" not in response.text.lower()


def test_queue_fragment_returns_reply_queue_items() -> None:
    _create_queue_item(queue_type=QueueType.OUTGOING, tweet_id="77")

    response = client.get("/dashboard/fragments/queue")

    assert response.status_code == 200
    assert "outgoing" in response.text
    assert "77" in response.text
    assert "<html" not in response.text.lower()


def test_analytics_fragment_returns_html_only() -> None:
    response = client.get("/dashboard/fragments/analytics")

    assert response.status_code == 200
    assert "Total Replies Generated" in response.text
    assert "<html" not in response.text.lower()


def test_preview_fragment_shows_full_reply_details() -> None:
    draft_id = _create_draft(reply="Great signing!")

    response = client.get(f"/dashboard/pending/{draft_id}/preview")

    assert response.status_code == 200
    assert "Great signing!" in response.text
    assert "claude-sonnet-5" in response.text
    assert "<html" not in response.text.lower()


def test_preview_fragment_returns_404_for_missing_draft() -> None:
    response = client.get("/dashboard/pending/999/preview")

    assert response.status_code == 404


def test_reject_form_fragment_prefills_reply_text() -> None:
    draft_id = _create_draft(reply="Original reply")

    response = client.get(f"/dashboard/pending/{draft_id}/reject-form")

    assert response.status_code == 200
    assert "Original reply" in response.text
    assert f'hx-post="/dashboard/pending/{draft_id}/reject"' in response.text


def test_reject_form_fragment_returns_404_for_missing_draft() -> None:
    response = client.get("/dashboard/pending/999/reject-form")

    assert response.status_code == 404
    assert "not found" in response.text


def test_edit_form_fragment_prefills_reply_text() -> None:
    draft_id = _create_draft(reply="Original reply")

    response = client.get(f"/dashboard/pending/{draft_id}/edit-form")

    assert response.status_code == 200
    assert "Original reply" in response.text
    assert f'hx-post="/dashboard/pending/{draft_id}/edit"' in response.text
    assert 'maxlength="280"' in response.text


def test_edit_form_fragment_returns_404_for_missing_draft() -> None:
    response = client.get("/dashboard/pending/999/edit-form")

    assert response.status_code == 404
    assert "not found" in response.text


def test_approve_action_updates_status_and_returns_refreshed_table() -> None:
    draft_id = _create_draft()

    response = client.post(f"/dashboard/pending/{draft_id}/approve")

    assert response.status_code == 200
    # No status filter was posted, so the (now-approved) draft still appears, with
    # an "approved" badge and its Approve/Edit/Reject buttons now disabled.
    assert "Chelsea sign a new striker." in response.text
    assert "approved" in response.text
    row_start = response.text.index("Chelsea sign a new striker.")
    row_html = response.text[row_start : row_start + 2000]
    assert row_html.count("disabled") == 3

    session = TestSessionLocal()
    draft = session.get(ReplyDraft, draft_id)
    session.close()
    assert draft.status == ReplyDraftStatus.APPROVED
    assert draft.approved_by == "dashboard"


def test_approve_action_preserves_status_filter_in_response() -> None:
    pending_id = _create_draft(tweet_prompt_suffix="1")
    _create_draft(tweet_prompt_suffix="2", status=ReplyDraftStatus.APPROVED)

    response = client.post(f"/dashboard/pending/{pending_id}/approve", data={"status": "pending"})

    assert response.status_code == 200
    assert "No replies found" in response.text


def test_reject_action_updates_status_and_reason() -> None:
    draft_id = _create_draft()

    response = client.post(f"/dashboard/pending/{draft_id}/reject", data={"reason": "Off-brand tone"})

    assert response.status_code == 200

    session = TestSessionLocal()
    draft = session.get(ReplyDraft, draft_id)
    session.close()
    assert draft.status == ReplyDraftStatus.REJECTED
    assert draft.rejection_reason == "Off-brand tone"


def test_reject_action_requires_a_reason() -> None:
    draft_id = _create_draft()

    response = client.post(f"/dashboard/pending/{draft_id}/reject", data={})

    assert response.status_code == 422


def test_edit_action_updates_reply_text_and_editor() -> None:
    draft_id = _create_draft(reply="Original reply")

    response = client.post(f"/dashboard/pending/{draft_id}/edit", data={"reply": "Edited reply"})

    assert response.status_code == 200
    assert "Edited reply" in response.text

    session = TestSessionLocal()
    draft = session.get(ReplyDraft, draft_id)
    session.close()
    assert draft.reply == "Edited reply"
    assert draft.edited is True
    assert draft.edited_by == "dashboard"


def test_edit_action_over_max_length_leaves_draft_unchanged() -> None:
    draft_id = _create_draft(reply="Original reply")

    response = client.post(f"/dashboard/pending/{draft_id}/edit", data={"reply": "x" * (MAX_REPLY_LENGTH + 1)})

    assert response.status_code == 200

    session = TestSessionLocal()
    draft = session.get(ReplyDraft, draft_id)
    session.close()
    assert draft.reply == "Original reply"
    assert draft.edited is False


def test_approve_action_on_missing_draft_does_not_error() -> None:
    response = client.post("/dashboard/pending/999/approve")

    assert response.status_code == 200
