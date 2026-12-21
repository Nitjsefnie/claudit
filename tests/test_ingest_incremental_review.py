from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from test_ingest import (  # pylint: disable=unused-import
    _fresh_db_fixture as ingest_fresh_db_fixture,
    _mini_r2_env_fixture as ingest_mini_r2_env,
)
from test_ingest_incremental import _derived_snapshot, _run_and_assert_scope
from backend import db, ingest, ingest_scope, timing
from backend.ingest_rollup_latency import _overlapping_bucket_starts
from tests import dims_seed


def _rebuild_rollups(scope: ingest_scope.Scope | None = None) -> None:
    for name in (
        "rebuild_rollup", "rebuild_tool_rollup", "rebuild_tool_error_rollup",
        "rebuild_dispatch_rollup", "rebuild_dispatch_brief_rollup",
        "rebuild_latency_rollup", "rebuild_response_size_rollup",
        "rebuild_ctx_cost_rollup", "rebuild_agent_rollup",
        "rebuild_context_impact_rollup", "rebuild_api_error_rollup",
    ):
        getattr(ingest, name)(scope)


def _rebuild_derived(scope: ingest_scope.Scope | None = None) -> dict[str, list[tuple]]:
    ingest.purge_suppressed(scope)
    ingest.recompute_canonical(scope)
    ingest.resolve_teammate_agent_types(scope)
    _rebuild_rollups(scope)
    return _derived_snapshot()


def _seed_rollups() -> None:
    """Seed files whose canonical winner and tool use span projects: `b` shares
    `a`'s hour, `c` starts where the range read for that hour ends."""
    with db.viz_conn() as conn:
        for file_key, project_id in (("a", "p"), ("b", "q"), ("c", "p"), ("z", "q")):
            dims_seed.seed_file(conn, file_key, project_id, file_key)
        conn.execute("UPDATE files SET instruction_lines = '{1}', instruction_until = '{NULL}', "
                     "instruction_paths = '{/i}', instruction_chars = '{7}'")
        model_id = dims_seed.dim_id(conn, "dim_model", "model")
        agent_tool = dims_seed.dim_id(conn, "dim_tool_name", "Agent")
        read_tool = dims_seed.dim_id(conn, "dim_tool_name", "Read")
        failed_kind = dims_seed.dim_id(conn, "dim_error_kind", "failed")
        worker_type = dims_seed.dim_id(conn, "dim_agent_type", "worker")
        lost = dims_seed.dim_id(conn, "dim_api_error_kind", "connection_lost")
        for file_key, ts in (
            ("a", "2026-01-01T13:15:00Z"),
            ("b", "2026-01-01T13:45:00Z"),
            ("c", "2026-01-01T15:00:00Z"),
            ("z", "2026-01-02T14:45:00Z"),
        ):
            fid = dims_seed.file_id(conn, file_key)
            conn.execute(
                "INSERT INTO records (file_id, line_num, fallback, ts, model_id, "
                "reply_latency_s, text_chars) VALUES "
                "(%s, 1, 'shared', %s, %s, 5, 40), "
                "(%s, 2, NULL, %s, %s, NULL, 70)",
                (fid, ts, model_id, fid, ts, model_id),
            )
            conn.execute("INSERT INTO api_errors (file_id, line_num, ts, api_error_kind_id, uuid, is_system) "
                         "VALUES (%s, 5, %s, %s, 'shared-error', FALSE)", (fid, ts, lost))
            conn.execute(
                "INSERT INTO tool_uses (file_id, line_num, idx, "
                "tool_name_id, tool_use_id, ts, model_id, is_error, "
                "error_kind_id, agent_type_id, dispatch_brief_ref, "
                "dispatch_prompt_chars) VALUES "
                "(%s, 3, 0, %s, 'shared-call', %s, %s, TRUE, "
                "%s, %s, TRUE, 50), "
                "(%s, 4, 0, %s, NULL, NULL, %s, FALSE, NULL, NULL, "
                "NULL, NULL)",
                (fid, agent_tool, ts, model_id, failed_kind, worker_type,
                 fid, read_tool, model_id),
            )
        # The copy of the shared record `b` holds has no price.
        conn.execute("INSERT INTO records_price (file_id, line_num, cost_usd) SELECT file_id, line_num, 2 "
                     "FROM records JOIN files USING (file_id) WHERE (file_key, line_num) <> ('b', 1)")
        conn.commit()
    ingest.recompute_canonical()
    _rebuild_rollups()


def _apply_shape(scope: ingest_scope.Scope, shape: str) -> set[str]:
    dirty = {"0"} if shape == "new_winner" else {"a"}
    with db.viz_conn() as conn:
        ingest_scope.capture_and_add(scope, conn, dirty)
        if shape == "delete_winner":
            conn.execute("DELETE FROM files WHERE file_key = 'a'")
        elif shape == "new_winner":
            zero_fid = dims_seed.seed_file(conn, "0", "q", "0")
            model_id = dims_seed.dim_id(conn, "dim_model", "model")
            read_tool = dims_seed.dim_id(conn, "dim_tool_name", "Read")
            conn.execute(
                "INSERT INTO records (file_id, line_num, fallback, ts, model_id, "
                "reply_latency_s, text_chars) VALUES (%s, 1, 'shared', "
                "'2026-01-03T15:00Z', %s, 9, 90)",
                (zero_fid, model_id),
            )
            conn.execute(
                "INSERT INTO records_price (file_id, line_num) "
                "VALUES (%s, 1)", (zero_fid,))
            conn.execute(
                "INSERT INTO tool_uses (file_id, line_num, idx, "
                "tool_name_id, tool_use_id, ts, model_id) VALUES "
                "(%s, 3, 0, %s, 'shared-call', '2026-01-03T15:00Z', %s)",
                (zero_fid, read_tool, model_id),
            )
        elif shape == "move_remove":
            conn.execute(
                "UPDATE files SET project_id = 'q', is_main = FALSE, "
                "agent_type = 'worker' WHERE file_key = 'a'"
            )
            conn.execute(
                "UPDATE records r SET ts = '2026-01-04T16:00Z' "
                "FROM files f WHERE r.file_id = f.file_id "
                "AND f.file_key = 'a'"
            )
            conn.execute(
                "DELETE FROM tool_uses t USING files f "
                "WHERE t.file_id = f.file_id AND f.file_key = 'a'")
        elif shape == "null_ts":
            conn.execute(
                "UPDATE records r SET ts = NULL, reply_latency_s = NULL "
                "FROM files f WHERE r.file_id = f.file_id "
                "AND f.file_key = 'a'"
            )
        else:
            conn.execute("INSERT INTO suppressed_models VALUES ('suppressed')")
            suppressed_id = dims_seed.dim_id(conn, "dim_model", "suppressed")
            conn.execute(
                "UPDATE records r SET model_id = %s "
                "FROM files f WHERE r.file_id = f.file_id "
                "AND f.file_key = 'a'", (suppressed_id,)
            )
            conn.execute(
                "UPDATE tool_uses t SET model_id = %s "
                "FROM files f WHERE t.file_id = f.file_id "
                "AND f.file_key = 'a'", (suppressed_id,)
            )
        conn.commit()
        ingest_scope.capture_and_add(scope, conn, dirty)
    return dirty


@pytest.mark.parametrize(
    "shape", ("delete_winner", "new_winner", "move_remove", "null_ts", "suppressed")
)
def test_differential_shapes(fresh_db, shape):
    """Incremental promotions and moved/deleted contributions equal full."""
    _seed_rollups()
    scope = ingest_scope.Scope(False, "test", 2000)
    _apply_shape(scope, shape)
    incremental = _rebuild_derived(scope)
    assert incremental["response_size_rollup"]
    assert incremental == _rebuild_derived()


def _seed_dispatches(conn) -> None:
    """Leads `a` and `b` send one teammate out, `b` last; `0` replays `b`'s dispatch elsewhere."""
    model = dims_seed.dim_id(conn, "dim_model", "model")
    agent = dims_seed.dim_id(conn, "dim_tool_name", "Agent")
    for key, project, hour, role in (("a", "p", 10, "early"), ("b", "p", 11, "late"),
                                     ("0", "q", 11, "late"), ("mate", "p", 12, None)):
        fid = dims_seed.seed_file(conn, key, project, project, teammate_name=None if role else "mate")
        ts = datetime(2026, 1, 1, hour, tzinfo=timezone.utc)
        conn.execute("INSERT INTO records (file_id, line_num, ts, model_id) VALUES (%s, 1, %s, %s)", (fid, ts, model))
        conn.execute("INSERT INTO records_price (file_id, line_num) VALUES (%s, 1)", (fid,))
        if role:
            conn.execute(
                "INSERT INTO tool_uses (file_id, line_num, idx, tool_name_id, tool_use_id, ts, model_id, "
                "agent_type_id, dispatch_name, is_replay) VALUES (%s, 1, 0, %s, %s, %s, %s, %s, 'mate', %s)",
                (fid, agent, role, ts, model, dims_seed.dim_id(conn, "dim_agent_type", role), key == "0"))


@pytest.mark.parametrize("dirty,change,role", (
    ("b", "DELETE FROM files WHERE file_id = %s", "early"),
    ("b", "UPDATE tool_uses SET dispatch_name = 'other' WHERE file_id = %s", "early"),
    ("b", "UPDATE files SET project_id = 'q' WHERE file_id = %s", "early"),
    ("0", "UPDATE tool_uses SET is_replay = NULL WHERE file_id = %s", "early"),
    ("mate", "UPDATE files SET agent_type = 'reparsed' WHERE file_id = %s", "late"),
), ids=("lead-deleted", "lead-reparsed", "lead-moved", "dispatch-reflagged", "teammate-reparsed"))
def test_a_teammates_role_follows_its_sessions_dispatches(fresh_db, dirty, change, role):
    """Whichever file of the session changed, a scoped run leaves the role a full one would."""
    with db.viz_conn() as conn:
        _seed_dispatches(conn)
        conn.commit()
        assert ("mate", "late") in _rebuild_derived()["files.agent_type"]
        scope = ingest_scope.Scope(False, "test", 2000)
        ingest_scope.capture_and_add(scope, conn, {dirty})
        conn.execute(change, (dims_seed.file_id(conn, dirty),))
        conn.commit()
        ingest_scope.capture_and_add(scope, conn, {dirty})
    incremental = _rebuild_derived(scope)
    assert ("mate", role) in incremental["files.agent_type"]
    assert incremental == _rebuild_derived()


def test_dirty_hour_bucket_endpoint_is_half_open():
    """A bucket at the expanded dirty interval's end is not touched."""
    hour = datetime(2026, 1, 1, 13, tzinfo=timezone.utc)
    assert _overlapping_bucket_starts(hour, 3600) == [
        hour, hour + timedelta(hours=1)]


def test_incremental_alias_phase_keeps_zero_argument_seam(
        fresh_db, mini_r2_env, monkeypatch):
    """The alias phase resolves its patch seam through ingest globals."""
    assert ingest.run_ingest(trigger="manual")["error"] is None
    scope = ingest_scope.begin_scope()
    assert not scope.full
    calls = []
    monkeypatch.setattr(ingest, "rekey_folded_projects", lambda: calls.append(1) or 0)
    try:
        ingest._rebuild_derived_state()  # pylint: disable=protected-access
    finally:
        ingest_scope.finish_scope()
    assert calls == [1]


def test_late_full_promotion_does_not_complete_incremental_rollups(
        fresh_db, mini_r2_env, monkeypatch, caplog):
    """Promotion after the first rollup cannot claim a full rebuild."""
    monkeypatch.setattr(timing, "TIMING_ON", True)
    assert ingest.run_ingest(trigger="manual")["error"] is None
    path = mini_r2_env / "projA" / "sess-A" / "sess-A.jsonl"
    path.write_bytes(path.read_bytes() + b"\n")
    original = ingest.rebuild_rollup
    with db.viz_conn() as conn:
        previous_full_at = conn.execute(
            "SELECT last_full_at FROM ingest_derived_state WHERE singleton"
        ).fetchone()
    assert previous_full_at is not None

    def promote_after_rollups_start():
        rows = original()
        scope = ingest_scope.current_scope()
        assert scope is not None and not scope.full
        scope.promote_full("late test promotion")
        return rows

    monkeypatch.setattr(ingest, "rebuild_rollup", promote_after_rollups_start)
    result = ingest.run_ingest(trigger="manual")
    assert result["error"] is None
    assert result["reparsed"] == 1
    with db.viz_conn() as conn:
        state = conn.execute(
            "SELECT complete, last_full_at FROM ingest_derived_state "
            "WHERE singleton"
        ).fetchone()
    assert state is not None and state[0] is False
    assert state[1] == previous_full_at[0]

    monkeypatch.setattr(ingest, "rebuild_rollup", original)
    caplog.clear()
    _run_and_assert_scope(caplog, "full")


def test_reserved_project_reseed_never_attempts_an_insert_when_present(
        fresh_db):
    """The latency rebuild's reserved-projects re-seed (proj_id 0, R8's
    all-projects row) must do NOTHING when the row already stands — the
    usual case. A BEFORE INSERT probe counts ATTEMPTS (it fires before
    ON CONFLICT DO NOTHING can resolve the conflict), so the unguarded
    INSERT ... VALUES form reddens here with 1 attempt."""
    with db.viz_conn() as conn:
        conn.execute("CREATE TABLE _reseed_probe (n int NOT NULL)")
        conn.execute(
            "CREATE FUNCTION _count_reseed() RETURNS trigger AS $fn$ "
            "BEGIN INSERT INTO _reseed_probe VALUES (1); RETURN NEW; END; "
            "$fn$ LANGUAGE plpgsql")
        conn.execute(
            "CREATE TRIGGER _reseed_attempts BEFORE INSERT ON projects "
            "FOR EACH ROW EXECUTE FUNCTION _count_reseed()")
        conn.commit()
    ingest.rebuild_latency_rollup()
    with db.viz_conn() as conn:
        attempts = conn.execute(
            "SELECT COUNT(*) FROM _reseed_probe").fetchone()
    assert attempts is not None and attempts[0] == 0, (
        "the re-seed attempted an insert although proj_id 0 exists")


def test_reserved_project_reseed_restores_the_row_when_missing(fresh_db):
    """End state the guard must not change: a wholesale projects wipe
    takes the reserved row, and the next latency rebuild puts it back."""
    with db.viz_conn() as conn:
        conn.execute("DELETE FROM projects WHERE proj_id = 0")
        count = conn.execute(
            "SELECT COUNT(*) FROM projects WHERE proj_id = 0"
        ).fetchone()
        assert count is not None and count[0] == 0
        conn.commit()
    ingest.rebuild_latency_rollup()
    with db.viz_conn() as conn:
        row = conn.execute(
            "SELECT project_id FROM projects WHERE proj_id = 0"
        ).fetchone()
    assert row == ("",), row
