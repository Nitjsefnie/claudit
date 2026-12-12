"""The Context Impact by File panel and the HBar row fields it adds, rendered under a stub React."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from tests.node_run import run_node

ROOT = Path(__file__).resolve().parents[1]
LOADED = [str(ROOT / p) for p in ("public/vendor/babel.min.js", "src/dashboard-fetch.js", "src/human-format.js", "src/model-group.js",
                                  "src/agent-list-caps.js", "src/dashboard-charts.jsx", "src/context-impact-panel.jsx")]

# steps(m) drives the mount and returns what the test reads; m.hbar() renders the HBar the panel mounted.
_HARNESS = """
const [babel, ...files] = %s, Babel = require(babel), urls = [];
globalThis.window = globalThis; globalThis.document = { documentElement: {} }; globalThis.getComputedStyle = () => ({ getPropertyValue: () => '' }); globalThis.monoAdvancePx = () => 7;
globalThis.fetch = url => { urls.push(url); return Promise.resolve({ ok: true, json: () => Promise.resolve(PAYLOAD) }); };
let slots = [], slot = 0, effects = []; const useState = init => { const own = slots, i = slot++; if (!(i in own)) own[i] = init; return [own[i], v => { own[i] = typeof v === 'function' ? v(own[i]) : v; }]; };
globalThis.React = { useState, useRef: () => ({ current: null }), useId: () => 'i', useMemo: f => f(), useLayoutEffect() {}, useEffect: f => effects.push(f),
  createElement: (type, props, ...kids) => ({ type, props: props || {}, kids: kids.flat(9).filter(k => k && k !== true) }) };
for (const f of files) (0, eval)(Babel.transform(require('fs').readFileSync(f, 'utf8'), { presets: [['react', { runtime: 'classic' }]] }).code);
const mount = (type, props) => { const own = []; return (next = props) => { [slots, slot] = [own, 0]; return type(next); }; };
const all = (n, out = []) => { if (n.kids) { out.push(n); n.kids.forEach(k => all(k, out)); } return out; }, text = n => n.kids ? n.kids.map(text).join('') : String(n);
const read = draw => { const tree = all(draw()); return { labels: tree.filter(n => 'data-hbar-label' in n.props).map(n => text({ kids: n.kids.filter(k => !k.kids) })),
  bars: tree.filter(n => n.type === 'g').map(g => g.kids.filter(k => 'data-hover-target' in k.props).map(k => [k.props.x, k.props.width, k.props.fill])),
  values: tree.filter(n => n.type === 'text' && n.props.fontWeight === 'bold').slice(1).map(text),
  tip: i => { tree.filter(n => n.type === 'g')[i].props.onMouseEnter(); return all(draw()).find(n => n.props.tip).props.tip; } }; };
const draw = mount(window.ContextImpactPanel, { project: PROJECT, range: '7d', nonce: 0 }), find = type => all(draw()).find(n => n.type === type), bars = mount(window.HBar);
const m = { text: () => text(draw()), button: () => find('button'), facts: () => m.text().split('token-requests =')[0], hbar: () => { const { props } = find(window.HBar); return read(() => bars(props)); } }, before = m.text(); effects.forEach(f => f());
setImmediate(() => console.log(JSON.stringify((() => { %s })())));
"""


def _run(payload: object, project: str, steps: str):
    script = f"const PAYLOAD = {json.dumps(payload)}, PROJECT = {json.dumps(project)};" + _HARNESS % (json.dumps(LOADED), steps)
    proc = run_node(["node"], input=script, capture_output=True, text=True, timeout=60, check=False)
    assert proc.returncode == 0, proc.stderr or proc.stdout
    return json.loads(proc.stdout)


def test_the_dashboard_mounts_the_panel_for_a_signed_in_backend_page_only():
    view = (ROOT / "src" / "dashboard-view.jsx").read_text(encoding="utf-8")
    assert view.count("<window.ContextImpactPanel") == 1
    assert "{backendOn && !window.IS_GUEST && window.featureOn('context_impact') && (" in view[:view.index("<window.ContextImpactPanel")][-120:]


def _payload(n: int, n_files: int) -> dict:
    rows = [{"project": "p-id", "project_name": "atlas", "path": f"src/{'deep/' * 30}f{i}.py", "read_calls": 1200 + i, "read_chars": 3500.4,
             "read_token_requests": (n - i) * 30.0, "instruction_requests": 7, "instruction_token_requests": (n - i) * 10.0,
             "total_token_requests": (n - i) * 40.0} for i in range(n)]
    return {"rows": rows, "n_files": n_files, "input_tokens": 10_000, "read_token_requests": 2100.0, "instruction_token_requests": 1230.0}


pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not available")


def test_the_header_says_how_much_of_the_window_the_drawn_files_are():
    out = _run(_payload(10, 32_344), "", """
      const now = () => { const h = m.hbar(); return [h.labels.length, m.facts(), m.button() && text(m.button())]; };
      const shut = now(); m.button().props.onClick(); const open = now(); m.button().props.onClick(); return { shut, open, again: now(), urls };""")
    tail = " \u00b7 all files: reads 21.0%, instruction files 12.3% of input"
    assert out["shut"] == [8, "top 8 of 32,344 files carry 62.5% of the impact" + tail, "top 10 files"], out  # 40 * (10 + … + 3) of 3330
    assert out["open"] == [10, "top 10 of 32,344 files carry 66.1% of the impact" + tail, "show fewer"], out
    assert out["again"] == out["shut"] and out["urls"] == ["/api/context-impact?range=7d"], out
    assert _run({**_payload(9, 9), "input_tokens": 0}, "", "return [m.facts(), text(m.button()), m.hbar().values[0]];") == ["top 8 of 9 files carry 52.9% of the impact", "all 9 files", "360"]


def test_a_bar_is_its_two_parts_end_to_end_and_its_tooltip_is_the_row():
    out = _run(_payload(3, 3), "", "const h = m.hbar(); return { bars: h.bars[0], label: h.labels[0], tip: h.tip(0), button: !!m.button(), before };")
    ((x1, w1, read), (x2, w2, instruction)), tip = out["bars"], out["tip"]
    assert read != instruction and x2 == pytest.approx(x1 + w1) and w1 == pytest.approx(3 * w2)
    assert out["label"].startswith("…") and out["label"].endswith("deep/f0.py"), out
    assert tip["title"] == "atlas: " + _payload(3, 3)["rows"][0]["path"] and [line[:2] for line in tip["lines"]] == [
        ["value", "120 (1.2%)"], ["project", "atlas"], ["read calls", "1,200"], ["characters read", "3,500"], ["read token-requests", "90"],
        ["requests that loaded it", "7"], ["instruction token-requests", "30"], ["total token-requests", "120"]], out
    assert not out["button"] and "no reads" not in out["before"], out


def test_a_selected_project_is_not_repeated_in_the_label_and_an_empty_window_says_so():
    out = _run({**_payload(1, 1), "project": "p-id"}, "p-id", "return { tip: m.hbar().tip(0).title, facts: m.facts(), urls };")
    assert out == {"facts": "1 file: reads 21.0%, instruction files 12.3% of input", "tip": _payload(1, 1)["rows"][0]["path"], "urls": ["/api/context-impact?range=7d&project=p-id"]}
    assert _run({**_payload(0, 0), "input_tokens": 0}, "", "return [m.text().includes('no reads or instruction files in this range'), m.facts(), m.hbar().labels];") == [True, "", []]


def test_a_row_without_the_new_fields_draws_one_bar_and_keeps_its_tooltip():
    out = _run({}, "", """const plain = { title: 't', rows: [{ label: 'x'.repeat(90), value: 3, color: 'red' }, { label: 'b', value: 0, segments: [] }] };
      const h = read(mount(window.HBar, plain)); return { bars: h.bars.map(b => b.map(r => r.slice(1))), label: h.labels[0], tip: h.tip(0).lines };""")
    assert out["bars"][0][0][1] == "red" and [len(b) for b in out["bars"]] == [1, 1] and out["bars"][1][0][0] == 2, out
    assert out["label"].startswith("x") and out["label"].endswith("…") and out["tip"] == [["value", "3"], ["% of bar", "100.00%"]], out


def test_a_list_that_shrinks_under_the_pointer_keeps_rendering():
    out = _run(_payload(10, 10), "", """m.button().props.onClick(); const over = m.hbar().tip(9).title; m.button().props.onClick();
      const columns = mount(window.VBar), draw = n => read(() => columns({ title: 't', rows: Array(n).fill({ label: 'c', value: 1 }) }));
      draw(3).tip(2); return { over, left: m.hbar().labels.length, columns: draw(1).bars.length };""")
    assert out["over"].endswith("f9.py") and (out["left"], out["columns"]) == (8, 1), out
