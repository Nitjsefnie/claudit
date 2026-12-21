"""Keep an incremental run's phases off whole-table reads of the source tables."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

import pytest

from test_ingest import _fresh_db_fixture as ingest_fresh_db_fixture  # pylint: disable=unused-import
from test_ingest_incremental_dst import _use_timezone
from test_ingest_incremental_review import _seed_rollups
from backend import db, ingest, ingest_scope
from tests import dims_seed, plan_capture


_SOURCES = ("records", "tool_uses", "records_price")
_SESSIONS = 300  # five files each: lead, teammate, two identity shapes and a fork
_FILE_ROWS = 20
_DIRTY_SESSIONS = (100, 200)
_DIRTY_ROWS = len(_DIRTY_SESSIONS) * 5 * _FILE_ROWS

# Each phase and the source rows one of its statements may read.
_SCOPED_PHASES = (
    ("recompute_canonical", 2 * _DIRTY_ROWS),
    ("resolve_teammate_agent_types", _DIRTY_ROWS + len(_DIRTY_SESSIONS) * _FILE_ROWS),
)


def _seed_corpus() -> None:
    """Eight months of sessions, every second one in one big project."""
    with db.viz_conn() as conn:
        dims = {
            "model": dims_seed.dim_id(conn, "dim_model", "model"),
            "forked": dims_seed.dim_id(conn, "dim_model", "forked"),
            "agent": dims_seed.dim_id(conn, "dim_tool_name", "Agent"),
            "worker": dims_seed.dim_id(conn, "dim_agent_type", "worker"),
            "rows": _FILE_ROWS, "sessions": _SESSIONS,
            "step": f"{240 * 24 // _SESSIONS} hours",
        }
        for statement in (
            "INSERT INTO projects SELECT p, p, now(), now() FROM (SELECT 'big' AS p"
            " UNION ALL SELECT 'p' || i FROM generate_series(1, 39, 2) i) AS names",
            """INSERT INTO files (file_id, file_key, project_id, session_id, is_main, r2_etag,
                 r2_size_bytes, r2_last_modified, parsed_at, parser_version, teammate_name)
               SELECT s * 5 + k, s || '/' || k, CASE WHEN s %% 2 = 0 THEN 'big' ELSE 'p' || s %% 40 END,
                      s, k = 0, 'e', 1, now(), now(), 'v', CASE WHEN k = 1 THEN 'mate' END
                 FROM generate_series(1, %(sessions)s) s, generate_series(0, 4) k""",
            """INSERT INTO records (file_id, line_num, uuid_col, seq, fallback, ts, model_id,
                 is_replay, text_chars, reply_latency_s)
               SELECT file_id, n,
                      CASE k WHEN 3 THEN NULL WHEN 2 THEN md5(s::text)::uuid
                             ELSE md5(s || '/' || k %% 4 || '/' || n)::uuid END,
                      CASE WHEN k = 2 THEN n END, CASE WHEN k = 3 THEN file_key || ':' || n END,
                      '2026-01-01T00:00Z'::timestamptz + s * %(step)s::interval + n * interval '3 minutes',
                      CASE WHEN k = 4 THEN %(forked)s ELSE %(model)s END,
                      CASE WHEN k = 4 THEN TRUE END, 40, CASE WHEN n %% 5 = 0 THEN n END
                 FROM files, generate_series(1, %(rows)s) n,
                      LATERAL (SELECT file_id / 5 AS s, file_id %% 5 AS k) AS shape""",
            "INSERT INTO records_price (file_id, line_num) SELECT file_id, line_num FROM records",
            """INSERT INTO tool_uses (file_id, line_num, idx, tool_name_id, tool_use_id, ts, model_id,
                 is_replay, agent_type_id, dispatch_name, dispatch_brief_ref, is_error, patch_ids)
               SELECT file_id, line_num, 0, %(agent)s,
                      CASE WHEN NOT (patched AND is_replay IS TRUE)
                           THEN file_id - CASE WHEN is_replay THEN 4 ELSE 0 END || '/' || line_num END,
                      ts - interval '5 minutes', model_id, is_replay,
                      CASE WHEN lead THEN %(worker)s::int END, CASE WHEN lead THEN 'mate' END,
                      CASE WHEN lead THEN TRUE END, FALSE, CASE WHEN patched THEN
                        ARRAY[file_id / 5 || ':a', file_id / 5 || ':b', file_id / 5 || ':c'] END
                 FROM records, LATERAL (SELECT file_id %% 5 = 0 AND line_num < 3 AS lead,
                                               file_id %% 5 IN (0, 4) AND line_num = %(rows)s AS patched) AS kind""",
        ):
            conn.execute(statement, dims)
        for table in ("files", *_SOURCES):
            conn.execute(f"ANALYZE {table}")
        conn.commit()


def _source_reads(plan: dict[str, Any]) -> list[tuple[str, str, int]]:
    """(relation, scan, rows read) of each scan, rows it discarded included."""
    return [
        (node["Relation Name"], f"{node['Node Type']} {node.get('Index Name', '')}".rstrip(),
         round(node["Actual Loops"] * (node["Actual Rows"] + node.get("Rows Removed by Filter", 0)
                                       + node.get("Rows Removed by Index Recheck", 0))))
        for node in plan_capture.walk(plan["Plan"])
        if node.get("Relation Name") in _SOURCES and "Scan" in node["Node Type"]]


def test_scoped_phases_read_only_what_the_run_can_have_changed(
        fresh_db, monkeypatch: pytest.MonkeyPatch) -> None:
    """No scan of a whole source table, sequential or through an index."""
    _seed_corpus()
    scope = ingest_scope.Scope(False, "plan-test", 2000)
    with db.viz_conn() as conn:
        ingest_scope.capture_and_add(scope, conn, {
            f"{session}/{k}" for session in _DIRTY_SESSIONS for k in range(5)})
    plans: list[dict[str, Any]] = []

    def capture(conn: Any, statement: str, params: Any) -> None:
        if re.search(r"\b(records|tool_uses)\b", statement):
            plans.append(plan_capture.explain(conn, statement, params))

    plan_capture.watch_statements(monkeypatch, capture)
    failures = []
    for phase, bound in _SCOPED_PHASES:
        plans.clear()
        getattr(ingest, phase)(scope)
        assert plans, phase
        for plan in plans:
            reads = _source_reads(plan)
            print(phase, reads)
            if sum(rows for *_, rows in reads) > bound or any(
                    scan.endswith("Seq Scan") for _, scan, _ in reads):
                failures.append(f"{phase} may read {bound} rows: {reads}")
    assert not failures, "\n".join(failures)


def test_actual_scoped_insert_plans_use_timestamp_indexes(
        fresh_db, monkeypatch: pytest.MonkeyPatch) -> None:
    """A single dirty hour must avoid scanning the complete source tables."""
    _use_timezone(monkeypatch, "UTC")
    _seed_rollups()
    with db.viz_conn() as conn:
        conn.execute(
            "INSERT INTO files (file_key, project_id, session_id, is_main, "
            "r2_etag, r2_size_bytes, r2_last_modified, parsed_at, "
            "parser_version) SELECT 'bulk-' || i, 'q', 'bulk-' || i, TRUE, "
            "'e', 1, now(), now(), 'v' FROM generate_series(1, 200) i"
        )
        conn.execute(
            "INSERT INTO records (file_id, line_num, fallback, ts, model_id) "
            "SELECT file_id, n, file_key || '-' || n, "
            "       '2026-01-01T00:00Z'::timestamptz + n * interval '1 hour', %s "
            "FROM files, generate_series(1, 200) n WHERE file_key LIKE 'bulk-%%'",
            (dims_seed.dim_id(conn, "dim_model", "model"),),
        )
        conn.execute(
            "INSERT INTO tool_uses (file_id, line_num, idx, tool_name_id, ts, model_id) "
            "SELECT file_id, line_num, 0, %s, r.ts, r.model_id "
            "FROM records r JOIN files USING (file_id) WHERE file_key LIKE 'bulk-%%'",
            (dims_seed.dim_id(conn, "dim_tool_name", "Read"),),
        )
        conn.execute("INSERT INTO api_errors (file_id, line_num, ts, api_error_kind_id, is_system) "
                     "SELECT file_id, line_num, ts, %s, FALSE FROM tool_uses WHERE line_num > 5",
                     (dims_seed.dim_id(conn, "dim_api_error_kind", "connection_lost"),))
        for table in ("records", "tool_uses", "api_errors", "files"):
            conn.execute(f"ANALYZE {table}")
        conn.commit()

    scope = ingest_scope.Scope(False, "plan-test", 2000)
    scope.add_hour("q", datetime(2026, 1, 2, tzinfo=timezone.utc))
    plans: dict[str, dict[str, Any]] = {}

    def capture(conn: Any, statement: str, params: Any) -> None:
        match = re.search(r"INSERT INTO (usage_rollup|tool_rollup|api_error_rollup)\b|WITH near", statement)
        if match:
            plans[match[1] or "context_impact_rollup"] = plan_capture.explain(conn, statement, params)

    plan_capture.watch_statements(monkeypatch, capture)
    assert ingest.rebuild_rollup(scope) == 200
    assert ingest.rebuild_tool_rollup(scope) == 1
    assert ingest.rebuild_api_error_rollup(scope) == 1
    ingest.rebuild_context_impact_rollup(scope)

    failures = []
    for table, source in (("usage_rollup", "records"),
                          ("tool_rollup", "tool_uses"),
                          ("api_error_rollup", "api_errors"),
                          ("context_impact_rollup", "records"),
                          ("context_impact_rollup", "tool_uses")):
        plan = plans[table]
        nodes = list(plan_capture.walk(plan["Plan"]))
        print(table, f"{plan['Execution Time']:.3f}ms")
        for node in nodes:
            if "Scan" in node["Node Type"]:
                print(node["Node Type"], node.get("Relation Name"),
                      node.get("Index Name"), node.get("Index Cond"),
                      "rows", node["Actual Rows"], "loops", node["Actual Loops"])
        has_timestamp_index = any(
            "ts" in node.get("Index Cond", "") for node in nodes)
        source_seq_scan = any(
            node["Node Type"] == "Seq Scan"
            and node.get("Relation Name") == source
            for node in nodes)
        if not has_timestamp_index or source_seq_scan:
            failures.append(
                f"{table}: ts_index={has_timestamp_index}, "
                f"source_seq_scan={source_seq_scan}")
    assert not failures, "; ".join(failures)
