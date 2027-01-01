"""Live ingest progress and cache/pool readouts for /health."""
from __future__ import annotations

import logging
import re
import threading
from datetime import datetime, timezone

from fastapi.responses import JSONResponse
from starlette.responses import Response

from backend import cache, constants, db, parser_version, r2

# Live ingest progress, for /health. Held in memory rather than written to
# ingest_runs: that row's counters are only filled by the final UPDATE, so for
# the minutes a full reparse takes /health could report nothing at all. Single
# process (no --workers), so the scheduler thread that mutates this and the
# request thread that reads it share an interpreter.
_PROGRESS: dict = {"phase": "idle", "done": 0, "total": 0,
                   "run_id": None, "started_at": None}
_PROGRESS_LOCK = threading.Lock()

# The final row values (`_close_run`'s arguments after the run id) of a run
# that ended while the database was away: /health reads them until the next
# run writes them.
UNCLOSED: dict[int, tuple] = {}

HEALTH_TIMEOUT_S = 3.0

log = logging.getLogger("claudit.app")  # /health keeps its unit name


def progress_snapshot() -> dict:
    with _PROGRESS_LOCK:
        return dict(_PROGRESS)


def _set_progress(**kw) -> None:
    """Update live progress.

    Single-writer by construction: _RUN_LOCK admits one run at a time, so
    nothing else can interleave into this dict. Overlapping runs sharing one
    slot would let `total` change mid-run and `done` pass 100% and then go
    backwards.
    """
    with _PROGRESS_LOCK:
        _PROGRESS.update(kw)


def health() -> Response:
    last_ingest = None
    try:
        with db.viz_conn(timeout=HEALTH_TIMEOUT_S) as c:
            row = c.execute(
                "SELECT id, started_at, finished_at, trigger, "
                "r2_listed, reparsed, newer, error "
                "FROM ingest_runs ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if row:
                finished_at, stored_error = row[2], row[7]
                if finished_at is None and row[0] in UNCLOSED:
                    finished_at, stored_error = UNCLOSED[row[0]][0], UNCLOSED[row[0]][-1]
                error = r2.redact(stored_error)
                if error:
                    # Sanitize persisted error text defensively; public health errors
                    # must stay count-only even when stored rows contain object keys.
                    error = re.sub(
                        r"(?s)^(\d+ objects? failed after retries):.*", r"\1", error)
                last_ingest = {
                    "id": row[0],
                    "started_at": row[1].isoformat() if row[1] else None,
                    "finished_at": finished_at.isoformat() if finished_at else None,
                    "trigger": row[3],
                    "r2_listed": row[4],
                    "reparsed": row[5],
                    "newer": row[6],
                    "error": error,
                }
    except Exception:  # noqa: BLE001
        # Driver text can name hosts, databases, buckets — the public
        # body gets a generic message; the details go to the logs.
        log.exception("health: database query failed")
        # A status-code monitor (curl -fsS, an LB probe) never parses the
        # body, so failing only in the body reads as healthy to it. 503
        # carries the same JSON fields.
        return JSONResponse(
            status_code=503,
            content={
                "ok": False, "db": False, "error": "database unavailable",
                "version": constants.VERSION,
                "parser_version": parser_version.PARSER_VERSION,
                "now": datetime.now(timezone.utc).isoformat(),
            },
        )
    # Live progress for the run in flight. ingest_runs only gains its
    # counters in the final UPDATE, which is written only after the
    # derived-state rebuilds finish — so a caller watching that row sees
    # nothing for minutes, then "done" with the rollups already rebuilt;
    # the progress readout below is what shows the rebuilds in flight.
    prog = progress_snapshot()
    running = prog.get("phase") not in (None, "idle")
    ingest_progress = None
    if running:
        done, total = prog.get("done") or 0, prog.get("total") or 0
        ingest_progress = {
            "phase": prog.get("phase"),
            "done": done,
            "total": total,
            "pct": round(100.0 * done / total, 1) if total else None,
            "run_id": prog.get("run_id"),
            "started_at": prog.get("started_at"),
        }

    return JSONResponse(content={
        "ok": True, "db": True,
        "ingest_running": running,
        "ingest_progress": ingest_progress,
        "last_ingest": last_ingest,
        # Which build is answering. The DB-error branch above reports it
        # too: "which version is broken" is exactly the question asked when
        # /health is failing, so it must not be the field that goes missing.
        "version": constants.VERSION,
        "parser_version": parser_version.PARSER_VERSION,
        # Expose cache outcomes and pool gauges for production diagnosis of
        # slow opens and requests queued during ingest.
        "cache": cache_readout(),
        "now": datetime.now(timezone.utc).isoformat(),
    })


def cache_readout() -> dict:
    return {
        "outcomes": cache.response_cache.outcomes(),
        "pool": db.viz_pool_statistics(),
    }
