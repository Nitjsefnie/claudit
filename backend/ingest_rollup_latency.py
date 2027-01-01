"""Per-display-bucket percentile rollups (reply latency, response size),
refreshed by whole affected display buckets."""
from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

import psycopg

from backend import buckets, db
from backend.constants import WEEK_S
from backend.ingest_rollup_ranges import (
    merged_ranges, pair_rows_sql, range_rows_sql,
)
from backend.ingest_scope import Scope, current_scope

log = logging.getLogger("claudit.ingest")

_LATENCY_ROWS = "r.reply_latency_s IS NOT NULL"
_SIZE_ROWS = "r.text_chars > 0"
_LATENCY_WHERE = f"{_LATENCY_ROWS} AND r.is_canonical AND r.ts IS NOT NULL"
# The live response_sizes pass's population: canonical text-bearing rows.
_SIZE_WHERE = f"{_SIZE_ROWS} AND r.is_canonical AND r.ts IS NOT NULL"
_SIZE_COLUMNS = "(bucket_s, bucket, proj_id, model_id, n, p50, p90)"
_SIZE_AGGREGATES = """COUNT(*),
               PERCENTILE_CONT(0.50) WITHIN GROUP (ORDER BY r.text_chars),
               PERCENTILE_CONT(0.90) WITHIN GROUP (ORDER BY r.text_chars)"""
_JOIN_FILES = " JOIN files f ON f.file_id = r.file_id"
_JOIN_PROJECTS = " JOIN projects p ON p.project_id = f.project_id"
_FULL_SOURCE = f"records r{_JOIN_FILES}{_JOIN_PROJECTS}"


def _overlapping_bucket_starts(hour: datetime, width: int) -> list[datetime]:
    end = hour.astimezone(timezone.utc) + timedelta(hours=2)
    starts = [buckets.start_of(hour, width)]
    while buckets.first_of(after := buckets.start_after(starts[-1], width), width) < end:
        starts.append(after)
    return starts


def _bucket_params(scope: Scope, width: int) -> dict:
    """The affected (project, bucket start) pairs, and the ranges their buckets span."""
    pairs = sorted({
        (project_id, bucket)
        for project_id, hour in scope.dirty_hours
        if hour is not None
        for bucket in _overlapping_bucket_starts(hour, width)
    })
    return {
        "projects": [project_id for project_id, _ in pairs],
        "starts": [bucket for _, bucket in pairs],
        **merged_ranges((buckets.first_of(bucket, width), buckets.first_of(buckets.start_after(bucket, width), width))
                        for _, bucket in pairs),
    }


def _delete_affected_buckets(conn, table: str, bucket_width: int,
                             params: dict) -> None:
    bucket = f"d.bucket_start + interval '{bucket_width // 2} seconds'"
    conn.execute(
        db.sql_text(f"""
        DELETE FROM {table} l
         USING (
           SELECT p.proj_id, d.bucket_start
             FROM unnest(%(projects)s::text[],
                         %(starts)s::timestamptz[])
                  AS d(project_id, bucket_start)
             JOIN projects p ON p.project_id = d.project_id
         ) d
         WHERE l.bucket_s = {bucket_width}
           AND l.proj_id = d.proj_id
           AND l.bucket = {bucket}
        """), params)
    conn.execute(
        db.sql_text(f"""
        DELETE FROM {table} l
         USING (
           SELECT DISTINCT bucket_start
             FROM unnest(%(starts)s::timestamptz[])
                  AS d(bucket_start)
         ) d
         WHERE l.bucket_s = {bucket_width} AND l.proj_id = 0
           AND l.bucket = {bucket}
        """), params)


def _scoped_sources(bucket_width: int, population: str
                    ) -> tuple[tuple[str, str], tuple[str, str]]:
    """The proj_id expression and FROM list of the per-project insert, then
    of the all-projects one."""
    by_project = pair_rows_sql(
        "records", "r", buckets.start_sql("r.ts", bucket_width), population)
    every_project = range_rows_sql("records", "r", population) + _JOIN_FILES
    return (("p.proj_id", by_project + _JOIN_PROJECTS), ("0", every_project))


def _rebuild_bucket_rollup(table: str,
                           insert_sql: Callable[[int, str, str], str],
                           population: str,
                           fill_all: Callable[[psycopg.Connection, tuple[int, ...]], int],
                           scope: Scope | None) -> int:
    """Rebuild `table` per buckets.stored_widths, for each project and the
    all-projects row. A full run is `fill_all`; in a scoped one
    `insert_sql(width, proj_expr, source)` writes the rows of `population`,
    the predicate its own WHERE also holds."""
    scope = scope if scope is not None else current_scope()
    incremental = scope is not None and not scope.full
    if scope is not None and not scope.full:
        if not any(hour is not None for _, hour in scope.dirty_hours):
            return 0
    written = 0
    with db.viz_conn() as conn:
        conn.execute("SET LOCAL work_mem = '128MB'")
        if incremental:
            # The planner costs each range as a share of the table: a few of them trigger JIT.
            conn.execute("SET LOCAL jit = off")
        # The reserved all-projects row (project_id '') is schema state, but a
        # wholesale DELETE FROM projects takes it: re-seed it before a proj_id = 0
        # insert violates the FK. WHERE NOT EXISTS: while the row stands no insert
        # is attempted; ON CONFLICT stays for the concurrent race.
        conn.execute(
            "INSERT INTO projects (proj_id, project_id, display_name, "
            "first_seen_at, last_seen_at) "
            "SELECT 0, '', '', now(), now() "
            "WHERE NOT EXISTS (SELECT 1 FROM projects WHERE proj_id = 0) "
            "ON CONFLICT DO NOTHING")
        widths = buckets.stored_widths(conn)
        if incremental and WEEK_S in widths:  # the run that stores weeks first fills them all
            incremental = bool(conn.execute(db.sql_text(
                f"SELECT EXISTS (SELECT FROM {table} WHERE bucket_s = {WEEK_S}) OR NOT EXISTS (SELECT FROM {table})"
            )).fetchall()[0][0])
        if not incremental:
            # DELETE keeps concurrent readers on the committed old rows; TRUNCATE
            # takes ACCESS EXCLUSIVE for the full percentile rebuild.
            conn.execute(db.sql_text(f"DELETE FROM {table}"))
            written = fill_all(conn, widths)
        else:
            assert scope is not None
            for bucket_width in widths:
                params = _bucket_params(scope, bucket_width)
                _delete_affected_buckets(conn, table, bucket_width, params)
                for project_expr, source in _scoped_sources(
                        bucket_width, population):
                    cur = conn.execute(
                        db.sql_text(insert_sql(bucket_width, project_expr, source)),
                        params)
                    written += cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
        conn.commit()
    log.info("rebuild_%s: %d rows", table, written)
    return written


def _latency_insert(bucket_width: int, project_expr: str, source: str,
                    file_key: str = "f.file_key",
                    where: str = f"WHERE {_LATENCY_WHERE}") -> str:
    return f"""
        WITH src AS (
          SELECT {buckets.middle_sql("r.ts", bucket_width)} AS bucket,
                 {project_expr} AS proj_id,
                 r.model_id AS model_id,
                 r.ts, {file_key}, r.file_id, r.line_num,
                 r.reply_latency_s AS latency_s
            FROM {source}
           {where}
        ),
        bands AS (
          SELECT bucket, proj_id, model_id, COUNT(*) AS n,
                 PERCENTILE_CONT(0.10) WITHIN GROUP
                   (ORDER BY latency_s) AS p10,
                 PERCENTILE_CONT(0.50) WITHIN GROUP
                   (ORDER BY latency_s) AS p50,
                 PERCENTILE_CONT(0.90) WITHIN GROUP
                   (ORDER BY latency_s) AS p90
            FROM src GROUP BY 1, 2, 3
        ),
        ranked AS (
          SELECT s.*, b.n AS bucket_n,
                 ROW_NUMBER() OVER (
                   PARTITION BY s.bucket, s.proj_id, s.model_id
                   ORDER BY s.latency_s DESC, s.file_key, s.line_num
                 ) AS rn_high,
                 ROW_NUMBER() OVER (
                   PARTITION BY s.bucket, s.proj_id, s.model_id
                   ORDER BY s.latency_s ASC, s.file_key, s.line_num
                 ) AS rn_low
            FROM src s JOIN bands b USING (bucket, proj_id, model_id)
           WHERE b.n >= 100
        ),
        picked AS (
          SELECT bucket, proj_id, model_id,
                 array_agg(ts ORDER BY latency_s DESC, file_key, line_num) AS out_ts,
                 array_agg(latency_s::double precision ORDER BY latency_s DESC, file_key, line_num) AS out_latency_s,
                 array_agg(file_id ORDER BY latency_s DESC, file_key, line_num) AS out_file_id,
                 array_agg(line_num ORDER BY latency_s DESC, file_key, line_num) AS out_line_num,
                 array_agg(rn_high <= GREATEST(1, CEIL(bucket_n * 0.01))
                           ORDER BY latency_s DESC, file_key, line_num) AS out_high
            FROM ranked
           WHERE rn_high <= GREATEST(1, CEIL(bucket_n * 0.01))
              OR rn_low <= GREATEST(1, CEIL(bucket_n * 0.01))
           GROUP BY 1, 2, 3
        )
        INSERT INTO latency_rollup
          (bucket_s, bucket, proj_id, model_id, n, p10, p50, p90,
           out_ts, out_latency_s, out_file_id, out_line_num, out_high)
        SELECT {bucket_width}, b.bucket, b.proj_id, b.model_id,
               b.n, b.p10, b.p50, b.p90,
               p.out_ts, p.out_latency_s, p.out_file_id, p.out_line_num, p.out_high
          FROM bands b
          LEFT JOIN picked p USING (bucket, proj_id, model_id)
        """


def _response_size_insert(bucket_width: int, project_expr: str,
                          source: str) -> str:
    return f"""
        INSERT INTO response_size_rollup
          {_SIZE_COLUMNS}
        SELECT {bucket_width},
               {buckets.middle_sql("r.ts", bucket_width)},
               {project_expr}, r.model_id, {_SIZE_AGGREGATES}
          FROM {source}
         WHERE {_SIZE_WHERE}
         GROUP BY 2, 3, 4
        """


def _fill_all_latency(conn: psycopg.Connection, widths: tuple[int, ...]) -> int:
    """One read of `records` into a temporary table that every insert reads."""
    conn.execute(db.sql_text(f"""
        CREATE TEMP TABLE latency_src ON COMMIT DROP AS
        SELECT r.ts, p.proj_id, r.model_id, r.reply_latency_s,
               f.file_key, r.file_id, r.line_num
          FROM {_FULL_SOURCE}
         WHERE {_LATENCY_WHERE}
        """))
    return sum(
        conn.execute(db.sql_text(_latency_insert(
            width, project_expr, "latency_src r", "r.file_key", ""))).rowcount
        for width in widths for project_expr in ("r.proj_id", "0"))


def _fill_all_response_sizes(conn: psycopg.Connection, stored: tuple[int, ...]) -> int:
    """One read of `records`, grouped per width by project and over all of
    them. Model sorts before project, so one sort serves both of a width."""
    columns = [f"b{width}" for width in stored]
    widths = " ".join(f"WHEN GROUPING(b{width}) = 0 THEN {width}"
                      for width in stored)
    middles = ", ".join(f"{buckets.middle_sql('r.ts', width)} AS b{width}" for width in stored)
    sets = ", ".join(f"({column}, model_id, proj_id), ({column}, model_id)"
                     for column in columns)
    return conn.execute(db.sql_text(f"""
        INSERT INTO response_size_rollup
          {_SIZE_COLUMNS}
        SELECT CASE {widths} END,
               COALESCE({", ".join(columns)}), COALESCE(proj_id, 0),
               model_id, {_SIZE_AGGREGATES}
          FROM (SELECT {middles}, p.proj_id, r.model_id, r.text_chars
                  FROM {_FULL_SOURCE}
                 WHERE {_SIZE_WHERE}) r
         GROUP BY GROUPING SETS ({sets})
        """)).rowcount


def rebuild_latency_rollup(scope: Scope | None = None) -> int:
    return _rebuild_bucket_rollup(
        "latency_rollup", _latency_insert, _LATENCY_ROWS, _fill_all_latency, scope)


def rebuild_response_size_rollup(scope: Scope | None = None) -> int:
    return _rebuild_bucket_rollup(
        "response_size_rollup", _response_size_insert, _SIZE_ROWS,
        _fill_all_response_sizes, scope)
