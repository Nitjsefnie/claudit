"""Subscription limits: the operator's file, what of it is stored, and the panel that draws it."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import api_limits, db, flags, limits
from tests.test_context_impact_panel import ROOT, _run
from tests.test_context_panels_selection import needs_node
from tests.test_ingest import _fresh_db_fixture  # noqa: F401  # pylint: disable=unused-import

NOW = (datetime.now(timezone.utc) - timedelta(minutes=1)).replace(second=25, microsecond=0)  # 9 s later is another minute, rounded


def _entry(minutes_ago: float = 0, **more) -> dict:
    return {"account": "one", "window": "7d", "used_percent": 58, "resets_at": (NOW + timedelta(days=2)).isoformat(),
            "read_at": (NOW - timedelta(minutes=minutes_ago)).isoformat(), **more}


@pytest.mark.parametrize("bad", [
    7, {}, {"account": ""}, {"account": 5}, {"account": "a\0"}, {"account": "a" * 201}, {"window": "1w"}, {"window": "0h"}, {"window": "9999d"}, {"window": 7},
    {"used_percent": -1}, {"used_percent": "much"}, {"used_percent": float("nan")}, {"used_percent": None}, {"read_at": "2026-01-01T00:00:00"}, {"read_at": None}, {"resets_at": 12}])
def test_an_entry_that_is_no_reading_is_left_out_alone(tmp_path, caplog, bad):
    path = tmp_path / "limits.json"
    path.write_text(json.dumps([bad if not isinstance(bad, dict) or not bad else _entry(**bad), _entry(account=" two ", window="5h", resets_at=None)]), encoding="utf-8")
    assert limits.read_file(str(path)) == [limits.Reading("two", 18000, NOW, 58.0, None)]
    assert caplog.text.count("entry left out") == 1


@pytest.mark.parametrize("text", [None, "", "[{", "{}", "\udcff"])
def test_a_file_that_cannot_be_read_has_no_readings(tmp_path, caplog, text):
    path = tmp_path / "limits.json"
    if text is not None:
        path.write_bytes(text.encode("utf-8", "surrogateescape"))
    assert not limits.read_file(str(path)) and "CLAUDIT_LIMITS_FILE" in caplog.text


def test_only_a_changed_value_is_a_new_row_and_the_course_is_drawn_from_both_ends(fresh_db, tmp_path, monkeypatch):  # pylint: disable=unused-argument
    path = tmp_path / "limits.json"
    monkeypatch.setenv(limits.FILE_ENV, str(path))

    def read(*entries: dict) -> list[tuple]:
        path.write_text(json.dumps(entries), encoding="utf-8")
        limits.collect()
        with db.viz_conn() as conn:
            return conn.execute("SELECT used_percent, read_at, seen_at FROM limit_reading WHERE account = 'one' ORDER BY read_at").fetchall()

    at = [NOW - timedelta(minutes=m) for m in range(200)]
    near = (NOW + timedelta(days=2, seconds=9)).isoformat()
    assert read(_entry(180), _entry(180, account="old", read_at=(NOW - timedelta(days=40)).isoformat())) == [(58, at[180], at[180])]
    assert read(_entry(120, resets_at=near)) == [(58, at[180], at[120])], "a reset time seconds away is the same one"
    assert read(_entry(150, used_percent=50)) == [(58, at[180], at[120])], "an older reading changes nothing"
    assert read(_entry(60, used_percent=61)) == [(58, at[180], at[120]), (61, at[60], at[60])]
    assert len(read(_entry(30, used_percent=61, resets_at=(NOW + timedelta(days=9)).isoformat()))) == 3, "another reset is another window"
    path.write_text("[", encoding="utf-8")
    limits.collect()

    app = FastAPI()
    app.include_router(api_limits.router)
    (one,) = TestClient(app).get("/limits", params={"range": "24h"}).raise_for_status().json()["limits"]
    assert (one["account"], one["window_s"], one["used_percent"], datetime.fromisoformat(one["read_at"])) == ("one", 604800, 61, at[30])
    course = [(datetime.fromisoformat(ts), used) for ts, used in one["course"]]
    assert course == sorted(course) and course[-1] == (at[30], 61) and {used for _, used in course} == {58, 61}


def test_a_failing_store_does_not_end_the_scheduled_read(tmp_path, caplog, monkeypatch):
    path = tmp_path / "limits.json"
    path.write_text(json.dumps([_entry()]), encoding="utf-8")
    monkeypatch.setenv(limits.FILE_ENV, str(path))
    monkeypatch.setattr(limits.db, "viz_conn", lambda: (_ for _ in ()).throw(RuntimeError("down")))
    limits.collect()
    assert "readings not stored" in caplog.text


def test_the_panel_is_off_without_the_file():
    for env, on in (({}, False), ({"CLAUDIT_LIMITS_FILE": ""}, False), ({"CLAUDIT_LIMITS_FILE": "f"}, True), ({"CLAUDIT_LIMITS_FILE": "f", "CLAUDIT_FEATURE_LIMITS": "0"}, False)):
        assert flags.resolve_config(env).features["limits"] is on, env


_READY = """
const NOW = Date.UTC(2026, 0, 9, 12), H = 36e5, iso = t => new Date(t).toISOString(); Date.now = () => NOW; window.BACKEND_URL = '/b'; globalThis.setInterval = () => 0;
const at = (account, used, hours, more) => ({ account, window_s: 604800, used_percent: used, resets_at: iso(NOW + hours * H), read_at: iso(NOW), course: [], ...more });
const group = (...limits) => limitGroups(limits, NOW)[0], left = 168 * 0.38, near = v => v == null ? null : Math.round(v);
"""
_FILES = [str(ROOT / "src" / name) for name in ("dashboard-fetch.js", "human-format.js", "model-group.js", "model-colors.js", "dashboard-shape.js", "ctx-axis.js", "dashboard-binning.js", "dashboard-charts.jsx", "dashboard-charts-extra.jsx", "chart-keys.jsx", "project-course-panel.jsx", "limits-panel.jsx")]


@needs_node
def test_the_pace_and_the_combined_row():
    out = _run({}, """const figures = r => r && ['used', 'even', 'pace'].map(k => near(r[k])), both = group(at('one', 58, left), at('two', 27, left));
      const fast = group(at('a', 88, 84)).rows[0], full = group(at('a', 100, 84)).rows[0], past = group(at('a', 58, -1), at('b', 10, 84)), open = group(at('a', 58, 84), at('b', 10, 0, { resets_at: null }));
      const old = group(at('a', 50, 84, { read_at: iso(NOW - 2 * H) }), at('b', 50, 84)), just = group(at('a', 0, 168)).rows[0];
      return { both: [...both.rows, both.all].map(figures), names: limitGroups([at('a', 1, 1, { window_s: 18000 }), at('a', 1, 1)], NOW).map(g => g.name), alone: group(at('a', 1, 1)).all,
        fast: [near(fast.pace), (fast.out - NOW) / H], slow: both.rows[0].out, full: full.out, past: [figures(past.rows[0]), past.all], open: figures(open.all),
        old: [old.rows.map(r => r.stale), old.all.stale, near(old.rows[0].even)], just: figures(just) };""", loaded=_FILES, ready=_READY)
    assert out["both"] == [[58, 62, 94], [27, 62, 44], [43, 62, 69]]
    assert out["names"] == ["Weekly limits", "5h limits"] and out["alone"] is None
    assert out["fast"] == [100, pytest.approx(84 * 12 / 88)] and (out["slow"], out["full"]) == (None, None)
    assert out["past"] == [[58, None, None], None], "a share read before the reset says nothing about now"
    assert out["open"] == [34, None, None], "a mean of only some accounts is not the mean of all"
    assert out["old"] == [[True, False], True, 49] and out["just"] == [0, None, None]


@needs_node
def test_the_table_and_the_course():
    out = _run({}, """PAYLOAD = { limits: [at('one', 58, left, { course: [[iso(NOW - 9 * H), 50], [iso(NOW), 58]] }), at('two', 88, 84, { read_at: iso(NOW - 2 * H), course: [[iso(NOW - 9 * H), 50]] }), at('gone', 5, -1)] };
      let known = 0; const onKnown = () => { known += 1; }; start(createElement(window.LimitsPanel, { range: '7d', nonce: 0, onKnown })); const empty = [TREE, known]; await settle(); const tagged = type => all(TREE).filter(n => n.type === type);
      const shot = { rows: tagged('tr').slice(1).map(r => r.kids.map(text)), grey: tagged('tr').slice(1).map(r => !!r.props.style), lines: tagged('polyline').map(n => n.props.points.split(' ').length), head: tagged('span').map(text).filter(t => t.startsWith('read ')) };
      const dot = tagged('circle')[0].props, plot = tagged('rect').find(n => n.props['data-role'] === 'plot').props; all(TREE).find(n => n.props.onMouseMove).props.onMouseMove({ clientX: dot.cx, clientY: dot.cy, currentTarget: DOM }); flush();
      const tip = text(all(TREE).find(n => n.props.className === 'chart-tooltip')), lit = tagged('circle').map(n => n.props.fillOpacity); PAYLOAD = {}; start(createElement(window.LimitsPanel, { range: '24h', nonce: 0, onKnown })); await settle();
      return { ...shot, tip, lit, empty, known, inside: dot.cx >= plot.x && dot.cy >= plot.y && dot.cy <= plot.y + plot.height, asked: urls, off: TREE };""", loaded=_FILES, ready=_READY)
    assert [row[1:] for row in out["rows"]] == [["58%", "62%", "Mon 03:50", "94%"], ["88%", "49%", "Tue 00:00", "100%, used up Fri 21:10"], ["5%", "—", "reset since", "—"]], out
    assert [row[0] for row in out["rows"]] == ["one", "two · read 2 h ago", "gone · read just now"] and out["grey"] == [False, True, True]
    assert out["lines"] == [2, 1, 1] and out["head"] == ["read just now"] and out["inside"]
    assert "two" in out["tip"] and "50%" in out["tip"] and out["lit"] == [0, 0, 1], "of two points on one spot, the one on top"
    assert (out["empty"], out["known"], out["off"], out["asked"]) == ([None, 0], 2, None, ["/api/limits?range=7d", "/api/limits?range=24h"])
