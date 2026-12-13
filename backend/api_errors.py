"""API errors per time bucket and kind, and those of no known kind as a list."""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Query
from starlette.requests import Request

from backend import db
from backend.api_common import _bucket_seconds, _iso, _parse_range
from backend.cache import cache_response
from backend.error_records import ASSISTANT, SYSTEM, UNKNOWN

router = APIRouter()

MAX_GROUPS = 50
# Project, session and transcript text: withheld from guests.
SIGNED_IN_ONLY = ("unknown", "unknown_omitted")

_LIVE = "api_errors e JOIN files f ON f.file_id = e.file_id JOIN projects pj ON pj.project_id = f.project_id"
_ROLLUP = "api_error_rollup e JOIN projects pj ON pj.proj_id = e.proj_id"

_BUCKETS_SQL = """
    SELECT to_timestamp(
             floor(EXTRACT(EPOCH FROM {ts}) / {bucket_s}) * {bucket_s} + {bucket_s} / 2
           ) AS bucket,
           k.value AS kind, {count} AS n
      FROM {source} JOIN dim_api_error_kind k ON k.id = e.api_error_kind_id
     WHERE {counted} {ts} >= {since} {project_filter}
     GROUP BY 1, 2
     ORDER BY 1, 2
"""

# A group is named after its newest error, whose (ts, file, line) also orders the groups.
_UNKNOWN_SQL = """
    WITH e AS (
      SELECT e.is_system, e.error, e.api_error, e.api_error_status, e.api_error_type, e.error_text,
             count(*) OVER same AS n, min(e.ts) OVER same AS first_ts, e.ts AS last_ts,
             f.session_id, pj.project_id, pj.display_name, f.file_key, e.line_num,
             row_number() OVER (same ORDER BY e.ts DESC, f.file_key, e.line_num) AS age
        FROM {source} JOIN dim_api_error_kind k ON k.id = e.api_error_kind_id
       WHERE e.is_canonical AND e.ts >= {since} {project_filter} AND k.value = %s
      WINDOW same AS (PARTITION BY e.is_system, e.error, e.api_error, e.api_error_status, e.api_error_type, e.error_text))
    SELECT is_system, error, api_error, api_error_status, api_error_type, error_text,
           n, first_ts, last_ts, session_id, project_id, display_name, count(*) OVER () AS n_groups
      FROM e
     WHERE age = 1
     ORDER BY last_ts DESC, file_key, line_num
     LIMIT {limit}
"""


@router.get("/api-errors")
def api_errors_route(
    request: Request,
    rng: str = Query("30d", alias="range"),
    project: str | None = Query(None),
) -> dict:
    """A guest gets a copy without the list: the cached body serves every caller."""
    payload = api_errors(rng=rng, project=project)
    if bool(getattr(request.state, "is_guest", False)):
        payload = {k: v for k, v in payload.items() if k not in SIGNED_IN_ONLY}
    return payload


@cache_response
def api_errors(
    rng: str = Query("30d", alias="range"),
    project: str | None = Query(None),
) -> dict:
    """Canonical errors per bucket and kind, and the `unknown` ones grouped by
    record type and stored fields, over one window, so the two add up."""
    delta = _parse_range(rng)
    bucket_s = _bucket_seconds(delta)
    hourly = bucket_s >= 3600
    args = [datetime.now(timezone.utc) - delta, *([project] if project else [])]
    window = {"since": "date_trunc('hour', %s::timestamptz)" if hourly else "%s",
              "project_filter": "AND pj.project_id = %s" if project else ""}
    grain = ({"source": _ROLLUP, "ts": "e.hour", "count": "SUM(e.n)", "counted": ""} if hourly else
             {"source": _LIVE, "ts": "e.ts", "count": "COUNT(*)", "counted": "e.is_canonical AND"})
    with db.viz_conn() as c:
        buckets = c.execute(db.sql_text(_BUCKETS_SQL.format(bucket_s=bucket_s, **grain, **window)), args).fetchall()
        groups = c.execute(db.sql_text(_UNKNOWN_SQL.format(source=_LIVE, limit=MAX_GROUPS, **window)),
                           [*args, UNKNOWN]).fetchall()
    return {
        "range": rng,
        "project": project,
        "bucket_s": bucket_s,
        "buckets": [{"ts": _iso(ts), "kind": kind, "n": int(n)} for (ts, kind, n) in buckets],
        "unknown": [{
            "record": SYSTEM if is_system else ASSISTANT,
            "error": error,
            "api_error": api_error,
            "api_error_status": status,
            "api_error_type": error_type,
            "text": text,
            "n": int(n),
            "first_ts": _iso(first_ts),
            "last_ts": _iso(last_ts),
            "session_id": session_id,
            "project": project_id,
            "project_name": name,
        } for (is_system, error, api_error, status, error_type, text,
               n, first_ts, last_ts, session_id, project_id, name, _) in groups],
        "unknown_omitted": int(groups[0][-1]) - len(groups) if groups else 0,
    }
