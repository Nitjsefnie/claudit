from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from tests.node_run import run_node

ROOT = Path(__file__).resolve().parents[1]


def _node(script: str) -> dict:
    proc = run_node(
        ["node", "-e", script], cwd=ROOT, capture_output=True,
        text=True, timeout=30, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_backend_bucket_centers_expand_to_their_full_coverage():
    result = _node(r"""
      const src = require('fs').readFileSync('src/dashboard-shape.js', 'utf8');
      const start = src.indexOf('function backendAggregateRange');
      if (start < 0) throw new Error('backendAggregateRange helper missing');
      const end = src.indexOf('\nfunction backendDashToShape', start);
      global.window = {}; require('./src/human-format.js'); require('./src/dashboard-binning.js');
      eval(src.slice(start, end));
      const hour = 3600000;
      const centers = [{ts: 3 * hour}, {ts: 9 * hour}, {ts: 15 * hour}];
      console.log(JSON.stringify({
        covered: backendAggregateRange(centers, 21600),
        fallback: backendAggregateRange(centers, null),
      }));
    """)
    assert result["covered"] == {"start": 0, "end": 18 * 3_600_000}
    assert result["fallback"] == {
        "start": 3 * 3_600_000,
        "end": 15 * 3_600_000 + 1,
    }


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_backend_adapter_uses_complete_bucket_coverage():
    result = _node(r"""
      global.window = {shortModelName: model => model};
      require('./src/feature-flags.js'); require('./src/human-format.js'); require('./src/dashboard-binning.js'); require('./src/view-range.js');
      const src = require('fs').readFileSync('src/dashboard-shape.js', 'utf8');
      const start = src.indexOf('function backendAggregateRange');
      if (start < 0) throw new Error('backendAggregateRange helper missing');
      const end = src.indexOf('\nwindow.backendDashToShape', start);
      const adapter = eval(src.slice(start, end) + '\n;({backendDashToShape})');
      const hour = 3600000;
      const hourly = [3, 9, 15].map((value, index) => ({
        hour: new Date(value * hour).toISOString(),
        model: 'model', input_tokens: index + 1, output_tokens: 0,
        cache_5m_tokens: 0, cache_1h_tokens: 0,
        cache_read_tokens: 0, cost_usd: 0,
        lines_added: 0, lines_deleted: 0, requests: 1,
        session_count: 0,
      }));
      const dashboard = adapter.backendDashToShape({
        bucket_s: 21600, hourly, sessions: [],
      });
      console.log(JSON.stringify(dashboard.range));
    """)
    assert result == {"start": 0, "end": 18 * 3_600_000}


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_bars_hover_and_the_cumulative_line_share_intervals_capped_to_the_range():
    got = _node(r"""
      const src = require('fs').readFileSync('src/dashboard-charts.jsx', 'utf8'), start = src.indexOf('function boundedTimeIntervals');
      eval(src.slice(start, src.indexOf('\nfunction TimeSeriesPanel', start)));
      const range = {start: 0, end: 10}, built = buildTimeSeriesData([{ts: 1, value: 2}, {ts: 8, value: 3}], range, 6, event => event.value);
      console.log(JSON.stringify({...built, rects: built.bins.map(bin => timeBarRect(bin, range, 60, 400)), x: built.cumPts.map(point => timeX(point.ts, range, 60, 400)),
        indices: [59, 60, 300, 459, 460, 461].map(x => timeBinIndexAtX(built.bins, range, 60, 400, x))}));
    """)
    assert got == {
        "bins": [{"start": 0, "end": 6, "sum": 2, "count": 1}, {"start": 6, "end": 10, "sum": 3, "count": 1}], "total": 5,
        "rects": [{"x": 60, "width": 216}, {"x": 300, "width": 144}], "x": [60, 300, 460], "indices": [-1, 0, 1, 1, 1, -1],
        "cumPts": [{"ts": 0, "v": 0, "binIdx": -1}, {"ts": 6, "v": 2, "binIdx": 0}, {"ts": 10, "v": 5, "binIdx": 1}]}
