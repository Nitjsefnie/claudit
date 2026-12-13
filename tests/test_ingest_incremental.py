from __future__ import annotations

from datetime import datetime, timezone

import json
import logging
from pathlib import Path

import pytest

from test_ingest import (  # pylint: disable=unused-import
    _fresh_db_fixture as ingest_fresh_db_fixture,
    _mini_r2_env_fixture as ingest_mini_r2_env,
)
from backend import constants, db, ingest, pricing, timing, uuid_split
from tests import dims_seed

# Synthetic rates, deliberately unlike any real price (SV-TEST-DATA):
# the simulated pricing bump the reprice-gate tests apply before their
# second ingest. Mutating BOTH tables replaces the whole row whatever
# the tree's data, so the move survives the perturbed-data CI leg.
_BUMP_RATES = {"fresh": 9.0, "create_5m": 9.5, "create_1h": 9.75,
               "read": 0.9, "output": 19.0}
UTC = timezone.utc


_ROOT = Path(__file__).resolve().parent.parent
_PARSER_FIXTURES = _ROOT / "fixtures" / "parser"
# The shape stores dim FK ids; every snapshot projects the TEXT
# back through its dim so incremental and full rebuilds still compare
# on one row per logical grain.
_ROLLUPS = {
    "usage_rollup": (
        "SELECT s.session_id, p.project_id, u.hour, dm.value, dp.value, "
        "u.is_main, u.long_context, u.first_ts, u.last_ts, u.requests, "
        "u.fresh_tokens, u.output_tokens, u.cache_creation_tokens, "
        "u.cache_read_tokens, u.eph5_tokens, u.eph1h_tokens, "
        "u.thinking_tokens, u.cost_usd "
        "FROM usage_rollup u "
        "JOIN sessions s ON s.ses_id = u.ses_id "
        "JOIN projects p ON p.proj_id = u.proj_id "
        "JOIN dim_model dm ON dm.id = u.model_id "
        "JOIN dim_provider dp ON dp.id = u.provider_id "
        "ORDER BY s.session_id, u.hour, dm.value, dp.value, u.is_main, "
        "u.long_context"),
    "tool_rollup": (
        "SELECT tr.hour, p.project_id, dm.value, dtn.value, tr.n_total, "
        "tr.n_rated, tr.n_error, tr.lines_added, tr.lines_deleted "
        "FROM tool_rollup tr "
        "JOIN projects p ON p.proj_id = tr.proj_id "
        "JOIN dim_model dm ON dm.id = tr.model_id "
        "JOIN dim_tool_name dtn ON dtn.id = tr.tool_name_id "
        "ORDER BY tr.hour, p.project_id, dm.value, dtn.value"),
    "tool_error_rollup": (
        "SELECT ter.hour, p.project_id, dm.value, dtn.value, dek.value, "
        "ter.n "
        "FROM tool_error_rollup ter "
        "JOIN projects p ON p.proj_id = ter.proj_id "
        "JOIN dim_model dm ON dm.id = ter.model_id "
        "JOIN dim_tool_name dtn ON dtn.id = ter.tool_name_id "
        "JOIN dim_error_kind dek ON dek.id = ter.error_kind_id "
        "ORDER BY ter.hour, p.project_id, dm.value, dtn.value, dek.value"),
    "dispatch_rollup": (
        "SELECT dr.hour, p.project_id, dat.value, dam.value, dr.n "
        "FROM dispatch_rollup dr "
        "JOIN projects p ON p.proj_id = dr.proj_id "
        "JOIN dim_agent_type dat ON dat.id = dr.agent_type_id "
        "JOIN dim_agent_model dam ON dam.id = dr.agent_model_id "
        "ORDER BY dr.hour, p.project_id, dat.value, dam.value"),
    "dispatch_brief_rollup": (
        "SELECT br.hour, p.project_id, dat.value, br.brief_ref, br.n, "
        "br.prompt_chars "
        "FROM dispatch_brief_rollup br "
        "JOIN projects p ON p.proj_id = br.proj_id "
        "JOIN dim_agent_type dat ON dat.id = br.agent_type_id "
        "ORDER BY br.hour, p.project_id, dat.value, br.brief_ref"),
    "latency_rollup": (
        "SELECT l.bucket_s, l.bucket, p.project_id, dm.value, l.n, l.p10, "
        "l.p50, l.p90, l.out_ts, l.out_latency_s, l.out_file_id, l.out_line_num, l.out_high "
        "FROM latency_rollup l "
        "JOIN projects p ON p.proj_id = l.proj_id "
        "JOIN dim_model dm ON dm.id = l.model_id "
        "ORDER BY l.bucket_s, l.bucket, p.project_id, dm.value"),
    "response_size_rollup": (
        "SELECT s.bucket_s, s.bucket, p.project_id, dm.value, s.n, s.p50, "
        "s.p90 FROM response_size_rollup s "
        "JOIN projects p ON p.proj_id = s.proj_id "
        "JOIN dim_model dm ON dm.id = s.model_id "
        "ORDER BY s.bucket_s, s.bucket, p.project_id, dm.value"),
    "ctx_cost_rollup": (
        "SELECT cr.hour, p.project_id, dm.value, cr.ctx_bucket, cr.requests, "
        "cr.total_tokens, cr.cost_usd "
        "FROM ctx_cost_rollup cr "
        "JOIN projects p ON p.proj_id = cr.proj_id "
        "JOIN dim_model dm ON dm.id = cr.model_id "
        "ORDER BY cr.hour, p.project_id, dm.value, cr.ctx_bucket"),
    "agent_rollup": (
        "SELECT ar.hour, p.project_id, dm.value, dat.value, ar.requests, "
        "ar.output_tokens, ar.total_tokens, ar.cost_usd "
        "FROM agent_rollup ar "
        "JOIN projects p ON p.proj_id = ar.proj_id "
        "JOIN dim_model dm ON dm.id = ar.model_id "
        "JOIN dim_agent_type dat ON dat.id = ar.agent_type_id "
        "ORDER BY ar.hour, p.project_id, dm.value, dat.value"),
    "context_impact_rollup": (
        "SELECT c.*, p.project_id FROM context_impact_rollup c "
        "JOIN projects p ON p.proj_id = c.proj_id ORDER BY c.day, p.project_id, c.path_key"),
    "api_error_rollup": (
        "SELECT a.hour, p.project_id, k.value, a.n FROM api_error_rollup a JOIN projects p ON p.proj_id = a.proj_id "
        "JOIN dim_api_error_kind k ON k.id = a.api_error_kind_id ORDER BY 1, 2, 3"),
}
_MEMBER_RELATIVE = (
    "projT/sess-t/subagents/"
    "agent-amigrate-rest-0123456789abcdef.jsonl"
)
_TEAMMATE_SIDECAR = json.dumps({
    "agentType": "migrate-rest",
    "name": "migrate-rest",
    "taskKind": "in_process_teammate",
    "teamName": "session-sess-t",
}).encode()


def _single_turn(record_uuid: str, session: str, request_id: str,
                 user_uuid: str) -> bytes:
    raw = (_PARSER_FIXTURES / "single_turn.jsonl").read_bytes()
    return (raw.replace(b'"u1"', f'"{user_uuid}"'.encode())
            .replace(b'"a1"', f'"{record_uuid}"'.encode())
            .replace(b'"req-1"', f'"{request_id}"'.encode())
            .replace(b'"sess-1"', f'"{session}"'.encode()))


def _timing_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records
            if record.name == "claudit.ingest"
            and record.getMessage().startswith("TIMING ingest ")]


def _derived_snapshot() -> dict[str, list[tuple]]:
    """Return every rollup row and the canonical/agent flags, all ordered."""
    with db.viz_conn() as conn:
        snapshot = {
            table: conn.execute(db.sql_text(sql)).fetchall()
            for table, sql in _ROLLUPS.items()
        }
        snapshot["records.is_canonical"] = conn.execute(
            "SELECT f.file_key, r.line_num, r.is_canonical "
            "FROM records r JOIN files f ON f.file_id = r.file_id "
            "ORDER BY f.file_key, r.line_num"
        ).fetchall()
        snapshot["tool_uses.is_canonical"] = conn.execute(
            "SELECT f.file_key, t.line_num, t.idx, t.is_canonical "
            "FROM tool_uses t JOIN files f ON f.file_id = t.file_id "
            "ORDER BY f.file_key, t.line_num, t.idx"
        ).fetchall()
        snapshot["api_errors.is_canonical"] = conn.execute(
            "SELECT f.file_key, e.line_num, e.is_canonical "
            "FROM api_errors e JOIN files f ON f.file_id = e.file_id ORDER BY 1, 2"
        ).fetchall()
        snapshot["files.agent_type"] = conn.execute(
            "SELECT file_key, agent_type FROM files ORDER BY file_key"
        ).fetchall()
    return snapshot


def _prepare_mixed_change_mirror(mini_r2_env: Path) -> None:
    """Seed a project fold and teammate member before the initial ingest."""
    with db.viz_conn() as conn:
        conn.execute(
            "INSERT INTO project_aliases (pattern, project_id) "
            "VALUES (%s, %s)", ("raw-project-%", "projA"))
        conn.commit()

    # These clean files keep five changed files below the 20% dirty-file
    # threshold while staying entirely within fixture-backed input data.
    for index in range(20):
        session = f"support-{index:02d}"
        path = mini_r2_env / "projZ" / session / f"{session}.jsonl"
        path.parent.mkdir(parents=True)
        path.write_bytes(_single_turn(
            f"support-record-{index}", session,
            f"support-request-{index}", f"support-user-{index}"))

    member = mini_r2_env / _MEMBER_RELATIVE
    member.parent.mkdir(parents=True)
    member.write_bytes(
        (_PARSER_FIXTURES / "teammate_member.jsonl").read_bytes())
    member.with_name(member.stem + ".meta.json").write_bytes(
        _TEAMMATE_SIDECAR)


def _run_and_assert_scope(caplog: pytest.LogCaptureFixture,
                          expected_scope: str) -> dict[str, object]:
    with caplog.at_level(logging.INFO, logger="claudit.ingest"):
        result = ingest.run_ingest(trigger="manual")
    assert result["error"] is None
    assert f"scope={expected_scope}" in _timing_lines(caplog)[-1]
    return result


def _canonical_file(record_uuid: str) -> tuple[str, ...] | None:
    with db.viz_conn() as conn:
        return conn.execute(
            "SELECT f.file_key FROM records r "
            "JOIN files f ON f.file_id = r.file_id "
            f"WHERE {uuid_split.uuid_text_sql('r')} = %s AND r.is_canonical",
            (record_uuid,),
        ).fetchone()


def _apply_mixed_changes(mini_r2_env: Path, old_winner_key: str) -> None:
    old_winner_path = mini_r2_env / old_winner_key.removeprefix("claude/")
    old_winner_path.unlink()

    changed = mini_r2_env / "projA" / "sess-A" / "sess-A.jsonl"
    changed.write_bytes(
        changed.read_bytes().rstrip(b"\n") + b"\n" + _single_turn(
            "appended-record", "sess-A", "appended-request", "appended-user"))

    new_winner = mini_r2_env / "projB" / "000-first" / "000-first.jsonl"
    new_winner.parent.mkdir(parents=True)
    new_winner.write_bytes(_single_turn(
        "shared-uuid-1", "sess-C", "new-shared-request", "new-shared-user"))

    alias_file = mini_r2_env / "raw-project-new" / "sess-alias" / "sess-alias.jsonl"
    alias_file.parent.mkdir(parents=True)
    alias_file.write_bytes(_single_turn(
        "alias-record", "sess-alias", "alias-request", "alias-user"))

    lead = mini_r2_env / "projT" / "sess-t" / "sess-t.jsonl"
    lead.parent.mkdir(parents=True, exist_ok=True)
    lead.write_bytes((_PARSER_FIXTURES / "teammate_lead.jsonl").read_bytes())


def _assert_incremental_mixed_rows() -> None:
    winner = _canonical_file("shared-uuid-1")
    with db.viz_conn() as conn:
        alias_project = conn.execute(
            "SELECT project_id FROM files WHERE file_key = %s",
            ("claude/raw-project-new/sess-alias/sess-alias.jsonl",),
        ).fetchone()
        teammate_type = conn.execute(
            "SELECT agent_type FROM files WHERE file_key = %s",
            ("claude/" + _MEMBER_RELATIVE,),
        ).fetchone()
    assert winner == ("claude/projB/000-first/000-first.jsonl",)
    assert alias_project == ("projA",)
    assert teammate_type == ("implementer",)


def _force_full_and_compare(caplog: pytest.LogCaptureFixture,
                            incremental_snapshot: dict[str, list[tuple]]) -> None:
    """Clear derived state to force full mode and compare every derived row."""
    with db.viz_conn() as conn:
        conn.execute("DELETE FROM ingest_derived_state")
        conn.commit()
    caplog.clear()
    _run_and_assert_scope(caplog, "full")
    assert _derived_snapshot() == incremental_snapshot


def test_incremental_rebuild_matches_full_after_mixed_changes(
        fresh_db, mini_r2_env, monkeypatch, caplog):
    """Every affected derived row must equal the full rebuild reference."""
    monkeypatch.setattr(timing, "TIMING_ON", True)
    _prepare_mixed_change_mirror(mini_r2_env)
    _run_and_assert_scope(caplog, "full")
    old_winner = _canonical_file("shared-uuid-1")
    assert old_winner is not None

    _apply_mixed_changes(mini_r2_env, old_winner[0])
    caplog.clear()
    incremental = _run_and_assert_scope(caplog, "incremental")
    assert incremental["inserted"] == 3
    assert incremental["reparsed"] == 1
    assert incremental["deleted"] == 1
    _assert_incremental_mixed_rows()
    snapshot = _derived_snapshot()
    assert snapshot["response_size_rollup"], "the mirror carries reply text"
    _force_full_and_compare(caplog, snapshot)


@pytest.mark.parametrize(
    "changed_input", ("suppressed", "aliases", "version", "pricing"),
    ids=["suppressed-models", "project-aliases", "derived-version", "repriced-rates"],
)
def test_fingerprint_changes_force_full_rebuild(
        fresh_db, mini_r2_env, monkeypatch, caplog, changed_input):
    """Every input to the derived fingerprint invalidates incremental state."""
    monkeypatch.setattr(timing, "TIMING_ON", True)
    assert ingest.run_ingest(trigger="manual")["error"] is None
    with db.viz_conn() as conn:
        if changed_input == "suppressed":
            conn.execute(
                "INSERT INTO suppressed_models (pattern) VALUES (%s)",
                ("unmatched-model-%",),
            )
        elif changed_input == "aliases":
            conn.execute(
                "INSERT INTO project_aliases (pattern, project_id) "
                "VALUES (%s, %s)", ("unmatched-project-%", "projA"),
            )
        conn.commit()
    if changed_input == "version":
        monkeypatch.setattr(
            constants, "DERIVED_STATE_VERSION",
            constants.DERIVED_STATE_VERSION + "-test",
        )
    elif changed_input == "pricing":
        monkeypatch.setattr(pricing, "MODEL_RATES", {
            **pricing.MODEL_RATES,
            "claude-opus-4-7": _BUMP_RATES,
        })
        monkeypatch.setattr(pricing, "DATED_RATES", {
            **pricing.DATED_RATES,
            # The window covers every fixture timestamp, so the synthetic
            # vector applies on the dated path too — replacing the whole row
            # in BOTH tables is what makes the move perturbation-proof (the
            # perturbed tree appends dated entries to every row).
            "claude-opus-4-7": [(datetime(2099, 1, 1, tzinfo=UTC), _BUMP_RATES)],
        })
        monkeypatch.setattr(constants, "PRICING_VERSION",
                            str(int(constants.PRICING_VERSION) + 1))

    caplog.clear()
    with caplog.at_level(logging.INFO, logger="claudit.ingest"):
        result = ingest.run_ingest(trigger="manual")
    assert result["error"] is None
    assert "scope=full" in _timing_lines(caplog)[-1]


@pytest.mark.parametrize("change", ("incomplete", "stale"))
def test_incomplete_or_old_full_state_forces_full(
        fresh_db, mini_r2_env, monkeypatch, caplog, change):
    monkeypatch.setattr(timing, "TIMING_ON", True)
    assert ingest.run_ingest(trigger="manual")["error"] is None
    with db.viz_conn() as conn:
        if change == "incomplete":
            conn.execute(
                "UPDATE ingest_derived_state SET complete = FALSE "
                "WHERE singleton"
            )
        else:
            conn.execute(
                "UPDATE ingest_derived_state "
                "SET last_full_at = now() - interval '25 hours' "
                "WHERE singleton"
            )
        conn.commit()
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="claudit.ingest"):
        result = ingest.run_ingest(trigger="manual")
    assert result["error"] is None
    assert "scope=full" in _timing_lines(caplog)[-1]


def test_dirty_file_threshold_forces_full(fresh_db, mini_r2_env,
                                          monkeypatch, caplog):
    monkeypatch.setattr(timing, "TIMING_ON", True)
    assert ingest.run_ingest(trigger="manual")["error"] is None
    for session in ("sess-A", "sess-B"):
        path = mini_r2_env / "projA" / session / f"{session}.jsonl"
        path.write_bytes(path.read_bytes().rstrip(b"\n") + b"\n")
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="claudit.ingest"):
        result = ingest.run_ingest(trigger="manual")
    assert result["error"] is None
    assert "scope=full" in _timing_lines(caplog)[-1]


def test_dirty_latency_with_null_timestamp_forces_full(
        fresh_db, mini_r2_env, monkeypatch, caplog):
    monkeypatch.setattr(timing, "TIMING_ON", True)
    assert ingest.run_ingest(trigger="manual")["error"] is None
    file_key = "claude/projA/sess-A/sess-A.jsonl"
    with db.viz_conn() as conn:
        fid = dims_seed.file_id(conn, file_key)
        mid = dims_seed.dim_id(conn, "dim_model", "test-model")
        conn.execute(
            "INSERT INTO records (file_id, line_num, fallback, model_id, "
            "reply_latency_s) VALUES (%s, %s, %s, %s, %s)",
            (fid, 9000, "null-time-latency", mid, 5.0),
        )
        conn.commit()
    changed = mini_r2_env / "projA" / "sess-A" / "sess-A.jsonl"
    changed.write_bytes(changed.read_bytes().rstrip(b"\n") + b"\n")
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="claudit.ingest"):
        result = ingest.run_ingest(trigger="manual")
    assert result["error"] is None
    assert "scope=full" in _timing_lines(caplog)[-1]


def test_abort_after_persist_leaves_incomplete_state_for_full_recovery(
        fresh_db, mini_r2_env, monkeypatch, caplog):  # pylint: disable=too-many-locals
    monkeypatch.setattr(timing, "TIMING_ON", True)
    assert ingest.run_ingest(trigger="manual")["error"] is None
    added = mini_r2_env / "projA" / "sess-new" / "sess-new.jsonl"
    added.parent.mkdir()
    added.write_bytes(_single_turn(
        "after-abort", "sess-new", "after-abort-request", "after-abort-user"))
    real = ingest._fetch_parse_persist  # pylint: disable=protected-access

    def persist_then_abort(todo, parser_version, failed, seen_keys):
        persisted = real(todo, parser_version, failed, seen_keys)
        ingest._SHUTDOWN.set()  # pylint: disable=protected-access
        return persisted

    monkeypatch.setattr(ingest, "_fetch_parse_persist", persist_then_abort)
    try:
        aborted = ingest.run_ingest(trigger="manual")
    finally:
        ingest._SHUTDOWN.clear()  # pylint: disable=protected-access
    assert aborted["aborted"] is True
    with db.viz_conn() as conn:
        complete = conn.execute(
            "SELECT complete FROM ingest_derived_state WHERE singleton"
        ).fetchone()
    assert complete == (False,)

    monkeypatch.setattr(ingest, "_fetch_parse_persist", real)
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="claudit.ingest"):
        recovered = ingest.run_ingest(trigger="manual")
    assert recovered["error"] is None
    assert "scope=full" in _timing_lines(caplog)[-1]
    after_full = _derived_snapshot()
    assert ingest._rebuild_derived_state() >= 0  # pylint: disable=protected-access
    assert _derived_snapshot() == after_full


def test_tied_latency_outliers_are_deterministic(
        fresh_db, mini_r2_env):
    assert ingest.run_ingest(trigger="manual")["error"] is None
    with db.viz_conn() as conn:
        source = conn.execute(
            "SELECT file_key, project_id FROM files ORDER BY file_key LIMIT 1"
        ).fetchone()
        assert source is not None
        file_key, project_id = source
        with conn.cursor() as cur:
            fid = dims_seed.file_id(conn, file_key)
            mid = dims_seed.dim_id(conn, "dim_model", "tied-model")
            cur.executemany(
                "INSERT INTO records (file_id, line_num, ts, model_id, "
                "reply_latency_s) VALUES (%s, %s, %s, %s, %s)",
                [(fid, 1000 + index, "2026-01-01T12:00:00Z",
                  mid, 5.0) for index in range(100)],
            )
        conn.commit()
    ingest.rebuild_latency_rollup()
    with db.viz_conn() as conn:
        first = conn.execute(
            "SELECT l.out_ts, l.out_latency_s, l.out_file_id, l.out_line_num, l.out_high FROM latency_rollup l "
            "JOIN projects p ON p.proj_id = l.proj_id "
            "JOIN dim_model dm ON dm.id = l.model_id "
            "WHERE l.bucket_s = 3600 "
            "AND p.project_id = %s AND dm.value = 'tied-model'",
            (project_id,),
        ).fetchone()
    ingest.rebuild_latency_rollup()
    with db.viz_conn() as conn:
        second = conn.execute(
            "SELECT l.out_ts, l.out_latency_s, l.out_file_id, l.out_line_num, l.out_high FROM latency_rollup l "
            "JOIN projects p ON p.proj_id = l.proj_id "
            "JOIN dim_model dm ON dm.id = l.model_id "
            "WHERE l.bucket_s = 3600 "
            "AND p.project_id = %s AND dm.value = 'tied-model'",
            (project_id,),
        ).fetchone()
    assert first is not None and second == first
