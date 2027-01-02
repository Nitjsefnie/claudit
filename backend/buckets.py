"""Display buckets on the page's clock."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from backend.constants import LATENCY_BUCKETS, MAX_DAYS, WEEK_S
from backend.env_config import getenv

ZONE = ZoneInfo(getenv("CLAUDIT_TIME_ZONE") or "Europe/Prague")


def page_days(c: Any) -> None:
    """Until the transaction ends, a day in its SQL is one of the page's."""
    c.execute("SELECT set_config('TimeZone', %s, true)", (ZONE.key,))


def start_sql(ts: str, width: int) -> str:
    # The hourly rollups are in UTC; before its origin date_bin errs.
    if width <= 3600:
        return f"date_bin(interval '{width} seconds', {ts}, timestamptz '0001-01-01 00:00:00+00')"
    return (f"(date_bin(interval '{width} seconds', {ts} AT TIME ZONE '{ZONE.key}', timestamp '0001-01-01')"
            f" AT TIME ZONE '{ZONE.key}')")


def middle_sql(ts: str, width: int) -> str:
    return f"{start_sql(ts, width)} + interval '{width // 2} seconds'"


def inside_sql(middle: str, width: int) -> str:
    """Takes Window.ends; buckets count whole."""
    return (f"{middle} >= {middle_sql('%s::timestamptz', width)}"
            f" AND {middle} - interval '{width // 2} seconds' < %s")


def _edges(ts: datetime, width: int) -> tuple[datetime, datetime]:
    # A clock change can repeat the edge: first and last reading.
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
    return _edges(start, width)[0]


def reaches_back(c: Any, end: datetime, days: int) -> bool:
    return bool(c.execute("SELECT min(hour) < %s FROM usage_rollup", (end - timedelta(days=days),)).fetchall()[0][0])


def stored_widths(c: Any) -> tuple[int, ...]:
    """Weeks come some days before a range asks for them."""
    return (*LATENCY_BUCKETS, *((WEEK_S,) if reaches_back(c, datetime.now(timezone.utc), MAX_DAYS - 10) else ()))
