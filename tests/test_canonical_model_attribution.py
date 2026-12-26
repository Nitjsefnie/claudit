"""A replayed copy loses to its original, whatever the key order.
A forked Codex rollout replays its parent's leading history under a declared
model, so both copies may be attributed. Replay rank must precede attribution
and file_key: the fork's subagents key sorts before its parent's wire.jsonl,
but must not win.
Rows before the fork's own history are marked is_replay. An original
wins the same uuid, retaining the parent's model at that request, so
replayed history counts once as part of the main session.
With no parent, the fork's only copy remains canonical under the model it was
parsed with, never an unknown placeholder. With the parent present,
the losing copy adopts the original's model, because a declaration after a
replayed request does not describe it.
The winner rule (SV-CANONICAL-FLAG) orders original before replay,
attributed before unattributed, then file_key and line_num. Parsers refuse
model-less files, so unattributed rank members occur only as stored
historical rows, covered by the lockstep shapes in test_ingest."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from backend import db, ingest, uuid_split
from backend.ingest_scope import Scope
from tests import dims_seed, scratch_db
from tests.test_parse_codex import (
    ADVANCING_FORK, ADVANCING_SECOND_FORK, OWN_SEARCHES, PENDING_SECOND_FORK, RESTART, RESTARTED_FORK, SECOND_FORK, THREAD, UNDATED_SEARCHES, USER_FORK,
    fork_search_rollout, undated)

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "codex"
FORK_FIXTURE = FIX / "rollout_fork_model_switch.jsonl"
DIFFERENT_MODEL_FORK_FIXTURE = FIX / "rollout_fork_different_model.jsonl"

# The parent's thread, which names the requests a fork repeats
# (parse_codex._codex_record_uuid), and so its session.
S = f"{THREAD}1"
REPLAY_UUIDS = (f"{S}:100500", f"{S}:110920")


def _token_count(ts, cumulative, last):
    """One token_count event. (input, cached, output, reasoning) order."""
    return {
        "timestamp": ts, "type": "event_msg",
        "payload": {
            "type": "token_count",
            "info": {
                "total_token_usage": {
                    "input_tokens": cumulative[0],
                    "cached_input_tokens": cumulative[1],
                    "cache_write_input_tokens": 0,
                    "output_tokens": cumulative[2],
                    "reasoning_output_tokens": cumulative[3],
                    "total_tokens": cumulative[0] + cumulative[2],
                },
                "last_token_usage": {
                    "input_tokens": last[0],
                    "cached_input_tokens": last[1],
                    "cache_write_input_tokens": 0,
                    "output_tokens": last[2],
                    "reasoning_output_tokens": last[3],
                    "total_tokens": last[0] + last[2],
                },
            },
        },
    }


def _parent_rollout() -> bytes:
    """The parent the fork's replayed prefix replays: two requests on
    gpt-5.6-sol, at exactly the cumulative totals the fork fixtures'
    leading token_count events reproduce."""
    lines = [
        {"timestamp": "2026-06-14T11:00:01.000Z", "type": "session_meta",
         "payload": {"session_id": S, "id": S,
                     "cwd": "/workspace/toy-project",
                     "originator": "codex-tui", "cli_version": "1.0.0"}},
        {"timestamp": "2026-06-14T11:00:02.000Z", "type": "turn_context",
         "payload": {"model": "gpt-5.6-sol"}},
        _token_count("2026-06-14T11:00:03.000Z",
                     (100000, 98000, 500, 300), (100000, 98000, 500, 300)),
        _token_count("2026-06-14T11:00:04.000Z",
                     (109800, 107604, 1120, 520), (9800, 9604, 620, 220)),
    ]
    return ("".join(json.dumps(lne, separators=(",", ":")) + "\n" for lne in lines)).encode()


def _searching_parent_rollout() -> bytes:
    """The web-search fork's parent: a search and a repeated snapshot after request 2."""
    lines = (FIX / "rollout_web_search_fork.jsonl").read_bytes().splitlines(keepends=True)
    return _parent_rollout() + lines[5] + lines[9]


def _advancing_parent_rollout() -> bytes:
    """That parent when its next request takes the search, at the total of the second fork's own."""
    lines = (FIX / "rollout_web_search_fork.jsonl").read_bytes().splitlines(keepends=True)
    request = _token_count("2026-06-14T11:00:06.000Z", (211800, 206000, 1740, 700), (102000, 98396, 620, 180))
    return _parent_rollout() + lines[5] + json.dumps(request, separators=(",", ":")).encode() + b"\n"


def _switching_parent_rollout() -> bytes:
    """The parent of the different-model fork fixture, switching models
    mid-history: request 1 runs on gpt-5.6-sol, request 2 on
    gpt-5.6-terra. The fork (cut after the switch) declares terra — the
    model at the fork point — so its replayed copy of request 1 is wrong
    at parse time, and only the parent's copy knows sol."""
    lines = [
        {"timestamp": "2026-06-14T11:00:01.000Z", "type": "session_meta",
         "payload": {"session_id": S, "id": S,
                     "cwd": "/workspace/toy-project",
                     "originator": "codex-tui", "cli_version": "1.0.0"}},
        {"timestamp": "2026-06-14T11:00:02.000Z", "type": "turn_context",
         "payload": {"model": "gpt-5.6-sol"}},
        _token_count("2026-06-14T11:00:03.000Z",
                     (100000, 98000, 500, 300), (100000, 98000, 500, 300)),
        {"timestamp": "2026-06-14T11:00:04.000Z", "type": "turn_context",
         "payload": {"model": "gpt-5.6-terra"}},
        _token_count("2026-06-14T11:00:05.000Z",
                     (109800, 107604, 1120, 520), (9800, 9604, 620, 220)),
    ]
    return ("".join(json.dumps(lne, separators=(",", ":")) + "\n" for lne in lines)).encode()


@pytest.fixture(name="fresh_db")
def _fresh_db_fixture(monkeypatch):
    yield from scratch_db.scratch_viz_database(monkeypatch, "canon_attr")


def _mirror(monkeypatch, tmp_path, fixture: Path, parent_bytes: bytes | None):
    """A lane mirror holding `fixture` as the fork and, when given, the
    parent rollout beside it. Yields the mirror root."""
    root = tmp_path / "mirror"
    fork_dir = root / "mini/sessions/toyproj/sessA/subagents/forkthread"
    fork_dir.mkdir(parents=True)
    shutil.copyfile(fixture, fork_dir / "wire.jsonl")
    if parent_bytes is not None:
        parent = root / "mini/sessions/toyproj/sessA/wire.jsonl"
        parent.write_bytes(parent_bytes)
    monkeypatch.setenv("CLAUDIT_R2_ENDPOINT", root.as_uri() + "/")
    monkeypatch.setenv("CLAUDIT_R2_BUCKET", "mini")
    return root


@pytest.fixture(name="fork_mirror")
def _fork_mirror_fixture(monkeypatch, tmp_path):
    return _mirror(monkeypatch, tmp_path, FORK_FIXTURE, None)


def _replay_rows():
    """Both copies of every replayed uuid, ordered by file_key."""
    with db.viz_conn() as c:
        uuid_text = uuid_split.uuid_text_sql("r")
        return c.execute(
            f"""
            SELECT {uuid_text} AS uuid, f.file_key, dm.value, r.is_canonical
              FROM records r
              JOIN files f ON f.file_id = r.file_id
              JOIN dim_model dm ON dm.id = r.model_id
             WHERE {uuid_text} = ANY(%s)
             ORDER BY {uuid_text}, f.file_key
            """, (list(REPLAY_UUIDS),),
        ).fetchall()


@pytest.mark.parametrize("parent_bytes,models", [
    (_parent_rollout(), ("gpt-5.6-sol", "gpt-5.6-sol")),
    (_switching_parent_rollout(), ("gpt-5.6-sol", "gpt-5.6-terra")),
], ids=["uniform-parent-model", "switching-parent-model"])
def test_a_replayed_copy_takes_the_model_the_parent_had_in_force(fresh_db, monkeypatch, tmp_path, parent_bytes, models):
    _mirror(monkeypatch, tmp_path, DIFFERENT_MODEL_FORK_FIXTURE, parent_bytes)
    assert ingest.run_ingest(trigger="manual")["error"] is None
    rows = _replay_rows()
    assert len(rows) == 4, rows
    by_file = {(u, fk.split("toyproj/")[1]): (m, canon) for u, fk, m, canon in rows}
    for uuid, parent_model in zip(REPLAY_UUIDS, models):
        fork_model, fork_canon = by_file[
            (uuid, "sessA/subagents/forkthread/wire.jsonl")]
        stored, parent_canon = by_file[(uuid, "sessA/wire.jsonl")]
        assert stored == parent_model
        assert fork_model == parent_model, (
            f"the fork's copy of {uuid} must adopt the parent's model")
        assert parent_canon is True, f"the original of {uuid} must win"
        assert fork_canon is False, f"the replay of {uuid} must lose"
    with db.viz_conn() as c:  # the fork's own request stays canonical, under the model it ran
        own = c.execute("SELECT dm.value, r.is_canonical, f.is_main FROM records r JOIN files f ON f.file_id = r.file_id "
                        "JOIN dim_model dm ON dm.id = r.model_id WHERE r.is_replay IS FALSE").fetchall()
    assert own == [("gpt-5.6-terra", True, False)]


_P1, _OWN = {"1:110920": None, "1:110920:exec-p1": 1}, OWN_SEARCHES | {"5:215540": None}
_ADVANCED, _SECOND = {"1:110920": None, "1:213540": 1}, OWN_SEARCHES | {"7:213540": None}
_ALL_ADVANCED = _ADVANCED | {"5:213540": 1, "7:215540": None}


@pytest.mark.parametrize("parent,forks,expected", [
    (_searching_parent_rollout(), [fork_search_rollout()], _P1 | _OWN),
    (None, [fork_search_rollout()], {"1:110920": 1} | _OWN),
    (_searching_parent_rollout(), [fork_search_rollout((9, 11))], _P1 | {"5:215540": 2}),
    (_searching_parent_rollout(), [fork_search_rollout((3, 4, 9, 11))], _P1 | {"5:215540": 2}),
    (_searching_parent_rollout(), [USER_FORK], _P1 | _SECOND),
    (None, [SECOND_FORK], {"1:110920": 1} | _SECOND),
    (_searching_parent_rollout(), [SECOND_FORK, fork_search_rollout()], _P1 | _OWN | _SECOND),
    (_advancing_parent_rollout(), [SECOND_FORK], _ADVANCED | _SECOND),
    (_advancing_parent_rollout(), [SECOND_FORK, fork_search_rollout()], _ADVANCED | _OWN | _SECOND),
    (None, [fork_search_rollout(), SECOND_FORK], {"1:110920": 1} | _OWN | _SECOND),
    (_advancing_parent_rollout(), [ADVANCING_SECOND_FORK], _ALL_ADVANCED),
    (_advancing_parent_rollout(), [ADVANCING_SECOND_FORK, ADVANCING_FORK], _ALL_ADVANCED),
    (_searching_parent_rollout(), [undated(SECOND_FORK), undated(fork_search_rollout())],
     _P1 | UNDATED_SEARCHES | {"1:215540": None, "7:213540": None}),
    (_searching_parent_rollout(), [undated(PENDING_SECOND_FORK), undated(ADVANCING_FORK)], _P1 | {"1:213540": 1, "7:213540": None}),
    (_parent_rollout() + RESTART, [RESTARTED_FORK], {"1:110920": None, "1:7070": None, "5:8080": None}),
], ids=["repeated-snapshot", "fork-alone", "advancing-snapshot", "no-request-replayed",
        "own-session-middle-fork-missing", "fork-of-the-fork-alone", "both-forks",
        "advancing-parent-middle-fork-missing", "advancing-parent-both-forks", "parent-missing",
        "all-advancing-middle-fork-missing", "all-advancing", "undated-middle-fork", "undated-middle-forks-pending-search", "restarted-parent"])
def test_each_search_of_a_parent_and_its_forks_is_canonical_once(fresh_db, monkeypatch, tmp_path, parent, forks, expected):
    fork = tmp_path / "fork.jsonl"
    fork.write_bytes(forks[0])
    root = _mirror(monkeypatch, tmp_path, fork, parent)
    for middle in forks[1:]:
        (root / "mini/sessions/toyproj/sessA/subagents/middle").mkdir()
        (root / "mini/sessions/toyproj/sessA/subagents/middle/wire.jsonl").write_bytes(middle)
    assert ingest.run_ingest(trigger="manual")["error"] is None
    with db.viz_conn() as c:
        rows = c.execute(f"SELECT {uuid_split.uuid_text_sql('r')}, r.web_search_requests "
                         "FROM records r WHERE r.is_canonical").fetchall()
    assert sorted(rows) == sorted((THREAD + key, searches) for key, searches in ({"1:100500": None} | expected).items())


def test_a_parent_arriving_later_adopts_into_the_stored_fork(fresh_db, monkeypatch, tmp_path):
    """The adoption is an ingest pass, so it also fires when the parent
    ARRIVES after the fork was stored: the fork's first ingest keeps the
     fallback (its own first declaration), the second — the parent's
    uuids joining the scope — adopts the parent's models into the fork's
    stored rows."""
    root = _mirror(monkeypatch, tmp_path, DIFFERENT_MODEL_FORK_FIXTURE, None)
    assert ingest.run_ingest(trigger="manual")["error"] is None
    rows = {(u, fk.split("toyproj/")[1]): m for u, fk, m, _ in _replay_rows()}
    assert rows == {(u, "sessA/subagents/forkthread/wire.jsonl"): "gpt-5.6-terra" for u in REPLAY_UUIDS}

    (root / "mini/sessions/toyproj/sessA/wire.jsonl").write_bytes(_switching_parent_rollout())
    assert ingest.run_ingest(trigger="manual")["error"] is None
    rows = {(u, fk.split("toyproj/")[1]): m for u, fk, m, _ in _replay_rows()}
    assert rows[(REPLAY_UUIDS[0], "sessA/subagents/forkthread/wire.jsonl")] == "gpt-5.6-sol"
    assert rows[(REPLAY_UUIDS[1], "sessA/subagents/forkthread/wire.jsonl")] == "gpt-5.6-terra"


def test_a_promoted_replay_keeps_the_adopted_models(fresh_db, monkeypatch, tmp_path):
    """When the parent rollout later leaves the mirror, the canonical
    pass promotes the fork's replayed copies — which keep the models
    they adopted while the parent was present, so the promotion surfaces
    the parent's model in force, not the fork's first declaration."""
    root = _mirror(monkeypatch, tmp_path, DIFFERENT_MODEL_FORK_FIXTURE, _switching_parent_rollout())
    assert ingest.run_ingest(trigger="manual")["error"] is None

    (root / "mini/sessions/toyproj/sessA/wire.jsonl").unlink()
    assert ingest.run_ingest(trigger="manual")["error"] is None

    rows = {(u, fk.split("toyproj/")[1]): (m, canon) for u, fk, m, canon in _replay_rows()}
    assert len(rows) == 2, rows
    for uuid, model in zip(REPLAY_UUIDS, ("gpt-5.6-sol", "gpt-5.6-terra")):
        fork_model, fork_canon = rows[
            (uuid, "sessA/subagents/forkthread/wire.jsonl")]
        assert (fork_model, fork_canon) == (model, True), uuid


def test_adoption_extends_files_models(fresh_db, monkeypatch, tmp_path):
    """files.models lists every model that answered in the file; the fork
    journals its parent's requests, so once the originals are present the
    fork's list carries the parent's models too."""
    _mirror(monkeypatch, tmp_path, DIFFERENT_MODEL_FORK_FIXTURE, _switching_parent_rollout())
    assert ingest.run_ingest(trigger="manual")["error"] is None

    with db.viz_conn() as c:
        models = dict(c.execute(
            "SELECT file_key, models FROM files").fetchall())
    fork = next(v for k, v in models.items() if "forkthread" in k)
    parent = next(v for k, v in models.items() if k.endswith("sessA/wire.jsonl"))
    assert fork == ["gpt-5.6-sol", "gpt-5.6-terra"]
    assert parent == ["gpt-5.6-sol", "gpt-5.6-terra"]


def test_a_fork_alone_attributes_its_replay_to_the_first_declared_model(fresh_db, fork_mirror):
    """With the parent file absent, the fork's replayed prefix has no
    competitor: it takes the file's first declared model and
    stays canonical — no `unknown` placeholder is stored."""
    assert ingest.run_ingest(trigger="manual")["error"] is None

    rows = _replay_rows()
    assert len(rows) == 2, rows
    assert all(model == "gpt-5.6-sol" and canon is True for _, _, model, canon in rows)


def test_the_replay_rank_applies_to_tool_uses_too(fresh_db):
    """The winner rule ranks a replayed copy below an original in the
    tool_uses partition as well: a replayed fork call (same call_id as
    the parent's) loses to the parent's copy whatever the key order."""
    with db.viz_conn() as c:
        dims_seed.seed_file(c, "main")
        dims_seed.seed_file(c, "zzz-subagent", is_main=False)
        # The parent's original call and the fork's replay, the fork's
        # key FIRST — the order the old file_key rule would have picked.
        for fk, replay in (("zzz-subagent", True), ("main", False)):
            fid = dims_seed.file_id(c, fk)
            tid = dims_seed.dim_id(c, "dim_tool_name", "exec")
            mid = dims_seed.dim_id(c, "dim_model", "gpt-5.6-sol")
            c.execute(
                "INSERT INTO tool_uses (file_id, line_num, idx, ts, "
                "tool_name_id, model_id, tool_use_id, is_replay) "
                "VALUES (%s, 1, 0, now(), %s, %s, "
                "'call-replay-1', %s)", (fid, tid, mid, replay))
        c.commit()

    ingest.recompute_canonical()

    with db.viz_conn() as c:
        rows = dict(c.execute(
            "SELECT f.file_key, t.is_canonical FROM tool_uses t "
            "JOIN files f ON f.file_id = t.file_id "
            "WHERE t.tool_use_id = 'call-replay-1'").fetchall())
    assert rows == {"main": True, "zzz-subagent": False}


def test_a_replayed_tool_call_adopts_the_originals_model(fresh_db):
    """The adoption is keyed on tool_use_id too: a replayed
    fork call stored with the fork's first declaration takes the
    original's model, like its record does."""
    with db.viz_conn() as c:
        dims_seed.seed_file(c, "main")
        dims_seed.seed_file(c, "zzz-subagent", is_main=False)
        # The parent's original call and the fork's replay under the
        # fork's first declared model — the shape the pass corrects.
        for fk, replay, model in (("zzz-subagent", True, "gpt-5.6-terra"),
                                  ("main", False, "gpt-5.6-sol")):
            fid = dims_seed.file_id(c, fk)
            tid = dims_seed.dim_id(c, "dim_tool_name", "exec")
            mid = dims_seed.dim_id(c, "dim_model", model)
            c.execute(
                "INSERT INTO tool_uses (file_id, line_num, idx, ts, "
                "tool_name_id, model_id, tool_use_id, is_replay) "
                "VALUES (%s, 1, 0, now(), %s, %s, "
                "'call-replay-1', %s)", (fid, tid, mid, replay))
        c.commit()

    ingest.recompute_canonical()

    with db.viz_conn() as c:
        rows = dict(c.execute(
            "SELECT f.file_key, dm.value FROM tool_uses t "
            "JOIN files f ON f.file_id = t.file_id "
            "LEFT JOIN dim_model dm ON dm.id = t.model_id "
            "WHERE t.tool_use_id = 'call-replay-1'").fetchall())
    assert rows == {"main": "gpt-5.6-sol", "zzz-subagent": "gpt-5.6-sol"}


def test_a_null_original_model_is_never_adopted(fresh_db):
    """A winner model of NULL is not a model in force — the replayed copy
    keeps its own attribution instead of losing it (the adoption's
    `model IS NOT NULL` limb; records.model is NOT NULL, so the limb is
    reachable on tool_uses only)."""
    with db.viz_conn() as c:
        for fk, is_main in (("main", True), ("zzz-subagent", False)):
            dims_seed.seed_file(c, fk, is_main=is_main)
        tid = dims_seed.dim_id(c, "dim_tool_name", "exec")
        main_fid = dims_seed.file_id(c, "main")
        fork_fid = dims_seed.file_id(c, "zzz-subagent")
        terra = dims_seed.dim_id(c, "dim_model", "gpt-5.6-terra")
        c.execute(
            "INSERT INTO tool_uses (file_id, line_num, idx, ts, tool_name_id, "
            "model_id, tool_use_id, is_replay) VALUES "
            "(%s, 1, 0, now(), %s, NULL, 'call-replay-1', NULL), "
            "(%s, 3, 0, now(), %s, %s, 'call-replay-1', TRUE)",
            (main_fid, tid, fork_fid, tid, terra))
        c.commit()

    ingest.recompute_canonical()

    with db.viz_conn() as c:
        rows = dict(c.execute(
            "SELECT f.file_key, dm.value FROM tool_uses t "
            "JOIN files f ON f.file_id = t.file_id "
            "LEFT JOIN dim_model dm ON dm.id = t.model_id "
            "WHERE t.tool_use_id = 'call-replay-1'").fetchall())
    assert rows == {"main": None, "zzz-subagent": "gpt-5.6-terra"}


def _claude_copy(model: str | None, output_tokens: int) -> str:
    """One Claude assistant line: model omitted entirely when None, which
    the refusal rejects at parse_file."""
    message = {"role": "assistant",
               "usage": {"input_tokens": 100,
                         "cache_creation_input_tokens": 0,
                         "cache_read_input_tokens": 0,
                         "output_tokens": output_tokens}}
    if model is not None:
        message["model"] = model
    return json.dumps(
        {"type": "assistant", "timestamp": "2026-05-07T10:00:00Z",
         "uuid": "u-shared", "requestId": "req-1", "sessionId": "sessU",
         "message": message}, separators=(",", ":")) + "\n"


def test_a_claude_modelless_copy_is_refused(fresh_db, monkeypatch, tmp_path):
    """A model-less Claude file is refused at parse and stores no rows.
    An attributed copy of the same uuid in the same run stores and stays canonical."""
    root = tmp_path / "mirror"
    for proj, model, out in (
            ("aaa-proj", None, 200),                    # -> refused
            ("zzz-proj", "claude-sonnet-4-5", 300)):
        d = root / "mini" / proj / "sessU"
        d.mkdir(parents=True)
        (d / "sessU.jsonl").write_text(_claude_copy(model, out))
    monkeypatch.setenv("CLAUDIT_R2_ENDPOINT", root.as_uri() + "/")
    monkeypatch.setenv("CLAUDIT_R2_BUCKET", "mini")

    result = ingest.run_ingest(trigger="manual")
    assert result["failed"] == 1
    assert result["error"] == "1 object failed after retries"

    with db.viz_conn() as c:
        rows = c.execute(
            f"""
            SELECT f.file_key, dm.value, r.is_canonical
              FROM records r
              JOIN files f ON f.file_id = r.file_id
              JOIN dim_model dm ON dm.id = r.model_id
             WHERE {uuid_split.uuid_text_sql('r')} = 'u-shared'
             ORDER BY f.file_key
            """,
        ).fetchall()
        stored_row = c.execute("SELECT COUNT(*) FROM files").fetchone()
        assert stored_row is not None
        stored = stored_row[0]
    assert rows == [("mini/zzz-proj/sessU/sessU.jsonl", "claude-sonnet-4-5", True)]
    assert stored == 1


def _seed_two_identities() -> None:
    """Two original/replay pairs on different uuids, canonical flags as a
    real ingest leaves them: the originals win, the replays lose."""
    with db.viz_conn() as c:
        for fk, is_main in (("main1", True), ("fork1", False),
                            ("main2", True), ("fork2", False)):
            dims_seed.seed_file(c, fk, is_main=is_main)
        sol = dims_seed.dim_id(c, "dim_model", "gpt-5.6-sol")
        terra = dims_seed.dim_id(c, "dim_model", "gpt-5.6-terra")
        c.execute(
            "INSERT INTO records (file_id, line_num, fallback, model_id, "
            "is_replay, is_canonical) VALUES "
            "(%s, 1, 'u1', %s, NULL, TRUE), "
            "(%s, 3, 'u1', %s, TRUE, FALSE), "
            "(%s, 1, 'u2', %s, NULL, TRUE), "
            "(%s, 3, 'u2', %s, TRUE, FALSE)",
            (dims_seed.file_id(c, "main1"), sol,
             dims_seed.file_id(c, "fork1"), terra,
             dims_seed.file_id(c, "main2"), sol,
             dims_seed.file_id(c, "fork2"), terra))
        c.commit()


def test_an_incremental_scope_adopts_only_its_own_uuids(fresh_db):
    """The adoption's incremental limb: a scoped run adopts
    only the uuids the run touched — the out-of-scope replayed copy keeps
    the fallback until a run touches its identity."""
    _seed_two_identities()
    scope = Scope(False, "test", 2000)
    scope.affected_uuids = {"u1"}

    ingest.recompute_canonical(scope)

    with db.viz_conn() as c:
        rows = dict(c.execute(
            f"SELECT f.file_key, dm.value FROM records r "
            f"JOIN files f ON f.file_id = r.file_id "
            f"JOIN dim_model dm ON dm.id = r.model_id "
            f"WHERE {uuid_split.uuid_text_sql('r')} IN ('u1', 'u2') "
            f"AND r.is_replay IS TRUE").fetchall())
    assert rows == {"fork1": "gpt-5.6-sol", "fork2": "gpt-5.6-terra"}

    # The full pass picks up what the scoped run left.
    ingest.recompute_canonical()
    with db.viz_conn() as c:
        rows = dict(c.execute(
            f"SELECT f.file_key, dm.value FROM records r "
            f"JOIN files f ON f.file_id = r.file_id "
            f"JOIN dim_model dm ON dm.id = r.model_id "
            f"WHERE {uuid_split.uuid_text_sql('r')} IN ('u1', 'u2') "
            f"AND r.is_replay IS TRUE").fetchall())
    assert rows == {"fork1": "gpt-5.6-sol", "fork2": "gpt-5.6-sol"}


def test_two_replays_without_an_original_keep_their_declarations(fresh_db):
    """Every copy of the uuid is a replay (the parent was never ingested):
    no original means no model in force to adopt, so the loser keeps its
    own first declaration instead of adopting the winner-replay's."""
    with db.viz_conn() as c:
        for fk, is_main in (("aaa-fork", True), ("zzz-fork", False)):
            dims_seed.seed_file(c, fk, is_main=is_main)
        # Both copies replayed; the winner rule made the aaa copy canonical.
        sol = dims_seed.dim_id(c, "dim_model", "gpt-5.6-sol")
        terra = dims_seed.dim_id(c, "dim_model", "gpt-5.6-terra")
        c.execute(
            "INSERT INTO records (file_id, line_num, fallback, model_id, "
            "is_replay, is_canonical) VALUES "
            "(%s, 3, 'u3', %s, TRUE, TRUE), "
            "(%s, 3, 'u3', %s, TRUE, FALSE)",
            (dims_seed.file_id(c, "aaa-fork"), sol,
             dims_seed.file_id(c, "zzz-fork"), terra))
        c.commit()

    ingest.recompute_canonical()

    with db.viz_conn() as c:
        rows = dict(c.execute(
            f"SELECT f.file_key, dm.value FROM records r "
            f"JOIN files f ON f.file_id = r.file_id "
            f"JOIN dim_model dm ON dm.id = r.model_id "
            f"WHERE {uuid_split.uuid_text_sql('r')} = 'u3'").fetchall())
    assert rows == {"aaa-fork": "gpt-5.6-sol", "zzz-fork": "gpt-5.6-terra"}
