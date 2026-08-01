"""Datetime helpers."""

from datetime import datetime, timezone


def ensure_utc(value: datetime) -> datetime:
    """Return ``value`` as a timezone-aware UTC datetime.

    SQLite does not persist timezone info, so datetimes stored as UTC come back
    naive when read from it. This normalizes both naive and aware inputs to UTC
    so callers can safely compare them against `datetime.now(timezone.utc)`.
    """
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
