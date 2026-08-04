"""WorkerConfigService: the runtime, DB-persisted configuration for the reply worker.

Replaces the static `DRY_RUN` environment variable for anything that changes at
runtime — dry-run/live mode and the emergency pause — so an operator can flip
either from the dashboard without restarting the server. `ReplyWorkerService`
calls `get_config()` fresh at the start of every processing cycle; nothing here
is cached across calls.
"""

from datetime import datetime, timezone
from typing import Annotated

from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.logger import logger
from app.db.database import get_db
from app.models.worker_config import WorkerConfig
from app.services.worker_activity_service import WorkerActivityService

MODE_DRY_RUN = "dry_run"
MODE_LIVE = "live"


class WorkerConfigService:
    """Reads and mutates the single `worker_config` row, logging every change made through it."""

    def __init__(self, db: Session) -> None:
        self._db = db
        self._activity_service = WorkerActivityService(db)

    def get_config(self) -> WorkerConfig:
        """Return the current worker config, creating the default (safe) row if none exists yet."""
        config = self._db.scalar(select(WorkerConfig).limit(1))
        if config is None:
            config = WorkerConfig(dry_run=True, paused=False)
            self._db.add(config)
            self._db.commit()
            self._db.refresh(config)
            logger.info("Worker config: seeded default row (dry_run=True, paused=False)")
        return config

    def set_dry_run(self, dry_run: bool, *, changed_by: str) -> WorkerConfig:
        """Toggle dry-run/live mode. Takes effect on the worker's very next processing cycle."""
        config = self.get_config()
        previous = config.dry_run
        config.dry_run = dry_run
        config.updated_at = datetime.now(timezone.utc)
        config.updated_by = changed_by
        self._db.commit()
        self._db.refresh(config)

        if previous != dry_run:
            new_mode = self.mode_label(config)
            old_mode = MODE_DRY_RUN if previous else MODE_LIVE
            logger.warning(f"Worker config: mode changed {old_mode} -> {new_mode} by {changed_by!r}")
            self._activity_service.log(
                action="mode_change",
                result="info",
                mode=new_mode,
                actor=changed_by,
                detail=f"{old_mode} -> {new_mode}",
            )
        return config

    def pause(self, *, paused_by: str) -> WorkerConfig:
        """Emergency stop: the outgoing worker skips every cycle until `resume()` is called.
        The scheduler tick, the incoming worker, and the tweet monitor are unaffected."""
        config = self.get_config()
        config.paused = True
        config.paused_at = datetime.now(timezone.utc)
        config.paused_by = paused_by
        self._db.commit()
        self._db.refresh(config)

        logger.warning(f"Worker EMERGENCY STOP triggered by {paused_by!r}, outgoing posting paused")
        self._activity_service.log(action="stop", result="info", mode=self.mode_label(config), actor=paused_by)
        return config

    def resume(self, *, resumed_by: str) -> WorkerConfig:
        """Resume normal outgoing processing after an emergency stop."""
        config = self.get_config()
        config.paused = False
        config.updated_at = datetime.now(timezone.utc)
        config.updated_by = resumed_by
        self._db.commit()
        self._db.refresh(config)

        logger.info(f"Worker resumed by {resumed_by!r}, outgoing posting active again")
        self._activity_service.log(action="start", result="info", mode=self.mode_label(config), actor=resumed_by)
        return config

    @staticmethod
    def mode_label(config: WorkerConfig) -> str:
        """The short mode string ("dry_run"/"live") used in logs, events, and API responses."""
        return MODE_DRY_RUN if config.dry_run else MODE_LIVE


def get_worker_config_service(db: Annotated[Session, Depends(get_db)]) -> WorkerConfigService:
    """FastAPI dependency that provides a request-scoped WorkerConfigService."""
    return WorkerConfigService(db=db)
