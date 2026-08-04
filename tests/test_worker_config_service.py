"""Unit tests for WorkerConfigService: the DB-persisted dry-run/live and pause runtime config."""

from collections.abc import Generator

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.database import Base
from app.services.worker_activity_service import WorkerActivityService
from app.services.worker_config_service import MODE_DRY_RUN, MODE_LIVE, WorkerConfigService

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


def test_get_config_seeds_a_safe_default_row_on_first_access(db: Session) -> None:
    config = WorkerConfigService(db).get_config()

    assert config.dry_run is True
    assert config.paused is False
    assert config.updated_by is None


def test_get_config_does_not_reseed_on_subsequent_calls(db: Session) -> None:
    service = WorkerConfigService(db)
    first = service.get_config()

    second = service.get_config()

    assert first.id == second.id


def test_set_dry_run_updates_the_flag_and_who_changed_it(db: Session) -> None:
    service = WorkerConfigService(db)

    config = service.set_dry_run(False, changed_by="alice")

    assert config.dry_run is False
    assert config.updated_by == "alice"


def test_set_dry_run_logs_a_mode_change_event_when_the_value_actually_changes(db: Session) -> None:
    service = WorkerConfigService(db)

    service.set_dry_run(False, changed_by="alice")  # default is already True -> real change

    events = WorkerActivityService(db).list_recent()
    mode_changes = [e for e in events if e.action == "mode_change"]
    assert len(mode_changes) == 1
    assert mode_changes[0].actor == "alice"
    assert mode_changes[0].mode == MODE_LIVE
    assert mode_changes[0].detail == "dry_run -> live"


def test_set_dry_run_does_not_log_when_the_value_is_unchanged(db: Session) -> None:
    service = WorkerConfigService(db)

    service.set_dry_run(True, changed_by="alice")  # already True by default -> no-op

    events = WorkerActivityService(db).list_recent()
    assert [e for e in events if e.action == "mode_change"] == []


def test_pause_sets_paused_flag_and_records_who_and_when(db: Session) -> None:
    service = WorkerConfigService(db)

    config = service.pause(paused_by="alice")

    assert config.paused is True
    assert config.paused_by == "alice"
    assert config.paused_at is not None


def test_pause_logs_a_stop_activity_event(db: Session) -> None:
    service = WorkerConfigService(db)

    service.pause(paused_by="alice")

    events = WorkerActivityService(db).list_recent()
    stop_events = [e for e in events if e.action == "stop"]
    assert len(stop_events) == 1
    assert stop_events[0].actor == "alice"


def test_resume_clears_the_paused_flag(db: Session) -> None:
    service = WorkerConfigService(db)
    service.pause(paused_by="alice")

    config = service.resume(resumed_by="bob")

    assert config.paused is False
    assert config.updated_by == "bob"


def test_resume_logs_a_start_activity_event(db: Session) -> None:
    service = WorkerConfigService(db)
    service.pause(paused_by="alice")

    service.resume(resumed_by="bob")

    events = WorkerActivityService(db).list_recent()
    start_events = [e for e in events if e.action == "start"]
    assert len(start_events) == 1
    assert start_events[0].actor == "bob"


def test_mode_label_reflects_dry_run_flag(db: Session) -> None:
    service = WorkerConfigService(db)

    dry_run_config = service.get_config()
    assert WorkerConfigService.mode_label(dry_run_config) == MODE_DRY_RUN

    live_config = service.set_dry_run(False, changed_by="alice")
    assert WorkerConfigService.mode_label(live_config) == MODE_LIVE
