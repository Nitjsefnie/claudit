"""The page's zone: display buckets on its clock, in Postgres and in Python alike."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from tests.node_run import run_node
from tests.test_context_panels_selection import needs_node
from tests.test_api import _app_with_data_fixture  # pylint: disable=unused-import
from backend import buckets, db
from backend.constants import LATENCY_BUCKETS, WEEK_S

_ZONES = ("UTC", "Europe/Prague", "America/New_York", "Asia/Kolkata", "Australia/Lord_Howe", "Pacific/Chatham",
          "America/Sao_Paulo")
# Both clock changes of each zone of 2018 or 2026 above, and one before 1970.
_DAYS = ("1960-03-31", "2018-02-17", "2018-11-04", "2026-03-08", "2026-03-29", "2026-04-04", "2026-10-03",
         "2026-10-25", "2026-11-01")


_ROOT = Path(__file__).resolve().parents[1]


def _js(zone: str, value: str, expression: str) -> Any:
    """`expression` of `$` on a page of `zone`."""
    script = f"""
      const fs = require('fs');
      global.window = {{ TIME_ZONE: '{zone}', monoAdvancePx: () => 0 }};
      require('./src/human-format.js'); require('./src/dashboard-binning.js');
      const src = fs.readFileSync('src/dashboard-charts.jsx', 'utf8');
      const cut = (from, to) => src.slice(src.indexOf('function ' + from), src.indexOf(to));
      const boundedTimeIntervals = eval('(' + cut('boundedTimeIntervals', '\\nfunction buildTimeSeriesData') + ')');
      window.timeTicks = eval('(' + cut('timeTicks', '\\n// The pointer') + ')');
      const $ = {value};
      console.log(JSON.stringify({expression}));"""
    proc = run_node(["node", "-e", script], cwd=_ROOT, capture_output=True, text=True, timeout=30, check=False)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def _days(monkeypatch: pytest.MonkeyPatch, zone: str, first: str, n: int) -> list[str]:
    monkeypatch.setattr(buckets, "ZONE", ZoneInfo(zone))
    starts = [buckets.start_of(datetime.fromisoformat(first), 86400)]
    while len(starts) < n:
        starts.append(buckets.start_after(starts[-1], 86400))
    return [start.isoformat() for start in starts]


def test_days_begin_at_local_midnight_across_both_clock_changes(monkeypatch):
    """The day of a change is 23 or 25 hours long."""
    assert _days(monkeypatch, "Europe/Prague", "2026-03-28T12:00Z", 4) == [
        "2026-03-27T23:00:00+00:00", "2026-03-28T23:00:00+00:00", "2026-03-29T22:00:00+00:00", "2026-03-30T22:00:00+00:00"]
    assert _days(monkeypatch, "Europe/Prague", "2026-10-24T12:00Z", 4) == [
        "2026-10-23T22:00:00+00:00", "2026-10-24T22:00:00+00:00", "2026-10-25T23:00:00+00:00", "2026-10-26T23:00:00+00:00"]


@pytest.mark.db
@pytest.mark.parametrize("zone", _ZONES)
def test_python_and_postgres_name_the_same_bucket(app_with_data, monkeypatch, zone):  # pylint: disable=unused-argument
    """A scoped rebuild finds its buckets in Python, a full one in Postgres."""
    monkeypatch.setattr(buckets, "ZONE", ZoneInfo(zone))
    stamps = [datetime.fromisoformat(f"{day}T00:00Z") + timedelta(minutes=15 * i) for day in _DAYS for i in range(-96, 192)]
    with db.viz_conn() as conn:
        for width in (*LATENCY_BUCKETS, WEEK_S):
            rows = conn.execute(db.sql_text(
                f"SELECT ts, {buckets.start_sql('ts', width)} FROM unnest(%s::timestamptz[]) t(ts)"), (stamps,)).fetchall()
            wrong = [(str(ts), str(start), str(own)) for ts, start in rows
                     if (own := buckets.start_of(ts, width)) != start.astimezone(timezone.utc)]
            assert not wrong, (width, wrong[:5])


@needs_node
def test_the_page_draws_the_backend_s_buckets():
    """Its bins and tooltips find a bucket's edges by themselves."""
    stamps = [datetime.fromisoformat(f"{day}T00:00Z") + timedelta(minutes=30 * i) for day in _DAYS for i in range(-48, 96)]
    for zone in _ZONES:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(buckets, "ZONE", ZoneInfo(zone))
            expected = [[int(buckets.start_of(ts, width).timestamp()) * 1000 for ts in stamps] for width in (*LATENCY_BUCKETS, WEEK_S)]
        got = _js(zone, f"{[int(ts.timestamp()) * 1000 for ts in stamps]}", f"{[*LATENCY_BUCKETS, WEEK_S]}.map(s => $.map(ts => window.bucketStart(ts, s * 1000)))")
        assert got == expected, zone


@needs_node
@pytest.mark.parametrize(("first", "labels"), [
    ("2026-03-27T23:00Z", ["Mar 29", "Mar 30", "Mar 31", "Apr 1"]), ("2026-10-23T22:00Z", ["Oct 25", "Oct 26", "Oct 27", "Oct 28"])])
def test_bins_and_ticks_step_over_a_clock_change(first, labels):
    """A day of 23 or 25 hours is one bin, and its tick stands at its midnight."""
    day = 86_400_000
    bins, ticks = _js("Europe/Prague", f"Date.parse('{first}')", f"""(() => {{
      const end = window.bucketEnd($ + 3 * {day}, {day});
      return [boundedTimeIntervals({{ start: $, end }}, {day}), window.timeTicks($, end)]; }})()""")
    assert len(bins) == 4 and [b["end"] for b in bins] == [t["ts"] for t in ticks]
    assert [t["label"] for t in ticks] == labels


@needs_node
def test_hour_ticks_name_the_local_clock_once_each():
    ticks = _js("Europe/Prague", "Date.parse('2026-03-29T00:00Z')", "window.timeTicks($, $ + 4 * 3600_000).map(t => t.label)")
    assert ticks == ["01:00", "03:00", "04:00", "05:00", "06:00"]
