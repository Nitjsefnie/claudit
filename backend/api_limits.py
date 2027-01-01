"""/api/limits: how much of each account's subscription limits is used, and its course over the range."""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Query

from backend import db
from backend.window import parse_window

router = APIRouter()
# An account the file no longer names is shown with its age for this long.
_KEEP = "interval '30 days'"


@router.get("/limits")
def limits(rng: str = Query("30d", alias="range")) -> dict:
    """The latest reading of each account and window, and in `course` the last one of each display bucket."""
    window = parse_window(rng)
    with db.viz_conn() as c:
        latest = c.execute(db.sql_text(f"""
            SELECT DISTINCT ON (window_s, account) account, window_s, used_percent, resets_at, seen_at
              FROM limit_reading WHERE seen_at > now() - {_KEEP}
             ORDER BY window_s, account, read_at DESC""")).fetchall()
        ends = {"width": window.bucket_s, "since": window.since, "until": window.until}
        course = c.execute(db.sql_text("""
            SELECT DISTINCT ON (account, window_s, floor(extract(epoch FROM at) / %(width)s)) account, window_s, at, used_percent
              FROM limit_reading CROSS JOIN LATERAL (VALUES (read_at), (seen_at)) ends(at)
             WHERE at >= %(since)s AND at < %(until)s
             ORDER BY account, window_s, floor(extract(epoch FROM at) / %(width)s), at DESC, read_at DESC"""), ends).fetchall()
    points: dict[tuple[str, int], list] = {}
    for account, window_s, at, used in course:
        points.setdefault((account, window_s), []).append([at.isoformat(), used])
    return {
        "range": rng,
        "now": datetime.now(timezone.utc).isoformat(),
        "limits": [{
            "account": account, "window_s": window_s, "used_percent": used,
            "resets_at": resets_at and resets_at.isoformat(), "read_at": seen_at.isoformat(),
            "course": points.get((account, window_s), []),
        } for account, window_s, used, resets_at, seen_at in latest],
    }
