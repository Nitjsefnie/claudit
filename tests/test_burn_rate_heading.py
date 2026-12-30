"""The Session Burn Rate heading counts the range's sessions, not only the drawn ones."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.node_run import run_node

ROOT = Path(__file__).resolve().parents[1]

_RENDER = r"""
const fs = require('fs'); const Babel = require('./public/vendor/babel.min.js');
const nop = () => {};
global.React = { useRef: () => ({ current: null }), useState: v => [v, nop], useEffect: nop, useLayoutEffect: nop,
  createElement: (type, props, ...kids) => ({ type, props: props || {}, kids }) };
let label = '';
global.window = { dashboardTheme: {}, modelColors: {}, humanFmt: String, fmtDate: String, timeTicksUTC: () => [],
  Tooltip: nop, useChartA11y: (_, summary) => { label = summary; return {}; }, featureOn: () => true,
  panelLayout: { fitText: t => t } };
require('./src/burn-rate-legend.js');
(0, eval)(Babel.transform(fs.readFileSync('src/burn-rate-panel.jsx', 'utf8'), { presets: ['react'] }).code);
const { drawn, total } = JSON.parse(process.argv[1]);
const sessions = Array.from({ length: drawn }, (_, i) => ({ start: i * 3.6e6 + 1, end: i * 3.6e6 + 1.8e6, requests: 9,
  events: [{ model: 'm', input_tokens: 9, output_tokens: 9, cache_create: 9, cache_read: 9, cost_usd: 1 }] }));
const tree = window.BurnRatePanel({ sessions, totalSessions: total, limitHits: [], windowBoundaries: [],
  range: { start: 0, end: 1.8e9 }, events: [{ requests: 480830 }] });
const text = n => n == null || typeof n === 'boolean' ? '' : Array.isArray(n) ? n.map(text).join('')
  : typeof n === 'object' ? text(n.kids) : String(n);
process.stdout.write(JSON.stringify([text(tree), label]));
"""


@pytest.mark.parametrize(("drawn", "total", "count"), [
    (500, 7456, "500 costliest of 7,456 sessions"),
    (12, 12, "12 sessions"),
    (12, None, "12 sessions"),
])
def test_the_heading_names_the_sessions_it_leaves_out(drawn, total, count):
    result = run_node(["node", "-e", _RENDER, json.dumps({"drawn": drawn, "total": total})],
                      cwd=ROOT, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    heading, label = json.loads(result.stdout)
    assert f"UTC  |  {count}, 480,830 requests" in heading
    assert label == f"scatter, {count}"
