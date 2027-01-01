"""The stretch of time an answer covers: `7d`, `12h`, `all`, or two instants as `<from>..<to>`."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import LiteralString, NamedTuple

from fastapi import HTTPException

from backend.api_common import _bucket_seconds, _parse_range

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


def parse_window(rng: str, now: datetime | None = None) -> Window:
    now = now or datetime.now(timezone.utc)
    if ".." not in rng:
        span = _parse_range(rng)
        return Window(now - span, OPEN, _bucket_seconds(span))
    try:
        first, last = rng.split("..")
        start, end = _instant(first), _instant(last) if last else OPEN
    except (ValueError, OverflowError):
        raise HTTPException(400, f"bad range: {rng!r}") from None
    if start >= min(end, now):
        raise HTTPException(400, f"empty range: {rng!r}")
    return Window(start, end, _bucket_seconds(min(end, now + timedelta(days=1)) - start))
