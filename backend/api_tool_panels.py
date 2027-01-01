"""Tool usage and error-rate panels, retaining the cached callable seams."""
from __future__ import annotations

from collections import Counter
from typing import Any

from fastapi import APIRouter, Query
from starlette.requests import Request

from backend import buckets, db
from backend.api_common import _iso, model_filter_sql
from backend.cache import cache_response
from backend.tool_failures import failed_calls, SIGNED_IN_ONLY
from backend.window import inside, parse_window, Window

router = APIRouter()
TOP_TOOLS = 5
OTHER_TOOL = "__OTHER__"


def _tool_usage_source(window: Window, project: str | None, model: str | None) -> tuple:
    """(FROM, ts column, count expr, since predicate, tail, args) for the
    bucketed tool-usage query.

    tool_rollup pre-aggregates (hour, project, model, tool); see
    ingest.rebuild_tool_rollup. Same bucket-width gate as /api/dashboard:
    the 24h view buckets finer than an hour and takes the live path, which
    filters on the call's own model (a dim id, joined) and, like the rollup,
    counts only canonical calls (a compaction sidecar's replays are not; see
    SV-CANONICAL-FLAG). Args come back in the placeholders' order.
    """
    args: list[Any] = window.ends
    if project:
        args.append(project)
    if model:
        args.append(model)
    model_filter = f"AND {model_filter_sql('dm.value')}" if model else ""
    if not window.live:
        proj_filter = "AND pj.project_id = %s" if project else ""
        return (
            "tool_rollup tu JOIN dim_tool_name tn ON tn.id = tu.tool_name_id"
            " JOIN dim_model dm ON dm.id = tu.model_id"
            " JOIN projects pj ON pj.proj_id = tu.proj_id",
            "tu.hour", "SUM(tu.n_total)",
            inside("tu.hour", hours=True),
            f"{proj_filter} {model_filter}", args,
        )

    proj_filter = "AND f.project_id = %s" if project else ""
    return (
        "tool_uses tu JOIN files f ON f.file_id = tu.file_id"
        " JOIN dim_tool_name tn ON tn.id = tu.tool_name_id"
        " LEFT JOIN dim_model dm ON dm.id = tu.model_id",
        "tu.ts", "COUNT(*)", f"{inside('tu.ts')} AND tu.is_canonical",
        f"{proj_filter} {model_filter}", args,
    )


@router.get("/tool-usage")
@cache_response
def tool_usage(
    rng: str = Query("30d", alias="range"),
    project: str | None = Query(None),
    model: str | None = Query(None),
) -> dict:
    """Bucketed tool-call counts. Bucket size = largest in [60s, 1d]
    that yields ≥100 bins across the range. Frontend stacks to 100%
    and promotes any tool that ever cracked top-N at any bucket.
    Tools that never make the cut land in 'Other'.

    `model=claude-opus-4-7` filters to tool calls of that model."""
    window = parse_window(rng)
    bucket_s = window.bucket_s
    tu_from, ts_col, cnt, since_pred, tail, args = _tool_usage_source(window, project, model)

    with db.viz_conn() as c:
        rows = c.execute(
            db.sql_text(f"""
            SELECT {buckets.middle_sql(ts_col, bucket_s)} AS bucket,
                   tn.value  AS tool,
                   {cnt}        AS n
            FROM {tu_from}
            WHERE {since_pred} {tail}
            GROUP BY 1, 2
            ORDER BY 1, 2
            """),
            args,
        ).fetchall()

    return {
        "range": rng,
        "project": project,
        "bucket_s": bucket_s,
        "buckets": [
            {"ts": _iso(b), "tool": t, "n": int(n or 0)}
            for (b, t, n) in rows
        ],
    }


def _tool_error_rate_sql(window: Window, project: str | None, model: str | None, args: list) -> str:
    """The bucketed (n_total, n_error) per (model, tool_name) query.

    Args appended in the order placeholders appear in the SQL string:
    the window (already in `args`), then project, then model.
    """
    bucket_s = window.bucket_s
    if not window.live:
        # n_rated/n_error encode is_error IS NOT NULL; exclude empty model
        # text exactly as the live path does.
        proj_filter = ""
        if project:
            proj_filter = "AND pj.project_id = %s"
            args.append(project)
        model_filter = ""
        if model:
            model_filter = f"AND {model_filter_sql('dm.value')}"
            args.append(model)
        return f"""
            SELECT {buckets.middle_sql("hour", bucket_s)} AS bucket,
                   dm.value AS model, tn.value AS tool,
                   SUM(n_rated) AS n_total,
                   SUM(n_error) AS n_error
            FROM tool_rollup tr
            JOIN dim_model dm ON dm.id = tr.model_id
            JOIN dim_tool_name tn ON tn.id = tr.tool_name_id
            JOIN projects pj ON pj.proj_id = tr.proj_id
            WHERE {inside("hour", hours=True)}
              AND dm.value <> ''
              {proj_filter}
              {model_filter}
            GROUP BY 1, 2, 3
            HAVING SUM(n_rated) > 0
            ORDER BY 1, 2, 3
        """
    proj_filter = ""
    if project:
        proj_filter = "AND f.project_id = %s"
        args.append(project)
    model_filter = ""
    if model:
        model_filter = f"AND {model_filter_sql('dm.value')}"
        args.append(model)
    return f"""
            SELECT {buckets.middle_sql("tu.ts", bucket_s)} AS bucket,
                   dm.value     AS model,
                   tn.value     AS tool,
                   COUNT(*)                              AS n_total,
                   COUNT(*) FILTER (WHERE tu.is_error)   AS n_error
            FROM tool_uses tu
            JOIN files   f ON f.file_id = tu.file_id
            JOIN dim_tool_name tn ON tn.id = tu.tool_name_id
            LEFT JOIN dim_model dm ON dm.id = tu.model_id
            WHERE tu.is_error IS NOT NULL AND tu.is_canonical
              AND dm.value <> ''
              AND {inside("tu.ts")}
              {proj_filter}
              {model_filter}
            GROUP BY 1, 2, 3
            ORDER BY 1, 2, 3
        """


def _fold_tools(rows: list) -> tuple[dict, int]:
    """(n_total, n_error) per bucket, model and tool, the tools outside the
    TOP_TOOLS with the most calls as one, and their number."""
    calls: Counter[str] = Counter()
    for _, _, tool, n_total, _ in rows:
        calls[tool] += n_total
    top = {tool for tool, _ in sorted(calls.items(), key=lambda item: (-item[1], item[0]))[:TOP_TOOLS]}
    sums: dict[tuple, tuple[int, int]] = {}
    for bucket, model, tool, n_total, n_error in rows:
        key = (bucket, model, tool if tool in top else OTHER_TOOL)
        total, error = sums.get(key, (0, 0))
        sums[key] = (total + int(n_total), error + int(n_error))
    return sums, len(calls) - len(top)


@router.get("/tool-error-rate")
def tool_error_rate_route(
    request: Request,
    rng: str = Query("30d", alias="range"),
    project: str | None = Query(None),
    model: str | None = Query(None),
) -> dict:
    """A guest gets a copy without the messages: the cached body serves every caller."""
    payload = tool_error_rate(rng=rng, project=project, model=model)
    if bool(getattr(request.state, "is_guest", False)):
        payload = {k: v for k, v in payload.items() if k not in SIGNED_IN_ONLY}
    return payload


@cache_response
def tool_error_rate(
    rng: str = Query("30d", alias="range"),
    project: str | None = Query(None),
    model: str | None = Query(None),
) -> dict:
    """Bucketed (n_total, n_error) per (model, tool_name) over settled
    tool calls only (is_error IS NOT NULL). The frontend computes
    error-rate = n_error / n_total per series and EMA-smooths the
    sequence. `failures` lists the failed ones by message."""
    window = parse_window(rng)
    bucket_s = window.bucket_s
    args: list[Any] = window.ends
    sql = _tool_error_rate_sql(window, project, model, args)

    with db.viz_conn() as c:
        rows = c.execute(db.sql_text(sql), args).fetchall()
        failed = failed_calls(c, window, project, model)
    sums, other_tools = _fold_tools(rows)

    return {
        **failed,
        "range": rng,
        "project": project,
        "bucket_s": bucket_s,
        "other_tools": other_tools,
        "buckets": [
            {"ts": _iso(b), "model": m, "tool": t, "n_total": n_total, "n_error": n_error}
            for (b, m, t), (n_total, n_error) in sums.items()
        ],
    }
