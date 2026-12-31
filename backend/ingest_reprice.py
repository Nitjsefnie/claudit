"""Recompute rate-derived stored state without R2 access or reparsing.

Staleness is a pricing-version mismatch (NULL included). Preserve rows
whose integer version is newer than this binary. Derive cost, meter
flag and factor provenance from each row's own stored columns.

Classify stale model/provider pairs once and restamp matching complete
fingerprints set-wise. Fingerprints cover rate inputs and pricing/reprice
logic, proving recomputation is identity. Skip the keyset scan when
that restamp covered every counted stale row.

Remaining rows use (file_id, line_num) keyset batches, one transaction
and at most two set-based UPDATEs per batch: unchanged restamps and
changed values. Advance past guard skips; never OFFSET-scan. Committed
batches survive failure and the next run converges.

Return only rows whose rate-derived data changed, so marker-only
restamps do not trigger full rebuild, cache invalidation or broadcast.
All written rows receive the current version and pair fingerprint."""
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


# Rows per batch/transaction. Read at call time, so a test can shrink
# it (monkeypatch the module attribute).
REPRICE_BATCH = 20_000

# The version this process last left on every row. An older binary's rows mean
# a restart since, and a full run reads all of them again.
_all_priced_at: str | None = None

# All writes target records_price: repricing rewrites narrow sidecar
# pages with HOT updates, never records. INNER JOIN excludes records
# without a price row. The batch is cut from records_price before the
# joins (each row has one record and one model), so no join order can
# read price rows outside it.
_SELECT_SQL = SELECT_RATE_STATE.replace("JOIN records_price rp", """JOIN (
        SELECT * FROM records_price
         WHERE (file_id, line_num) > (%s, %s) AND pricing_version_id IS DISTINCT FROM %s
         ORDER BY file_id, line_num
         LIMIT %s) rp""") + """
     ORDER BY r.file_id, r.line_num
"""

# Restamp unchanged rows in one statement, advancing version and rate
# fingerprint together so the next run can prove them clean set-wise.
# Both stamps are dim ids.
_SQL_RESTAMP = """
    UPDATE records_price rp
       SET pricing_version_id = %s, rate_fingerprint_id = d.f
      FROM unnest(%s::bigint[], %s::bigint[], %s::bigint[]) AS d(k, n, f)
     WHERE rp.file_id = d.k AND rp.line_num = d.n
"""

# Classify stale model/provider pairs and count each pair's rows per
# stored fingerprint in one GROUP BY. If clean restamping covers all
# counted rows, skip the keyset scan that would traverse the PK just to
# prove emptiness.
# Resolve texts through dims; staleness and pair joins use records_price.
_SQL_STALE_PAIRS = """
    SELECT dm.value, COALESCE(dp.value, ''), rp.rate_fingerprint_id, count(*)
      FROM records r JOIN records_price rp ON rp.file_id = r.file_id AND rp.line_num = r.line_num
      JOIN dim_model dm ON dm.id = r.model_id
      LEFT JOIN dim_provider dp ON dp.id = r.provider_id
     WHERE rp.pricing_version_id IS DISTINCT FROM %s GROUP BY 1, 2, 3
"""

# The versions a clean restamp may overwrite: 1-9 digit spellings <= V,
# with the cast inside CASE to avoid int4 overflow; Python guards other
# spellings and newer versions.
_SQL_RESTAMPABLE_VERSIONS = """
    SELECT id FROM dim_pricing_version
     WHERE id <> %s
       AND (CASE WHEN value ~ '^[0-9]{1,9}$' THEN value::int END) <= %s
"""

# Clean-restamp only matching fingerprints with complete meter
# provenance; incomplete pairs go through the keyset path.
# Versions and fingerprints arrive resolved, so this is one scan of
# records_price: the planner estimates the meter guards at a handful of
# rows and would run any join here as a nested loop over the whole table.
# Only a fingerprint shared by a clean and a moved pair is matched to its
# row's own pair, by primary key.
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
    """Restamp the stale rows whose stored fingerprint is their pair's current one.

    `stale` holds (model, provider, stored fingerprint id, current fingerprint)."""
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
    """Whether stored state equals recomputation, requiring only restamping.

    The frozen differential imports this unchanged beside record_updates.
    Cost is stored as NUMERIC(12,6); round(cost, 6) read back through float
    produces the same double, so equality is exact for persisted values."""
    return (float(row.cost_usd) == updates["cost_usd"]
            and row.long_context == updates["long_context"]
            and all(getattr(row, column) == updates[column]
                    for column in METER_COLUMNS)
            and (row.request_fee_usd is None)
            == (updates["request_fee_usd"] is None))


def reprice_stale(should_stop: Callable[[], bool | None] | None = None  # pylint: disable=too-many-locals,too-many-branches,too-many-statements
                  ) -> int:
    """Recompute cost_usd for every stale record; return the count whose
    rate-derived data CHANGED.

    Each batch computes its rows' updates, splits them into an unchanged
    restamp set and a changed reprice set, and writes both set-based in
    the batch's transaction. The keyset cursor advances to the last row
    of each batch whether the row was restamped, repriced or skipped by
    the rollback guard, so the pass always terminates and a guard skip
    never spins. The loop runs only while rows remain after Phase A's
    clean restamp: when the restamp covered every stale row the pairs
    scan counted, the loop is skipped outright.

    should_stop, when given, is consulted at the top of every batch
    iteration: a truthy return — or an exception it raises — unwinds the
    pass via IngestAborted. Batches already committed persist, the
    interrupted batch never opens, and the next run converges (the
    ingest stop contract). ingest
    passes its _check_shutdown, which raises; direct and test callers
    pass nothing, which prices the whole table in one go.

    With CLAUDIT_TIMING on, the pass emits one TIMING line whose marks
    (select, fetch, pairs, clean, recompute, restamp, moved,
    commit) accumulate across
    batches and must account for the measured total — the gap is the
    unattributed residue. Python CPU time rides the same line. A
    skipped loop leaves only the pairs/clean marks.

    An incremental run reads nothing once a pass of this process left every
    row at the current version: ingest writes new rows at that version.
    """
    global _all_priced_at
    scope = current_scope()
    if scope is not None and not scope.full and _all_priced_at == constants.PRICING_VERSION:
        return 0
    ph = timing.Phases("reprice", logger=log, account=True) \
        if timing.TIMING_ON else None
    marks: dict[str, float] = {}
    cpu0 = time.process_time()
    # "failed" until the pass finishes normally: an unexpected exception
    # (a DB error) must not land in the TIMING line labelled complete.
    outcome = "failed"
    changed = 0
    restamped = 0
    skipped = 0
    batches = 0
    rows_seen = 0
    clean = 0
    after_key: tuple[int, int] = (-1, 0)
    try:
        # Phase A: classify the stale (model, provider)
        # pairs — few rows, one GROUP BY scan that also counts each
        # pair's stale rows — then restamp, in ONE
        # set-based statement, every stale row whose stored fingerprint
        # still equals its pair's current fingerprint: the fp covers
        # every rate input resolve() consults plus the pricing modules'
        # source, so its recomputed cost IS its stored cost by
        # construction and only the marker needs advancing. The keyset
        # loop below then reads only the rows a fingerprint change or
        # an unprovable version spelling left behind.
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
        # When clean == stale_total, no stale row remains: skip the PK scan
        # that would only prove emptiness. Changed fingerprints, NULL/odd
        # versions, newer versions and digit runs past int4 leave clean below
        # the count and therefore take the guarded keyset path.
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
    # The return stays CHANGED-only — promote_full and the cache
    # invalidation key on it — but the restamp sets wrote records_price
    # rows too, and the post-ingest vacuum's count must see them.
    ingest_vacuum.note_phase("reprice", clean + restamped)
    return changed
