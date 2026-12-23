"""The dashboard must not run the context-growth trace query.

The panel fetches /api/context-growth/traces itself; /api/dashboard needs only
each session's ctx_at_end. Pinned from outside by the statement count and the
response bytes, and at source level for the panel's deferred `setTraces`
(node cannot parse the JSX and nothing in the suite renders React).
"""
from __future__ import annotations

import contextlib
import os
import re
from contextlib import closing
from pathlib import Path

import psycopg

# Importing the fixture functions registers them; __all__ marks the re-export.
from test_api import _app_with_data_fixture, _app_with_fresh_data_fixture

from backend import cache, db

__all__ = ["_app_with_data_fixture", "_app_with_fresh_data_fixture"]

_ROOT = Path(__file__).resolve().parents[1]
_EXTRA_JSX = _ROOT / "src" / "dashboard-charts-extra.jsx"


# The most statements one /api/dashboard?range=all may run: `SET LOCAL work_mem`,
# the eight panel queries, and counted-files, ctx-end and rate-limit; counted-files
# adds 3 when a session in range has several main files (none in the mini mirror).
# The trace query is NOT among them.
_DASHBOARD_STATEMENT_BUDGET = 12

# The payload budget fits the mini fixture but rejects the trace-bearing
# body seeded by test_dashboard_payload_stays_within_budget.
_PAYLOAD_BUDGET_BYTES = 8 * 1024


class _CountingCursor:

    def __init__(self, cur, log):
        self._cur = cur
        self._log = log

    def execute(self, sql, *args, **kwargs):
        self._log.append(sql)
        return self._cur.execute(sql, *args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._cur, name)


@contextlib.contextmanager
def _counting_conn(real_ctx, log):
    with real_ctx as conn:
        yield _CountingCursor(conn, log)


def _log_statements(monkeypatch):
    """Record every SQL statement the read endpoints run.

    Not a fixture: it only logs, and db_marker.DB_FIXTURES would over-mark it.
    """
    log: list[str] = []
    real = db.viz_conn

    def patched():
        return _counting_conn(real(), log)

    monkeypatch.setattr(db, "viz_conn", patched)
    monkeypatch.setattr("backend.api_dashboard.db.viz_conn", patched)
    monkeypatch.setattr("backend.api_ctx_growth.db.viz_conn", patched)
    return log


def test_dashboard_runs_no_context_trace_query(app_with_data, monkeypatch):
    """`file_models`, the trace SQL's records-scanning CTE, marks the trace query."""
    statement_log = _log_statements(monkeypatch)
    cache.response_cache.clear()
    r = app_with_data.get("/api/dashboard?range=all")
    assert r.status_code == 200

    traces = [s for s in statement_log if "file_models" in s]
    assert not traces, (
        "the dashboard ran the context-growth trace query "
        f"({len(traces)} statement(s)); it needs only each session's "
        "last turn (api_ctx_growth.ctx_end_rows)")
    assert len(statement_log) <= _DASHBOARD_STATEMENT_BUDGET, (
        f"the dashboard ran {len(statement_log)} statements, over the "
        f"budget of {_DASHBOARD_STATEMENT_BUDGET}")


def test_opening_the_dashboard_runs_the_trace_query_at_most_once(app_with_data, monkeypatch):
    """A dashboard open plus a panel open runs the trace query once, the panel's."""
    statement_log = _log_statements(monkeypatch)
    cache.response_cache.clear()
    app_with_data.get("/api/dashboard?range=all")
    after_dashboard = len(statement_log)
    dash_traces = [s for s in statement_log[:after_dashboard] if "file_models" in s]
    assert not dash_traces, "the dashboard ran the trace query"

    cache.response_cache.clear()
    r = app_with_data.get("/api/context-growth/traces?range=all")
    assert r.status_code == 200
    panel_traces = [s for s in statement_log[after_dashboard:] if "file_models" in s]
    assert len(panel_traces) == 1, (
        "the panel endpoint must run the trace query exactly once, ran "
        f"{len(panel_traces)}")


def _seed_large_ctx_turns(turns: int = 400) -> None:
    """Give one main file a trace large enough to break the payload budget:
    the mini fixture's traces are too small to be noticed returning."""
    with closing(psycopg.connect(os.environ["CLAUDIT_DATABASE_URL_VIZ"])) as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE files SET (ctx_ts, ctx_line, ctx_input, ctx_output) = ("
            "  SELECT array_agg(NULL::timestamptz ORDER BY i),"
            "         array_agg(i ORDER BY i), array_agg(i * 1000 ORDER BY i),"
            "         array_agg(5 ORDER BY i)"
            "  FROM generate_series(1, %s) AS i) "
            "WHERE file_key = (SELECT file_key FROM files "
            "                  WHERE is_main ORDER BY file_key LIMIT 1)",
            (turns,),
        )
        conn.commit()


def test_dashboard_payload_stays_within_budget(app_with_fresh_data):
    """No `"turns"` (the traces' per-file key, not `total_turns`) and inside the
    byte budget, which a re-shaped trace payload cannot slip under either."""
    _seed_large_ctx_turns()
    cache.response_cache.clear()
    r = app_with_fresh_data.get("/api/dashboard?range=all")
    assert r.status_code == 200
    body = r.content
    assert b'"turns"' not in body, "the dashboard payload carries per-file ctx turns again"
    assert len(body) < _PAYLOAD_BUDGET_BYTES, (
        f"dashboard payload is {len(body)} bytes, over the "
        f"{_PAYLOAD_BUDGET_BYTES}-byte budget")


def _main_file_with_records() -> tuple[str, str]:
    """A main file with usage records, so its session is in the sessions panel."""
    with closing(psycopg.connect(os.environ["CLAUDIT_DATABASE_URL_VIZ"])) as conn, \
            conn.cursor() as cur:
        cur.execute(
            "SELECT f.file_key, f.session_id FROM files f "
            "WHERE f.is_main "
            "  AND EXISTS (SELECT 1 FROM records r "
            "              WHERE r.file_id = f.file_id) "
            "ORDER BY f.file_key LIMIT 1")
        row = cur.fetchone()
        assert row is not None, "fixture has no main file with records"
        return row


def _seed_ctx_turn_inputs(file_key: str, inputs: list[int]) -> None:
    with closing(psycopg.connect(os.environ["CLAUDIT_DATABASE_URL_VIZ"])) as conn, \
            conn.cursor() as cur:
        cur.execute(
            "UPDATE files SET (ctx_ts, ctx_line, ctx_input, ctx_output) = ("
            "  SELECT array_agg(NULL::timestamptz ORDER BY i),"
            "         array_agg(i ORDER BY i), %s::integer[], array_agg(5 ORDER BY i)"
            "  FROM generate_series(1, %s) AS i"
            ") WHERE file_key = %s",
            (inputs, len(inputs), file_key),
        )
        conn.commit()


def test_ctx_at_end_is_the_last_turn_not_the_first(app_with_fresh_data):
    """Every fixtures/r2_mini file has ONE ctx turn, so only a seeded multi-turn
    trace tells the last subscript from the first."""
    file_key, sid = _main_file_with_records()
    _seed_ctx_turn_inputs(file_key, [11, 22, 333])
    cache.response_cache.clear()
    body = app_with_fresh_data.get("/api/dashboard?range=all").json()
    entries = {s["session_id"]: s for s in body["sessions"]}
    assert sid in entries, "the seeded session is absent from the payload"
    assert entries[sid]["ctx_at_end"] == 333, (
        "ctx_at_end is not the LAST ctx turn's input (333); the jsonb "
        "projection may have become `-> 0`")
    assert entries[sid]["ctx_at_end"] != 11, "ctx_at_end reported the FIRST ctx turn's input"


def _strip_comments(src: str) -> str:
    """Drop block, then `//` comments (sparing `https://`), so a commented-out
    `window.deferred.run(...)` cannot satisfy the pin."""
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"(?<![:'\"\w])//.*$", "", src, flags=re.M)


def _traces_effect_src() -> str:
    """The Context Growth panel's traces-fetch effect, comment-stripped."""
    src = _strip_comments(_EXTRA_JSX.read_text(encoding="utf-8"))
    at = src.index("/api/context-growth/traces")
    start, end = src.rfind("React.useEffect(", 0, at), src.index("[project, range, nonce]);", at)
    assert 0 <= start < at < end, "could not locate the traces-fetch effect in the panel source"
    return src[start:end]


def test_traces_fetch_routes_setTraces_through_the_deferred_helper():
    """The traces fetch resolves through `window.deferred.run`, and `setTraces`
    runs only as loadPanel's apply, never in the commit that lands the fetch.
    The positive match is the pin; comments are stripped before it."""
    effect = _traces_effect_src()
    assert re.search(
        r"window\.deferred\.run\(\s*b\.traces\s*\|\|\s*\[\]\s*,\s*resolve\s*\)",
        effect), (
        "the traces fetch no longer defers its answer through "
        "window.deferred.run (issue #838)")
    assert re.search(r"loadPanel\(shown,[^;]*,\s*deferred\);", effect), "the deferral is not loadPanel's request, so a superseded one is not inert"
    offenders = [handler.strip() for handler in re.findall(r"\.then\(([^\n]*)\)", effect) if re.search(r"setTraces\s*\(", handler)]
    assert not offenders, f"the traces fetch calls setTraces directly instead of after window.deferred.run (issue #838): {offenders}"
