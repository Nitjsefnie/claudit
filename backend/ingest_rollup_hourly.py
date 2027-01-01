"""Eight hour-keyed rollups, sharing their full and scoped SELECT bodies."""
from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import timedelta

import psycopg

from backend import db
from backend.agent_types import REPORTED_TYPE_SQL
from backend.constants import CTX_BUCKET_MAX, CTX_BUCKET_WIDTH
from backend.ingest_abort import IngestAborted
from backend.ingest_rollup_ranges import merged_ranges, pair_rows_sql
from backend.ingest_scope import Scope, current_scope

log = logging.getLogger("claudit.ingest")
_SOURCE_TABLES = {"r": "records", "tu": "tool_uses", "ae": "api_errors"}
# How long a rebuild waits for the writers of `files`; the next run retries.
_FILES_LOCK_TIMEOUT = "30s"


def _phase_scope(scope: Scope | None) -> Scope | None:
    return scope if scope is not None else current_scope()


def _scope_params(scope: Scope) -> dict:
    """The dirty (project, hour) pairs, and the ranges that hold their rows."""
    pairs = sorted((project_id, hour) for project_id, hour in scope.dirty_hours
                   if hour is not None)
    return {
        "projects": [project_id for project_id, _ in pairs],
        "starts": [hour for _, hour in pairs],
        **merged_ranges((hour, hour + timedelta(hours=1)) for _, hour in pairs),
    }


def _delete_scope(conn, table: str, scoped: bool, params: dict) -> None:
    if not scoped:
        conn.execute(f"DELETE FROM {table}")
        return
    # Scope keys stay TEXT project ids (the scope's own vocabulary);
    # the rollups store proj_id, so the pairs resolve through
    # projects here — one join over a handful of pairs.
    conn.execute(
        f"""DELETE FROM {table} t
              USING unnest(%(projects)s::text[], %(starts)s::timestamptz[])
                    AS d(project_id, hour),
                    projects p
             WHERE p.project_id = d.project_id
               AND t.proj_id = p.proj_id AND t.hour = d.hour""",
        params,
    )


def _source_from(alias: str, scoped: bool) -> str:
    """The hourly statements' rows, their files `f` and, for records, their prices `rp`."""
    table = _SOURCE_TABLES[alias]
    source = (pair_rows_sql(table, alias, f"date_trunc('hour', {alias}.ts)") if scoped
              else f"{table} {alias} JOIN files f ON f.file_id = {alias}.file_id")
    if alias != "r":
        return source
    key = "rp.file_id = r.file_id AND rp.line_num = r.line_num"
    if not scoped:
        return f"{source} LEFT JOIN records_price rp ON {key}"
    # OFFSET 0: the planner overestimates the scoped rows, and would scan every price.
    return (f"{source} LEFT JOIN LATERAL (SELECT rp.* FROM records_price rp"
            f" WHERE {key} OFFSET 0) AS rp ON TRUE")


def _run_hourly(table: str, insert_sql: str, source_alias: str,
                scope: Scope | None, params: dict | None = None,
                prepare: Callable[[psycopg.Connection], None] | None = None) -> int:
    values = dict(params or {})
    scoped = scope is not None and not scope.full
    if scope is not None and scoped:
        values.update(_scope_params(scope))
        if not values["projects"]:
            return 0
    with db.viz_conn() as conn:
        conn.execute("SET LOCAL work_mem = '64MB'")
        if scoped:
            # The planner costs each range as a share of the table: a few of them trigger JIT.
            conn.execute("SET LOCAL jit = off")
        if prepare is not None:
            # Each statement has its own snapshot: a run that lost its lock could meet another's new file.
            conn.execute("SELECT set_config('lock_timeout', %s, true)", (_FILES_LOCK_TIMEOUT,))
            try:
                conn.execute("LOCK TABLE files IN SHARE MODE")
            except psycopg.errors.LockNotAvailable as exc:
                raise IngestAborted(
                    f"waited {_FILES_LOCK_TIMEOUT} for the SHARE lock on files") from exc
            prepare(conn)
        if not scoped and source_alias == "r":
            # At the default page cost the planner looks up each record's price and sorts to group.
            conn.execute("SET LOCAL enable_nestloop = off")
            conn.execute("SET LOCAL enable_sort = off")
        _delete_scope(conn, table, scoped, values)
        cur = conn.execute(
            db.sql_text(insert_sql.format(source_from=_source_from(source_alias, scoped))),
            values or None)
        written = cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
        conn.commit()
    return written


def ensure_sessions(conn: psycopg.Connection) -> None:
    """Insert every stored file's (project, session) into `sessions`.

    usage_rollup's grain is ses_id, so the rows must exist
    before any rollup row can reference one. `files` is small, so the
    DISTINCT pass beats threading a per-file upsert through persist.

    The NOT EXISTS anti-join is what keeps a rebuild from spending a
    ses_id per session it merely re-observes: the INSERT's tuple — and
    with it the DEFAULT nextval — is formed before ON CONFLICT sees the
    conflict, so rows already stored must never reach the INSERT at all.
    DO NOTHING stays for the race against a concurrent rebuild.
    """
    conn.execute(
        """
        INSERT INTO sessions (proj_id, session_id)
        SELECT DISTINCT p.proj_id, f.session_id
          FROM files f
          JOIN projects p ON p.project_id = f.project_id
         WHERE NOT EXISTS (
                 SELECT 1 FROM sessions s
                  WHERE s.proj_id = p.proj_id
                    AND s.session_id = f.session_id)
        ON CONFLICT (proj_id, session_id) DO NOTHING
        """
    )


def ensure_agent_type_dims(conn: psycopg.Connection) -> None:
    """Insert the stored files' reported types before joining their dim ids.

    The anti-join keeps existing values away from INSERT, so DEFAULT
    nextval spends no id on a conflict. DO NOTHING protects the concurrent
    race without locking every existing row as DO UPDATE would."""
    conn.execute(
        db.sql_text(f"""
        INSERT INTO dim_agent_type (value)
        SELECT t.value FROM (SELECT DISTINCT {REPORTED_TYPE_SQL} AS value FROM files f) t
         WHERE NOT EXISTS (SELECT 1 FROM dim_agent_type d WHERE d.value = t.value)
        ON CONFLICT (value) DO NOTHING
        """)
    )


def rebuild_rollup(scope: Scope | None = None) -> int:
    scope = _phase_scope(scope)
    written = _run_hourly(
        "usage_rollup",
        """
        INSERT INTO usage_rollup (
          ses_id, proj_id, hour, model_id, is_main, long_context,
          provider_id, long_context_input_mult, long_context_output_mult,
          long_context_create_5m_mult, long_context_create_1h_mult,
          long_context_read_mult, first_ts, last_ts, requests,
          fresh_tokens, output_tokens, cache_creation_tokens,
          cache_read_tokens, eph5_tokens, eph1h_tokens,
          thinking_tokens, cost_usd, max_output_tokens,
          max_cache_creation_tokens, max_cache_read_tokens
        )
        SELECT s.ses_id, p.proj_id, date_trunc('hour', r.ts) AS hour,
               r.model_id, f.is_main,
               COALESCE(rp.long_context, FALSE) AS long_context,
               COALESCE(r.provider_id, 0) AS provider_id,
               COALESCE(rp.long_context_input_mult, 0),
               COALESCE(rp.long_context_output_mult, 0),
               COALESCE(rp.long_context_create_5m_mult, 0),
               COALESCE(rp.long_context_create_1h_mult, 0),
               COALESCE(rp.long_context_read_mult, 0),
               MIN(r.ts), MAX(r.ts), COUNT(*),
               COALESCE(SUM(r.fresh_tokens), 0),
               COALESCE(SUM(r.output_tokens), 0),
               COALESCE(SUM(r.cache_creation_tokens), 0),
               COALESCE(SUM(r.cache_read_tokens), 0),
               COALESCE(SUM(r.eph5_tokens), 0),
               COALESCE(SUM(r.eph1h_tokens), 0),
               COALESCE(SUM(r.thinking_tokens), 0),
               COALESCE(SUM(rp.cost_usd), 0), COALESCE(MAX(r.output_tokens), 0),
               COALESCE(MAX(r.cache_creation_tokens), 0), COALESCE(MAX(r.cache_read_tokens), 0)
          FROM {source_from}
          JOIN projects p ON p.project_id = f.project_id
          -- LEFT: the planner expects an inner join to lose almost every record.
          -- None is lost: ensure_sessions stored every file's pair, and the lock bars new files.
          LEFT JOIN sessions s ON s.proj_id = p.proj_id
                              AND s.session_id = f.session_id
         WHERE r.is_canonical AND r.ts IS NOT NULL
         GROUP BY 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12
        """,
        "r", scope, prepare=ensure_sessions,
    )
    log.info("rebuild_rollup: %d rows", written)
    return written


def rebuild_tool_rollup(scope: Scope | None = None) -> int:
    scope = _phase_scope(scope)
    written = _run_hourly(
        "tool_rollup",
        """
        INSERT INTO tool_rollup (
          hour, proj_id, model_id, tool_name_id, n_total, n_rated, n_error,
          lines_added, lines_deleted
        )
        SELECT date_trunc('hour', tu.ts) AS hour, p.proj_id,
               COALESCE(tu.model_id, 0) AS model_id, tu.tool_name_id,
               COUNT(*) AS n_total,
               COUNT(*) FILTER (WHERE tu.is_error IS NOT NULL) AS n_rated,
               COUNT(*) FILTER (WHERE tu.is_error) AS n_error,
               SUM(tu.lines_added) AS lines_added,
               SUM(tu.lines_deleted) AS lines_deleted
          FROM {source_from}
          JOIN projects p ON p.project_id = f.project_id
         WHERE tu.ts IS NOT NULL AND tu.is_canonical
         GROUP BY 1, 2, 3, 4
        """,
        "tu", scope,
    )
    log.info("rebuild_tool_rollup: %d rows", written)
    return written


def rebuild_tool_error_rollup(scope: Scope | None = None) -> int:
    scope = _phase_scope(scope)
    written = _run_hourly(
        "tool_error_rollup",
        """
        INSERT INTO tool_error_rollup (
          hour, proj_id, model_id, tool_name_id, error_kind_id, n
        )
        SELECT date_trunc('hour', tu.ts) AS hour, p.proj_id,
               COALESCE(tu.model_id, 0) AS model_id, tu.tool_name_id,
               tu.error_kind_id, COUNT(*) AS n
          FROM {source_from}
          JOIN projects p ON p.project_id = f.project_id
         WHERE tu.ts IS NOT NULL AND tu.error_kind_id IS NOT NULL
           AND tu.is_canonical
         GROUP BY 1, 2, 3, 4, 5
        """,
        "tu", scope,
    )
    log.info("rebuild_tool_error_rollup: %d rows", written)
    return written


def rebuild_api_error_rollup(scope: Scope | None = None) -> int:
    scope = _phase_scope(scope)
    written = _run_hourly(
        "api_error_rollup",
        """
        INSERT INTO api_error_rollup (hour, proj_id, api_error_kind_id, n)
        SELECT date_trunc('hour', ae.ts) AS hour, p.proj_id,
               ae.api_error_kind_id, COUNT(*) AS n
          FROM {source_from}
          JOIN projects p ON p.project_id = f.project_id
         WHERE ae.ts IS NOT NULL AND ae.is_canonical
         GROUP BY 1, 2, 3
        """,
        "ae", scope,
    )
    log.info("rebuild_api_error_rollup: %d rows", written)
    return written


def rebuild_dispatch_rollup(scope: Scope | None = None) -> int:
    scope = _phase_scope(scope)
    written = _run_hourly(
        "dispatch_rollup",
        """
        INSERT INTO dispatch_rollup (hour, proj_id, agent_type_id,
                                     agent_model_id, n)
        SELECT date_trunc('hour', tu.ts) AS hour, p.proj_id,
               tu.agent_type_id,
               COALESCE(tu.agent_model_id, 0) AS agent_model_id,
               COUNT(*) AS n
          FROM {source_from}
          JOIN projects p ON p.project_id = f.project_id
         WHERE tu.ts IS NOT NULL AND tu.agent_type_id IS NOT NULL
           AND tu.is_canonical
         GROUP BY 1, 2, 3, 4
        """,
        "tu", scope,
    )
    log.info("rebuild_dispatch_rollup: %d rows", written)
    return written


def rebuild_dispatch_brief_rollup(scope: Scope | None = None) -> int:
    scope = _phase_scope(scope)
    written = _run_hourly(
        "dispatch_brief_rollup",
        """
        INSERT INTO dispatch_brief_rollup (
          hour, proj_id, agent_type_id, brief_ref, n, prompt_chars
        )
        SELECT date_trunc('hour', tu.ts) AS hour, p.proj_id,
               COALESCE(tu.agent_type_id, 0) AS agent_type_id,
               tu.dispatch_brief_ref AS brief_ref, COUNT(*) AS n,
               COALESCE(SUM(tu.dispatch_prompt_chars), 0) AS prompt_chars
          FROM {source_from}
          JOIN projects p ON p.project_id = f.project_id
         WHERE tu.ts IS NOT NULL AND tu.dispatch_brief_ref IS NOT NULL
           AND tu.is_canonical
         GROUP BY 1, 2, 3, 4
        """,
        "tu", scope,
    )
    log.info("rebuild_dispatch_brief_rollup: %d rows", written)
    return written


def rebuild_ctx_cost_rollup(scope: Scope | None = None) -> int:
    scope = _phase_scope(scope)
    written = _run_hourly(
        "ctx_cost_rollup",
        """
        INSERT INTO ctx_cost_rollup (
          hour, proj_id, model_id, ctx_bucket, requests, total_tokens,
          cost_usd
        )
        SELECT date_trunc('hour', r.ts) AS hour, p.proj_id, r.model_id,
               LEAST(GREATEST(COALESCE(r.ctx_input, r.fresh_tokens + r.cache_creation_tokens
                                                    + r.cache_read_tokens), 0)
                     / %(w)s * %(w)s, %(mx)s) AS ctx_bucket,
               COUNT(*) AS requests,
               SUM(r.fresh_tokens + r.cache_creation_tokens
                   + r.cache_read_tokens + r.output_tokens) AS total_tokens,
               COALESCE(SUM(rp.cost_usd), 0) AS cost_usd
          FROM {source_from}
          JOIN projects p ON p.project_id = f.project_id
         WHERE r.is_canonical AND r.ts IS NOT NULL
         GROUP BY 1, 2, 3, 4
        """,
        "r", scope, {"mx": CTX_BUCKET_MAX, "w": CTX_BUCKET_WIDTH},
    )
    log.info("rebuild_ctx_cost_rollup: %d rows", written)
    return written


def rebuild_agent_rollup(scope: Scope | None = None) -> int:
    scope = _phase_scope(scope)
    written = _run_hourly(
        "agent_rollup",
        f"""
        INSERT INTO agent_rollup (
          hour, proj_id, model_id, agent_type_id, requests, output_tokens,
          total_tokens, cost_usd
        )
        SELECT date_trunc('hour', r.ts) AS hour, p.proj_id, r.model_id,
               dat.id AS agent_type_id, COUNT(*) AS requests,
               SUM(r.output_tokens) AS output_tokens,
               SUM(r.fresh_tokens + r.cache_creation_tokens
                   + r.cache_read_tokens + r.output_tokens) AS total_tokens,
               COALESCE(SUM(rp.cost_usd), 0) AS cost_usd
          FROM {{source_from}}
          JOIN projects p ON p.project_id = f.project_id
          JOIN dim_agent_type dat ON dat.value = {REPORTED_TYPE_SQL}
         WHERE r.is_canonical AND r.ts IS NOT NULL
         GROUP BY 1, 2, 3, 4
        """,
        "r", scope, prepare=ensure_agent_type_dims,
    )
    log.info("rebuild_agent_rollup: %d rows", written)
    return written
