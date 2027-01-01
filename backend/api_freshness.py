"""GET /api/freshness: up to when the stored data reaches."""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Request

from backend import constants, db

router = APIRouter()

# A run that failed on single objects has read the others (ingest_runs.failure_summary).
_FRESHNESS_SQL = """
    WITH closed AS (
      SELECT id, started_at, error IS NULL OR error LIKE '% failed after retries' AS read
        FROM ingest_runs WHERE finished_at IS NOT NULL)
    SELECT (SELECT max(started_at) FROM closed WHERE read),
           (SELECT NOT read FROM closed ORDER BY id DESC LIMIT 1),
           (SELECT max(ts) FROM records WHERE is_canonical)
"""


@router.get("/freshness")
def freshness(request: Request) -> dict:
    """A run's start, not its end: a transcript may have grown after it was read."""
    with db.viz_conn() as c:
        row = c.execute(_FRESHNESS_SQL).fetchone()
    assert row is not None
    read_at, failed, newest = row
    scheduler = getattr(request.app.state, "scheduler", None)
    job = scheduler.get_job(constants.INGEST_JOB) if scheduler else None
    times = {"read_at": read_at, "newest_request": newest, "next_read": job and job.next_run_time,
             "now": datetime.now(timezone.utc)}
    return {"last_failed": bool(failed), "interval_s": constants.INGEST_INTERVAL_S,
            **{key: value and value.isoformat() for key, value in times.items()}}
