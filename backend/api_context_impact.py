"""Context impact by file: the rollup's character-requests over a window of days."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, LiteralString

from fastapi import APIRouter, Query

from backend import buckets, db
from backend.cache import cache_response
from backend.window import parse_window

router = APIRouter()

CHARS_PER_TOKEN = 3.5
MAX_ROWS = 200

# Window functions run before the LIMIT: totals and n_files cover every file.
_ROWS_SQL = """
    WITH g AS (
      SELECT pj.project_id, pj.display_name, c.path_key,
             sum(c.read_calls) AS read_calls, sum(c.read_chars) AS read_chars,
             sum(c.read_char_requests) AS read_cr,
             sum(c.instruction_requests) AS instruction_requests,
             sum(c.instruction_char_requests) AS instruction_cr
        FROM context_impact_rollup c JOIN projects pj ON pj.proj_id = c.proj_id
       WHERE c.day >= %s::timestamptz::date AND c.day < %s {project_filter}
       GROUP BY pj.project_id, pj.display_name, c.path_key)
    SELECT project_id, display_name, path_key, read_calls, read_chars, read_cr,
           instruction_requests, instruction_cr,
           count(*) OVER () AS n_files, sum(read_cr) OVER () AS all_read_cr,
           sum(instruction_cr) OVER () AS all_instruction_cr
      FROM g
     ORDER BY read_cr + instruction_cr DESC, project_id, path_key
     LIMIT {limit}
"""

# The rollup's rows of day -infinity hold each file's sums over all days. A rebuild
# writes them, so an older rollup has none until the first ingest.
_WHOLE_SQL = """
    SELECT (SELECT min(day) FROM context_impact_rollup) = '-infinity' AND %s::timestamptz::date
           <= (SELECT min(day) FROM context_impact_rollup WHERE day > '-infinity')
           AND (SELECT max(day) FROM context_impact_rollup) < %s
"""
# An index ranks a project's files, so the first rows of each project suffice.
_WHOLE_ROWS_SQL = """
    SELECT pj.project_id, pj.display_name, c.* FROM projects pj CROSS JOIN LATERAL (
      SELECT path_key, read_calls, read_chars, read_char_requests, instruction_requests, instruction_char_requests
        FROM context_impact_rollup WHERE day = '-infinity' AND proj_id = pj.proj_id
       ORDER BY read_char_requests + instruction_char_requests DESC, path_key LIMIT {limit}) c
     WHERE TRUE {project_filter}
     ORDER BY read_char_requests + instruction_char_requests DESC, project_id, path_key
     LIMIT {limit}
"""
_WHOLE_TOTALS_SQL = """
    SELECT count(*), coalesce(sum(read_char_requests), 0), coalesce(sum(instruction_char_requests), 0)
      FROM context_impact_rollup WHERE day = '-infinity' {project_filter}
"""

_USAGE_SQL = """
    SELECT coalesce(sum(u.requests), 0),
           coalesce(sum(u.fresh_tokens + u.cache_creation_tokens + u.cache_read_tokens), 0),
           (SELECT %s::timestamptz::date)
      FROM usage_rollup u {project_join}
     WHERE u.hour >= date_trunc('day', %s::timestamptz) AND u.hour::date < %s {project_filter}
"""


def _files(c: Any, since: datetime, until: datetime, project: str | None) -> tuple[list, tuple]:
    """The costliest files of the days between, and over every file the number and both sums."""
    where: LiteralString = " AND pj.project_id = %s" if project else ""
    tail = [project] if project else []
    if c.execute(_WHOLE_SQL, [since, until]).fetchall()[0][0]:
        within: LiteralString = "AND proj_id = (SELECT proj_id FROM projects WHERE project_id = %s)" if project else ""
        return (c.execute(_WHOLE_ROWS_SQL.format(project_filter=where, limit=MAX_ROWS), tail).fetchall(),
                c.execute(_WHOLE_TOTALS_SQL.format(project_filter=within), tail).fetchall()[0])
    rows = c.execute(db.sql_text(_ROWS_SQL.format(project_filter=where, limit=MAX_ROWS)), [since, until, *tail]).fetchall()
    return rows, rows[0][8:] if rows else (0, 0, 0)


@router.get("/context-impact")
@cache_response
def context_impact(
    rng: str = Query("30d", alias="range"),
    project: str | None = Query(None),
) -> dict:
    """Files ranked by token-requests (characters / 3.5 times the requests
    that carried them), over the whole days the range reaches into."""
    # `all` lands microseconds before the epoch, which a UTC session dates 1969-12-31.
    window = parse_window(rng)
    since = max(window.since, datetime.fromtimestamp(0, timezone.utc))
    where = " AND pj.project_id = %s" if project else ""
    tail = [project] if project else []
    with db.viz_conn() as c:
        buckets.page_days(c)
        rows, (n_files, read, instruction) = _files(c, since, window.until, project)
        requests, input_tokens, since_day = c.execute(db.sql_text(_USAGE_SQL.format(
            project_join=" JOIN projects pj ON pj.proj_id = u.proj_id" if project else "",
            project_filter=where)), [since, since, window.until, *tail]).fetchall()[0]
    return {
        "range": rng,
        "project": project,
        "since": since_day.isoformat(),
        "requests": int(requests),
        "input_tokens": int(input_tokens),
        "read_token_requests": float(read) / CHARS_PER_TOKEN,
        "instruction_token_requests": float(instruction) / CHARS_PER_TOKEN,
        "n_files": int(n_files),
        "rows": [{
            "project": pid,
            "project_name": name,
            "path": path,
            "read_calls": int(calls),
            "read_chars": float(chars),
            "read_token_requests": float(read_cr) / CHARS_PER_TOKEN,
            "instruction_requests": int(n_req),
            "instruction_token_requests": float(inst_cr) / CHARS_PER_TOKEN,
            "total_token_requests": float(read_cr + inst_cr) / CHARS_PER_TOKEN,
        } for (pid, name, path, calls, chars, read_cr, n_req, inst_cr, *_) in rows],
    }
