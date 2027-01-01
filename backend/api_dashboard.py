"""GET /api/dashboard: hourly aggregates, sessions and ctx_at_end.

Separate shared SQL sources, panel queries and row folding to keep each
function within the locals/branches/statements gates."""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Query
from starlette.requests import Request

from backend import db
from backend.api_common import Phases, _bucket_seconds, _parse_range, model_filter_sql
from backend.cache import cache_response
from backend.constants import LATENCY_BUCKETS
from backend.dashboard_queries import SessionSort, _dashboard_queries
from backend.dashboard_build import (
    _dashboard_build, _fold_tokens_by_project, TOKEN_TYPE_FIELDS,
    drop_zero_token_types, surviving_token_types,
)

__all__ = [
    "_fold_tokens_by_project", "TOKEN_TYPE_FIELDS",
    "drop_zero_token_types", "surviving_token_types",
]

router = APIRouter()


def usage_source(use_rollup: bool, roll_proj: str = "", roll_model: str = "") -> str:
    """The FROM+WHERE fragment for the pure-sums panels, its argument the start.

    Pre-aggregated source for everything that is a pure sum/count/min/max.
    `usage_rollup` is grain (session_id, hour, model) and is rebuilt at
    ingest, so the panels read numbers that are already summed instead of
    re-aggregating ~285k records on every request.

    An hourly rollup cannot express the 24h view's 5-minute buckets or its
    edge, so the live subquery below has the SAME column names.
    """
    if use_rollup:
        # Project the dim TEXT back inside the source so both fragments
        # expose the SAME column names; queries below use `u.*`.
        roll_from = """(SELECT se.session_id, pj.project_id, u.is_main, u.hour,
                 u.first_ts, u.last_ts, dm.value AS model, u.long_context,
                 NULLIF(u.long_context_input_mult, 0) AS long_context_input_mult,
                 NULLIF(u.long_context_output_mult, 0) AS long_context_output_mult,
                 NULLIF(u.long_context_create_5m_mult, 0) AS long_context_create_5m_mult,
                 NULLIF(u.long_context_create_1h_mult, 0) AS long_context_create_1h_mult,
                 NULLIF(u.long_context_read_mult, 0) AS long_context_read_mult,
                 dp.value AS provider, u.requests, u.fresh_tokens,
                 u.output_tokens, u.cache_creation_tokens, u.cache_read_tokens,
                 u.eph5_tokens, u.eph1h_tokens, u.thinking_tokens, u.cost_usd
            FROM usage_rollup u JOIN sessions se ON se.ses_id = u.ses_id JOIN dim_model dm ON dm.id = u.model_id JOIN dim_provider dp ON dp.id = u.provider_id JOIN projects pj ON pj.proj_id = u.proj_id) u"""
        # date_trunc so the partial hour containing `since` is included
        # rather than silently dropped.
        roll_since = "u.hour >= date_trunc('hour', %s::timestamptz)"
    else:
        roll_from = """(SELECT f.session_id, f.project_id, f.is_main,
                 r.ts AS hour, r.ts AS first_ts, r.ts AS last_ts,
                 dm.value AS model, COALESCE(rp.long_context, FALSE) AS long_context,
                 rp.long_context_input_mult, rp.long_context_output_mult,
                 rp.long_context_create_5m_mult, rp.long_context_create_1h_mult,
                 rp.long_context_read_mult,
                 COALESCE(dp.value, '') AS provider, 1::bigint AS requests,
                 r.fresh_tokens, r.output_tokens, r.cache_creation_tokens,
                 r.cache_read_tokens, r.eph5_tokens, r.eph1h_tokens,
                 r.thinking_tokens, rp.cost_usd
            FROM records r JOIN files f ON f.file_id = r.file_id JOIN dim_model dm ON dm.id = r.model_id LEFT JOIN dim_provider dp ON dp.id = r.provider_id LEFT JOIN records_price rp ON rp.file_id = r.file_id AND rp.line_num = r.line_num
           WHERE r.is_canonical AND r.ts IS NOT NULL) u"""
        roll_since = "u.hour >= %s"
    return f"""
        FROM {roll_from}
        WHERE {roll_since} {roll_proj} {roll_model}
    """


def _churn_source(project: str | None, model: str | None,
                  since: datetime, use_rollup: bool) -> dict[str, Any]:
    """The FROM+WHERE fragment (and its args) for the line-churn query.

    Churn lives on tool calls, so hourly-or-coarser buckets use tool_rollup
    while sub-hour buckets retain the live tool_uses path. Both filter on
    the call's own model (tool_uses.model, rolled up as-is), so a call on a
    line with no record still matches.
    """
    if use_rollup:
        proj_filter = "AND pj.project_id = %s" if project else ""
        model_filter = f"AND {model_filter_sql('dm.value')}" if model else ""
        args: list[Any] = [since]
        if project:
            args.append(project)
        if model:
            args.append(model)
        return {
            "sql": f"""
                FROM tool_rollup tu JOIN dim_model dm ON dm.id = tu.model_id JOIN projects pj ON pj.proj_id = tu.proj_id
                WHERE tu.hour >= date_trunc('hour', %s::timestamptz)
                  {proj_filter} {model_filter}
                  AND (tu.lines_added > 0 OR tu.lines_deleted > 0)
            """,
            "args": args,
            "ts": "tu.hour",
        }

    proj_filter = "AND f.project_id = %s" if project else ""
    model_filter = ""
    args = [since]
    if project:
        args.append(project)
    if model:
        model_filter = f"AND {model_filter_sql('dm.value')}"
        args.append(model)
    return {
        "sql": f"""
            FROM tool_uses tu JOIN files f ON f.file_id = tu.file_id LEFT JOIN dim_model dm ON dm.id = tu.model_id
            WHERE tu.ts >= %s {proj_filter} {model_filter} AND tu.is_canonical
              AND (tu.lines_added > 0 OR tu.lines_deleted > 0)
        """,
        "args": args,
        "ts": "tu.ts",
    }


def _response_size_source(project: str | None, model: str | None,
                          since: datetime, bucket_s: int,
                          use_rollup: bool) -> dict[str, Any]:
    """response_sizes' rows: the per-width rollup (percentiles do not
    compose; all projects at project_id ''), else the live pass."""
    model_filter = f"AND {model_filter_sql('dmm.value')}" if model else ""
    model_args = [model] if model else []
    if use_rollup:
        # The first in-range bucket is served whole, like latency_from_rollup.
        return {"size_src": f"""
            FROM (SELECT s.bucket, dmm.value AS model, s.n, s.p50, s.p90
                    FROM response_size_rollup s JOIN dim_model dmm ON dmm.id = s.model_id JOIN projects pj ON pj.proj_id = s.proj_id
                   WHERE s.bucket_s = {bucket_s} AND pj.project_id = %s
                     AND s.bucket >= to_timestamp(
                           floor(EXTRACT(EPOCH FROM %s::timestamptz) / {bucket_s})
                           * {bucket_s} + {bucket_s} / 2.0)
                     {model_filter}) s
        """, "size_args": [project or "", since, *model_args]}
    proj_filter = "AND f.project_id = %s" if project else ""
    # Ingest-resolved is_canonical via records_canonical_ts_idx: no
    # per-request sort or shared temp table.
    return {"size_src": f"""
        FROM (SELECT to_timestamp(
                       floor(EXTRACT(EPOCH FROM d.ts) / {bucket_s}) * {bucket_s} + {bucket_s} / 2
                     ) AS bucket,
                     dmm.value AS model,
                     COUNT(*) AS n,
                     PERCENTILE_CONT(0.50) WITHIN GROUP (ORDER BY d.text_chars) AS p50,
                     PERCENTILE_CONT(0.90) WITHIN GROUP (ORDER BY d.text_chars) AS p90
                FROM records d JOIN files f ON f.file_id = d.file_id JOIN dim_model dmm ON dmm.id = d.model_id
               WHERE d.ts >= %s AND d.is_canonical {proj_filter} {model_filter}
                 AND d.text_chars > 0
               GROUP BY 1, 2) s
    """, "size_args": [since, *([project] if project else []), *model_args]}


def _dashboard_sources(project: str | None, model: str | None,
                       since: datetime, bucket_s: int, sort: SessionSort = "recent") -> dict:
    # `file_args` feeds counted_files and the per-FILE timestamp tests:
    # range + project only, never model, or their placeholders mis-bind.
    file_args: list[Any] = [since]
    if project:
        file_args.append(project)

    roll_proj = "AND u.project_id = %s" if project else ""
    roll_model = f"AND {model_filter_sql('u.model')}" if model else ""
    roll_src = usage_source(bucket_s >= 3600, roll_proj, roll_model)
    roll_args: list[Any] = [since]
    if project:
        roll_args.append(project)
    if model:
        roll_args.append(model)

    churn = _churn_source(project, model, since, bucket_s >= 3600)

    return {
        "roll_src": roll_src,
        "roll_args": roll_args,
        "churn_src": churn["sql"],
        "churn_args": churn["args"],
        "churn_ts": churn["ts"],
        "file_args": file_args,
        "sort": sort,
        **_response_size_source(project, model, since, bucket_s,
                                bucket_s in LATENCY_BUCKETS),
    }


@router.get("/dashboard")
def dashboard_route(
    request: Request,
    rng: str = Query("30d", alias="range"),
    project: str | None = Query(None),
    model: str | None = Query(None),
    sort: SessionSort = "recent",
    fresh: int = Query(0),
) -> dict:
    """Route wrapper around the cached dashboard payload.

    The cached body carries the enabled project-comparison fields
    (one cache entry shared by every caller, so `cache.warm(dashboard)`
    keeps working and a guest never triggers a second compute). Guests
    get the same payload MINUS those two keys and the sessions' projects:
    per-project names/costs/tokens are exactly what the guest gates on /api/projects and on
    project= exist to withhold (see session.auth_middleware), and
    /api/dashboard is guest-accessible. Copy, never mutate: the cached
    object serves later non-guest hits."""
    payload = dashboard(rng=rng, project=project, model=model, sort=sort, fresh=fresh)
    if bool(getattr(request.state, "is_guest", False)):
        payload = {k: v for k, v in payload.items()
                   if k not in ("cost_by_project", "tokens_by_project")}
        if "sessions" in payload:
            payload["sessions"] = [{k: v for k, v in row.items() if k != "project_id"} for row in payload["sessions"]]
    return payload


@cache_response
def dashboard(
    rng: str = Query("30d", alias="range"),
    project: str | None = Query(None),
    model: str | None = Query(None),
    sort: SessionSort = "recent",
    fresh: int = Query(0),
) -> dict:
    """Hourly aggregates + per-session burns + per-session ctx_at_end.

    Queries filter records.is_canonical (ingest.recompute_canonical).
    Legacy
    NULL-uuid rows are kept verbatim and always canonical.
    `sessions` holds the range's first ones in the order of `sort`.
    `model=claude-opus-4-7` filters the deduped body so every panel derived
    from it is constrained to that model's records.
    cost_by_project is folded from the same rollup source as
    cost_by_model, and tokens_by_project beside it measures the billed
    token partition per project; the route wrapper strips BOTH
    per-project keys for guests."""
    delta = _parse_range(rng)
    since = datetime.now(timezone.utc) - delta
    bucket_s = _bucket_seconds(delta)
    src = _dashboard_sources(project, model, since, bucket_s, sort)

    ph = Phases("dashboard")
    _t_sql = time.perf_counter()
    with db.viz_conn() as c:
        c.execute("SET LOCAL work_mem = '64MB'")
        rows = _dashboard_queries(c, ph, bucket_s, src)
    ph.mark("sql_total", time.perf_counter() - _t_sql)

    _t_build = time.perf_counter()
    out = _dashboard_build(rows, rng, project, bucket_s)
    ph.mark("build", time.perf_counter() - _t_build)
    ph.done(
        hourly=len(out.get("hourly", [])),
        sessions=len(out.get("sessions", [])),
        ctx_end=len(rows["ctx_end"]),
    )
    return out
