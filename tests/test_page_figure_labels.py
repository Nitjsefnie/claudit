"""What the page says a figure counts is what the figure counts."""
from __future__ import annotations

import json

import pytest

from tests.page_tips import FILES, READY
from tests.test_context_impact_panel import ROOT, _run
from tests.test_context_panels_selection import needs_node

_LOADED = [*FILES, *(str(ROOT / "src" / name) for name in (
    "sessions-list.jsx", "cache-ttl-panel.jsx", "burn-rate-legend.js", "burn-rate-panel.jsx", "views/cache-view.jsx"))]
_SESSION = {"session_id": "s-1", "model": "m-1", "start_ts": 1767261600, "end_ts": 1767261636, "requests": 2, "cost_usd": 7.24}


def _page(steps: str, first: tuple[str, ...] = ()):
    return _run({}, steps, loaded=[*first, *_LOADED], ready=READY)


def _tips(element: str, shape: dict, first: tuple[str, ...] = ()) -> list[dict]:
    tips = _page(f"const d = window.backendDashToShape({json.dumps(shape)}); start({element}); await settle(); return tips();", first)
    return [{"title": tip[0], **dict(zip(tip[1::2], tip[2::2]))} for tip in tips]


@needs_node
def test_the_cache_page_counts_requests_and_shows_times_on_the_pages_clock():
    row = {"turns": 3, "fresh": 1, "cache_create": 1, "cache_read": 1, "output": 1, "eph5": 0, "eph1h": 0, "hit_rate_pct": 1, "cost_total": 6}
    top = [{"ts": "2026-07-01T14:30:00+02:00", "line": 1, "request_id": "r", "model": "m", "output": 1}]
    cache = {"per_model": [{"model": "m", **row}], "session_total": {**row, "cost_buckets": {}}, "top_output": top, "top_cache_create": [], "top_cache_read": []}
    shown = _page(f"PAYLOAD = () => ({json.dumps(cache)}); start(createElement(window.CacheView, {{ range: '7d' }})); await settle(); return text(TREE);")
    assert "UTC" not in shown and "2026-07-01 12:30:00" in shown and "PER REQUEST$2.0000(3 requests)" in shown
    assert "turn" not in shown.lower() and "SESSION" not in shown


@needs_node
def test_a_ttl_bin_names_its_requests_and_both_its_ends(tmp_path):
    hourly = [{"hour": f"2026-01-01T00:{m}:30Z", "model": "m", "cache_5m_tokens": 5, "cache_1h_tokens": 5, "requests": 75} for m in ("02", "32")]
    tips = _tips("createElement(window.CacheTTLPanel, { events: d.events, range: d.range, binMs: 300000 })", {"bucket_s": 300, "hourly": hourly})
    assert {tip["requests"] for tip in tips} == {"0", "75"}
    assert any("00:00 – " in tip["title"] and tip["title"].endswith("00:05") for tip in tips), tips
    # A server bucket of 06:00 to 12:00 in New York, by its middle.
    (tmp_path / "zone.js").write_text("window.TIME_ZONE = 'America/New_York';", encoding="utf-8")
    tips = _tips("createElement(window.CacheTTLPanel, { events: d.events, range: d.range, binMs: 21600000 })", {
        "bucket_s": 21600, "hourly": [{**hourly[0], "hour": "2026-01-01T14:00:00Z"}]}, (str(tmp_path / "zone.js"),))
    assert {(tip["title"][-22:], tip["requests"]) for tip in tips} == {("06:00 – Jan 01, 2026 12:00"[-22:], "75")}, tips


@needs_node
@pytest.mark.parametrize("five", [0, 5, 10])
def test_the_two_labels_of_the_ttl_strip_never_share_a_line(five):
    row = {"hour": "2026-01-01T00:02:30Z", "model": "m", "cache_5m_tokens": five, "cache_1h_tokens": 10 - five, "requests": 1}
    median, p95 = _page(f"""const d = window.backendDashToShape({json.dumps({"bucket_s": 300, "hourly": [row]})});
        start(createElement(window.CacheTTLPanel, {{ events: d.events, range: d.range, binMs: 300000 }})); await settle();
        return all(TREE).filter(n => n.type === 'text' && /of bins/.test(text(n))).map(n => n.props.y);""")
    assert abs(median - p95) > 10


@needs_node
@pytest.mark.parametrize(("cum", "half"), [
    ([0.16, 0.6, 1], {"share": 0.84, "side": "above", "edge": 50}), ([0.7, 0.9, 1], {"share": 0.7, "side": "below", "edge": 50}), ([0, 0], None)])
def test_the_spend_beside_the_middle_edge_is_its_real_share(cum, half):
    assert _page(f"return window.costByContext.half({json.dumps(cum)}.map((cum, i) => ({{ cum, edge: i * 50 }})), 50);") == half


@needs_node
@pytest.mark.parametrize(("extra", "duration", "start"), [({}, "duration", "Jan 01, 2026 10:00"), ({"began_ts": 1764583200}, "in the range", "Dec 01, 2025 10:00, before the range")])
def test_a_burn_dot_gives_the_true_length_and_start_and_no_rate_from_seconds(extra, duration, start):
    other = {**_SESSION, "session_id": "s-2", "start_ts": 1767348000, "end_ts": 1767355200}
    tips = _tips("createElement(window.BurnRatePanel, { events: [], sessions: d.sessionsOverride, limitHits: [], windowBoundaries: [], range: d.range })",
                 {"bucket_s": 300, "hourly": [], "sessions": [{**_SESSION, **extra}, other]})
    brief, long = (next(tip for tip in tips if tip["title"] == name) for name in ("Session 1", "Session 2"))
    assert (brief["start"], brief[duration], brief["rates"]) == (start, "36s", "under 1 min, rate not meaningful")
    assert "cost / hour" not in brief and long["cost / hour"] == "$3.62/h" and long["duration"] == "2.0h"


@needs_node
def test_a_session_of_seconds_does_not_move_the_burn_rate_lines():
    sessions = [{**_SESSION, "session_id": str(n), "start_ts": start, "end_ts": start + length, "output_tokens": tokens} for n, (start, length, tokens) in enumerate(((1767261600, 7200, 20000), (1767270000, 5, 20), (1767272400, 7200, 20000)))]
    line, = _page(f"""const d = window.backendDashToShape({json.dumps({"bucket_s": 300, "hourly": [], "sessions": sessions})});
      start(createElement(window.BurnRatePanel, {{ events: [], sessions: d.sessionsOverride, limitHits: [], windowBoundaries: [], range: d.range }})); await settle();
      return all(TREE).filter(n => n.type === 'polyline' && n.props.stroke === window.dashboardCol.outputTokens).map(n => n.props.points);""")
    heights = [float(point.split(",")[1]) for point in line.split()]
    assert len(heights) > 2 and max(heights) - min(heights) < 0.01


@needs_node
def test_a_session_older_than_the_range_shows_its_own_start_and_length():
    rows = _page(f"""ANS.dash = {{ sessions: [{json.dumps({**_SESSION, "began_ts": 1767175236})}] }};
      start(createElement(window.SessionsList, {{ backendOn: true, project: 'p', range: '1d', onOpen() {{}} }})); await settle();
      return all(TREE).filter(n => n.props.className === 'srow').map(row => row.kids.map(text));""")
    assert rows[0][2:4] == ["Dec 31, 2025 10:00before the range", "24.0h"]


@needs_node
def test_the_inspector_says_that_subagents_are_left_out_and_gives_the_total():
    stats = {"turns": 185, "userMsgs": 1, "toolCalls": 1, "errorResults": 0, "parallelBatches": 0, "output": 1, "hitRate": 1, "cost": 20.82}
    asked, shown, bare = _page(f"""PAYLOAD = () => ({{ request_count: 2901, cost_usd: 364.11 }}); start(createElement(SessionHeader, {{ stats: {json.dumps(stats)}, id: 's/1' }}));
      await settle(); const first = [[...urls], text(TREE)]; PAYLOAD = () => ({{}}); start(createElement(SessionHeader, {{ stats: {json.dumps(stats)}, id: 't' }}));
      await settle(); return [...first, text(TREE)];""")
    assert asked == ["/api/sessions/s%2F1"]
    assert "main transcript only · whole session: 2,901 requests, $364" in shown and "requests185" in shown
    assert "main transcript only" in bare and "whole session" not in bare
