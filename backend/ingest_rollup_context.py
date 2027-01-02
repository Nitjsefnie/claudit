"""context_impact_rollup: what each file costs the context, per project-day and over all days."""
from __future__ import annotations

import logging
from datetime import date

import psycopg

from backend import buckets, db
from backend.ingest_scope import Scope, current_scope
from backend.target_paths import relative_key

log = logging.getLogger("claudit.ingest")

_DIRTY_DAYS_SQL = """
    SELECT DISTINCT p.proj_id, d.day
      FROM (SELECT project_id, hour::date AS day
              FROM unnest(%(projects)s::text[], %(hours)s::timestamptz[]) AS h(project_id, hour)
             UNION ALL
            SELECT f.project_id, tu.ts::date
              FROM tool_uses tu JOIN files f ON f.file_id = tu.file_id
             WHERE tu.file_id = ANY(%(flipped)s)) AS d
      JOIN projects p ON p.project_id = d.project_id
     WHERE d.day IS NOT NULL
"""

# The range is wider than the day: a clock change can repeat local midnight.
_DIRTY_FILES_SQL = """
    WITH near AS MATERIALIZED (
      SELECT DISTINCT e.file_id, d.day
        FROM (SELECT DISTINCT day FROM unnest(%(days)s::date[]) AS u(day)) AS d
       CROSS JOIN LATERAL (
              SELECT r.file_id FROM records r
               WHERE r.ts >= d.day - interval '2 hours' AND r.ts < d.day + interval '26 hours'
              UNION ALL
              SELECT tu.file_id FROM tool_uses tu
               WHERE tu.ts >= d.day - interval '2 hours' AND tu.ts < d.day + interval '26 hours') AS e
    )
    SELECT DISTINCT n.file_id
      FROM near n JOIN files f ON f.file_id = n.file_id
      JOIN projects p ON p.project_id = f.project_id
      JOIN unnest(%(proj_ids)s::int[], %(days)s::date[]) AS d(proj_id, day)
        ON d.proj_id = p.proj_id AND d.day = n.day
"""

# One row per day, project and raw path. A read is carried by the requests left
# in its segment, the run of requests up to the next compaction; at one line the
# request sorts first, since a call never carries its own result.
_PART_SQL = r"""
    CREATE TEMP TABLE context_impact_part ON COMMIT DROP AS
    WITH requests AS MATERIALIZED (
      SELECT file_id, line_num, ts::date AS day,
             2 * input < lag(input) OVER (PARTITION BY file_id ORDER BY line_num) AS compacts
        FROM (SELECT file_id, line_num, ts,
                     COALESCE(ctx_input, fresh_tokens::bigint + cache_creation_tokens
                                         + cache_read_tokens) AS input
                FROM records WHERE {file_filter}is_canonical) AS r
    ), events AS (
      SELECT file_id, line_num, FALSE AS is_read, day, compacts,
             NULL::int AS chars, NULL::text[] AS targets
        FROM requests
       UNION ALL
      SELECT file_id, line_num, TRUE, ts::date, FALSE, result_chars, read_targets
        FROM tool_uses
       WHERE {file_filter}is_canonical AND ts IS NOT NULL AND is_error IS NOT TRUE
         AND result_chars > 0 AND cardinality(read_targets) > 0
    ), counted AS (
      SELECT *, count(*) FILTER (WHERE NOT is_read AND day IS NOT NULL) OVER so_far AS seen,
             count(*) FILTER (WHERE compacts) OVER so_far AS segment
        FROM events
      WINDOW so_far AS (PARTITION BY file_id ORDER BY line_num, is_read ROWS UNBOUNDED PRECEDING)
    ), carried AS (
      SELECT *, max(seen) OVER (PARTITION BY file_id, segment) - seen AS requests FROM counted
    ), loaded AS (
      SELECT f.file_id, i.line, coalesce(i.until, 2147483647) AS until, i.path, i.chars
        FROM files f, unnest(f.instruction_lines, f.instruction_until,
                             f.instruction_paths, f.instruction_chars) AS i(line, until, path, chars)
       WHERE {loaded_filter}TRUE
    ), loaded_days AS (
      SELECT l.file_id, l.line, l.until, r.day, count(*) AS requests
        FROM (SELECT DISTINCT file_id, line, until FROM loaded) AS l
        JOIN requests r ON r.file_id = l.file_id AND r.line_num >= l.line AND r.line_num < l.until
       WHERE r.day IS NOT NULL
       GROUP BY 1, 2, 3, 4
    ), impact AS (
      SELECT file_id, day, path, 1 AS read_calls, chars AS read_chars, requests AS carried,
             0::bigint AS instruction_requests, 0::bigint AS instruction_char_requests
        FROM (SELECT file_id, day, unnest(targets) AS path,
                     chars::numeric / cardinality(targets) AS chars, requests
                FROM carried WHERE is_read) AS t
       WHERE right(path, 5) !~* '\.(jpe?g|png|gif|webp|pdf|bmp|ico)$'
       UNION ALL
      SELECT d.file_id, d.day, l.path, 0, 0, 0, d.requests, d.requests * l.chars
        FROM loaded_days d JOIN loaded l USING (file_id, line, until)
    )
    SELECT i.day, p.proj_id, coalesce(f.start_cwd, '') AS start_cwd, i.path,
           sum(i.read_calls) AS read_calls, sum(i.read_chars) AS read_chars,
           sum(i.read_chars * i.carried) AS read_char_requests,
           sum(i.instruction_requests) AS instruction_requests,
           sum(i.instruction_char_requests) AS instruction_char_requests
      FROM impact i JOIN files f ON f.file_id = i.file_id
      JOIN projects p ON p.project_id = f.project_id
     WHERE {loaded_filter}{day_filter}TRUE
     GROUP BY 1, 2, 3, 4
"""

_MEASURES = ("read_calls", "read_chars", "read_char_requests", "instruction_requests", "instruction_char_requests")
_SUMS = ", ".join(f"sum({name}) AS {name}" for name in _MEASURES)
_INSERT_SQL = f"""
    INSERT INTO context_impact_rollup
    SELECT part.day, part.proj_id, coalesce(k.path_key, part.path), {_SUMS}
      FROM context_impact_part part
      LEFT JOIN context_impact_key k ON k.start_cwd = part.start_cwd AND k.path = part.path
     GROUP BY 1, 2, 3
"""
_TOTALS_SQL = f"""
    INSERT INTO context_impact_rollup
    SELECT '-infinity', proj_id, path_key, {_SUMS}
      FROM context_impact_rollup WHERE day > '-infinity' GROUP BY proj_id, path_key
"""

# What the replaced days held, negated, and then what they hold now.
_MOVED_SQL = f"""
    CREATE TEMP TABLE context_impact_moved ON COMMIT DROP AS
    SELECT proj_id, path_key, {", ".join(f"-{name} AS {name}" for name in _MEASURES)}
      FROM context_impact_rollup"""
_ADD_MOVED_SQL = f"""
    INSERT INTO context_impact_moved
    SELECT proj_id, path_key, {", ".join(_MEASURES)} FROM context_impact_rollup"""
# A row of a day has a call or a request, so a total without either has no day left.
_APPLY_SQL = f"""
    WITH moved AS MATERIALIZED (
      SELECT proj_id, path_key, {_SUMS} FROM context_impact_moved
       GROUP BY 1, 2 HAVING ({", ".join(f"sum({name})" for name in _MEASURES)}) <> (0, 0, 0, 0, 0)
    ), replaced AS (
      DELETE FROM context_impact_rollup t USING moved m
       WHERE t.day = '-infinity' AND t.proj_id = m.proj_id AND t.path_key = m.path_key
         AND hashtextextended(t.path_key, 0) = hashtextextended(m.path_key, 0)
      RETURNING t.proj_id, t.path_key, {", ".join(f"t.{name}" for name in _MEASURES)})
    INSERT INTO context_impact_rollup
    SELECT '-infinity', proj_id, path_key, {_SUMS}
      FROM (SELECT * FROM replaced UNION ALL SELECT * FROM moved) AS t
     GROUP BY proj_id, path_key HAVING sum(read_calls) + sum(instruction_requests) > 0
"""


def _dirty(conn: psycopg.Connection, scope: Scope) -> dict[str, list]:
    """The project-days to rewrite and every file with a row on one of them.

    A dirty file's old and new hours are in the scope already. A request that
    flipped in a clean file changes what that file's reads on other days cost."""
    hours = [(project_id, hour) for project_id, hour in scope.dirty_hours if hour is not None]
    pairs: list[tuple[int, date]] = conn.execute(_DIRTY_DAYS_SQL, {
        "projects": [project_id for project_id, _ in hours],
        "hours": [hour for _, hour in hours],
        "flipped": sorted(scope.flipped_files)}).fetchall()
    dirty: dict[str, list] = {"proj_ids": [proj_id for proj_id, _ in pairs],
                              "days": [day for _, day in pairs]}
    if pairs:
        dirty["files"] = [row[0] for row in conn.execute(_DIRTY_FILES_SQL, dirty).fetchall()]
    return dirty


def _store_keys(conn: psycopg.Connection) -> None:
    """Key the distinct raw paths, storing only the keys that differ."""
    conn.execute("CREATE TEMP TABLE context_impact_key "
                 "(start_cwd TEXT, path TEXT, path_key TEXT) ON COMMIT DROP")
    with conn.cursor(name="context_impact_paths") as paths, conn.cursor() as keys:
        paths.execute("SELECT DISTINCT start_cwd, path FROM context_impact_part")
        while batch := paths.fetchmany(20_000):
            with keys.copy("COPY context_impact_key FROM STDIN") as copy:
                for start, path in batch:
                    if (key := relative_key(path, start)) != path:
                        copy.write_row((start, path, key))


def rebuild_context_impact_rollup(scope: Scope | None = None) -> int:
    scope = scope if scope is not None else current_scope()
    params: dict[str, list] = {}
    file_filter = loaded_filter = day_filter = delete_filter = ""
    with db.viz_conn() as conn:
        conn.execute("SET LOCAL work_mem = '64MB'")
        buckets.page_days(conn)
        if scope is not None and not scope.full:
            params = _dirty(conn, scope)
            if not params["days"]:
                return 0
            file_filter = "file_id = ANY(%(files)s) AND "
            loaded_filter = "f." + file_filter
            pairs = "(SELECT * FROM unnest(%(proj_ids)s::int[], %(days)s::date[]))"
            day_filter = f"(p.proj_id, i.day) IN {pairs} AND "
            delete_filter = f" WHERE (proj_id, day) IN {pairs}"
        conn.execute(db.sql_text(_PART_SQL.format(
            file_filter=file_filter, loaded_filter=loaded_filter, day_filter=day_filter)), params)
        _store_keys(conn)
        conn.execute("ANALYZE context_impact_part, context_impact_key")
        if delete_filter:
            conn.execute(db.sql_text(_MOVED_SQL + delete_filter), params)
        conn.execute(db.sql_text("DELETE FROM context_impact_rollup" + delete_filter), params)
        written = conn.execute(_INSERT_SQL).rowcount
        if delete_filter:
            conn.execute(db.sql_text(_ADD_MOVED_SQL + delete_filter), params)
            conn.execute("ANALYZE context_impact_moved")
            # A hash or merge join reads every total to move a few thousand.
            conn.execute("SET LOCAL enable_hashjoin = off")
            conn.execute("SET LOCAL enable_mergejoin = off")
        written += conn.execute(_APPLY_SQL if delete_filter else _TOTALS_SQL).rowcount
        conn.commit()
    log.info("rebuild_context_impact_rollup: %d rows", written)
    return written
