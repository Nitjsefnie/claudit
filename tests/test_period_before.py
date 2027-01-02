"""What the time before the range came to, and the tiles and bars that say so."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from backend import db, ingest
from tests.test_context_panels_selection import _app, needs_node
from tests.test_ingest import _fresh_db_fixture, _mini_r2_env_fixture  # noqa: F401  # pylint: disable=unused-import
from tests.test_window import _client_fixture, _put  # noqa: F401  # pylint: disable=unused-import


@pytest.mark.parametrize("hours", [30, 120], ids=["from-the-records", "from-the-rollups"])
def test_the_time_before_ends_where_the_range_begins(client: TestClient, hours: int):
    def read(path: str, start: datetime, end: datetime, **params) -> dict:
        return client.get(path, params={"range": f"{start.isoformat()}..{end.isoformat()}", **params}).raise_for_status().json()

    with db.viz_conn() as conn:
        first = conn.execute("SELECT min(hour) FROM usage_rollup").fetchall()[0][0]
    length, start = timedelta(hours=hours), first + timedelta(hours=hours + 1, minutes=20)
    # The rollups answer for whole hours, those of both ends included.
    counted = length if hours < 100 else length + timedelta(hours=1)
    for params in ({}, {"project": read("/api/period-before", start, start + length)["projects"][0]["project"]}):
        answer = read("/api/period-before", start, start + length, **params)
        whole = start if hours < 100 else start.replace(minute=0)
        earlier = read("/api/dashboard", whole - counted, whole, **params)["hourly"]
        before = answer["before"]
        assert before["requests"] == sum(row["requests"] for row in earlier) > 0 and before["seconds"] == counted.total_seconds()
        assert before["cost_usd"] == pytest.approx(sum(row["cost_usd"] for row in earlier)) == pytest.approx(sum(row["cost_usd"] for row in answer["models"]))
        assert (before["input_tokens"], before["cache_read_tokens"]) == (1100 * before["requests"], 1000 * before["requests"])
    assert sum(row["cost_usd"] for row in answer["projects"]) == pytest.approx(before["cost_usd"])
    # Before the first stored request there is nothing to compare with.
    assert read("/api/period-before", start - timedelta(hours=3), start + length)["before"] is None
    assert client.get("/api/period-before", params={"range": "all"}).json() == {"range": "all", "before": None}


def test_the_time_before_is_as_long_as_the_part_that_has_been_read(client, mini_r2_env):
    now = datetime.now(timezone.utc)
    read = now - timedelta(minutes=50)
    _put(mini_r2_env, "steady/one", *({"type": "assistant", "uuid": f"u{n}", "timestamp": (read - timedelta(minutes=5 * n + 1)).isoformat(), "requestId": f"q{n}", "message": {
        "id": f"n{n}", "role": "assistant", "model": "claude-haiku-4-5", "content": [], "usage": {"input_tokens": 1, "output_tokens": 1}}} for n in range(200)))
    assert ingest.run_ingest("manual")["error"] is None
    with db.viz_conn() as conn:
        conn.execute("UPDATE ingest_runs SET started_at = %s", (read,))

    def ask(path: str, minutes: int) -> dict:
        return client.get(path, params={"range": f"{(now - timedelta(minutes=minutes)).isoformat()}..", "project": "steady"}).json()
    requests = sum(row["requests"] for row in ask("/api/dashboard", 180)["hourly"])
    assert abs(ask("/api/period-before", 180)["before"]["requests"] - requests) <= 1
    assert ask("/api/period-before", 40)["before"] is None  # nothing of it has been read


_TILES = """
ON.clear(); ON.add('summary'); ON.add('model_comparison'); ON.add('project_comparison'); Date.now = () => Date.UTC(2026, 0, 9);
const body = PAYLOAD; PAYLOAD = url => url.startsWith('/api/period-before') ? ANS.before : body(url);
const tiles = () => Object.fromEntries(all(TREE).filter(n => /^stat /.test(n.props.className || '')).map(n => [text(n.kids[0]), [...n.kids.slice(1).map(text), ...(n.props.title ? [n.props.title] : [])]]));
ANS.dash = { bucket_s: 3600, main_w_usage: 44, main_empty: 3, subagent_files: 98, subagent_only_sessions: 2, cost_by_project: [{ project: 'site', cost_usd: 30 }, { project: 'new', cost_usd: 10 }],
  hourly: [{ hour: '2026-01-05T00:00:00Z', model: 'm-1', input_tokens: 10, cache_read_tokens: 90, output_tokens: 20, cost_usd: 40, requests: 500 }], cost_by_model: [{ model: 'm-1', cost_usd: 40 }] };
ANS.before = { range: '7d', before: { from: '2025-12-26T00:00:00Z', until: '2026-01-02T00:00:00Z', seconds: 604800, requests: 480, input_tokens: 50, cache_read_tokens: 40, output_tokens: 50, cost_usd: 50 },
  models: [{ model: 'm-1', provider: null, cost_usd: 50 }], projects: [{ project: 'site', cost_usd: 60 }] };
const tips = title => { const rows = all(all(TREE).find(n => n.type === 'svg' && n.props['data-panel'] === title)).filter(n => n.type === 'g' && n.props.onMouseEnter);
  return rows.map((_, i) => { all(all(TREE).find(n => n.type === 'svg' && n.props['data-panel'] === title)).filter(n => n.type === 'g' && n.props.onMouseEnter)[i].props.onMouseEnter(); flush();
    return text(all(TREE).filter(n => n.props.className === 'chart-tooltip').at(-1)); }); };
"""


@needs_node
def test_each_tile_and_cost_bar_says_what_it_is_compared_with():
    out = _app(_TILES + """visit(0, 0, '?range=7d'); await boot(); await settle(); const week = tiles(), bars = [...tips('Cost by Model'), ...tips('Cost by Project')];
      const later = hold(); ANS.before = later.promise; await pick('30d'); const waiting = tiles(); later.release({ range: '30d', before: null }); await settle(); const short = tiles(); await pick('all'); const whole = tiles(); ANS.dash.hourly[0].cost_usd = 0; await pick('90d');
      return { week, bars, waiting, short, all: whole, free: Object.keys(tiles()).filter(label => label.includes('cost')), asked: urls.filter(u => u.includes('period-before')) };""")
    when = "7d before (Dec 26, 2025 00:00 \u2013 Jan 02, 2026 00:00): "
    assert out["week"] == out["week"] | {
        "main sessions \u00b7 subagents": ["44 \u00b7 98", "3 empty \u00b7 2 subagent-only \u00b7 145 in all"],
        "requests": ["500", "+4% vs 7d before", when + "480"], "total tokens": ["120", "+20%", when + "100"], "total cost": ["$40.0", "-20%", when + "$50.0"],
        "cost / request": ["$0.0800", "-23%", when + "$0.104"], "input / request": ["0.200", "+92%", when + "0.104"], "from cache": ["90.0%", "+10 pt", when + "80.0%"]}, out
    assert [tip.split("7d before")[1:] for tip in out["bars"]] == [["$50.0 (-20%)"], ["$60.0 (-50%)"], ["$0.00"]], out
    assert [out[key]["requests"] for key in ("waiting", "short", "all")] == [["500", "\u00a0"], ["500", "\u00a0"], ["500"]], out
    assert out["free"] == [] and out["asked"] == [f"/api/period-before?range={days}d" for days in (7, 30, 90)]
