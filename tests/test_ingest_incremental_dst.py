from __future__ import annotations

from contextlib import contextmanager

import pytest

from test_ingest import _fresh_db_fixture as ingest_fresh_db_fixture  # pylint: disable=unused-import
from test_ingest_incremental import _derived_snapshot
from test_ingest_incremental_review import _rebuild_rollups, _seed_rollups
from backend import db, ingest_scope
from tests import dims_seed


_DST_CASES = (
    ("Asia/Kolkata", ("2026-01-01T13:15Z", "2026-01-01T12:45Z")),
    ("America/New_York", ("2026-11-01T05:15Z", "2026-11-01T06:15Z")),
    ("Europe/Prague", ("2026-10-25T00:15Z", "2026-10-25T01:15Z")),
    ("Australia/Lord_Howe", ("2026-04-04T14:45Z", "2026-04-04T15:15Z")),
    ("Australia/Lord_Howe", ("2026-10-03T15:45Z", "2026-10-03T16:15Z")),
    ("Pacific/Chatham", ("2026-04-04T13:15Z", "2026-04-04T14:15Z")),
    ("Atlantic/Azores", ("2026-10-25T00:15Z", "2026-10-25T00:45Z")),
)


def _use_setting(monkeypatch: pytest.MonkeyPatch, name: str, value: str) -> None:
    original = db.viz_conn

    @contextmanager
    def configured():
        with original() as conn:
            conn.execute("SELECT set_config(%s, %s, true)", (name, value))
            yield conn

    monkeypatch.setattr(db, "viz_conn", configured)


def _assert_rollups_match_full(scope: ingest_scope.Scope) -> None:
    _rebuild_rollups(scope)
    incremental = _derived_snapshot()
    _rebuild_rollups()
    assert incremental == _derived_snapshot(), scope.dirty_hours


def _change_records_and_compare(times: tuple[str, str]) -> None:
    with db.viz_conn() as conn:
        for line_num, timestamp in enumerate(times, 1):
            conn.execute(
                "UPDATE records r SET ts = %s, reply_latency_s = 5 "
                "FROM files f WHERE r.file_id = f.file_id "
                "AND f.file_key = 'a' AND r.line_num = %s",
                (timestamp, line_num),
            )
        conn.execute("UPDATE tool_uses t SET ts = %s FROM files f WHERE t.file_id = f.file_id "
                     "AND f.file_key = 'a' AND t.ts IS NOT NULL", (times[0],))
        conn.execute("UPDATE api_errors e SET ts = %s FROM files f WHERE f.file_id = e.file_id AND f.file_key = 'a'", (times[1],))
        conn.commit()
    _rebuild_rollups()

    scope = ingest_scope.Scope(False, "test", 2000)
    with db.viz_conn() as conn:
        ingest_scope.capture_and_add(scope, conn, {"a"})
        conn.execute(
            "UPDATE records r SET reply_latency_s = 17, output_tokens = 19 "
            "FROM files f WHERE r.file_id = f.file_id "
            "AND f.file_key = 'a'"
        )
        conn.commit()
    _assert_rollups_match_full(scope)


@pytest.mark.parametrize("zone,times", _DST_CASES)
def test_dst_differential(fresh_db, monkeypatch, zone, times):
    """Incremental rollups equal full rebuilds on both sides of DST shifts."""
    _use_setting(monkeypatch, "TimeZone", zone)
    _seed_rollups()
    _change_records_and_compare(times)


def test_lord_howe_fallback_tool_rollup_differential(fresh_db, monkeypatch):
    """Overlapping Lord Howe ranges do not multiply tool rollup source rows."""
    _use_setting(monkeypatch, "TimeZone", "Australia/Lord_Howe")
    _seed_rollups()
    with db.viz_conn() as conn:
        conn.execute(
            "UPDATE tool_uses t SET ts = '2026-04-04T14:45Z' "
            "FROM files f WHERE t.file_id = f.file_id "
            "AND f.file_key = 'a' AND t.line_num = 3"
        )
        agent_tool = dims_seed.dim_id(conn, "dim_tool_name", "Agent")
        model_id = dims_seed.dim_id(conn, "dim_model", "model")
        a_fid = dims_seed.file_id(conn, "a")
        conn.execute(
            "INSERT INTO tool_uses (file_id, line_num, idx, tool_name_id, "
            "tool_use_id, ts, model_id) VALUES "
            "(%s, 5, 0, %s, 'lord-howe-second-call', "
            "'2026-04-04T15:15Z', %s)",
            (a_fid, agent_tool, model_id),
        )
        conn.commit()
    _rebuild_rollups()

    scope = ingest_scope.Scope(False, "test", 2000)
    with db.viz_conn() as conn:
        ingest_scope.capture_and_add(scope, conn, {"a"})
        changed = dims_seed.dim_id(conn, "dim_model", "changed-model")
        conn.execute(
            "UPDATE tool_uses t SET model_id = %s "
            "FROM files f WHERE t.file_id = f.file_id "
            "AND f.file_key = 'a' AND t.line_num IN (3, 5)",
            (changed,),
        )
        conn.commit()
    _assert_rollups_match_full(scope)
