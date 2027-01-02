"""The stretch of time an endpoint answers for, and that two adjoining ones count everything once."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from backend import api, buckets, db, ingest
from backend.window import OPEN, parse_window
from tests.test_api_errors_ingest import _put
from tests.test_ingest import (  # noqa: F401  # pylint: disable=unused-import
    _fresh_db_fixture, _mini_r2_env_fixture,
)

UTC = timezone.utc
NOW = datetime(2026, 6, 1, 12, tzinfo=UTC)
START = datetime(2026, 5, 1, 0, 11, tzinfo=UTC)


@pytest.mark.parametrize(("rng", "since", "until", "bucket_s"), [
    ("7d", NOW - timedelta(days=7), OPEN, 3600),
    ("2026-05-31T12:00Z..", NOW - timedelta(days=1), OPEN, 300),
    ("2026-05-31T14:00:00.000+02:00..2026-05-31T14:00Z", NOW - timedelta(days=1), NOW - timedelta(hours=22), 60),
    ("2026-05-01T12:00Z..2027-01-01T00:00Z", NOW - timedelta(days=31), datetime(2027, 1, 1, tzinfo=UTC), 21600),
])
def test_a_range_is_a_length_or_two_instants(rng, since, until, bucket_s):
    assert parse_window(rng, NOW) == (since, until, bucket_s)


@pytest.mark.parametrize("rng", [
    "..", "..2026-05-01T00:00Z", "2026-05-01T00:00..", "2026-05-01T00:00Z", "x..", "2026-05-01T00:00Z..x", "2026-05-01T00:00Z..2026-05-02T00:00Z..",
    "2026-05-01T00:00Z..2026-05-01T00:00Z", "2026-05-02T00:00Z..2026-05-01T00:00Z", "2026-06-01T12:00Z..", "0001-01-01T00:00+14:00..", "9999-12-31T23:59-12:00..",
])
def test_anything_else_answers_400(rng):
    with pytest.raises(HTTPException) as bad:
        parse_window(rng, NOW)
    assert bad.value.status_code == 400


def _turn(key: str, at: datetime) -> list[dict]:
    """A prompt, a request that edits one line, reads a file and runs a command that fails, their results, and a lost answer."""
    def stamp(seconds: int) -> str:
        return (at + timedelta(seconds=seconds)).isoformat()
    edit = {"file_path": "/a.py", "old_string": "x", "new_string": "y"}
    return [
        {"type": "user", "uuid": f"{key}p", "timestamp": stamp(0), "message": {"role": "user", "content": "go"}},
        {"type": "assistant", "uuid": f"{key}a", "timestamp": stamp(5), "requestId": f"{key}r", "message": {
            "id": f"{key}m", "role": "assistant", "model": "claude-haiku-4-5", "usage": {"input_tokens": 100, "output_tokens": 10, "cache_read_input_tokens": 1000},
            "content": [{"type": "text", "text": "fine"}, {"type": "tool_use", "id": f"{key}e", "name": "Edit", "input": edit}, {"type": "tool_use", "id": f"{key}f", "name": "Read", "input": {"file_path": "/a.py"}},
                        {"type": "tool_use", "id": f"{key}b", "name": "Bash", "input": {"command": "x"}}]}},
        {"type": "user", "uuid": f"{key}t", "timestamp": stamp(6), "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": f"{key}e", "content": "done"}, {"type": "tool_result", "tool_use_id": f"{key}f", "content": "x\n" * 9},
            {"type": "tool_result", "tool_use_id": f"{key}b", "is_error": True, "content": "no"}]}},
        {"type": "assistant", "uuid": f"{key}l", "timestamp": stamp(7), "isApiErrorMessage": True, "error": "server_error", "apiError": "connection_failed", "message": {"role": "assistant", "content": []}}]


def _total(key: str, *fields: str):
    return lambda body: [sum(row.get(field) or 0 for row in body[key]) for field in fields]


# What of each answer adds up over adjoining ranges.
_SUMS = {
    "/api/dashboard": lambda b: [*_total("hourly", "requests", "input_tokens", "cost_usd", "lines_added")(b), *_total("cost_by_project", "cost_usd")(b), *_total("tokens_by_project", "total_tokens")(b),
                                 *_total("sessions", "requests")(b), *_total("response_sizes", "n")(b), b["total_prompts"], b["total_turns"]],
    "/api/activity-heatmap": _total("cells", "requests", "output_tokens"),
    "/api/reply-latency": _total("bands", "n"),
    "/api/cost-by-context": _total("buckets", "requests", "total_tokens"),
    "/api/cost-by-agent": _total("agents", "requests"),
    "/api/project-course": lambda b: [sum(sum(column["parts"]) + column["other"] for column in b["columns"])],
    "/api/projects": _total("projects", "total_cost"),
    "/api/tool-usage": _total("buckets", "n"),
    "/api/tool-error-rate": lambda b: [*_total("buckets", "n_total", "n_error")(b), *_total("failures", "n")(b)],
    "/api/api-errors": _total("buckets", "n"),
    "/api/context-impact": lambda b: [b["input_tokens"], *_total("rows", "read_calls")(b)],
    "/api/cache": lambda b: [b["session_total"]["turns"], b["session_total"]["cost_total"]],
    "/api/context-growth/agg": lambda b: [b["per_turn"]["n"]],
}


@pytest.fixture(name="client")
def _client_fixture(fresh_db, mini_r2_env):
    for path in sorted(mini_r2_env.rglob("*.jsonl")):
        path.unlink()
    for s, name in enumerate(("p/one", "p/two", "q/three")):
        _put(mini_r2_env, f"w-{name}", *(row for i in range(s, 54, 3) for row in _turn(f"{s}-{i}-", START + timedelta(hours=5.3 * i))))
    assert ingest.run_ingest("manual")["error"] is None
    app = FastAPI()
    app.include_router(api.router)
    return TestClient(app)


@pytest.mark.parametrize("days", [(2, 3, 5), (1, 6, 11)], ids=["from-the-records", "from-the-rollups"])
def test_two_adjoining_stretches_add_up_to_the_whole(client, days):
    """Under 100 hours each record is tested, above it the hourly rollups' rows; one turn in 5.3 hours."""
    with db.viz_conn() as conn:  # Context Impact counts the page's whole days
        buckets.page_days(conn)
        ends = conn.execute("SELECT unnest(%s::text[])::timestamptz", ([f"2026-05-{day:02}" for day in days],)).fetchall()
    first, middle, last = (at.isoformat() for (at,) in ends)
    turns = [i for i in range(54) if ends[0][0] <= START + timedelta(hours=5.3 * i) < ends[2][0]]
    for path, figures in _SUMS.items():
        early, late, whole = (figures(client.get(path, params={"range": f"{a}..{b}"}).raise_for_status().json())
                              for a, b in ((first, middle), (middle, last), (first, last)))
        assert [a + b for a, b in zip(early, late)] == pytest.approx(whole, abs=2e-4), path  # each is rounded to four places
        assert all(early) and all(late), (path, early, late)
        if path not in ("/api/projects", "/api/context-impact", "/api/project-course"):
            assert whole[0] in (len(turns), 3 * len(turns)), path


def test_a_session_at_work_all_through_a_range_belongs_to_it(client, mini_r2_env):
    def request(minute: int) -> dict:
        return {"type": "assistant", "uuid": f"a{minute}", "timestamp": (START + timedelta(days=30, minutes=minute)).isoformat(), "requestId": f"r{minute}",
                "message": {"id": f"m{minute}", "role": "assistant", "model": "claude-haiku-4-5", "content": [], "usage": {"input_tokens": 1000 + minute, "output_tokens": 10}}}
    prompt = {**_turn("t", START + timedelta(days=30))[0], "message": {"role": "user", "content": "go"}}
    for name in ("long/one", "other/two"):
        _put(mini_r2_env, name, {**prompt, "uuid": name}, *({**row, "uuid": name + row["uuid"], "requestId": name + row["requestId"]} for row in map(request, range(1, 180, 10))))
    assert ingest.run_ingest("manual")["error"] is None
    hour = "..".join((START + timedelta(days=30, hours=h)).isoformat() for h in (1, 2))
    answer = client.get("/api/dashboard", params={"range": hour, "project": "long"}).json()
    session, = answer["sessions"]
    assert (answer["main_w_usage"], answer["main_empty"], session["requests"], answer["total_prompts"], answer["total_turns"]) == (1, 0, 6, 0, 0)
    assert session["ctx_at_end"] is not None
    assert client.get("/api/dashboard", params={"range": hour}).json()["main_w_usage"] == 2
