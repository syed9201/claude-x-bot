"""Unit tests for DashboardService: summary counts, views, and log tailing."""

from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.database import Base
from app.models.oauth_token import OAuthToken
from app.models.post_queue import PostQueue
from app.models.reply_draft import ReplyDraft, ReplyDraftStatus
from app.models.reply_queue import QueueType
from app.services.dashboard_service import DashboardService
from app.services.queue_service import QueueService

engine = create_engine(
    "sqlite:///:memory:",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestSessionLocal = sessionmaker(bind=engine)


@pytest.fixture
def db() -> Generator[Session, None, None]:
    Base.metadata.create_all(bind=engine)
    session = TestSessionLocal()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(bind=engine)


def _make_draft(db: Session, *, status: ReplyDraftStatus, created_at: datetime | None = None) -> ReplyDraft:
    draft = ReplyDraft(
        tweet_id=None,
        prompt="You are the official AI social media manager.\n\nTweet: Chelsea sign a new striker.\nWrite a reply to this tweet.",
        reply="Nice signing!",
        model="claude-sonnet-5",
        tokens_input=10,
        tokens_output=20,
        cost_estimate=0.001,
        status=status,
    )
    db.add(draft)
    db.commit()
    db.refresh(draft)
    if created_at is not None:
        draft.created_at = created_at
        db.commit()
        db.refresh(draft)
    return draft


def test_get_summary_counts_drafts_by_status(db: Session) -> None:
    _make_draft(db, status=ReplyDraftStatus.PENDING)
    _make_draft(db, status=ReplyDraftStatus.PENDING)
    _make_draft(db, status=ReplyDraftStatus.APPROVED)
    _make_draft(db, status=ReplyDraftStatus.REJECTED)

    summary = DashboardService(db=db).get_summary()

    assert summary.pending_count == 2
    assert summary.approved_count == 1
    assert summary.rejected_count == 1
    assert summary.generated_today_count == 4


def test_get_summary_excludes_drafts_from_before_today(db: Session) -> None:
    yesterday = datetime.now(timezone.utc) - timedelta(days=1)
    _make_draft(db, status=ReplyDraftStatus.PENDING, created_at=yesterday)
    _make_draft(db, status=ReplyDraftStatus.PENDING)

    summary = DashboardService(db=db).get_summary()

    assert summary.generated_today_count == 1


def test_get_summary_reports_twitter_not_connected_when_no_token(db: Session) -> None:
    summary = DashboardService(db=db).get_summary()

    assert summary.twitter_connected is False
    assert summary.twitter_expires_in_seconds is None


def test_get_summary_reports_twitter_connected_when_token_has_refresh_token(db: Session) -> None:
    db.add(
        OAuthToken(
            provider="x",
            user_id="1",
            access_token="access",
            refresh_token="refresh",
            token_type="bearer",
            scope="tweet.read",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        )
    )
    db.commit()

    summary = DashboardService(db=db).get_summary()

    assert summary.twitter_connected is True
    assert summary.twitter_expires_in_seconds is not None
    assert summary.twitter_expires_in_seconds > 0


def test_get_summary_reports_queue_size(db: Session) -> None:
    draft = _make_draft(db, status=ReplyDraftStatus.APPROVED)
    db.add(PostQueue(draft_id=draft.id, tweet_id=None, reply_text="Nice signing!"))
    db.commit()

    summary = DashboardService(db=db).get_summary()

    assert summary.queue_size == 1


def test_to_pending_view_extracts_tweet_text_from_prompt(db: Session) -> None:
    draft = _make_draft(db, status=ReplyDraftStatus.PENDING)

    views = DashboardService.to_pending_view([draft])

    assert views[0].tweet_text == "Chelsea sign a new striker."
    assert views[0].reply == "Nice signing!"
    assert views[0].status == "pending"


def test_to_pending_view_projects_approval_edit_and_rejection_metadata(db: Session) -> None:
    approved = _make_draft(db, status=ReplyDraftStatus.APPROVED)
    approved.approved_by = "alice"
    approved.approved_at = datetime.now(timezone.utc)
    approved.edited = True
    approved.edited_by = "bob"
    approved.edited_at = datetime.now(timezone.utc)

    rejected = _make_draft(db, status=ReplyDraftStatus.REJECTED)
    rejected.rejection_reason = "Off-brand tone"
    db.commit()

    views = {view.id: view for view in DashboardService.to_pending_view([approved, rejected])}

    assert views[approved.id].approved_by == "alice"
    assert views[approved.id].approved_at is not None
    assert views[approved.id].edited is True
    assert views[approved.id].edited_by == "bob"
    assert views[approved.id].edited_at is not None
    assert views[rejected.id].rejection_reason == "Off-brand tone"
    assert views[rejected.id].model == "claude-sonnet-5"
    assert views[rejected.id].tokens_input == 10


def test_list_queue_view_returns_newest_first(db: Session) -> None:
    draft1 = _make_draft(db, status=ReplyDraftStatus.APPROVED)
    draft2 = _make_draft(db, status=ReplyDraftStatus.APPROVED)
    db.add(PostQueue(draft_id=draft1.id, tweet_id=None, reply_text="First"))
    db.commit()
    db.add(PostQueue(draft_id=draft2.id, tweet_id=None, reply_text="Second"))
    db.commit()

    items = DashboardService(db=db).list_queue_view()

    assert [item.reply_text for item in items] == ["Second", "First"]


def test_list_recent_logs_returns_empty_when_file_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.dashboard_service.LOG_FILE_PATH", Path("does-not-exist.log"))

    assert DashboardService.list_recent_logs() == []


def test_list_recent_logs_returns_last_n_lines(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log_file = tmp_path / "app.log"
    log_file.write_text("\n".join(f"line {i}" for i in range(10)) + "\n", encoding="utf-8")
    monkeypatch.setattr("app.services.dashboard_service.LOG_FILE_PATH", log_file)

    lines = DashboardService.list_recent_logs(max_lines=3)

    assert lines == ["line 7", "line 8", "line 9"]


def test_list_recent_replies_includes_all_statuses(db: Session) -> None:
    _make_draft(db, status=ReplyDraftStatus.PENDING)
    _make_draft(db, status=ReplyDraftStatus.APPROVED)
    _make_draft(db, status=ReplyDraftStatus.REJECTED)
    _make_draft(db, status=ReplyDraftStatus.POSTED)

    views = DashboardService(db=db).list_recent_replies()

    assert len(views) == 4
    assert {view.status for view in views} == {"pending", "approved", "rejected", "posted"}


def test_list_recent_replies_respects_limit(db: Session) -> None:
    for _ in range(5):
        _make_draft(db, status=ReplyDraftStatus.PENDING)

    views = DashboardService(db=db).list_recent_replies(limit=2)

    assert len(views) == 2


def test_list_reply_queue_view_projects_engine_items(db: Session) -> None:
    QueueService(db).enqueue(QueueType.INCOMING, tweet_id="42", priority=3)

    views = DashboardService(db=db).list_reply_queue_view()

    assert len(views) == 1
    assert views[0].queue_type == "incoming"
    assert views[0].tweet_id == "42"
    assert views[0].status == "pending"
    assert views[0].priority == 3
    assert views[0].attempts == 0
    assert views[0].scheduled_at


def test_get_analytics_aggregates_status_breakdown_tokens_and_cost(db: Session) -> None:
    draft1 = _make_draft(db, status=ReplyDraftStatus.PENDING)
    draft1.tokens_input = 10
    draft1.tokens_output = 20
    draft1.cost_estimate = 0.01
    draft2 = _make_draft(db, status=ReplyDraftStatus.APPROVED)
    draft2.tokens_input = 5
    draft2.tokens_output = 15
    draft2.cost_estimate = 0.02
    db.commit()

    QueueService(db).enqueue(QueueType.OUTGOING, tweet_id="1")

    analytics = DashboardService(db=db).get_analytics()

    assert analytics.total_drafts == 2
    assert analytics.status_breakdown.pending == 1
    assert analytics.status_breakdown.approved == 1
    assert analytics.total_tokens_input == 15
    assert analytics.total_tokens_output == 35
    assert analytics.total_cost_estimate == pytest.approx(0.03)
    assert analytics.queue_stats == {"pending": 1, "processing": 0, "completed": 0, "failed": 0}


def test_get_analytics_handles_no_drafts(db: Session) -> None:
    analytics = DashboardService(db=db).get_analytics()

    assert analytics.total_drafts == 0
    assert analytics.total_tokens_input == 0
    assert analytics.total_cost_estimate == 0.0


def test_get_settings_view_never_includes_secrets() -> None:
    view = DashboardService.get_settings_view()

    dumped = str(view)
    assert "ANTHROPIC_API_KEY" not in dumped
    assert view.claude_model
    assert isinstance(view.monitor_rules, list)
    assert len(view.monitor_rules) > 0
