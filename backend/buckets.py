"""The page's time zone, and the display buckets aligned to it."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from backend.env_config import getenv

ZONE = ZoneInfo(getenv("CLAUDIT_TIME_ZONE") or "Europe/Prague")


def start_sql(ts: str, width: int) -> str:
    """The start of the bucket `ts` falls in: a whole UTC multiple up to an hour, as the hourly
    rollups are stored, and above it a multiple of the local clock, so a day begins at midnight."""
    # Older servers misplace edges before the origin.
    if width <= 3600:
        return f"date_bin(interval '{width} seconds', {ts}, timestamptz '0001-01-01 00:00:00+00')"
    return (f"(date_bin(interval '{width} seconds', {ts} AT TIME ZONE '{ZONE.key}', timestamp '0001-01-01')"
            f" AT TIME ZONE '{ZONE.key}')")


def middle_sql(ts: str, width: int) -> str:
    """What an answer and the percentile rollups call the bucket of `ts`."""
    return f"{start_sql(ts, width)} + interval '{width // 2} seconds'"


def start_of(ts: datetime, width: int) -> datetime:
    zone = timezone.utc if width <= 3600 else ZONE
    local = ts.astimezone(zone).replace(tzinfo=None)
    floored = local - (local - datetime.min) % timedelta(seconds=width)
    # A clock change at the edge: Postgres takes standard time, the later of the two readings.
    return max(floored.replace(tzinfo=zone, fold=fold).astimezone(timezone.utc) for fold in (0, 1))


def start_after(start: datetime, width: int) -> datetime:
    return start_of(start + timedelta(seconds=width * 1.5), width)
