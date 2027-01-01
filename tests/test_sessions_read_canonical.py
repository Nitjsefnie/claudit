"""/api/sessions* must filter is_canonical, not re-sort at read time.

SV-CANONICAL-FLAG resolves cross-file uuid dedup at INGEST into
records.is_canonical so read endpoints filter a boolean instead of
sorting the table per request. /api/sessions must filter it too, and
/api/sessions/{id} must drop the loser rows: a session whose main file
carries a loser row would otherwise count it.

Guards, one per failure mode (source-level guards are repo precedent
-- tests/test_panel_wiring.py -- for wrongness a green suite cannot see):

1. A source pin: backend/api_sessions.py must not reintroduce the
   per-request read-time dedup sort (~2.0 s a request at 50k rows,
   against 0.28-0.5 s for the rollup-served endpoints).
2. A behavioral net over the mini fixture's cross-file duplicate
   (shared-uuid-1 sits in sess-C.jsonl, agent-aaaa.jsonl AND
   sess-D.jsonl; the lexicographically-first file_key -- the sidecar
   agent-aaaa.jsonl -- is the winner, per the ingest-time rule): the
   uuid counts exactly once, attributed to the winner's session.
3. Sessions with several main files: each per-session read resolves
   one main file; detail totals equal the list's, for every session.
4. Paging returns every session exactly once.
"""
from __future__ import annotations

import base64
import json
import os
import re
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg

# Importing the fixture functions registers them here under their
# @pytest.fixture names (test_api_token_types.py precedent).
from test_api import _app_with_data_fixture, _app_with_fresh_data_fixture  # noqa: F401  pylint: disable=unused-import
from backend import api_common, api_ctx_growth, cache, db, window
from tests import dims_seed, mini_mirror

ROOT = Path(__file__).resolve().parents[1]
SESSIONS = ROOT / "backend" / "api_sessions.py"

# session_id -> (request_count, input_tokens, output_tokens). The shared uuid
# counts ONCE, in sess-C (its agent-aaaa.jsonl wins, item 2 above).
_EXPECTED_SESSIONS = {"sess-A": (1, 100, 200), "sess-B": (1, 0, 0), "sess-C": (1, 1000, 500), "sess-D": (1, 50, 25)}


def _strip_python_line_comments(src: str) -> str:
    """Drop `#` line comments so prose ABOUT the ban is not read as the
    ban. The lookbehind spares `#` opening a string literal (the only
    `#` this module's string literals could legitimately carry)."""
    return re.sub(r"(?<![:'\"\w])#.*$", "", src, flags=re.M)


def test_sessions_module_has_no_read_time_distinct_on():
    """The read path must filter the ingest-time flag, not sort per request."""
    src = _strip_python_line_comments(SESSIONS.read_text(encoding="utf-8"))
    assert "FROM records" in src, "guard would pass vacuously on an emptied module"
    hits = re.findall(r"DISTINCT\s+ON", src, re.I)
    assert not hits, f"backend/api_sessions.py reintroduces read-time dedup (SV-CANONICAL-FLAG): {hits}"


def test_list_counts_the_shared_uuid_once(app_with_data):
    """Every session's list row reflects the dedup: the winner's session
    carries the shared uuid once, the loser sessions once excluding it."""
    body = app_with_data.get("/api/sessions?limit=500").json()
    items = {i["session_id"]: i for i in body["items"]}
    # The table holds the Claude sessions; lane wires add their own, so the
    # set is the table's plus the mirror's, and the table pins its numbers.
    assert set(items) == (set(_EXPECTED_SESSIONS) | set(mini_mirror.session_ids())), sorted(items)
    for sid, (req, inp, out) in _EXPECTED_SESSIONS.items():
        assert items[sid]["request_count"] == req, sid
        assert items[sid]["input_tokens"] == inp, sid
        assert items[sid]["output_tokens"] == out, sid


# (key, session, canonical or None: no record, age in days, last context input,
# model), losers but w6's first, so an unordered LIMIT 1 meets them first.
# /subagents/ is not main.
_MAINS = [
    ("claude/aa/p/s1.jsonl", "s1", None, 0, 111, "probe-zeta"),
    ("claude/zz/x/p/s1.jsonl", "s1", True, 60, 222, "probe-zeta"), ("claude/p/s1/subagents/agent-s1.jsonl", "s1", None, 60, 55, "probe-zeta"),
    ("claude/sessions/p/t2/wire.jsonl", "t2", False, 0, 333, "probe-zeta"),
    ("claude/sessions/p/t2/rollouts/r1/wire.jsonl", "t2", True, 0, 444, "probe-zeta"),
    ("claude/m3/p/s3.jsonl", "s3", True, 0, 888, "probe-zeta"),
    ("claude/m2/p/s3.jsonl", "s3", True, 0, 555, "probe-zeta"),
    ("claude/m1/p/s3.jsonl", "s3", True, 0, 666, "probe-alpha"),
    ("claude/p/s0/s0.jsonl", "s0", False, 0, 777, "probe-zeta"),
    ("claude/p/s0/subagents/agent-s0.jsonl", "s0", None, 0, 9999, "probe-zeta"),  # after s0's main: a scan without is_main keeps it
    ("claude/e/x/p/e2.jsonl", "e2", False, 0, 999, "probe-zeta"),
    ("claude/e/p/e2.jsonl", "e2", None, 0, 30, "probe-zeta"),
    ("claude/n/p/n0.jsonl", "n0", None, 0, None, "probe-zeta"), ("claude/p/x7/subagents/agent-x7.jsonl", "x7", None, 60, 7, "probe-zeta"),
    ("claude/o/p/o4.jsonl", "o4", None, 60, 50, "probe-zeta"),
    ("claude/o/x/p/o4.jsonl", "o4", None, 60, 60, "probe-zeta"),
    ("claude/o/p/o4/subagents/agent-o4.jsonl", "o4", None, 0, 70, "probe-zeta"), ("mirror/o/p/o4/subagents/agent-o4.jsonl", "o4", None, 0, 71, "probe-zeta"),
    ("claude/u/x/p/u5.jsonl", "u5", False, 0, 80, "probe-zeta"),
    ("claude/uuuu/p/u5.jsonl", "u5", False, 0, 90, "probe-zeta"),
    ("claude/p/w6/w6.jsonl", "w6", True, 0, 41, "probe-zeta"), ("mirror/q/w6/w6.jsonl", "w6", False, 0, 42, "probe-zeta"),
    ("claude/p/w6/subagents/agent-w6.jsonl", "w6", False, 0, 43, "probe-zeta"), ("mirror/q/w6/subagents/agent-w6.jsonl.xz", "w6", True, 0, 44, "probe-zeta"),
    ("mirror/q/s0/subagents/agent-s0.jsonl", "s0", None, 0, 9999, "probe-zeta"),
    ("claude/sessions/p/t2/subagents/a/wire.jsonl", "t2", None, 0, 45, "probe-zeta"),
    ("claude/sessions/p/t2/rollouts/r1/subagents/a/wire.jsonl", "t2", None, 0, 45, "probe-zeta"),
    ("mirror/sessions/q/t2/wire.jsonl", "t2", None, 0, 333, "probe-zeta"),
]
# Most canonical records, fewest '/' (u5: not length), lowest key.
_WINNERS = {"s1": _MAINS[1], "t2": _MAINS[4], "s3": _MAINS[7], "s0": _MAINS[8], "e2": _MAINS[11], "u5": _MAINS[19], "w6": _MAINS[20]}


def _seed_mains(now: datetime) -> None:
    """A record unless None, a transcript and a sidecar per file, naming its key."""
    root = Path(os.environ["CLAUDIT_R2_ENDPOINT"].removeprefix("file://"))
    with closing(psycopg.connect(os.environ["CLAUDIT_DATABASE_URL_VIZ"])) as conn:
        dims_seed.seed_project(conn, "projP")
        for n, (key, sid, canonical, age, ctx, model) in enumerate(_MAINS):
            (root / key).parent.joinpath("data").mkdir(parents=True)
            (root / key).write_text(json.dumps({"key": key}) + "\n")
            (root / key).parent.joinpath("data", "x.txt").write_text(key)
            conn.execute(
                "INSERT INTO files (file_key, project_id, session_id, is_main, r2_etag, r2_size_bytes, r2_last_modified, "
                "parsed_at, parser_version, ctx_ts, ctx_line, ctx_input, ctx_output, prompt_ts, rate_limit_hits) VALUES (%s, 'projP', %s, %s, %s, 1, %s, now(), "
                "'test', ARRAY[%s], '{1}', ARRAY[%s]::int[], '{1}', ARRAY[%s]::timestamptz[], jsonb_build_array(jsonb_build_object('ts', %s::text, 'content', %s::text)))",
                (key, sid, "/subagents/" not in key, key, now - timedelta(days=age), now, ctx, now, now, key))
            if canonical is None:
                continue
            fid = dims_seed.file_id(conn, key)
            conn.execute(
                "INSERT INTO records (file_id, line_num, fallback, ts, model_id, fresh_tokens, output_tokens, "
                "cache_creation_tokens, eph5_tokens, eph1h_tokens, is_canonical) "
                "VALUES (%s, 1, %s, %s, %s, 10, 5, 1000, 100, 200, %s)", (fid, f"probe-{n}", now, dims_seed.dim_id(conn, "dim_model", model), canonical))
            conn.execute("INSERT INTO records_price (file_id, line_num, cost_usd) VALUES (%s, 1, 0.01)", (fid,))
        conn.commit()


def test_every_per_session_read_resolves_the_same_main_file(app_with_fresh_data):
    """Transcript, sidecar, context growth, detail and ctx_end_rows (over
    every main file, in range or not) pick one file."""
    now = datetime.now(timezone.utc)
    _seed_mains(now)
    with db.viz_conn() as c:
        c.execute("SET jit = on")
        ends = api_ctx_growth.ctx_end_rows(c, api_common.counted_files(c, window.since(now - timedelta(days=30))))
        assert c.execute("SHOW jit").fetchone() == ("on",), "JIT not restored"
        c.commit()
        assert c.execute("SHOW jit").fetchone() == ("on",), "the JIT switch outlived its transaction"
    get = app_with_fresh_data.get
    for sid, (key, _sid, _canonical, _age, ctx, _model) in _WINNERS.items():
        public = key.removeprefix("claude/")
        assert json.loads(get(f"/api/sessions/{sid}/transcript").text) == {"key": key}
        assert get(f"/api/sessions/{sid}/sidecar", params={"path": "data/x.txt"}).text == key
        growth = get(f"/api/context-growth/session/{sid}").json()
        assert (growth["file_key"], growth["final_ctx"]) == (public, ctx)
        detail = get(f"/api/sessions/{sid}").json()
        assert (detail["r2_key"], [p["ctx"] for p in detail["ctx_trace"]]) == (public, [ctx])
        assert ends[sid] == ctx, sid
    assert get("/api/sessions/x7").status_code == 404, "a session with only a subagent file has no main file"


def test_detail_totals_equal_the_list_item(app_with_fresh_data):
    """Detail totals are the list's (every file, canonical records), unsplit
    cache writes included and in burn."""
    _seed_mains(datetime.now(timezone.utc))
    get = app_with_fresh_data.get
    items = {i["session_id"]: i for i in get("/api/sessions?limit=500").json()["items"]}
    assert {"sess-C", "s1", "t2", "s3"} <= set(items)
    for sid, item in items.items():
        body = get(f"/api/sessions/{sid}").json()
        assert {k: body[k] for k in item} == item, sid
        assert body["burn"]["model"] == min(item["models"].items(), key=lambda kv: (-kv[1], kv[0]), default=("",))[0], sid
    assert (items["s1"]["cache_create_unsplit_tokens"], items["s3"]["cache_create_unsplit_tokens"]) == (700, 2100)
    assert get("/api/sessions/s1").json()["burn"]["tps"] == 10 + 100 + 200 + 700
    # A main file without canonical records keeps a zeroed detail, no 404.
    zero = get("/api/sessions/s0")
    assert zero.status_code == 200 and zero.json()["models"] == {} and zero.json()["project_id"] == "projP"
    assert not any(zero.json()[k] for k in items["s1"] if k.endswith(("_count", "_tokens", "_usd")))


def test_paging_returns_every_session_once(app_with_fresh_data):
    """Pages of one session, across equal start times and missing ones, repeat the whole list.
    The cursor goes into the URL as it came."""
    _seed_mains(datetime.now(timezone.utc))
    with db.viz_conn() as c:
        c.execute("UPDATE records SET ts = NULL WHERE file_id IN (SELECT file_id FROM files WHERE session_id IN ('s1', 's3', 'w6'))")
        c.commit()
    get = app_with_fresh_data.get
    items = get("/api/sessions?limit=500").json()["items"]
    assert [i["session_id"] for i in items if i["first_event_at"] is None] == ["s1", "s3", "w6"]
    assert len({i["first_event_at"] for i in items}) < len(items) - 2, "no two sessions share a start time"
    paged, cursor = [], ""
    while cursor is not None and len(paged) <= len(items):
        page = get(f"/api/sessions?limit=1&cursor={cursor}").json()
        paged, cursor = paged + page["items"], page["next_cursor"]
    assert paged == items
    for text in ("2026-06-14T12:00:00", "never s1", "2026-06-14T12:00:00 s\0"):
        for bad in (text, base64.urlsafe_b64encode(text.encode()).decode()):
            assert get("/api/sessions", params={"cursor": bad}).status_code == 400, bad


def test_summary_and_final_context_count_each_session_once(app_with_fresh_data):
    """Summary and context stats count each session once, and every rollout's turns."""
    _seed_mains(datetime.now(timezone.utc))
    cache.response_cache.clear()
    get = app_with_fresh_data.get
    dash = get("/api/dashboard?range=30d&project=projP").json()
    keys = ("main_w_usage", "main_empty", "subagent_files", "subagent_only_sessions", "total_prompts", "total_turns")
    assert {k: dash[k] for k in keys} == dict(zip(keys, (6, 2, 4, 0, 13, 13)))
    assert sorted(h["content"] for h in dash["rate_limit_hits"]) == sorted({w[0] for w in _WINNERS.values()} | {_MAINS[i][0] for i in (9, 12, 16, 23, 25)})
    agg = get("/api/context-growth/agg?range=30d&project=projP").json()
    assert agg["per_session_final"] == {"n": 8, "mean": 324, "p50": 222, "p90": 710, "p99": 770, "max": 777}
    assert agg["per_turn"] == {"n": 13, "mean": 1063, "p50": 156, "p90": 765, "p99": 8984, "max": 9999}
    traces = get("/api/context-growth/traces?range=30d&project=projP&sessions=1").json()["traces"]
    assert sorted(t["turns"][0] for t in traces) == [0, 30, 41, 44, 45, 70, 90, 222, 333, 444, 666, 777, 9999]
