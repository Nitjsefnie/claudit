"""The Session Burn Rate heading counts the range's sessions, not only the drawn ones."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.node_run import run_node

_RENDER = r"""
const fs = require('fs'), Babel = require('./public/vendor/babel.min.js'), nop = () => {}; let label;
global.React = { useRef: () => ({}), useState: v => [v, nop], useEffect: nop, useLayoutEffect: nop,
  createElement: (type, props, ...kids) => kids };
global.window = { dashboardTheme: {}, dashboardCol: {}, modelColors: {}, humanFmt: String, fmtDate: String, fmtDateRange: () => '', timeTicksUTC: () => [],
  useChartA11y: (_, summary) => { label = summary; return {}; }, featureOn: () => true, panelLayout: { fitText: t => t } };
require('./src/burn-rate-legend.js');
(0, eval)(Babel.transform(fs.readFileSync('src/burn-rate-panel.jsx', 'utf8'), { presets: ['react'] }).code);
const [drawn, totalSessions] = JSON.parse(process.argv[1]);
const sessions = Array.from({ length: drawn }, (_, i) => ({ start: i * 3.6e6, end: i * 3.6e6 + 1.8e6, events: [{ model: 'm', cost_usd: 1 }] }));
const tree = window.BurnRatePanel({ sessions, totalSessions, limitHits: [], windowBoundaries: [], events: [{ requests: 480830 }] });
console.log(JSON.stringify([tree.flat(Infinity).join(' '), label]));
"""


@pytest.mark.parametrize(("drawn", "total", "count"), [
    (500, 7456, "500 costliest of 7,456 sessions"), (12, 12, "12 sessions"), (12, None, "12 sessions")])
def test_the_heading_names_the_sessions_it_leaves_out(drawn, total, count):
    result = run_node(["node", "-e", _RENDER, json.dumps([drawn, total])], cwd=Path(__file__).resolve().parents[1],
                      capture_output=True, text=True, check=False)
    heading, label = json.loads(result.stdout or result.stderr)
    assert f"UTC  |  {count}, 480,830 requests" in heading and label == f"scatter, {count}"
