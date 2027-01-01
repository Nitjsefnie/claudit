"""Readings of an account's subscription limits, from the file the operator's own tool rewrites (CLAUDIT_LIMITS_FILE)."""
from __future__ import annotations

import json
import logging
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple

from backend import db
from backend.env_config import getenv

log = logging.getLogger("claudit.limits")

FILE_ENV = "CLAUDIT_LIMITS_FILE"
READ_INTERVAL_S = 60
_UNIT_S = {"h": 3600, "d": 86400}
_MAX_WINDOW_S = 366 * 86400


class Reading(NamedTuple):
    account: str
    window_s: int
    read_at: datetime
    used_percent: float
    resets_at: datetime | None


def _instant(value: Any) -> datetime:
    at = datetime.fromisoformat(value)
    if at.tzinfo is None:
        raise ValueError(f"no time zone: {value!r}")
    return at.astimezone(timezone.utc)


def parse_reading(entry: Any) -> Reading:
    account, used = entry["account"], float(entry["used_percent"])
    window = re.fullmatch(r"([1-9]\d{0,3})([hd])", entry["window"])
    if not isinstance(account, str) or not account.strip() or "\0" in account or len(account) > 200:
        raise ValueError("bad account")
    if window is None or (window_s := int(window[1]) * _UNIT_S[window[2]]) > _MAX_WINDOW_S:
        raise ValueError(f"bad window: {entry['window']!r}")
    if not math.isfinite(used) or not 0 <= used <= 1000:
        raise ValueError(f"bad used_percent: {used!r}")
    resets_at = entry.get("resets_at")
    return Reading(account.strip(), window_s, _instant(entry["read_at"]), used, None if resets_at is None else _instant(resets_at))


def read_file(path: str) -> list[Reading]:
    """The file's readings; a bad entry is logged and left out, as is a file that cannot be read."""
    try:
        entries = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(entries, list):
            raise ValueError("not a list")
    except (OSError, ValueError) as error:
        log.warning("%s: %s", FILE_ENV, error)
        return []
    readings = []
    for entry in entries:
        try:
            readings.append(parse_reading(entry))
        except (ValueError, TypeError, KeyError, OverflowError) as error:
            log.warning("%s: entry left out: %s: %s", FILE_ENV, type(error).__name__, error)
    return readings


# A vendor's reset time moves by seconds between two readings: under a minute is no change.
_STORE_SQL = """
    WITH latest AS (
      SELECT read_at, seen_at, used_percent, resets_at FROM limit_reading
       WHERE account = %(account)s AND window_s = %(window_s)s ORDER BY read_at DESC LIMIT 1),
    same AS (
      SELECT read_at FROM latest
       WHERE used_percent = %(used_percent)s::real
         AND (resets_at IS NOT DISTINCT FROM %(resets_at)s::timestamptz OR abs(extract(epoch FROM resets_at - %(resets_at)s::timestamptz)) < 60)),
    seen AS (
      UPDATE limit_reading l SET seen_at = greatest(l.seen_at, %(read_at)s) FROM same
       WHERE l.account = %(account)s AND l.window_s = %(window_s)s AND l.read_at = same.read_at)
    INSERT INTO limit_reading (account, window_s, read_at, seen_at, used_percent, resets_at)
    SELECT %(account)s, %(window_s)s, %(read_at)s, %(read_at)s, %(used_percent)s, %(resets_at)s
     WHERE NOT EXISTS (SELECT FROM same) AND NOT EXISTS (SELECT FROM latest WHERE seen_at >= %(read_at)s)
"""


def store(readings: list[Reading]) -> None:
    """A row for each changed value; an unchanged one only moves its row's `seen_at`."""
    with db.viz_conn() as conn:
        for reading in readings:
            conn.execute(db.sql_text(_STORE_SQL), reading._asdict())


def collect() -> None:
    """The scheduled read; never raises."""
    try:
        store(read_file(getenv(FILE_ENV) or ""))
    except Exception:  # pylint: disable=broad-exception-caught
        log.exception("%s: readings not stored", FILE_ENV)
