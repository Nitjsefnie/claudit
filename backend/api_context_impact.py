"""Context impact by file: the rollup's character-requests over a window of days."""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Query

from backend import db
from backend.api_common import _parse_range
from backend.cache import cache_response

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
       WHERE c.day >= %s::timestamptz::date {project_filter}
       GROUP BY pj.project_id, pj.display_name, c.path_key)
    SELECT project_id, display_name, path_key, read_calls, read_chars, read_cr,
           instruction_requests, instruction_cr,
           count(*) OVER () AS n_files, sum(read_cr) OVER () AS all_read_cr,
           sum(instruction_cr) OVER () AS all_instruction_cr
      FROM g
     ORDER BY read_cr + instruction_cr DESC, project_id, path_key
     LIMIT {limit}
"""

_USAGE_SQL = """
    SELECT coalesce(sum(u.requests), 0),
           coalesce(sum(u.fresh_tokens + u.cache_creation_tokens + u.cache_read_tokens), 0),
           (SELECT %s::timestamptz::date)
      FROM usage_rollup u {project_join}
     WHERE u.hour >= date_trunc('day', %s::timestamptz) {project_filter}
"""


@router.get("/context-impact")
@cache_response
def context_impact(
    rng: str = Query("30d", alias="range"),
    project: str | None = Query(None),
) -> dict:
    """Files ranked by token-requests (characters / 3.5 times the requests
    that carried them), over the whole days from the one holding the start."""
    # `all` lands microseconds before the epoch, which a UTC session dates 1969-12-31.
    since = max(datetime.now(timezone.utc) - _parse_range(rng), datetime.fromtimestamp(0, timezone.utc))
    where = " AND pj.project_id = %s" if project else ""
    tail = [project] if project else []
    with db.viz_conn() as c:
        rows = c.execute(db.sql_text(_ROWS_SQL.format(project_filter=where, limit=MAX_ROWS)),
                         [since, *tail]).fetchall()
        requests, input_tokens, since_day = c.execute(db.sql_text(_USAGE_SQL.format(
            project_join=" JOIN projects pj ON pj.proj_id = u.proj_id" if project else "",
            project_filter=where)), [since, since, *tail]).fetchall()[0]
    first = rows[0] if rows else None
    return {
        "range": rng,
        "project": project,
        "since": since_day.isoformat(),
        "requests": int(requests),
        "input_tokens": int(input_tokens),
        "read_token_requests": float(first[9]) / CHARS_PER_TOKEN if first else 0.0,
        "instruction_token_requests": float(first[10]) / CHARS_PER_TOKEN if first else 0.0,
        "n_files": int(first[8]) if first else 0,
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
