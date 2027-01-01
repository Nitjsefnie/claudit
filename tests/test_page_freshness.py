"""The page says up to when its data reaches."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from backend import db
from tests.page_tips import tips_of
from tests.test_api import _app_with_fresh_data_fixture  # noqa: F401  pylint: disable=unused-import
from tests.test_context_impact_panel import ROOT, _run
from tests.test_context_panels_selection import needs_node

NOW = datetime(2026, 5, 4, 1, tzinfo=timezone.utc)
OBJECTS, BROKEN = "2 objects failed after retries", "OSError: details are in the server log"


@pytest.mark.parametrize(("errors", "read", "failed"), [
    ([], None, False), ([None, None], 1, False), ([None, OBJECTS], 1, False), ([None, BROKEN], 0, True), ([BROKEN, None, ...], 1, False)])
def test_the_data_reaches_to_the_start_of_the_last_run_that_read_it(app_with_fresh_data, errors, read, failed):
    with db.viz_conn() as c:
        [(newest,)] = c.execute("SELECT max(ts) FROM records").fetchall()
        c.execute("DELETE FROM ingest_runs")
        for hour, error in enumerate(errors):  # ... is a run still going
            start = NOW + timedelta(hours=hour)
            c.execute("INSERT INTO ingest_runs (started_at, finished_at, trigger, error) VALUES (%s, %s, 'cron', %s)",
                      (start, *((None, None) if error is ... else (start + timedelta(minutes=5), error))))
        c.commit()
    body = app_with_fresh_data.get("/api/freshness").json()
    assert body["last_failed"] is failed and datetime.fromisoformat(body["newest_request"]) == newest
    assert (body["read_at"] and datetime.fromisoformat(body["read_at"])) == (None if read is None else NOW + timedelta(hours=read))


def _line(minutes_ago: int | None, steps: str = "", **over) -> list:
    body = {"now": NOW.isoformat(), "read_at": minutes_ago and (NOW - timedelta(minutes=minutes_ago)).isoformat(), "interval_s": 3600,
            "newest_request": "2026-05-04T00:09:00Z", "next_read": "2026-05-04T01:15:00Z", "last_failed": False, **over}
    # The browser's clock is a day behind the server's, so May 3 is its today.
    return _run(body, f"""const line = () => {{ const n = all(TREE).find(k => k.type === 'span' && String(k.props.className).startsWith('freshness')); return [text(n), n.props.className.includes('late')]; }};
      start(createElement(Page)); await settle(); {steps} return line();""", loaded=[str(ROOT / "src" / f) for f in ("dashboard-fetch.js", "human-format.js", "view-range.js", "app-navigation.jsx")],
                ready=f"""Date.now = () => {int(NOW.timestamp() * 1000)} - 86400000; let tick; globalThis.setInterval = f => (tick = f, 1); globalThis.clearInterval = () => {{}};
      const Page = () => createElement(window.RangePicker, {{ active: 'all', freshness: window.useFreshness(true, 0) }});""")


@needs_node
@pytest.mark.parametrize(("minutes", "over", "says", "late"), [
    (44, {}, "read 44 min ago (May 04 00:16) · newest request May 04 00:09 · next read about May 04 01:15 · times in UTC", False),
    (119, {"last_failed": True, "next_read": None}, "read 2 h ago (23:01) · newest request May 04 00:09 · times in UTC", False),
    (121, {"last_failed": True, "next_read": None}, "read 2 h ago (22:59) · the last read failed · newest request May 04 00:09 · times in UTC", True),
    (None, {"newest_request": None}, "nothing read yet · next read about May 04 01:15 · times in UTC", False)])
def test_the_line_beside_the_ranges_says_it_and_warns_after_two_intervals(minutes, over, says, late):
    assert _line(minutes, **over) == [says, late]


@needs_node
def test_the_line_ages_while_the_server_does_not_answer():
    later = "PAYLOAD = null; const then = Date.now(); Date.now = () => then + 90 * 60000; tick(); await settle();"
    text, late = _line(44, later)
    assert text.startswith("read 2 h ago") and late


@needs_node
def test_a_column_that_was_not_read_whole_is_hatched_and_says_so():
    panel = """createElement(window.TimeSeriesPanel, { title: 'T', color: '#123456', valueKey: 'v', binMs: 3600000, events: [0, 1, 2].map(h => ({ ts: h * 3600000 + 1, v: 5, requests: 1 })),
      range: { start: 0, end: 3 * 3600000, readAt: %s } })"""
    partial, whole, unknown = (tips_of(panel % at) for at in ("2.5 * 3600000", "3 * 3600000", "null"))
    assert ["not complete" in tip for tip in partial] == [False, False, True], json.dumps(partial)
    assert not any("not complete" in tip for tip in whole + unknown)
