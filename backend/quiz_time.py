"""Asia/Colombo time helpers for the quiz draw.

Sri Lanka uses UTC+05:30 with no daylight saving. The cloud runs in UTC, so
every hour bucket and draw time must be computed explicitly in Colombo time.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

COLOMBO = ZoneInfo("Asia/Colombo")
UTC = timezone.utc


def _require_aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Datetime must be timezone-aware")
    return value


def colombo_hour_key(value: datetime) -> str:
    return _require_aware(value).astimezone(COLOMBO).strftime("%Y-%m-%dT%H")


def next_colombo_hour_boundary(value: datetime) -> datetime:
    local = _require_aware(value).astimezone(COLOMBO)
    next_hour = local.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    return next_hour.astimezone(UTC)


def format_colombo_time(value: datetime) -> str:
    return _require_aware(value).astimezone(COLOMBO).strftime("%H:%M")
