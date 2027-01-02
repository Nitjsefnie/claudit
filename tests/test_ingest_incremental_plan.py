"""Keep an incremental run's phases off whole-table reads of the source tables."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

import pytest

from test_ingest import _fresh_db_fixture as ingest_fresh_db_fixture  # pylint: disable=unused-import
from test_ingest_incremental_dst import _use_setting
from backend import db, ingest, ingest_scope
from tests import dims_seed, plan_capture


_SOURCES = ("records", "tool_uses", "records_price", "api_errors")
_SESSIONS = 300  # five files each: lead, teammate, two identity shapes and a fork
_FILE_ROWS = 20

# Each phase and the source rows one of its statements may read per dirty session
# of 100 rows. The last hour of an even session holds the first rows of its pair.
_SCOPED_PHASES = (
    ("recompute_canonical", 200), ("resolve_teammate_agent_types", 120),
    *((f"rebuild_{name}rollup", 220) for name in ("", "ctx_cost_", "agent_")),  # and its prices
    *((f"rebuild_{name}_rollup", 120) for name in ("tool", "tool_error", "dispatch", "dispatch_brief", "api_error")),
    ("rebuild_response_size_rollup", 200),  # whole buckets
    ("rebuild_latency_rollup", 40),
    ("rebuild_context_impact_rollup", 500),  # both tables, over days
)


def _seed_corpus() -> None:
    """Eight months of sessions in pairs that share an hour, one of each in one big project."""
    with db.viz_conn() as conn:
        dims = {
            "model": dims_seed.dim_id(conn, "dim_model", "model"),
            "forked": dims_seed.dim_id(conn, "dim_model", "forked"),
            "agent": dims_seed.dim_id(conn, "dim_tool_name", "Agent"),
            "worker": dims_seed.dim_id(conn, "dim_agent_type", "worker"),
            "rows": _FILE_ROWS, "sessions": _SESSIONS, "step": f"{2 * 240 * 24 // _SESSIONS} hours",
            "failed": dims_seed.dim_id(conn, "dim_error_kind", "failed"),
            "lost": dims_seed.dim_id(conn, "dim_api_error_kind", "connection_lost"),
        }
        for statement in (
            "INSERT INTO projects SELECT p, p, now(), now() FROM (SELECT 'big' AS p"
            " UNION ALL SELECT 'p' || i FROM generate_series(1, 39, 2) i) AS names",
            """INSERT INTO files (file_id, file_key, project_id, session_id, is_main, r2_etag,
                 r2_size_bytes, r2_last_modified, parsed_at, parser_version, teammate_name,
                 instruction_lines, instruction_until, instruction_paths, instruction_chars)
               SELECT s * 5 + k, s || '/' || k, CASE WHEN s %% 2 = 0 THEN 'big' ELSE 'p' || s %% 40 END,
                      s, k = 0, 'e', 1, now(), now(), 'v', CASE WHEN k = 1 THEN 'mate' END,
                      '{1}', '{NULL}', '{/i}', '{7}'
                 FROM generate_series(1, %(sessions)s) s, generate_series(0, 4) k""",
            "INSERT INTO sessions (proj_id, session_id)"
            " SELECT proj_id, session_id FROM files JOIN projects USING (project_id) WHERE is_main",
            """INSERT INTO records (file_id, line_num, request_id, uuid_col, seq, fallback, ts, model_id,
                 is_replay, text_chars, reply_latency_s)
               SELECT file_id, n, file_id || '/' || n,
                      CASE k WHEN 3 THEN NULL WHEN 2 THEN md5(s::text)::uuid
                             ELSE md5(s || '/' || k %% 4 || '/' || n)::uuid END,
                      CASE WHEN k = 2 THEN n END, CASE WHEN k = 3 THEN file_key || ':' || n END,
                      '2026-01-01T00:00Z'::timestamptz + s / 2 * %(step)s::interval
                        + (s %% 2 * 110 + n * 3) * interval '1 minute',
                      CASE WHEN k = 4 THEN %(forked)s ELSE %(model)s END,
                      CASE WHEN k = 4 THEN TRUE END, 40, CASE WHEN n %% 5 = 0 THEN n END
                 FROM files, generate_series(1, %(rows)s) n,
                      LATERAL (SELECT file_id / 5 AS s, file_id %% 5 AS k) AS shape""",
            "INSERT INTO records_price (file_id, line_num) SELECT file_id, line_num FROM records",
            """INSERT INTO tool_uses (file_id, line_num, idx, tool_name_id, tool_use_id, ts, model_id,
                 is_replay, agent_type_id, dispatch_name, dispatch_brief_ref, is_error, error_kind_id, patch_ids)
               SELECT file_id, line_num, 0, %(agent)s,
                      CASE WHEN NOT (patched AND is_replay IS TRUE)
                           THEN file_id - CASE WHEN is_replay THEN 4 ELSE 0 END || '/' || line_num END,
                      ts - interval '5 minutes', model_id, is_replay,
                      CASE WHEN lead THEN %(worker)s::int END, CASE WHEN lead THEN 'mate' END,
                      CASE WHEN lead THEN TRUE END, line_num = 5, CASE WHEN line_num = 5 THEN %(failed)s::int END,
                      CASE WHEN patched THEN
                        ARRAY[file_id / 5 || ':a', file_id / 5 || ':b', file_id / 5 || ':c'] END
                 FROM records, LATERAL (SELECT file_id %% 5 = 0 AND line_num < 3 AS lead,
                                               file_id %% 5 IN (0, 4) AND line_num = %(rows)s AS patched) AS kind""",
            """INSERT INTO api_errors (file_id, line_num, ts, api_error_kind_id, is_system)
               SELECT file_id, line_num, ts, %(lost)s, FALSE FROM records""",
        ):
            conn.execute(statement, dims)
        conn.execute(f"ANALYZE files, sessions, {', '.join(_SOURCES)}")
        conn.commit()


def _source_reads(plan: list[dict[str, Any]]) -> list[tuple[str, str, int]]:
    """(relation, scan, rows read) of each scan, rows it discarded included."""
    return [(node["Relation Name"], f"{node['Node Type']} {node.get('Index Name', '')}".rstrip(),
             round(node["Actual Loops"] * (node["Actual Rows"] + node.get("Rows Removed by Filter", 0)
                                           + node.get("Rows Removed by Index Recheck", 0))))
            for node in plan if node.get("Relation Name") in _SOURCES and "Scan" in node["Node Type"]]


def _phase_failures(plans: list[dict[str, Any]], phase: str, per_session: int, sessions: int) -> list[str]:
    nodes = [list(plan_capture.walk(plan["Plan"])) for plan in plans]
    failures = []
    if "rebuild" in phase and not any("(ts >=" in node.get("Index Cond", "") for plan in nodes for node in plan):
        failures.append(f"{phase} reads no timestamp index")
    for plan in nodes:
        reads = _source_reads(plan)
        largest = max(node["Actual Loops"] * node["Actual Rows"] for node in plan)
        print(phase, reads, "largest", round(largest))
        if sum(rows for *_, rows in reads) > per_session * sessions or any(
                scan.endswith("Seq Scan") for _, scan, _ in reads):
            failures.append(f"{phase} may read {per_session * sessions} rows: {reads}")
        if sessions > 2 and largest > 500 * sessions:
            failures.append(f"{phase} joins {largest:.0f} rows")
    return failures


def test_scoped_phases_read_only_what_the_run_can_have_changed(fresh_db, monkeypatch: pytest.MonkeyPatch) -> None:
    """No scan of a whole source table, sequential or through an index, and no join that multiplies rows."""
    _use_setting(monkeypatch, "TimeZone", "UTC")
    _seed_corpus()
    plans: list[dict[str, Any]] = []

    def capture(conn: Any, statement: str, params: Any) -> None:
        if re.search(r"\b(records|tool_uses)\b|INTO api_error_rollup", statement):
            plans.append(plan_capture.explain(conn, statement, params))

    plan_capture.watch_statements(monkeypatch, capture)
    failures = []
    for sessions, phases in (((100, 200), _SCOPED_PHASES), (range(1, _SESSIONS, 11), _SCOPED_PHASES[2:])):
        scope = ingest_scope.Scope(False, "plan-test", 2000)
        with db.viz_conn() as conn:
            ingest_scope.capture_and_add(scope, conn, {f"{session}/{k}" for session in sessions for k in range(5)})
        for phase, per_session in phases:
            plans.clear()
            assert getattr(ingest, phase)(scope), f"{phase} wrote nothing"
            failures += _phase_failures(plans, phase, per_session, len(sessions))
    assert not failures, "\n".join(failures)


def test_the_full_rollups_read_each_price_once(fresh_db, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each price read in one scan and groups hashed; separately, join estimates that hold."""
    _use_setting(monkeypatch, "random_page_cost", "4")
    _seed_corpus()
    plans: dict[str, list[dict[str, Any]]] = {}

    def capture(conn: Any, statement: str, params: Any) -> None:
        if table := re.search(r"INTO (usage|ctx_cost|agent)_rollup", statement):
            conn.execute("SET LOCAL work_mem = '1MB'")  # prices outgrow the memory, as a large corpus's do
            plans[table[1]] = list(plan_capture.walk(plan_capture.explain(conn, statement, params)["Plan"]))

    plan_capture.watch_statements(monkeypatch, capture)
    assert ingest.rebuild_rollup() and ingest.rebuild_ctx_cost_rollup() and ingest.rebuild_agent_rollup()
    for table, nodes in plans.items():
        assert [n["Actual Loops"] for n in nodes if n.get("Relation Name") == "records_price"] == [1], table
        assert {n["Strategy"] for n in nodes if n["Node Type"] == "Aggregate"} == {"Hashed"}, table
    joins = [(n["Node Type"], n["Plan Rows"], n["Actual Rows"] * n["Actual Loops"])
             for n in plans["usage"] if "Join Type" in n]
    assert len(plans) == 3 and len(joins) == 4 and all(planned * 2 >= rows for _, planned, rows in joins), joins


def test_jit_is_off_when_scoped_and_loops_and_sorts_are_off_for_full_price_reads(fresh_db, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, ...]] = []
    _use_setting(monkeypatch, "jit", "on")

    def capture(conn: Any, statement: str, _params: Any) -> None:
        if re.search(r"INTO \w+_rollup", statement):
            seen.append(conn.execute("SELECT current_setting('jit'), current_setting('enable_nestloop'),"
                                     " current_setting('enable_sort')").fetchone())

    plan_capture.watch_statements(monkeypatch, capture)
    for full, jit in ((False, "off"), (True, "on")):
        scope = ingest_scope.Scope(full, "jit-test", 2000)
        scope.add_hour("p", datetime(2026, 1, 1, tzinfo=timezone.utc))
        for phase, _ in _SCOPED_PHASES[2:-1]:
            seen.clear()
            getattr(ingest, phase)(scope)
            planner = "off" if full and phase in [name for name, _ in _SCOPED_PHASES[2:5]] else "on"
            assert set(seen) == {(jit, planner, planner)}, (phase, full)
