"""A forked Claude session repeats its original's lines: each counts for the session that made it."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import api, db, ingest, parse
from backend.api_sessions import list_sessions
from tests.test_ingest import (  # pylint: disable=unused-import
    _fresh_db_fixture as ingest_fresh_db_fixture,
    _mini_r2_env_fixture as ingest_mini_r2_env,
)

FORKED = (Path(__file__).resolve().parents[1] / "fixtures" / "parser" / "claude_fork.jsonl").read_text(encoding="utf-8")
MADE, FORK = "f0000000-0000-4000-8000-000000000001", "10000000-0000-4000-8000-000000000002"
BRANCHED = "".join(
    json.dumps({k: v for k, v in json.loads(line).items() if k != "requestSessionId"}
               | ({"forkedFrom": {"sessionId": MADE, "messageUuid": "example"}} if n <= 4 else {})) + "\n"
    for n, line in enumerate(FORKED.splitlines(), 1))


def _put(bucket, session: str, text: str) -> None:
    path = bucket / "fork-p" / session / f"{session}.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8", newline="\n")


@pytest.mark.parametrize("fork", [FORKED, BRANCHED], ids=["fork-session", "branch"])
def test_a_fork_counts_only_what_happened_in_it(fresh_db, mini_r2_env, fork):
    """Its key sorts before its original's, which alone would give it all three requests."""
    _put(mini_r2_env, MADE, "".join(FORKED.splitlines(True)[:4]).replace(f',"requestSessionId":"{MADE}"', "").replace(FORK, MADE))
    _put(mini_r2_env, FORK, fork)
    assert ingest.run_ingest("manual")["error"] is None
    items = list_sessions(project="fork-p", limit=50, cursor=None)["items"]
    assert {item["session_id"]: item["request_count"] for item in items} == {MADE: 2, FORK: 1}
    with db.viz_conn() as conn:
        calls = conn.execute("SELECT f.session_id, count(*) FROM tool_uses t JOIN files f USING (file_id) "
                             "WHERE t.is_canonical AND f.project_id = 'fork-p' GROUP BY 1").fetchall()
    assert dict(calls) == {MADE: 2, FORK: 1}
    app = FastAPI()
    app.include_router(api.router)
    summary = TestClient(app).get("/api/dashboard?range=all&project=fork-p").json()
    assert (summary["total_prompts"], summary["total_turns"]) == (3, 3)


def test_the_calls_of_another_model_follow_their_request():
    """An advisor's call stands on a later line than its request, here past the last copied one."""
    lines = [json.loads(line) for line in FORKED.splitlines()]
    lines[3]["message"]["usage"]["iterations"] = [
        {"input_tokens": 200, "output_tokens": 10}, {"type": "advisor_message", "model": "claude-fable-5-2", "input_tokens": 5, "output_tokens": 5}]
    records = parse.parse_file("p/s/s.jsonl", "".join(json.dumps(line) + "\n" for line in lines).encode())["records"]
    assert [(r["request_id"], r["is_replay"]) for r in records] == [("r1", True), ("r2", True), ("r3", False), ("r2", True)]


def test_the_answer_that_launches_a_fork_agent_counts_once(fresh_db, mini_r2_env):
    """The agent's file opens with that answer, its uuid and key new: it counts there once the original is gone."""
    lines = FORKED.replace(f',"requestSessionId":"{MADE}"', "").replace(FORK, MADE).splitlines(True)
    main = mini_r2_env / "fork-p" / MADE / f"{MADE}.jsonl"
    agent = main.parent / "subagents" / "agent-a1.jsonl"
    agent.parent.mkdir(parents=True)
    agent.write_text(lines[3].replace("-0000000000b2", "-0000000000c2").replace("02:00:05", "02:00:06") + lines[5],
                     encoding="utf-8", newline="\n")
    for text, counted in (("".join(lines[:4]), [2, 1]), (None, [2]), ("".join(lines[:4]), [2, 1])):
        _ = main.unlink() if text is None else main.write_text(text, encoding="utf-8", newline="\n")
        assert ingest.run_ingest("manual")["error"] is None
        with db.viz_conn() as conn:
            assert [n for n, in conn.execute(
                "SELECT count(*) FILTER (WHERE r.is_canonical) FROM records r JOIN files f USING (file_id) "
                "WHERE f.session_id = %s GROUP BY f.file_key, f.is_main ORDER BY f.is_main DESC", (MADE,))] == counted
        assert ingest.recompute_canonical() == 0
