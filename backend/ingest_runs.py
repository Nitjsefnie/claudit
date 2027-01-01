"""ingest_runs row lifecycle: open at run start, close at run end.

ingest re-exports _open_run and _close_run for existing callers.
"""
from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone

from backend import db, ingest_progress, r2

log = logging.getLogger("claudit.ingest")

# The ingest_runs.error text an aborted run is closed with. The row text
# spells "aborted: <cause>"; a plain shutdown keeps this exact value.
_ABORT_ERROR = "aborted: shutdown requested"

# The ingest_runs.error text the run-start sweep closes a crash leftover
# with. Same "aborted: ..." family as _ABORT_ERROR, but a
# distinct value: /health must let an operator tell "died without a
# graceful stop" from "stopped cleanly".
_STALE_ERROR = "aborted: previous run died without closing (crash)"


def failure_summary(failed: list[tuple[str, str]]) -> str | None:
    """Count failed objects for `ingest_runs.error`.

    This text feeds the unauthenticated /health endpoint, so
    names must not cross that boundary. Failed keys stay in the
    `_record_failure` log and the admin-only `failed_keys` summary.
    """
    if not failed:
        return None
    count = len(failed)
    noun = "object" if count == 1 else "objects"
    return f"{count} {noun} failed after retries"


def failed_public_keys(failed: list[tuple[str, str]]) -> list[str]:
    """Return bucket-stripped failed keys for authenticated triage."""
    return [r2.public_key(key) or key for key, _ in failed]


def _open_run(started: datetime, trigger: str) -> int:
    with db.viz_conn() as c, c.cursor() as cur:
        cur.execute(
            "INSERT INTO ingest_runs (started_at, trigger) VALUES (%s, %s) "
            "RETURNING id",
            (started, trigger),
        )
        row = cur.fetchone()
        assert row is not None  # INSERT ... RETURNING always yields a row
        run_id = row[0]
        c.commit()
    return run_id


def _close_run(run_id: int, finished: datetime, listed: int, reparsed: int,
               inserted: int, deleted: int, newer: int,
               err: str | None) -> None:
    """Write the final counters onto the ingest_runs row.

    `newer` counts the files this run declined to reparse because their
    stored parser_version is newer than this binary's own (the
    rollback guard). Persisted so /health can show a rollback in progress
    without trawling the logs.
    """
    with db.viz_conn() as c, c.cursor() as cur:
        cur.execute(
            "UPDATE ingest_runs SET finished_at=%s, r2_listed=%s, "
            "reparsed=%s, inserted=%s, deleted=%s, newer=%s, "
            "error=%s WHERE id=%s",
            (finished, listed, reparsed, inserted, deleted, newer, err,
             run_id),
        )
        c.commit()


@contextmanager
def kept_for_next_run(run_id: int, *final) -> Iterator[None]:
    """Keep the final values of a run whose row cannot be written."""
    try:
        yield
    except Exception as exc:
        *values, err = final
        ingest_progress.UNCLOSED[run_id] = (
            *values, err or f"{type(exc).__name__}: details are in the server log")
        raise


def _close_unclosed() -> None:
    for run_id, final in list(ingest_progress.UNCLOSED.items()):
        _close_run(run_id, *final)
        ingest_progress.UNCLOSED.pop(run_id, None)


def close_open_run(err: str = _ABORT_ERROR) -> bool:
    """Close a still-open run as aborted after teardown's bounded wait.

    A long statement may outlive cooperative abort steps. Write only a
    still-open row, so the run thread's own close wins on either side.
    Return whether this call closed the row."""
    run_id = ingest_progress.progress_snapshot().get("run_id")
    if run_id is None:
        return False
    with db.viz_conn() as c, c.cursor() as cur:
        cur.execute(
            "UPDATE ingest_runs SET finished_at = %s, error = %s "
            "WHERE id = %s AND finished_at IS NULL",
            (datetime.now(timezone.utc), err, run_id),
        )
        closed = bool(cur.rowcount)
        c.commit()
    return closed


def sweep_stale_runs() -> int:
    """Close every still-open ingest_runs row as a crash leftover.

    Called at the top of a run that holds the db-wide advisory lock
    (ingest._db_run_lock): the server releases that lock the moment the
    holding connection dies, so an open row under it proves the process
    that opened it is gone — the SIGKILL shape the graceful paths  can never close behind. No host/pid columns are needed: the
    lock is the liveness proof. One set-based UPDATE; returns how many
    rows it closed. The lock also serialises runs, so a row the current
    run thread will close itself cannot exist at sweep time.
    """
    with db.viz_conn() as c, c.cursor() as cur:
        cur.execute(
            "UPDATE ingest_runs SET finished_at = %s, error = %s "
            "WHERE finished_at IS NULL",
            (datetime.now(timezone.utc), _STALE_ERROR),
        )
        closed = cur.rowcount
        c.commit()
    return closed


def _open_run_swept(trigger: str) -> tuple[datetime, int]:
    """Sweep crash leftovers, then book this run's row.

    Called in place of _open_run at the top of a run that holds the
    db-wide advisory lock (ingest._db_run_lock): the server releases the
    lock the moment the holding connection dies, so an open row under it
    proves the process that opened it is gone — the SIGKILL shape the
    graceful paths  can never close behind. No host/pid
    columns are needed: the lock is the liveness proof. `started` is
    taken AFTER the sweep, so the booked row starts when the run itself
    does, and the sweep provably landed before the booking.
    """
    _close_unclosed()
    closed = sweep_stale_runs()
    if closed:
        log.warning(
            "ingest (%s): closed %d ingest_runs row(s) the previous "
            "process left open (it died without a graceful stop)",
            trigger, closed)
    started = datetime.now(timezone.utc)
    return started, _open_run(started, trigger)
