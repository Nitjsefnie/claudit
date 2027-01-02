"""The Context panels follow the selection on screen: the real App, Dashboard and panels run under the stub React of test_context_impact_panel."""
from __future__ import annotations

import json
import shutil

import pytest

from tests.test_context_impact_panel import ROOT, _run

_FILES = (
    "dashboard-fetch.js human-format.js model-group.js model-colors.js dashboard-shape.js dashboard-summary.jsx ctx-axis.js model-select.js per-turn-stats.js panel-layout.js panel-gating.js cost-by-context.js "
    "dashboard-binning.js dashboard-charts.jsx dashboard-charts-extra.jsx context-growth-comparison.jsx rate-series.js reply-latency-panel.jsx tool-error-panel.jsx api-errors-panel.jsx project-course-panel.jsx dashboard-view.jsx view-range.js view-address.js app.jsx")
SRC = [str(ROOT / "src" / name) for name in _FILES.split()]
# The page's own App with its pickers, summary and perf hooks stubbed; ANS holds each endpoint's answer (null = HTTP 500, a promise = still in flight).
_APP = """
const POP = [], ON = new Set(['sessions', 'context_growth', 'context_comparison', 'live_updates']), ANS = {}, PICK = {}, SSE = [], hourly = model => [{ hour: '2026-01-0' + (1 + model.length) + 'T00:00:00Z', model, input_tokens: 5, cost_usd: 1 }];
PAYLOAD = url => url.startsWith('/api/dashboard') ? ANS.dash : url.startsWith('/api/context-growth/traces') ? ANS.traces : url.startsWith('/api/cost-by-context') ? ANS.cost : url.startsWith('/api/tool') || url.startsWith('/api/reply') || url.startsWith('/api/api-errors') || url.startsWith('/api/project-course') ? ANS.panel : {};
const visit = (_, __, search) => { window.location = { search }; }; visit(0, 0, '?range=all');
Object.assign(window, { history: { pushState: visit, replaceState: visit }, addEventListener: (name, f) => name === 'popstate' && POP.push(f), removeEventListener() {}, BACKEND_URL: '/b', IS_GUEST: false, featureOn: k => ON.has(k), perf: new Proxy({}, { get: () => () => {} }), useFreshness: () => null, ingestChangeSummary: () => '', TopBar: () => null,
  RangePicker: p => (PICK.range = p.onChange, null), ProjectPicker: () => null, OverviewStatus: () => null, EventSource: class { addEventListener(_, f) { SSE.push(f); } removeEventListener() {} close() {} } });
const boot = async () => { start(createElement(window.App)); await settle(); };
const pick = async range => { PICK.range(range); await settle(); };
const refresh = async () => { SSE.at(-1)({}); await settle(); };
const view = () => ({ legend: all(TREE).filter(n => n.type === 'label').map(text), medians: all(TREE).filter(n => n.type === 'polyline' && n.props.strokeWidth === '2').length,
  note: ['no data loaded', 'no sessions in range'].filter(t => text(TREE).includes(t)) });
const tooltip = () => ({ box: all(TREE).some(n => n.props.className === 'chart-tooltip'), crosshair: all(TREE).some(n => n.type === 'line' && n.props.strokeDasharray === '2,3'),
  column: all(TREE).some(n => n.props.fillOpacity === 0.12) });
const hover = () => { const move = all(TREE).find(n => n.props.onMouseMove).props.onMouseMove;
  for (const y of [60, 100, 140, 180, 220, 260]) { move({ clientX: 600, clientY: y, currentTarget: DOM }); flush(); if (tooltip().box) return; } };
const dash = model => ({ hourly: hourly(model), ...(SESSIONS ? { sessions: [{ session_id: 's-' + model, model, start_ts: 1, end_ts: 2, requests: 1 }] } : {}) });
// The endpoint's answer for conversations of these models, each of the same turns.
const curves = (turns, ...names) => ({ models: [...new Set(names)].map(model => { const n = names.filter(m => m === model).length, v = [0, ...turns];
  return { model, count: n, peak: Math.max(...v), turns: v.map((_, i) => i), median: v, p25: v, p75: v, p90: v, active: v.map(() => n) }; }) });
const hold = () => { let release; const promise = new Promise(r => { release = r; }); return { promise, release }; };
"""


needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
NONE = {"legend": [], "medians": 0}


def _drawn(name: str | None, note: str | None = None) -> dict:
    return {**({"legend": [f"{name}(1)"], "medians": 1} if name else NONE), "note": [note] if note else []}


def _app(steps: str, sessions: bool = False):
    return _run({}, steps, loaded=SRC, ready=_APP + f"const SESSIONS = {str(sessions).lower()};")


@needs_node
@pytest.mark.parametrize("sessions", [False, True])
def test_a_new_selection_whose_requests_fail_draws_nothing_from_the_selection_before(sessions):
    first, failed, loading, fallback, empty, refreshed, traced = _app("""
      ANS.dash = dash('hm-1'); ANS.traces = { models: [] }; await boot(); const first = view();
      ANS.dash = null; ANS.traces = null; await pick('7d'); const failed = view(); await refresh(); const refreshed = view();
      const d = hold(), t = hold(); ANS.dash = d.promise; ANS.traces = t.promise; await pick('30d'); const loading = view();
      d.release(dash('hm-3')); t.release(null); await settle(); const fallback = view();
      ANS.dash = null; ANS.traces = { models: [] }; await pick('90d'); const empty = view(); ANS.traces = curves([10, 20], 'tm-1'); await pick('365d'); return [first, failed, loading, fallback, empty, refreshed, view()];""", sessions)
    assert first == (_drawn(None, "no sessions in range") if sessions else _drawn("hm-1"))
    assert failed == refreshed == loading == _drawn(None, "no data loaded")
    assert fallback == (_drawn(None, "no data loaded") if sessions else _drawn("hm-3"))
    assert empty == _drawn(None, "no sessions in range")
    assert traced == _drawn("tm-1")


@needs_node
@pytest.mark.parametrize("held, name", [("events: [{ session_id: 'e1', model: 'em-1', ts: 1, input_tokens: 5 }]", "em-1"), ("events: [], realSessions: [{ session_id: 's1', model: 'sm-1', turns: [{ t: 0, ctx: 10 }, { t: 1, ctx: 20 }] }]", "sm-1")])
def test_the_panel_stops_drawing_a_held_payload_the_moment_it_is_marked_stale(held, name):
    drawn, stale = _app(f"""ANS.traces = {{ models: [] }}; const props = payloadStale => ({{ {held}, project: '', range: 'all', nonce: 0, payloadStale }});
      start(createElement(window.ContextGrowthPanel, props(false))); await settle(); const held = view(); start(createElement(window.ContextGrowthPanel, props(true))); return [held, view()];""")
    assert drawn == _drawn(name) and stale == _drawn(None, "no sessions in range")


@needs_node
@pytest.mark.parametrize("traces, name", [("curves([10, 20, 30], 'tm-1')", "tm-1"), ("curves([])", "hm-1")])
def test_a_failed_live_refresh_of_the_same_selection_keeps_the_drawing(traces, name):
    first, after = _app(f"""ANS.dash = dash('hm-1'); ANS.traces = {traces}; await boot(); const first = view();
      ANS.dash = null; ANS.traces = null; await refresh(); return [first, view()];""")
    assert first == after == _drawn(name)


@needs_node
def test_ticking_a_model_drops_the_tooltip_with_its_crosshair_and_column_but_a_render_without_one_keeps_it():
    out = _app("""ANS.dash = dash('hm-1'); ANS.traces = curves([10, 20, 30], 'tm-1', 'tm-1', 'tm-2', 'tm-2', 'tm-3'); await boot();
      const boxes = () => all(TREE).filter(n => n.type === 'input' && n.props.type === 'checkbox'), before = boxes().map(n => n.props.checked); hover(); const hovered = tooltip();
      all(TREE).find(n => n.type === 'button' && text(n).startsWith('sessions')).props.onClick(); flush(); const chip = tooltip();
      observers.forEach(resize => resize([{ contentRect: { width: 900 } }])); flush(); const resized = tooltip();
      boxes()[2].props.onChange(); flush(); const ticked = tooltip(); return [before, hovered, chip, resized, ticked, boxes().map(n => n.props.checked)];""")
    shown, gone = {"box": True, "crosshair": True, "column": True}, {"box": False, "crosshair": False, "column": False}
    assert out == [[True, True, False], shown, shown, shown, gone, [True, True, True]]


_PANELS = "const panels = () => [...instances('ContextGrowthPanel'), ...instances('CostByContextPanel')], totals = () => all(TREE).filter(n => n.type === 'text' && text(n).startsWith('Total:')).map(text);"


@needs_node
@pytest.mark.parametrize("first", ["{ hourly: [] }", "null"])
def test_a_live_refresh_of_an_empty_range_keeps_the_context_panels_and_their_answer(first):
    out = _app(_PANELS + f"const FIRST = {first};" + """
      const d = hold(); ANS.dash = d.promise; ANS.traces = { models: [] }; ANS.cost = { buckets: [], total_cost_usd: 0, total_tokens: 0 };
      await boot(); const unresolved = panels().length; d.release(FIRST); await settle(); const mounted = panels(), answered = [text(TREE).includes('no sessions in range'), totals()];
      const again = hold(); ANS.dash = again.promise; ANS.traces = null; ANS.cost = null; await refresh(); const reloading = panels().map((p, i) => p === mounted[i]);
      again.release({ hourly: [] }); await settle(); return [unresolved, mounted.length, answered, reloading, panels().map((p, i) => p === mounted[i]), text(TREE).includes('no data loaded'), text(TREE).includes('no sessions in range'), totals()];""")
    assert out == [0, 3, [True, ["Total: $0.00", "Total: 0"]], [True] * 3, [True] * 3, False, True, ["Total: $0.00", "Total: 0"]], out


@needs_node
def test_the_cost_panel_stays_hidden_for_a_range_that_cost_nothing():
    out = _app(_PANELS + """ON.add('summary'); ANS.traces = { models: [] }; ANS.cost = { buckets: [] };
      ANS.dash = { hourly: [{ hour: '2026-01-01T00:00:00Z', model: 'hm-1', input_tokens: 5, cost_usd: 0 }] }; await boot(); const free = instances('CostByContextPanel').length;
      ANS.dash = { hourly: hourly('hm-1') }; await refresh(); return [free, instances('CostByContextPanel').length];""")
    assert out == [1, 2], out


_ROWS = [(day, name) for day in ("2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z") for name in ("m-1", "m-2")]
_BOX0, _TICK_TOOL, _CHIP = "boxes()[0].props.onChange()", "boxes().at(-1).props.onChange()", "button('per-tool').props.onClick()"
_SIBLINGS = {
    "ToolUsagePanel": ({"bucket_s": 86400, "buckets": [{"ts": d, "tool": t, "n": n} for d, ts in (("2026-01-01T00:00:00Z", (3, 2, 1)), ("2026-01-02T00:00:00Z", (2, 2, 2))) for t, n in zip(("Read", "Edit", "Bash"), ts)]},
                       [_BOX0, "button('none').props.onClick()"]),
    "ReplyLatencyPanel": ({"bucket_s": 86400, "outliers": [], "bands": [{"ts": d, "model": m, "n": 9, "p10": 1, "p50": 4, "p90": 16} for d, m in _ROWS]}, [_BOX0]),
    "ToolErrorRatePanel": ({"bucket_s": 86400, "buckets": [{"ts": d, "model": m, "tool": t, "n_total": 10, "n_error": 2} for d, m in _ROWS for t in ("Read", "Edit")]}, [_BOX0, _TICK_TOOL, _CHIP]),
    "ApiErrorsPanel": ({"bucket_s": 86400, "range": "all", "buckets": [{"ts": d, "kind": k, "n": 3} for d, _ in _ROWS[::2] for k in ("connection_lost", "unknown")]}, [_BOX0]),
}


@needs_node
@pytest.mark.parametrize("panel", _SIBLINGS)
def test_ticking_a_tool_or_model_drops_the_tooltip_with_its_marks_but_a_render_without_one_keeps_it(panel):
    answer, actions = _SIBLINGS[panel]
    out = _app(f"""ANS.panel = {json.dumps(answer)}; start(createElement(window.{panel}, {{ models: [], project: '', range: 'all', nonce: 0 }})); await settle();
      const boxes = () => all(TREE).filter(n => n.type === 'input' && n.props.type === 'checkbox'), button = label => all(TREE).find(n => n.type === 'button' && text(n).startsWith(label));
      const act = [{", ".join("() => " + a for a in actions)}], out = [];
      hover(); const hovered = tooltip(); observers.forEach(resize => resize([{{ contentRect: {{ width: 900 }} }}])); flush(); const resized = tooltip();
      for (const step of act) {{ hover(); const before = tooltip(); step(); flush(); out.push([before, tooltip()]); }} return [hovered, resized, out];""")
    hovered, resized, out = out
    gone = {"box": False, "crosshair": False, "column": False}
    assert hovered["box"] and (hovered["crosshair"] or hovered["column"]) and resized == hovered, out
    assert [after for _, after in out] == [gone] * len(actions) and all(before["box"] for before, _ in out), out
