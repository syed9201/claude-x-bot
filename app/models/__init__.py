"""ORM models package.

Importing model modules here registers them on ``Base.metadata`` for Alembic
autogeneration and for ``Base.metadata.create_all`` at startup.
"""

from app.db.database import Base
from app.models.football_collector_event import FootballCollectorEvent
from app.models.keyword import Keyword, KeywordCategory
from app.models.monitored_account import MonitoredAccount
from app.models.oauth_token import OAuthToken
from app.models.post_queue import PostQueue
from app.models.reply import Reply
from app.models.reply_draft import ReplyDraft, ReplyDraftStatus
from app.models.reply_queue import QueueStatus, QueueType, ReplyQueueItem
from app.models.tweet import ReplyStatus, Tweet
from app.models.worker_config import WorkerConfig
from app.models.worker_event import WorkerEvent

__all__ = [
    "Base",
    "FootballCollectorEvent",
    "Keyword",
    "KeywordCategory",
    "MonitoredAccount",
    "OAuthToken",
    "PostQueue",
    "QueueStatus",
    "QueueType",
    "Reply",
    "ReplyDraft",
    "ReplyDraftStatus",
    "ReplyQueueItem",
    "ReplyStatus",
    "Tweet",
    "WorkerConfig",
    "WorkerEvent",
]
