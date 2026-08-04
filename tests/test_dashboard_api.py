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
from app.services.worker_activity_service import WorkerActivityService
from app.services.worker_config_service import WorkerConfigService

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
    assert "Reply Worker" in response.text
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
    assert "Dashboard Overview" in response.text
    assert "Claude Analytics" in response.text
    assert "X API Analytics" in response.text
    assert "Queue Analytics" in response.text
    assert "Estimated Cost" in response.text
    assert "Queue Throughput" in response.text
    assert "Export CSV" in response.text
    assert "Export JSON" in response.text


def test_analytics_page_defaults_to_today_range() -> None:
    response = client.get("/dashboard/analytics")

    assert response.status_code == 200
    assert 'value="today" selected' in response.text


def test_analytics_page_accepts_range_query_param() -> None:
    response = client.get("/dashboard/analytics", params={"range": "7d"})

    assert response.status_code == 200
    assert 'value="7d" selected' in response.text


def test_analytics_page_rejects_invalid_range() -> None:
    response = client.get("/dashboard/analytics", params={"range": "bogus"})

    assert response.status_code == 400


def test_analytics_page_custom_range_requires_start_and_end() -> None:
    response = client.get("/dashboard/analytics", params={"range": "custom"})

    assert response.status_code == 400


def test_analytics_page_accepts_custom_range() -> None:
    response = client.get(
        "/dashboard/analytics", params={"range": "custom", "start": "2026-07-01", "end": "2026-07-03"}
    )

    assert response.status_code == 200
    assert 'value="custom" selected' in response.text


def test_analytics_page_rejects_malformed_date() -> None:
    response = client.get(
        "/dashboard/analytics", params={"range": "custom", "start": "not-a-date", "end": "2026-07-03"}
    )

    assert response.status_code == 400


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
    assert "Reply Worker" in response.text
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
    assert "Dashboard Overview" in response.text
    assert "analytics-chart-data" in response.text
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


# --- Sprint 9.5: Reply Worker Controls (Settings page + /dashboard/worker) --------------------


def test_settings_page_includes_worker_controls_panel() -> None:
    response = client.get("/dashboard/settings")

    assert response.status_code == 200
    assert "Reply Worker Controls" in response.text
    assert "STOP WORKER" in response.text
    assert "START WORKER" in response.text
    assert "Retry Failed Items" in response.text


def test_worker_activity_page_renders_with_table_columns() -> None:
    session = TestSessionLocal()
    WorkerActivityService(session).log(action="post", result="success", mode="live", tweet_id="1")
    session.close()

    response = client.get("/dashboard/worker")

    assert response.status_code == 200
    assert "Time" in response.text
    assert "Action" in response.text
    assert "Tweet ID" in response.text
    assert "Result" in response.text
    assert "Duration" in response.text
    assert "Mode" in response.text
    assert "Error" in response.text


def test_worker_activity_page_shows_empty_state_with_no_events() -> None:
    response = client.get("/dashboard/worker")

    assert response.status_code == 200
    assert "No worker activity yet." in response.text


def test_worker_activity_page_lists_recent_events() -> None:
    session = TestSessionLocal()
    WorkerActivityService(session).log(action="post", result="success", mode="live", tweet_id="123")
    session.close()

    response = client.get("/dashboard/worker")

    assert response.status_code == 200
    assert "123" in response.text


def test_worker_events_fragment_returns_html_only() -> None:
    session = TestSessionLocal()
    WorkerActivityService(session).log(action="claim", result="info", mode="dry_run", tweet_id="42")
    session.close()

    response = client.get("/dashboard/fragments/worker-events")

    assert response.status_code == 200
    assert "42" in response.text
    assert "<html" not in response.text.lower()


def test_worker_controls_fragment_shows_current_mode_and_queue_stats() -> None:
    response = client.get("/dashboard/fragments/worker-controls")

    assert response.status_code == 200
    assert "SAFE MODE" in response.text or "Dry Run" in response.text
    assert "<html" not in response.text.lower()


def test_safety_banner_fragment_shows_safe_mode_by_default() -> None:
    response = client.get("/dashboard/fragments/safety-banner")

    assert response.status_code == 200
    assert "SAFE MODE" in response.text
    assert "will NOT be posted" in response.text


def test_safety_banner_fragment_shows_live_mode_after_toggle() -> None:
    session = TestSessionLocal()
    WorkerConfigService(session).set_dry_run(False, changed_by="test")
    session.close()

    response = client.get("/dashboard/fragments/safety-banner")

    assert response.status_code == 200
    assert "LIVE MODE" in response.text
    assert "being posted to X" in response.text


def test_worker_toggle_mode_flips_dry_run_and_returns_updated_panel() -> None:
    response = client.post("/dashboard/worker/toggle-mode")

    assert response.status_code == 200
    session = TestSessionLocal()
    config = WorkerConfigService(session).get_config()
    session.close()
    assert config.dry_run is False  # started True (default), toggled to False
    assert config.updated_by == "dashboard"


def test_worker_stop_pauses_and_returns_updated_panel() -> None:
    response = client.post("/dashboard/worker/stop")

    assert response.status_code == 200
    assert "START WORKER" in response.text
    session = TestSessionLocal()
    config = WorkerConfigService(session).get_config()
    session.close()
    assert config.paused is True
    assert config.paused_by == "dashboard"


def test_worker_start_resumes_after_a_stop() -> None:
    client.post("/dashboard/worker/stop")

    response = client.post("/dashboard/worker/start")

    assert response.status_code == 200
    session = TestSessionLocal()
    config = WorkerConfigService(session).get_config()
    session.close()
    assert config.paused is False


def test_worker_retry_failed_resets_failed_items_and_logs_activity() -> None:
    session = TestSessionLocal()
    queue_service = QueueService(session)
    item = queue_service.enqueue(QueueType.OUTGOING, tweet_id="1", max_attempts=1)
    queue_service.dequeue(QueueType.OUTGOING, limit=10)
    queue_service.fail(item.id, "boom")
    session.close()

    response = client.post("/dashboard/worker/retry-failed")

    assert response.status_code == 200
    session = TestSessionLocal()
    refreshed = QueueService(session).get(item.id)
    events = WorkerActivityService(session).list_recent()
    session.close()
    assert refreshed.status.value == "pending"
    assert refreshed.attempts == 1
    assert any(e.action == "retry_failed" for e in events)


# --- Sprint 10A: GET /dashboard/analytics/data and /dashboard/analytics/export ----------------


def test_analytics_data_returns_every_top_level_section() -> None:
    _create_draft()

    response = client.get("/dashboard/analytics/data")
    body = response.json()

    assert response.status_code == 200
    assert body["range"] == "today"
    assert set(body.keys()) == {
        "range",
        "range_start",
        "range_end",
        "overview",
        "claude",
        "x_api",
        "queue",
        "charts",
    }
    assert set(body["overview"].keys()) == {
        "tweets_collected_today",
        "replies_generated_today",
        "replies_approved",
        "replies_posted",
        "failed_replies",
        "success_rate",
        "average_processing_time_seconds",
    }
    assert set(body["claude"].keys()) == {
        "total_requests",
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "estimated_cost",
        "average_reply_length",
        "average_claude_latency_ms",
    }
    assert set(body["x_api"].keys()) == {
        "posts_created",
        "replies_posted",
        "api_calls_today",
        "remaining_rate_limit",
        "reset_time",
    }
    assert set(body["queue"].keys()) == {
        "pending",
        "processing",
        "completed",
        "failed",
        "retry_count",
        "average_queue_time_seconds",
    }
    assert set(body["charts"].keys()) == {
        "hourly_replies",
        "daily_posts",
        "queue_throughput",
        "claude_token_usage",
    }
    assert body["claude"]["total_requests"] == 1


def test_analytics_data_accepts_range_query_param() -> None:
    response = client.get("/dashboard/analytics/data", params={"range": "30d"})

    assert response.status_code == 200
    assert response.json()["range"] == "30d"
    assert len(response.json()["charts"]["daily_posts"]) == 30


def test_analytics_data_rejects_invalid_range() -> None:
    response = client.get("/dashboard/analytics/data", params={"range": "bogus"})

    assert response.status_code == 400


def test_analytics_data_rejects_malformed_custom_dates() -> None:
    response = client.get(
        "/dashboard/analytics/data", params={"range": "custom", "start": "not-a-date", "end": "2026-07-03"}
    )

    assert response.status_code == 400


def test_analytics_export_csv_returns_a_csv_download() -> None:
    _create_draft()

    response = client.get("/dashboard/analytics/export", params={"format": "csv"})

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "attachment" in response.headers["content-disposition"]
    assert "overview" in response.text
    assert "claude" in response.text


def test_analytics_export_json_returns_a_json_download() -> None:
    _create_draft()

    response = client.get("/dashboard/analytics/export", params={"format": "json"})
    body = response.json()

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    assert "attachment" in response.headers["content-disposition"]
    assert body["claude"]["total_requests"] == 1


def test_analytics_export_defaults_to_json_when_format_omitted() -> None:
    response = client.get("/dashboard/analytics/export")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")


def test_analytics_export_rejects_unknown_format() -> None:
    response = client.get("/dashboard/analytics/export", params={"format": "xml"})

    assert response.status_code == 400


# --- Sprint 10B: Monitoring page, fragments, and the dashboard's Overall Health card ----------


def test_dashboard_page_includes_overall_health_card() -> None:
    response = client.get("/dashboard")

    assert response.status_code == 200
    assert "Overall Health" in response.text
    assert 'href="/dashboard/monitoring"' in response.text


def test_cards_fragment_includes_overall_health_card() -> None:
    response = client.get("/dashboard/fragments/cards")

    assert response.status_code == 200
    assert "Overall Health" in response.text


def test_monitoring_page_renders_all_sections() -> None:
    response = client.get("/dashboard/monitoring")

    assert response.status_code == 200
    assert "Monitoring" in response.text
    assert "Database" in response.text
    assert "Scheduler" in response.text
    assert "Reply Worker" in response.text
    assert "Claude API" in response.text
    assert "Twitter API" in response.text
    assert "OAuth" in response.text
    assert "Queue Engine" in response.text
    assert "Live Worker Monitor" in response.text
    assert "Queue Health" in response.text
    assert "System Health" in response.text
    assert "Alert Center" in response.text
    assert "Live Logs" in response.text


def test_monitoring_fragment_returns_html_only() -> None:
    response = client.get("/dashboard/fragments/monitoring")

    assert response.status_code == 200
    assert "Live Worker Monitor" in response.text
    assert "<html" not in response.text.lower()


def test_monitoring_alerts_fragment_returns_html_only() -> None:
    response = client.get("/dashboard/fragments/monitoring-alerts")

    assert response.status_code == 200
    assert "<html" not in response.text.lower()


def test_monitoring_alerts_fragment_shows_alerts_when_present() -> None:
    session = TestSessionLocal()
    queue_service = QueueService(session)
    for i in range(30):
        queue_service.enqueue(QueueType.OUTGOING, tweet_id=str(i))
    session.close()

    response = client.get("/dashboard/fragments/monitoring-alerts")

    assert response.status_code == 200
    assert "Queue backlog" in response.text


def test_monitoring_logs_fragment_returns_html_only() -> None:
    response = client.get("/dashboard/fragments/monitoring-logs")

    assert response.status_code == 200
    assert "<html" not in response.text.lower()


def test_monitoring_logs_fragment_accepts_level_and_category_filters() -> None:
    response = client.get("/dashboard/fragments/monitoring-logs", params={"level": "ERROR", "category": "TWITTER"})

    assert response.status_code == 200
