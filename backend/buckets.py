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


def _edges(ts: datetime, width: int) -> tuple[datetime, datetime]:
    """Where the bucket of `ts` starts: the first instant in it, and the one Postgres names it by.
    They differ where a clock change repeats the edge: `AT TIME ZONE` takes the later reading."""
    zone = timezone.utc if width <= 3600 else ZONE
    local = ts.astimezone(zone).replace(tzinfo=None)
    floored = local - (local - datetime.min) % timedelta(seconds=width)
    readings = [floored.replace(tzinfo=zone, fold=fold).astimezone(timezone.utc) for fold in (0, 1)]
    shown = [at for at in readings if at.astimezone(zone).replace(tzinfo=None) == floored]
    return min(shown, default=max(readings)), max(readings)


def start_of(ts: datetime, width: int) -> datetime:
    return _edges(ts, width)[1]


def start_after(start: datetime, width: int) -> datetime:
    return start_of(start + timedelta(seconds=width * 1.5), width)


def first_of(start: datetime, width: int) -> datetime:
    """The first instant that falls in the bucket of this start."""
    return _edges(start, width)[0]
