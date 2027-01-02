"""Dashboard SQL queries under the effective startup policy."""
from __future__ import annotations

from typing import Literal

from backend import api_ctx_growth, buckets, flags
from backend.api_common import counted_files, OWN_PROMPTS, OWN_TURNS, Phases, unsplit_cache_sql
from backend.dashboard_estimates import query_estimates
from backend.feature_payloads import hourly_enabled
from backend.window import inside, Window


SessionSort = Literal["recent", "cost", "tokens", "active", "context"]
# The Sessions page's own orders; the Burn Rate panel draws the costliest.
SESSION_ORDER: dict[SessionSort, str] = {
    "recent": "MIN(first_ts)", "active": "MAX(last_ts)", "cost": "SUM(cost_usd)", "context": "MAX(ctx.size)",
    "tokens": "SUM(input_tokens + output_tokens + cache_create_tokens + cache_read_tokens)"}


MAX_RATE_LIMIT_HITS = 1000


def _rate_limit_hits(c, ph: Phases, counted, window: Window) -> list:
    """The newest, each with the number of all."""
    if not flags.CONFIG.features["rate_limits"]:
        return []
    return ph.execute(
        "rate_limit_hits", c, f"""
        SELECT f.session_id, hit, COUNT(*) OVER () AS n_all
        FROM files f, jsonb_array_elements(f.rate_limit_hits) AS hit
        WHERE {counted.where}
          AND jsonb_array_length(f.rate_limit_hits) > 0
          -- r2_last_modified is the file's mtime, not the hit's time:
          -- a file touched within range can still carry hits older
          -- than `since`, so filter on each hit's own ts too.
          --
          -- The cast is guarded, because casting a malformed ts RAISES
          -- (`invalid input syntax for type timestamp with time zone`)
          -- and the traceback would take out the WHOLE dashboard, not
          -- just this panel. Two halves to the guard:
          --   * pg_input_is_valid, not a regex — a shape test admits
          --     '2026-13-45T99:99:99Z' and '2026-02-30T00:00:00Z',
          --     which look like timestamps and still raise on cast.
          --     (PG16+; production is 17 and CI runs pgrust, an 18.)
          --   * CASE, not `AND valid AND cast` — the planner may
          --     evaluate a bare cast before the test protecting it,
          --     while CASE's evaluation order is guaranteed.
          -- A hit that fails the test yields NULL, which fails the >=
          -- and is dropped, which is what we want for junk.
          AND CASE WHEN pg_input_is_valid(hit->>'ts', 'timestamptz')
                   THEN {inside("(hit->>'ts')::timestamptz")} END
        ORDER BY CASE WHEN pg_input_is_valid(hit->>'ts', 'timestamptz') THEN (hit->>'ts')::timestamptz END DESC
        LIMIT {MAX_RATE_LIMIT_HITS}
        """,
        [*counted.args, *window.ends],
    ).fetchall()


def _here(window: Window) -> str:
    """Whether a counted file has anything of its own in the range; a closed range counts by these times already."""
    return "TRUE" if window.closed else f"""prompts > 0 OR turns > 0 OR (
                SELECT r.ts IS NULL OR {inside("r.ts")} FROM records r WHERE r.file_id = counted.file_id
                ORDER BY r.line_num DESC LIMIT 1)"""


def _dashboard_queries(c, ph: Phases, bucket_s: int, src: dict) -> dict:
    hourly_rows = None
    if hourly_enabled(flags.CONFIG):
        hourly_rows = ph.execute(
            "hourly", c, f"""
            SELECT {buckets.middle_sql("u.hour", bucket_s)} AS hour,
                   u.model,
                   COALESCE(u.long_context, FALSE) AS long_context,
                   u.provider, u.long_context_input_mult, u.long_context_output_mult,
                   u.long_context_create_5m_mult, u.long_context_create_1h_mult,
                   u.long_context_read_mult,
                   SUM(u.fresh_tokens)      AS input_tokens,
                   SUM(u.output_tokens)     AS output_tokens,
                   SUM(u.eph5_tokens)       AS cache_5m_tokens,
                   SUM(u.eph1h_tokens)      AS cache_1h_tokens,
                   SUM({unsplit_cache_sql('u')}) AS cache_unsplit_tokens,
                   SUM(u.cache_read_tokens) AS cache_read_tokens,
                   SUM(u.thinking_tokens)   AS thinking_tokens,
                   SUM(u.cost_usd)          AS cost_usd,
                   SUM(u.requests)          AS requests,
                   COUNT(DISTINCT hashtextextended(u.session_id, 0)) AS session_count
            {src["roll_src"]}
            GROUP BY 1, 2, 3, 4, 5, 6, 7, 8, 9
            ORDER BY 1, 2, 3, 4, 5, 6, 7, 8, 9
            """,
            src["roll_args"],
        ).fetchall()

    response_sizes_rows = []
    if flags.CONFIG.features["response_sizes"]:
        response_sizes_rows = ph.execute(
            "response_sizes", c, f"""
            SELECT s.bucket, s.model, s.n, s.p50, s.p90
            {src["size_src"]}
            ORDER BY 1, 2
            """,
            src["size_args"],
        ).fetchall()

    # Line churn per bucket, folded onto the hourly panel entries below.
    # Live pass over tool_uses (~313k rows, but the >0 predicate keeps
    # only edit/write calls — ~11% of them).
    churn_rows = []
    if flags.CONFIG.features["line_churn"]:
        churn_rows = ph.execute(
            "churn", c, f"""
            SELECT {buckets.middle_sql(src["churn_ts"], bucket_s)} AS hour,
                   SUM(tu.lines_added)   AS lines_added,
                   SUM(tu.lines_deleted) AS lines_deleted
            {src["churn_src"]}
            GROUP BY 1
            ORDER BY 1
            """,
            src["churn_args"],
        ).fetchall()

    total_sessions_row = None
    if any(flags.CONFIG.features[key] for key in ("summary", "burn_rate", "sessions")):
        total_sessions_row = ph.execute(
            "total_sessions", c, f"""
            SELECT COUNT(DISTINCT hashtextextended(u.session_id, 0)) AS n
            {src["roll_src"]}
            """,
            src["roll_args"],
        ).fetchone()

    # Per-project range cost for the "Cost by Project" panel, folded
    # out of the same rollup source as cost_by_model (range-, project-
    # and model-filtered alike). Sorted DESC here so the top-10/Other
    # fold below is a plain slice.
    cost_by_project_rows = []
    if flags.CONFIG.features["project_comparison"]:
        cost_by_project_rows = ph.execute(
            "cost_by_project", c, f"""
            SELECT u.project_id, SUM(u.cost_usd) AS cost_usd
            {src["roll_src"]}
            GROUP BY 1
            ORDER BY 2 DESC
            """,
            src["roll_args"],
        ).fetchall()

    # Per-project range tokens for the "Tokens by Project" panel — the
    # billed partition Tokens by Model sums (fresh + cache_creation +
    # cache_read + output; thinking_tokens is a SUBSET of output and is
    # never added, SV-SUBSET-TOKENS), from the same rollup/live source as
    # cost_by_project (the >=1h rollup or the same-named live subquery),
    # under the same range/project/model filters. Sorted DESC so the
    # top-10/Other fold below is a plain slice.
    tokens_by_project_rows = []
    if flags.CONFIG.features["project_comparison"]:
        tokens_by_project_rows = ph.execute(
            "tokens_by_project", c, f"""
            SELECT u.project_id,
                   SUM(u.fresh_tokens + u.output_tokens
                       + u.cache_creation_tokens + u.cache_read_tokens)
                     AS total_tokens
            {src["roll_src"]}
            GROUP BY 1
            ORDER BY 2 DESC
            """,
            src["roll_args"],
        ).fetchall()

    with ph.step("counted_files"):
        counted = counted_files(c, src["window"], src["project"])

    file_counts_row = None
    if flags.CONFIG.features["summary"]:
        file_counts_row = ph.execute(
            "file_counts", c, f"""
            -- One LIMIT 1 probe per file in range (unlike EXISTS, never a hash of records); MATERIALIZED
            -- keeps files off the session index's random order; the session probe runs once per session.
            WITH counted AS MATERIALIZED (
              SELECT f.file_id, f.session_id, fr.file_id IS NOT NULL AS main_used,
                     -- NULL, neither main nor subagent: another rollout of a counted main file's thread.
                     CASE WHEN f.file_id <> ALL(%s::int[]) THEN f.is_main END AS is_main,
                     -- Prompts and turns count by OWN timestamp (issue #214); a missing or junk ts
                     -- cannot be proven out of range, so it counts.
                     (SELECT COUNT(*) FILTER (WHERE p IS NULL OR {inside("p")})
                      FROM unnest({OWN_PROMPTS}) AS p) AS prompts,
                     (SELECT COUNT(*) FILTER (WHERE t IS NULL OR {inside("t")})
                      FROM unnest({OWN_TURNS}) AS t) AS turns
              FROM files f
              LEFT JOIN LATERAL (
                SELECT r.file_id FROM records r WHERE f.is_main AND r.file_id = f.file_id LIMIT 1
              ) fr ON true
              WHERE ({counted.where}) OR f.file_id = ANY(%s::int[])
            ),
            mainless AS (
              SELECT s.session_id
              FROM (SELECT session_id FROM counted GROUP BY session_id HAVING NOT bool_or(is_main)) s
              LEFT JOIN LATERAL (
                SELECT m.session_id FROM files m WHERE m.session_id = s.session_id AND m.is_main LIMIT 1
              ) sm ON true
              WHERE sm.session_id IS NULL
            ),
            -- A file counts at the time of its own prompts and requests, not of its last writing.
            active AS (
              SELECT *, {_here(src["window"])} AS here FROM counted
            )
            SELECT
              COUNT(*) FILTER (WHERE is_main AND main_used AND here) AS main_w_usage,
              COUNT(*) FILTER (WHERE is_main AND NOT main_used AND here) AS main_empty,
              COUNT(*) FILTER (WHERE NOT is_main AND here) AS subagent_files,
              (SELECT COUNT(DISTINCT c.session_id) FROM mainless JOIN active c USING (session_id)
               CROSS JOIN LATERAL (SELECT FROM records r WHERE r.file_id = c.file_id LIMIT 1) fr WHERE c.here
              ) AS subagent_only_sessions,
              COALESCE(SUM(prompts), 0) AS total_prompts,
              COALESCE(SUM(turns), 0) AS total_turns
            FROM active
            """,
            [counted.rollouts, *src["window"].ends * 2, *counted.args, counted.rollouts, *([] if src["window"].closed else src["window"].ends)],
        ).fetchone()

    # The session fold's context-at-end needs only each session's last
    # turn, not the per-file trace SQL the panel runs on its own via
    # /api/context-growth/traces.
    lists_sessions = flags.CONFIG.features["sessions"] or flags.CONFIG.features["burn_rate"]
    with ph.step("ctx_end"):
        ctx_end = api_ctx_growth.ctx_end_rows(c, counted) if lists_sessions else {}

    # The rollup already carries per-(session, hour, model) sums, so the
    # dominant model is argmax(requests) over the in-range rows — exactly
    # what MODE() WITHIN GROUP computed from the raw records, without
    # re-sorting them.
    sessions_rows = []
    if lists_sessions:
        sessions_rows = ph.execute(
            "sessions", c, f"""
            WITH per_session_model AS (
              SELECT u.session_id, u.model, MIN(u.project_id) AS project_id,
                     SUM(u.requests)              AS requests,
                     SUM(u.fresh_tokens)          AS input_tokens,
                     SUM(u.output_tokens)         AS output_tokens,
                     SUM(u.cache_creation_tokens) AS cache_create_tokens,
                     SUM(u.cache_read_tokens)     AS cache_read_tokens,
                     SUM(u.cost_usd)              AS cost_usd,
                     MIN(u.first_ts)              AS first_ts,
                     MAX(u.last_ts)               AS last_ts
              {src["roll_src"]}
              GROUP BY 1, 2
            ), listed AS MATERIALIZED (
            SELECT session_id,
                   EXTRACT(EPOCH FROM MIN(first_ts))::float AS start_ts,
                   EXTRACT(EPOCH FROM MAX(last_ts))::float  AS end_ts,
                   SUM(requests)            AS requests,
                   SUM(input_tokens)        AS input_tokens,
                   SUM(output_tokens)       AS output_tokens,
                   SUM(cache_create_tokens) AS cache_create_tokens,
                   SUM(cache_read_tokens)   AS cache_read_tokens,
                   SUM(cost_usd)            AS cost_usd,
                   -- Prefer the most-used REAL model; a session whose only
                   -- rows are sub-agent '<synthetic>' still gets a label
                   -- rather than going blank.
                   (ARRAY_AGG(model ORDER BY
                      (model NOT IN ('unknown', '<synthetic>')) DESC,
                      requests DESC))[1] AS model,
                   -- Every distinct real model the session used, so
                   -- per-model panels include a session even when the
                   -- model isn't the dominant one.
                   ARRAY_REMOVE(
                     ARRAY_AGG(DISTINCT model) FILTER (
                       WHERE model NOT IN ('unknown', '<synthetic>')
                     ),
                     NULL
                   ) AS models_used,
                   MIN(project_id) AS project_id,
                   ROW_NUMBER() OVER (ORDER BY {SESSION_ORDER[src["sort"]]} DESC NULLS LAST, session_id) AS place
            FROM per_session_model LEFT JOIN unnest(%s::text[], %s::int[]) AS ctx(session_id, size) USING (session_id)
            GROUP BY session_id
            ORDER BY place
            LIMIT 500
            )
            -- began_ts: the first request of a session older than the range.
            SELECT listed.*, began_ts FROM listed LEFT JOIN (
              SELECT se.session_id, EXTRACT(EPOCH FROM MIN(u.first_ts))::float AS began_ts
              FROM sessions se JOIN usage_rollup u ON u.ses_id = se.ses_id
              WHERE se.session_id IN (SELECT session_id FROM listed)
              GROUP BY 1 HAVING MIN(u.first_ts) < %s
            ) began USING (session_id)
            ORDER BY place
            """,
            [*src["roll_args"], *map(list, (ctx_end, ctx_end.values()) if src["sort"] == "context" else ((), ())),
             src["window"].since],
        ).fetchall()

    return {
        "hourly": hourly_rows or [],
        "estimates": query_estimates(c, ph, src, hourly_rows),
        "response_sizes": response_sizes_rows,
        "churn": churn_rows,
        "total_sessions_row": total_sessions_row,
        "cost_by_project": cost_by_project_rows,
        "tokens_by_project": tokens_by_project_rows,
        "file_counts_row": file_counts_row,
        "sessions": sessions_rows,
        "ctx_end": ctx_end,
        "rate_limits": _rate_limit_hits(c, ph, counted, src["window"]),
    }
