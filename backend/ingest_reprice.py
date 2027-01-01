"""Recompute rate-derived stored state without reading a transcript.

A row is stale when its pricing version is not the current one; one priced by a
newer version than this binary's stays. First, every stale row whose stored
fingerprint equals its model/provider pair's current one is restamped in one
statement: the fingerprint covers the rate inputs and the pricing code, so its
cost is right. The rest goes in (file_id, line_num) keyset batches, one
transaction each, which survive a failure; the next run goes on from there.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable

import psycopg

from backend import constants, db, dims, ingest_vacuum, rate_fingerprint, timing
from backend.ingest_abort import IngestAborted
from backend.ingest_scope import current_scope
from backend.ingest_rate_state import (
    METER_COLUMNS, RateRow, SELECT_RATE_STATE, rate_update, record_updates,
    stored_pricing_version_is_newer, write_rate_updates,
)

log = logging.getLogger("claudit.ingest")


# Read at call time: a test shrinks it.
REPRICE_BATCH = 20_000

# An older binary's rows mean a restart since, and a full run reads all of them again.
_all_priced_at: str | None = None

# The batch is cut from records_price before the joins, each of which finds one row:
# no join order can read price rows outside it.
_SELECT_SQL = SELECT_RATE_STATE.replace("JOIN records_price rp", """JOIN (
        SELECT * FROM records_price
         WHERE (file_id, line_num) > (%s, %s) AND pricing_version_id IS DISTINCT FROM %s
         ORDER BY file_id, line_num
         LIMIT %s) rp""") + """
     ORDER BY r.file_id, r.line_num
"""

_SQL_RESTAMP = """
    UPDATE records_price rp
       SET pricing_version_id = %s, rate_fingerprint_id = d.f
      FROM unnest(%s::bigint[], %s::bigint[], %s::bigint[]) AS d(k, n, f)
     WHERE rp.file_id = d.k AND rp.line_num = d.n
"""

# The row counts tell whether the clean restamp covered everything, which saves the keyset scan.
_SQL_STALE_PAIRS = """
    SELECT dm.value, COALESCE(dp.value, ''), rp.rate_fingerprint_id, count(*)
      FROM records r JOIN records_price rp ON rp.file_id = r.file_id AND rp.line_num = r.line_num
      JOIN dim_model dm ON dm.id = r.model_id
      LEFT JOIN dim_provider dp ON dp.id = r.provider_id
     WHERE rp.pricing_version_id IS DISTINCT FROM %s GROUP BY 1, 2, 3
"""

# Digits only, 1 to 9 of them, with the cast inside CASE: a longer one overflows int4. The batches judge the others.
_SQL_RESTAMPABLE_VERSIONS = """
    SELECT id FROM dim_pricing_version
     WHERE id <> %s
       AND (CASE WHEN value ~ '^[0-9]{1,9}$' THEN value::int END) <= %s
"""

# One scan of records_price: the planner expects a handful of rows from the meter
# guards and would run a join here as a nested loop over the table. Only a
# fingerprint that a clean and a moved pair share is matched to its row's pair, by
# primary key. A row with incomplete meter factors is left to the batches.
_SQL_CLEAN_RESTAMP = """
    UPDATE records_price rp
       SET pricing_version_id = %s
     WHERE rp.pricing_version_id = ANY(%s::smallint[])
       AND rp.rate_fingerprint_id = ANY(%s::smallint[])
       AND COALESCE(rp.long_context, FALSE) = (rp.long_context_input_mult IS NOT NULL)
       AND COALESCE(rp.long_context, FALSE) = (rp.long_context_output_mult IS NOT NULL)
       AND (rp.rate_fingerprint_id <> ALL(%s::smallint[]) OR EXISTS (
         SELECT 1
           FROM records r
           JOIN dim_model dm ON dm.id = r.model_id
           LEFT JOIN dim_provider dp ON dp.id = r.provider_id
           JOIN unnest(%s::text[], %s::text[], %s::smallint[]) AS d(m, p, f)
             ON d.m = dm.value AND d.p = COALESCE(dp.value, '')
          WHERE r.file_id = rp.file_id AND r.line_num = rp.line_num
            AND d.f = rp.rate_fingerprint_id))
"""


def _clean_restamp(conn: psycopg.Connection, version_id: int,
                   stale: list[tuple[str, str, int | None, str]]) -> int:
    """`stale` holds (model, provider, stored fingerprint id, current fingerprint)."""
    current = dims.dim_ids(conn, "dim_rate_fingerprint", [fp for *_, fp in stale])
    clean = [(model, provider, stored) for model, provider, stored, fp in stale
             if stored == current[fp]]
    if not clean:
        return 0
    moved = {stored for _, _, stored, fp in stale if stored != current[fp]}
    versions = [row[0] for row in conn.execute(
        _SQL_RESTAMPABLE_VERSIONS,
        (version_id, int(constants.PRICING_VERSION))).fetchall()]
    models, providers, fp_ids = map(list, zip(*clean))
    return conn.execute(
        _SQL_CLEAN_RESTAMP,
        (version_id, versions, fp_ids, [fp for fp in fp_ids if fp in moved],
         models, providers, fp_ids)).rowcount


def _row_is_unchanged(row: RateRow, updates: dict) -> bool:
    """The comparison is exact: cost is NUMERIC(12,6), and round(cost, 6) read back as a float is the same double."""
    return (float(row.cost_usd) == updates["cost_usd"]
            and row.long_context == updates["long_context"]
            and all(getattr(row, column) == updates[column]
                    for column in METER_COLUMNS)
            and (row.request_fee_usd is None)
            == (updates["request_fee_usd"] is None))


def reprice_stale(should_stop: Callable[[], bool | None] | None = None  # pylint: disable=too-many-locals,too-many-branches,too-many-statements
                  ) -> int:
    """Bring every stale row to the current version; return how many changed in value.
    
    Only those need a rebuild, a cache invalidation or a broadcast. `should_stop` is
    asked before each batch: a true answer, or an exception of its own, ends the pass
    with IngestAborted, and committed batches stay. An incremental run reads nothing
    once a pass of this process left every row at the current version, since ingest
    writes new rows at it.
    """
    global _all_priced_at
    scope = current_scope()
    if scope is not None and not scope.full and _all_priced_at == constants.PRICING_VERSION:
        return 0
    ph = timing.Phases("reprice", logger=log, account=True) \
        if timing.TIMING_ON else None
    marks: dict[str, float] = {}
    cpu0 = time.process_time()
    # so that an exception's TIMING line does not read complete
    outcome = "failed"
    changed = 0
    restamped = 0
    skipped = 0
    batches = 0
    rows_seen = 0
    clean = 0
    after_key: tuple[int, int] = (-1, 0)
    try:
        t0 = time.perf_counter()
        stale_total = 0
        with db.viz_conn() as c:
            version_id = dims.dim_id(
                c, "dim_pricing_version", constants.PRICING_VERSION)
            pair_counts = c.execute(
                _SQL_STALE_PAIRS,
                (version_id,)).fetchall()
            stale = [
                (model, provider, stored,
                 rate_fingerprint.pair_fingerprint(
                     model, None if provider == "" else provider))
                for model, provider, stored, _count in pair_counts]
            stale_total = sum(count for *_, count in pair_counts)
            fp_done = time.perf_counter()
            clean = _clean_restamp(c, version_id, stale)
            c.commit()
        if ph is not None:
            marks["pairs"] = fp_done - t0
            marks["clean"] = time.perf_counter() - fp_done
        # equal: no stale row is left, and the scan would only find that
        while clean != stale_total:
            if should_stop is not None and should_stop():
                outcome = "aborted"
                raise IngestAborted("shutdown requested")
            with db.viz_conn() as c:
                version_id = dims.dim_id(
                    c, "dim_pricing_version", constants.PRICING_VERSION)
                t0 = time.perf_counter()
                cur = c.execute(
                    _SELECT_SQL,
                    (after_key[0], after_key[1], version_id,
                     REPRICE_BATCH),
                )
                if ph is not None:
                    marks["select"] = (
                        marks.get("select", 0.0) + time.perf_counter() - t0)
                t0 = time.perf_counter()
                raw_rows = cur.fetchall()
                if ph is not None:
                    marks["fetch"] = (
                        marks.get("fetch", 0.0) + time.perf_counter() - t0)
                if not raw_rows:
                    break
                rows_seen += len(raw_rows)
                t0 = time.perf_counter()
                rows = [RateRow(*raw) for raw in raw_rows]
                fp_map = dims.dim_ids(
                    c, "dim_rate_fingerprint",
                    [rate_fingerprint.pair_fingerprint(row.model, row.provider)
                     for row in rows])
                restamp_keys: list[tuple[int, int, int]] = []
                moved: list[tuple] = []
                for row in rows:
                    if stored_pricing_version_is_newer(
                            row.pricing_version, constants.PRICING_VERSION):
                        skipped += 1
                        continue
                    row_fp = rate_fingerprint.pair_fingerprint(row.model,
                                                               row.provider)
                    updates = record_updates(row)
                    if _row_is_unchanged(row, updates):
                        restamp_keys.append((row.file_id, row.line_num,
                                             fp_map[row_fp]))
                    else:
                        moved.append(rate_update(row, fp_map[row_fp], updates))
                if ph is not None:
                    marks["recompute"] = (marks.get("recompute", 0.0)
                                          + time.perf_counter() - t0)
                t0 = time.perf_counter()
                if restamp_keys:
                    c.execute(_SQL_RESTAMP,
                              (version_id,
                               [k for k, _, _ in restamp_keys],
                               [n for _, n, _ in restamp_keys],
                               [f for _, _, f in restamp_keys]))
                if ph is not None:
                    marks["restamp"] = (marks.get("restamp", 0.0)
                                        + time.perf_counter() - t0)
                t0 = time.perf_counter()
                if moved:
                    write_rate_updates(c, version_id, moved)
                if ph is not None:
                    marks["moved"] = (marks.get("moved", 0.0)
                                      + time.perf_counter() - t0)
                t0 = time.perf_counter()
                c.commit()
                if ph is not None:
                    marks["commit"] = (marks.get("commit", 0.0)
                                       + time.perf_counter() - t0)
            changed += len(moved)
            restamped += len(restamp_keys)
            batches += 1
            last = rows[-1]
            after_key = (last.file_id, last.line_num)
        outcome = "complete"
        _all_priced_at = None if skipped else constants.PRICING_VERSION
    finally:
        if ph is not None:
            for label, seconds in marks.items():
                ph.mark(label, seconds)
            ph.done(batches=batches, rows=rows_seen, changed=changed,
                    clean_rows=clean, outcome=outcome,
                    cpu=f"{time.process_time() - cpu0:.1f}s")
    log.info(
        "reprice: %d record(s) repriced (rate-derived data changed), "
        "%d restamped only", changed, restamped + clean)
    if skipped:
        log.info(
            "reprice: skipped %d record(s) priced by a NEWER "
            "PRICING_VERSION (rollback guard)", skipped)
    # the vacuum counts the restamped rows too: they were written
    ingest_vacuum.note_phase("reprice", clean + restamped)
    return changed
