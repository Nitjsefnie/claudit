"""The stretch of time an answer covers: `7d`, `12h`, `all`, or two instants as `<from>..<to>`."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import LiteralString, NamedTuple

from fastapi import HTTPException

from backend import buckets, db
from backend.api_common import _bucket_seconds, _parse_range
from backend.constants import LATENCY_BUCKETS, MAX_DAYS, WEEK_S

OPEN = datetime.max.replace(tzinfo=timezone.utc)


class Window(NamedTuple):
    since: datetime
    until: datetime
    bucket_s: int

    @property
    def live(self) -> bool:
        """Whether hours are too coarse, so that the rollups cannot answer."""
        return self.bucket_s < 3600

    @property
    def stored(self) -> bool:
        """Whether the percentile rollups hold this width."""
        return self.bucket_s in (*LATENCY_BUCKETS, WEEK_S)

    @property
    def closed(self) -> bool:
        return self.until != OPEN

    @property
    def ends(self) -> list[datetime]:
        return [self.since, self.until]


def since(start: datetime, bucket_s: int = 300) -> Window:
    return Window(start, OPEN, bucket_s)


def inside(column: LiteralString, hours: bool = False) -> LiteralString:
    """Takes Window.ends. A rollup's `hours` count whole at both ends."""
    return f"({column} >= {"date_trunc('hour', %s::timestamptz)" if hours else '%s'} AND {column} < %s)"


def _instant(text: str) -> datetime:
    at = datetime.fromisoformat(text)
    if at.tzinfo is None:
        raise ValueError("no zone")
    return at.astimezone(timezone.utc)


def _width(start: datetime, end: datetime) -> int:
    if end - start > timedelta(days=MAX_DAYS):
        with db.viz_conn() as c:
            if buckets.reaches_back(c, end, MAX_DAYS):
                return WEEK_S
    return _bucket_seconds(end - start)


def _whole_hours(window: Window) -> Window:
    """What the rollups answer for, so that a figure read from elsewhere covers the same time."""
    if window.live:
        return window
    first, last = (at.replace(minute=0, second=0, microsecond=0) for at in window[:2])
    return window._replace(since=first, until=last + timedelta(hours=window.until > last) if window.until <= OPEN - timedelta(hours=1) else OPEN)


def parse_window(rng: str, now: datetime | None = None) -> Window:
    now = now or datetime.now(timezone.utc)
    if ".." not in rng:
        start = now - _parse_range(rng)
        return _whole_hours(Window(start, OPEN, _width(start, now)))
    try:
        first, last = rng.split("..")
        start, end = _instant(first), _instant(last) if last else OPEN
    except (ValueError, OverflowError):
        raise HTTPException(400, f"bad range: {rng!r}") from None
    if start >= min(end, now):
        raise HTTPException(400, f"empty range: {rng!r}")
    return _whole_hours(Window(start, end, _width(start, min(end, now))))
