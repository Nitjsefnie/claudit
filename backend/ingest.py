"""R2 → Postgres ingest.

Each transcript key that `key_layout.classify()` accepts, in any bucket of
CLAUDIT_R2_BUCKET, is one row in `files`, keyed `<bucket>/<object-key>`, with its rows
in `records`. A uuid in several files is settled into records.is_canonical, which reads
filter on.

A file is parsed again when its row is missing, its etag or policy changed, or its
version is below its format's floor. Never when the stored parser_version is NEWER: an
older binary writes its own column list and would NULL each column it does not know.
A file whose key is gone is deleted, its rows by CASCADE.

A file's row and its fact rows are written in one transaction, so a crash leaves the old
state or the new. Orphan deletes and project rows commit on their own.
"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures.process import BrokenProcessPool
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import partial

import psycopg

from backend import flags, ingest_collection, collection_rollups
from backend.flags import CollectionPolicy
from backend import blob_cache, cache, constants, db, events, ingest_fetch, ingest_vacuum, key_layout, lane_projects, parse, parser_version, r2, timing  # pylint: disable=unused-import
from backend.ingest_fetch import (  # noqa: F401  (re-export)
    fetch_with_retry as _fetch_with_retry,
    parse_process_count, persist_thread_count,
    pipeline_pool as _pipeline_pool, pipeline_threads as _pipeline_threads,
    record_failure as _record_failure, resolve as _resolve, worker_count,
)
from backend.ingest_persist import _persist  # noqa: F401  (re-export)
from backend.ingest_runs import (  # noqa: F401  (re-export)  # pylint: disable=unused-import
    _ABORT_ERROR, _close_run, _open_run, _open_run_swept, close_open_run,
    failed_public_keys, failure_summary, kept_for_next_run, sweep_stale_runs,
)
from backend.ingest_scan import (  # noqa: F401  (re-export)  # pylint: disable=unused-import
    _Wire, _fetch_marker, _resolve_project_paths, _scan_objects,
)
from backend import ingest_lockwatch
from backend.ingest_lockwatch import (  # noqa: F401  (re-export)  # pylint: disable=unused-import
    _INGEST_LOCK_KEY, _db_run_lock,
)
from backend.ingest_reprice import IngestAborted, reprice_stale  # noqa: F401  (re-export)
from backend.ingest_timing import (  # noqa: F401  (re-export)
    _RUN_TIMING, _RunTiming, _record_phase, _record_scope, _timed_step,
)
from backend.ingest_walk import (  # noqa: F401  (re-export)  # pylint: disable=unused-import
    _stored_version_is_newer, _track_project, _track_walked_project,
)
from backend.ingest_rollups import (  # noqa: F401  (re-export)
    purge_suppressed, rebuild_agent_rollup, rebuild_api_error_rollup,
    rebuild_context_impact_rollup, rebuild_ctx_cost_rollup,
    rebuild_dispatch_brief_rollup, rebuild_dispatch_rollup,
    rebuild_latency_rollup, rebuild_response_size_rollup, rebuild_rollup,
    rebuild_tool_error_rollup, rebuild_tool_rollup, rebuild_web_metrics_rollup,
    recompute_canonical, resolve_teammate_agent_types,
)
from backend.ingest_scope import (  # noqa: F401  (re-export)
    begin_scope, current_scope, finish_scope, mark_rebuilt,
)
from backend.project_aliases import fold_tracked, rekey_folded_projects
from backend.ingest_warm import WARM_RANGES, warm_common  # noqa: F401  (re-export)  # pylint: disable=unused-import
from backend.ingest_progress import _set_progress, progress_snapshot  # noqa: F401  (re-export)  # pylint: disable=unused-import
# Callers resolve these on this module, and tests patch them here.
from backend.ingest_orphans import (  # noqa: F401  (re-export)
    _delete_orphan_projects, _delete_orphans,
)

log = logging.getLogger("claudit.ingest")

# One ingest at a time: an hourly tick can fall into the startup run or a full reparse,
# and its todo would predate that run's commits. Skipping is right, since the next tick
# resumes the work.
_RUN_LOCK = threading.Lock()

# Set at teardown: bounded steps then raise IngestAborted instead of waiting for
# SIGKILL, and the next successful run rebuilds the derived state.
_SHUTDOWN = threading.Event()


def request_shutdown() -> None:
    """Stop the run in flight at its next bounded step; later runs skip."""
    _SHUTDOWN.set()


def clear_shutdown() -> None:
    """Only after teardown's bounded wait, when nothing can start a run any more: a
    request that outlives its teardown would stop runs of others in this interpreter.
    """
    _SHUTDOWN.clear()


def _check_shutdown() -> None:
    """Raise IngestAborted on a requested shutdown or a lost database lock. For bounded steps only."""
    if _SHUTDOWN.is_set():
        raise IngestAborted("shutdown requested")
    ingest_lockwatch.check_lock_alive()


def _shutdown_cancel(exc: BaseException) -> bool:
    """Whether a stop of the service raised `exc`: the run then closes as aborted.

    Teardown cancels the statements in flight, since no bounded step fires
    inside a long one. systemd's stop signal also ends the parse workers, up
    to uvicorn's graceful window before the teardown asks the run to stop.
    """
    if isinstance(exc, BrokenProcessPool):
        return _SHUTDOWN.wait(constants.SHUTDOWN_GRACEFUL_S + 1)
    return _SHUTDOWN.is_set() and isinstance(exc, psycopg.errors.QueryCanceled)


TRANSIENT_FETCH_ERRORS = ingest_fetch.TRANSIENT_FETCH_ERRORS
CORRUPT_PAYLOAD_ERRORS = ingest_fetch.CORRUPT_PAYLOAD_ERRORS
FETCH_BACKOFF_S = ingest_fetch.FETCH_BACKOFF_S
FETCH_ATTEMPTS = ingest_fetch.FETCH_ATTEMPTS
VanishedObject = ingest_fetch.VanishedObject
FatalFetchError = ingest_fetch.FatalFetchError
ClientError = ingest_fetch.ClientError
BotoCoreError = ingest_fetch.BotoCoreError


@contextmanager
def _run_lock_nonblocking():
    """Yields False when another run holds the lock, which is no error."""
    acquired = _RUN_LOCK.acquire(blocking=False)
    try:
        yield acquired
    finally:
        if acquired:
            _RUN_LOCK.release()


def _skip(trigger: str, reason: str) -> dict:
    return {"skipped": True, "reason": reason, "trigger": trigger}


def run_ingest(trigger: str) -> dict:
    if _SHUTDOWN.is_set():
        log.warning("ingest (%s) skipped: shutdown requested", trigger)
        return _skip(trigger, "shutdown requested")
    with _run_lock_nonblocking() as acquired:
        if not acquired:
            log.warning(
                "ingest (%s) skipped: another run is still in flight", trigger
            )
            return _skip(trigger, "ingest already running")
        with _db_run_lock() as db_acquired:
            if not db_acquired:
                log.warning(
                    "ingest (%s) skipped: another instance is still running",
                    trigger,
                )
                return _skip(trigger, "ingest already running (another instance)")
            if _SHUTDOWN.is_set():  # landed while waiting on the locks
                log.warning("ingest (%s) skipped: shutdown requested", trigger)
                return _skip(trigger, "shutdown requested")
            return run_ingest_locked(trigger)


def wait_for_run(timeout: float) -> bool:
    """True once no run holds the lock, False at the timeout, which keeps teardown inside
    the unit's stop window.
    """
    # A timeout'd acquire has no `with` form; this release IS its finally.
    if _RUN_LOCK.acquire(timeout=timeout):  # pylint: disable=consider-using-with
        _RUN_LOCK.release()
        return True
    return False


def _existing_files() -> dict:
    return ingest_collection.existing_files()


def _collect_todo(existing: dict, parser_version_value: str,
                  failed: list[tuple[str, str]]) -> tuple:
    """List the buckets and queue the files that need parsing.

    Returns (listed, todo, seen_keys, newer, moved); todo holds (obj, proj, stored). newer
    counts the files left alone because their stored parser_version is newer than this
    binary's (_stored_version_is_newer).

    The project id is resolved here only (lane_projects.resolve_lane_project), so the walk
    and every _persist of the run agree on it. Marker bodies are fetched before the loop:
    _track_project needs a lane project's display_name.
    """
    # pylint: disable=too-many-locals
    wire_objs, marker_items = _scan_objects()
    with _timed_step("markers"):
        project_paths = _resolve_project_paths(
            marker_items, worker_count(), failed
        )
    with _timed_step("lane_ids"):
        stored_lane = lane_projects.stored_lane_ids()
        moved = lane_projects.rekey_stale_lane_projects(
            project_paths, stored_lane)
        if moved and (scope := current_scope()) is not None:
            scope.promote_full("lane-project identity move")
    with _timed_step("plan"):
        listed, todo, seen_keys, newer = ingest_collection.collect_wires(
            wire_objs, existing, parser_version_value, flags.CONFIG.collection,
            partial(_track_walked_project, project_paths=project_paths,
                    stored_lane=stored_lane))
        fold_tracked([tracked for _obj, tracked, _stored in todo])
    current = _RUN_TIMING.get()
    if current is not None:
        current.todo = len(todo)
    return listed, todo, seen_keys, newer, moved


def _fetch_parse_persist(todo: list[tuple], parser_version_value: str,
                         failed: list[tuple[str, str]],
                         seen_keys: set[str]) -> tuple[int, int, int]:
    """Passes this module's names on, so that tests can patch them on `ingest`."""
    return ingest_fetch.fetch_parse_persist(
        todo, parser_version_value, failed, seen_keys,
        parse_call=partial(_fetch_and_parse, collection=flags.CONFIG.collection),
        persist_call=_persist_one,
        check_shutdown=_check_shutdown)


def _persist_one(obj, proj, parsed, parser_version_value,
                 current: _RunTiming | None):
    """One file on a pool thread. `_persist` is looked up at call time, so tests can patch it."""
    blob_cache.note_fetched(obj.size or 0)
    started = time.perf_counter()
    try:
        _persist(obj, proj, parsed, parser_version_value)
    finally:
        if current is not None:
            with current.persist_lock:
                current.persist_seconds += time.perf_counter() - started
    return obj


def _rebuild_derived_state() -> int:
    """Canonical flags and teammate roles, then the rollups that read them.

    Returns the rows its phases changed. An abort skips the later phases, and the next run
    rebuilds.
    """
    # The order matters: suppression removes rows the canonical pass would rank, the alias
    # fold re-keys identity first, and the rollups read is_canonical and agent_type. The
    # names are this module's globals, so tests can patch each phase.
    reprice = partial(reprice_stale, should_stop=_check_shutdown)
    phases: tuple[tuple[str, Callable[[], int]], ...] = (
        ("suppressed", purge_suppressed),
        ("reprice", reprice),
        ("aliases", rekey_folded_projects),
        ("canonical", partial(recompute_canonical, should_stop=_check_shutdown)),
        ("teammates", resolve_teammate_agent_types),
        ("usage_rollup", rebuild_rollup),
        ("tool_rollup", rebuild_tool_rollup),
        ("tool_error_rollup", rebuild_tool_error_rollup),
        ("api_error_rollup", rebuild_api_error_rollup),
        ("dispatch_rollup", rebuild_dispatch_rollup),
        ("dispatch_brief_rollup", rebuild_dispatch_brief_rollup),
        ("latency_rollup", rebuild_latency_rollup),
        ("response_size_rollup", rebuild_response_size_rollup),
        ("ctx_cost_rollup", rebuild_ctx_cost_rollup),
        ("agent_rollup", rebuild_agent_rollup),
        ("context_impact_rollup", rebuild_context_impact_rollup),
        # The only phase reading a table no other phase writes.
        ("web_metrics_rollup", rebuild_web_metrics_rollup),
    )
    disabled = collection_rollups.disabled_rollups(flags.CONFIG.collection)
    _check_shutdown()
    changed = collection_rollups.clear_disabled_rollups(disabled)
    phases = collection_rollups.collected_phases(phases, disabled)
    scope = current_scope()
    for phase, rebuild in phases:
        _check_shutdown()
        if phase == "usage_rollup" and scope is not None:
            scope.start_rollups()
        with _timed_step(phase):
            _set_progress(phase=phase)
            rows = ingest_vacuum.note_phase(phase, rebuild() or 0)
        if phase == "reprice" and rows and scope is not None:
            scope.promote_full("reprice changed records")
        changed += rows if phase in ("suppressed", "reprice", "aliases", "canonical", "teammates") else 0
        current = _RUN_TIMING.get()
        if current is not None:
            current.changed = changed
    if scope is not None:
        scope.check_dirty_threshold(scope.dirty_files)
    # Outside every transaction, and before the run closes: finished_at marks all of the
    # run's work as complete. A failure is a warning in the summary, not the run's error.
    with _timed_step("vacuum"):
        ingest_vacuum.vacuum_after_run(check_shutdown=_check_shutdown)
    return changed


def _walk_and_persist(parser_version_value: str,
                      failed: list[tuple[str, str]]
                      ) -> tuple[int, int, int, int, int, int, int]:
    """List, fetch, parse, persist, sweep orphans.

    Returns the six walk counts and the number of files the lane re-key moved. An exception
    is the run's `fatal`, except IngestAborted, which closes it as aborted.
    """
    existing_started = time.perf_counter()
    existing = _existing_files()
    existing_seconds = time.perf_counter() - existing_started
    # Defer its mark to preserve the walk's reported order without moving SQL.
    try:
        listed, todo, seen_keys, newer, lane_moved = _collect_todo(existing, parser_version_value, failed)
    finally:
        _record_phase("existing", existing_seconds)
    try:
        _check_shutdown()
        inserted, reparsed, vanished = _fetch_parse_persist(todo, parser_version_value, failed, seen_keys)
        _check_shutdown()
        with _timed_step("orphans"):
            deleted = _delete_orphans(seen_keys)
        with _timed_step("orphan_projects"):
            _delete_orphan_projects()
    finally:
        with _timed_step("blob_cache_prune"):
            blob_cache.prune()
    _check_shutdown()
    if (scope := current_scope()) is not None:
        scope.check_dirty_threshold(scope.dirty_files)
    return listed, inserted, reparsed, deleted, vanished, newer, lane_moved


def run_ingest_locked(trigger: str) -> dict:
    """Run ingest under one phase-timing context.

    The context-local holder leaves each helper's signature as tests patch it. The outcome
    is fatal until the normal path sets another, so a failure before the summary exists
    still emits a last line. Without `CLAUDIT_TIMING` there is no context.
    """
    if not timing.TIMING_ON:
        try:
            return _run_ingest_locked(trigger)
        finally:
            _set_progress(phase="idle", done=0, total=0)
            finish_scope()
    phases = timing.Phases("ingest", logger=log, account=True)
    current = _RunTiming(phases)
    current.parse_processes = parse_process_count()
    current.persist_threads = persist_thread_count()
    token = _RUN_TIMING.set(current)
    summary: dict | None = None
    try:
        summary = _run_ingest_locked(trigger)
        return summary
    finally:
        _set_progress(phase="idle", done=0, total=0)
        scope = finish_scope()
        if scope is not None:
            used_full_scope = (scope.rollups_full if scope.rollups_full is not None
                               else scope.full)
            current.scope = "full" if used_full_scope else "incremental"
        _RUN_TIMING.reset(token)
        try:
            phases.done(
                listed=summary["r2_listed"] if summary is not None else 0,
                todo=current.todo,
                inserted=summary["inserted"] if summary is not None else 0,
                reparsed=summary["reparsed"] if summary is not None else 0,
                deleted=summary["deleted"] if summary is not None else 0,
                changed=current.changed,
                outcome=current.outcome,
                scope=current.scope,
                parse_processes=current.parse_processes,
                persist_threads=current.persist_threads,
            )
        except BaseException:
            # Instrumentation must not change what the run returns or raises.
            pass


def _run_ingest_locked(trigger: str) -> dict:  # pylint: disable=too-many-locals,too-many-statements,too-many-branches
    with _timed_step("open_run"):
        started, run_id = _open_run_swept(trigger)
        _set_progress(phase="listing", done=0, total=0, run_id=run_id, started_at=started.isoformat())
        ingest_vacuum.begin_run()
        listed = inserted = reparsed = deleted = vanished = newer = changed = lane_moved = 0
        # (qualified key, message) per object, for the log and the authenticated
        # `failed_keys`. /health is public and gets their count only. They do not fail
        # the run: each is retried by the next one.
        failed: list[tuple[str, str]] = []
        # An exception of the whole run; it skips the passes below.
        fatal = None
        # Stopped by a shutdown or a lost lock: skips them too, and the row says "aborted".
        aborted = False
        abort_msg = "shutdown requested"

    try:
        with _timed_step("scope"):
            scope = begin_scope()
        _record_scope("full" if scope.full else "incremental")
        listed, inserted, reparsed, deleted, vanished, newer, lane_moved = (
            _walk_and_persist(parser_version.PARSER_VERSION, failed))
        ingest_vacuum.note_files(inserted + reparsed + deleted + lane_moved)
    except IngestAborted as exc:
        abort_msg = str(exc) or "shutdown requested"
        log.warning("ingest (%s): aborted, %s", trigger, abort_msg)
        aborted = True
    except Exception as e:  # noqa: BLE001
        if _shutdown_cancel(e):
            log.warning(
                "ingest (%s): aborted, %s raised by the shutdown",
                trigger, type(e).__name__)
            aborted = True
        else:
            # /health is public: it gets the exception's type, and the log its message,
            # which can hold object keys.
            log.exception("ingest (%s): fatal, run aborted", trigger)
            fatal = f"{type(e).__name__}: details are in the server log"

    if newer:
        log.warning(
            "ingest (%s): skipped reparse of %d file(s) whose stored "
            "parser_version is newer than this binary's own", trigger, newer)

    # Trouble with single objects becomes a count, since /health is public.
    err: str | None
    if aborted:
        err = f"aborted: {abort_msg}"
    elif fatal is not None:
        err = fatal
    else:
        err = failure_summary(failed)

    # Before the run closes: a reader that waits for finished_at must find rollups and
    # canonical flags of THIS run. Failed objects do not skip it, since the derived state
    # describes what `records` holds; a fatal or aborted run does, since its walk is
    # incomplete. A failed rebuild becomes the run's error, above any count of failed
    # objects, and the run still closes so that the next can start.
    if fatal is None and not aborted:
        try:
            changed = _rebuild_derived_state()
        except IngestAborted as exc:
            abort_msg = str(exc) or "shutdown requested"
            log.warning(
                "ingest (%s): aborted during the derived-state rebuild, %s",
                trigger, abort_msg)
            aborted = True
            err = f"aborted: {abort_msg}"
        except Exception as e:  # noqa: BLE001
            if _shutdown_cancel(e):
                log.warning(
                    "ingest (%s): aborted during the derived-state "
                    "rebuild, %s raised by the shutdown", trigger, type(e).__name__)
                aborted = True
                err = f"aborted: {abort_msg}"
            else:
                log.exception(
                    "ingest (%s): fatal, derived-state rebuild failed",
                    trigger)
                fatal = f"{type(e).__name__}: details are in the server log"
                err = fatal

    changed += lane_moved  # a lane re-key counts at the gate like a derived phase

    with _timed_step("close_run"):
        finished = datetime.now(timezone.utc)
        final = (finished, listed, reparsed, inserted, deleted, newer, err)
        with kept_for_next_run(run_id, *final):
            _close_run(run_id, *final)
        summary = {
            "id": run_id,
            "started_at": started.isoformat(),
            "finished_at": finished.isoformat(),
            "trigger": trigger,
            "r2_listed": listed,
            "inserted": inserted,
            "reparsed": reparsed,
            "deleted": deleted,
            "failed": len(failed),
            "vanished": vanished,
            "newer": newer,
            "aborted": aborted,
            "error": err,
        }

    # Cache entries first, then the SSE clients, which refetch. Changes of derived state
    # alone count too, as does the rebuild of rollups left unfinished.
    if fatal is None and not aborted and (scope.rollups_outdated or any((inserted, reparsed, deleted, changed))):
        with _timed_step("notify"):
            cache.response_cache.invalidate()
            events.broadcast_threadsafe("ingest_done", summary)

    if fatal is None and not aborted:
        mark_rebuilt(complete=False)  # before the warm-up, whose failure must not repeat the refresh
        with _timed_step("warm"):
            _set_progress(phase="warming")
            warm_common()
    with _timed_step("finish"):
        # For the authenticated /admin/ingest answer only: the broadcast above is already
        # serialized, so guests never see it.
        summary["failed_keys"] = failed_public_keys(failed)
        if (vacuum_warning := ingest_vacuum.take_warning()) is not None:
            summary["vacuum_warning"] = vacuum_warning
        if fatal is None and not aborted and not failed:
            mark_rebuilt(complete=True)
    if (current := _RUN_TIMING.get()) is not None:
        current.outcome = "aborted" if aborted else "ok" if fatal is None else "fatal"
        current.changed = changed
    return summary


def _fetch_and_parse(key: str, sidecar_key: str | None = None,
                     etag: str | None = None, size: int | None = None, *,
                     collection: CollectionPolicy | None = None) -> dict:
    return ingest_fetch.fetch_and_parse(key, sidecar_key, _fetch_with_retry,
                                        parse.parse_file, etag=etag, size=size,
                                        collection=collection)
