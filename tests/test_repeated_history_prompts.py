"""A subagent's transcript that repeats its session's history adds no prompt and no turn of it."""
from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import api, db, ingest
from tests.test_ingest import (  # pylint: disable=unused-import
    _fresh_db_fixture as ingest_fresh_db_fixture,
    _mini_r2_env_fixture as ingest_mini_r2_env,
)

SESSION = "b0000000-0000-4000-8000-000000000001"  # sorts after agent-


def _turn(number: int, **marks) -> list[dict]:
    """A prompt and its answer; a repeated line keeps its uuid and its time."""
    return [{"type": "user", "uuid": f"00000000-0000-4000-8000-0000000000a{number}", "timestamp": f"2026-12-10T0{number}:00:00.000Z",
             "message": {"role": "user", "content": "example prompt"}, "sessionId": SESSION, **marks},
            {"type": "assistant", "uuid": f"00000000-0000-4000-8000-0000000000b{number}", "timestamp": f"2026-12-10T0{number}:00:05.000Z",
             "requestId": f"r{number}", "message": {"id": f"m{number}", "role": "assistant", "model": "claude-opus-5-6",
                                                    "content": [{"type": "text", "text": "example"}],
                                                    "usage": {"input_tokens": 10 * number, "output_tokens": 100}}, "sessionId": SESSION, **marks}]


def _put(path, *lines: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8", newline="\n")


def _counts() -> tuple:
    """Requests, prompts, turns and those of the context curves, after an ingest."""
    assert ingest.run_ingest("manual")["error"] is None
    app = FastAPI()
    app.include_router(api.router)
    get = TestClient(app).get
    summary = get("/api/dashboard?range=all&project=sidecar-p").json()
    traces = get("/api/context-growth/traces?range=all&project=sidecar-p&sessions=true").json()["traces"]
    return (sum(row["requests"] for row in summary["hourly"]), summary["total_prompts"], summary["total_turns"],
            get("/api/context-growth/agg?range=all&project=sidecar-p").json()["per_turn"]["n"], sorted(trace["turns"] for trace in traces))


@pytest.mark.parametrize("name", ["agent-acompact-0123456789abcdef", "agent-aside_question-0123456789abcdef", "agent-a1"])
def test_a_repeated_history_counts_once(fresh_db, mini_r2_env, monkeypatch, name: str):
    """The agent's file repeats two turns and has one of its own; without the main file it holds the only copy."""
    monkeypatch.setenv("CLAUDIT_R2_BUCKET", "claude+other")
    root = mini_r2_env / "sidecar-p" / SESSION
    marks = {"isSidechain": True, "agentId": name.removeprefix("agent-")}
    sidecar = [line for number in (1, 2, 3) for line in _turn(number, **marks)]
    for bucket in ("claude", "other"):
        _put(mini_r2_env.parent / bucket / "sidecar-p" / SESSION / f"{name}.jsonl", *sidecar)
    main = root / f"{SESSION}.jsonl"
    for there in (True, False, True):
        _ = _put(main, *_turn(1), *_turn(2)) if there else main.unlink()
        assert _counts() == (3, 3, 3, 3, [[10, 20], [30]] if there else [[10, 20, 30]])
        with db.viz_conn() as conn:
            assert conn.execute("SELECT DISTINCT f.is_main FROM records r JOIN files f USING (file_id) WHERE r.is_canonical "
                                "AND f.session_id = %s AND r.request_id <> 'r3'", (SESSION,)).fetchall() == [(there,)]


def test_an_aside_repeats_a_prompt_not_answered_yet(fresh_db, mini_r2_env):
    root = mini_r2_env / "sidecar-p" / SESSION
    _put(root / f"{SESSION}.jsonl", *_turn(1), *_turn(2))
    _put(root / "agent-aside_question-1.jsonl", *_turn(1, isSidechain=True), _turn(2, isSidechain=True)[0], *_turn(3, isSidechain=True))
    assert _counts() == (3, 3, 3, 3, [[10, 20], [30]])
