"""At a phone's width the charts' labels stay apart and the page stays as wide as the screen; under the page's zoom the pointer still finds its bar."""
from __future__ import annotations

import re

import pytest

from tests.test_context_impact_panel import ROOT, _run
from tests.test_context_panels_selection import _APP, SRC, needs_node

_READY = _APP + """const SESSIONS = false; ON.add('usage_timeseries');
  // [left, right] of each label under the plot: 9 px monospace, 5.4 px a character, centred on x.
  const chart = title => all(all(TREE).find(n => n.type === 'svg' && n.props['data-panel'] === title));
  const labels = title => chart(title).filter(n => n.type === 'text' && n.props.textAnchor === 'middle' && /^[A-Z][a-z]{2} [0-9]/.test(text(n)))
    .map(n => [n.props.x - text(n).length * 2.7, n.props.x + text(n).length * 2.7]).sort((a, b) => a[0] - b[0]);
  const phone = () => { observers.forEach(resize => resize([{ contentRect: { width: 346, height: 280 } }])); flush(); };
  ANS.traces = { traces: [] }; ANS.dash = { bucket_s: 86400, hourly: Array.from({ length: 12 }, (_, i) => ({ hour: `2026-${String(i + 1).padStart(2, '0')}-15T12:00:00Z`, model: 'm-1', input_tokens: 5, cost_usd: 1 })) };"""


@needs_node
def test_the_month_labels_of_a_year_do_not_run_into_each_other():
    drawn = _run({}, "await boot(); phone(); return labels('Input Tokens');", loaded=SRC, ready=_READY)
    assert len(drawn) >= 2
    assert [(left, right) for (_, right), (left, _) in zip(drawn, drawn[1:]) if left < right] == []


@needs_node
def test_a_value_ends_inside_its_panel():
    ends = _run({}, """start(createElement(window.HBar, { title: 'T', totalForPct: 9e9, rows: [{ label: 'a-long-model-name', value: 9e9 }, { label: 'b', value: 8.9e9 }] })); phone();
      return chart('T').filter(n => n.type === 'text' && n.props.fontWeight === 'bold' && !n.props['data-role']).map(n => n.props.x + text(n).length * 7);""", loaded=SRC, ready=_READY)
    assert len(ends) == 2 and max(ends) <= 346


@needs_node
def test_the_pointer_finds_the_same_bar_under_the_zoom_of_the_page():
    titles = _run({}, """await boot(); const found = []; for (const zoom of [1, 2.4]) { DOM.currentCSSZoom = zoom;
        const panel = all(TREE).find(n => n.props.onMouseMove && all(n).some(k => k.props['data-panel'] === 'Input Tokens'));
        panel.props.onMouseMove({ clientX: 300 * zoom, clientY: 100 * zoom }); flush(); found.push(all(TREE).filter(n => n.props.className === 'chart-tooltip-title').map(text)); } return found;""", loaded=SRC, ready=_READY)
    assert titles[0] and titles[0] == titles[1]


@needs_node
def test_the_agent_panel_wraps_its_header_when_a_model_name_is_long():
    wraps = _run({}, """ANS.panel = {}; start(createElement(window.CostByAgentPanel, { models: [{ model: 'vendor/a-model-with-a-long-name-0123456789', n: 1 }], project: '', range: 'all', nonce: 0 })); await settle();
      const holds = n => all(n).some(k => k.type === 'select'); return all(TREE).filter(n => n.type === 'div' && n.props.style && n.props.style.justifyContent === 'space-between' && holds(n)).map(n => n.props.style.flexWrap || 'nowrap');""",
                 loaded=[*SRC, str(ROOT / "src/agent-list-caps.js"), str(ROOT / "src/cost-by-agent-panel.jsx")], ready=_READY)
    assert wraps == ["wrap"]


@needs_node
def test_the_agent_panel_splits_its_total_and_folds_its_list_open_and_shut():
    """A range without a cost splits its tokens and draws no cost bars."""
    seen = _run({}, """const row = (agent_type, cost_usd, total_tokens) => ({ agent_type, cost_usd, total_tokens, requests: 1 }), seen = [], toggle = () => all(TREE).find(n => n.type === 'button');
      for (const cost of [1, 0]) { PAYLOAD = () => ({ agents: [row('general-purpose', 5 * cost, 1), row('main session', 3 * cost, 3), ...Array.from({ length: 8 }, (_, i) => row('r' + i, 0, 0.001))], total_cost_usd: 8 * cost, total_tokens: 4 });
        start(createElement(window.CostByAgentPanel, { models: [], project: '', range: 'all', nonce: cost })); await settle(); seen.push(all(TREE).filter(n => n.type === 'span').map(text).find(t => t.startsWith('main session')), text(TREE).includes('Cost by Agent Type')); }
      for (let i = 0; i < 3; i++) { seen.push(text(toggle())); toggle().props.onClick(); flush(); } return seen;""",
                loaded=[*SRC, str(ROOT / "src/agent-list-caps.js"), str(ROOT / "src/cost-by-agent-panel.jsx")], ready=_READY)
    assert seen == ["main session 37.5% · agents 62.5%", True, "main session 75.0% · agents 25.0%", False, "all 10 roles", "show fewer", "all 10 roles"]


@pytest.mark.parametrize(("source", "tables"), [("src/views/cache-view.jsx", 3), ("src/context-growth-view.jsx", 1)])
def test_a_wide_table_scrolls_in_its_own_box(source, tables):
    """As the Page performance table does: a table wider than a phone sits in an element that scrolls sideways."""
    jsx = (ROOT / source).read_text(encoding="utf-8")
    assert len(re.findall(r"<table", jsx)) == len(re.findall(r"<div[^<>]*overflowX: 'auto'[^<>]*>\s*<table", jsx)) == tables
