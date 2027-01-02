"""The Context Impact by File panel and the HBar row fields it adds, rendered under a stub React."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from tests.node_run import run_node

ROOT = Path(__file__).resolve().parents[1]
LOADED = [str(ROOT / "src" / f) for f in ("dashboard-fetch.js", "human-format.js", "model-group.js", "model-colors.js", "dashboard-charts.jsx", "context-impact-panel.jsx")]

_HARNESS = """
let PAYLOAD = %s; const PROJECT = %s, Babel = require(%s), urls = [], effects = [], live = new Map(), observers = [];
let slots = [], slot = 0, cur = null, dirty = false, ROOT = null, TREE = null;  // the hook slots of the component being rendered; the root and tree of a mounted app
const same = (a, b) => !!a && !!b && a.length === b.length && a.every((v, i) => Object.is(v, b[i]));
const hooks = { useState: init => { const own = slots, i = slot++; if (!(i in own)) own[i] = typeof init === 'function' ? init() : init;
    return [own[i], v => { const next = typeof v === 'function' ? v(own[i]) : v; if (!Object.is(next, own[i])) { own[i] = next; dirty = true; } }]; },
  useMemo: (f, deps) => { const own = slots, i = slot++; if (!own[i] || !same(own[i].deps, deps)) own[i] = { deps, v: f() }; return own[i].v; },
  useRef: init => { const own = slots, i = slot++; return own[i] || (own[i] = { current: init === undefined ? null : init }); },
  useEffect: (f, deps) => { effects.push(f); const own = slots, i = slot++, mine = cur; if (!mine) return; const r = own[i] || (own[i] = {}); if (!same(r.deps, deps)) { r.deps = deps; mine.todo.push([r, f]); } } };
const createElement = (type, props, ...raw) => ({ type, props: props || {}, raw, kids: raw.flat(9).filter(k => k && k !== true) });
Object.assign(globalThis, { window: globalThis, document: { documentElement: {} }, getComputedStyle: () => ({ getPropertyValue: () => '' }), monoAdvancePx: () => 7,
  fetch: async url => { urls.push(url); const body = typeof PAYLOAD === 'function' ? await PAYLOAD(url) : PAYLOAD;
    return { ok: !!body, status: 500, text: async () => JSON.stringify(body), json: async () => body || { detail: 'x' } }; },
  ResizeObserver: class { constructor(cb) { observers.push(cb); } observe() {} disconnect() {} }, deferred: { run: (v, cb) => cb(v) },
  React: { ...hooks, createElement, useId: () => 'i', useLayoutEffect() {}, Fragment: Symbol('fragment') }, });
const compile = file => Babel.transform(require('fs').readFileSync(file, 'utf8'), { presets: [['react', { runtime: 'classic' }]] }).code; %s.forEach(file => (0, eval)(compile(file)));
const mount = type => { const own = []; return props => { [slots, slot] = [own, 0]; return type(props); }; }; const all = node => node.kids ? [node, ...node.kids.flatMap(all)] : [];
const text = node => node.kids ? node.kids.map(text).join('') : String(node); const panel = mount(window.ContextImpactPanel), hbar = mount(window.HBar);
// start(element) mounts a whole tree the way React would: components keep their state and run their effects (children first) while they stay at their place in it.
const DOM = { addEventListener() {}, removeEventListener() {}, getBoundingClientRect: () => ({ left: 0, top: 0, width: 1200, height: 400 }), offsetParent: null };
const unmount = inst => inst.hooks.forEach(h => h && typeof h.stop === 'function' && h.stop());
const expand = (el, path, seen, commit) => {
  if (Array.isArray(el)) return el.map((k, i) => expand(k, path + '.' + (k && k.props && k.props.key != null ? k.props.key : i), seen, commit));
  if (!el || typeof el !== 'object') return el === true ? null : el;
  if (typeof el.type !== 'function') { if (el.props.ref && typeof el.props.ref === 'object') el.props.ref.current = DOM;
    return { type: el.type, props: el.props, kids: el.raw.map((k, i) => expand(k, path + '/' + i, seen, commit)).flat(9).filter(k => k && k !== true) }; }
  let inst = live.get(path); if (inst && inst.type !== el.type) { unmount(inst); inst = null; }
  if (!inst) live.set(path, inst = { type: el.type, hooks: [], todo: [] });
  seen.add(path); [slots, slot, cur] = [inst.hooks, 0, inst]; const out = el.type(el.props); cur = null;
  const mine = inst.todo; inst.todo = []; const res = expand(out, path + '/c', seen, commit); commit.push(...mine); return res; };
const flush = () => { for (let n = 0; n < 30; n++) { dirty = false; const seen = new Set(), commit = []; TREE = expand(ROOT, '', seen, commit);
    for (const [path, inst] of live) if (!seen.has(path)) { unmount(inst); live.delete(path); }
    commit.forEach(([r]) => { if (r.stop) { r.stop(); r.stop = undefined; } }); commit.forEach(([r, f]) => { r.stop = f(); });
    if (!dirty) return TREE; } throw new Error('render loop'); };
const start = element => { ROOT = element; return flush(); }; const settle = async () => { do await new Promise(setImmediate); while (dirty && flush()); };
const instances = name => [...live.values()].filter(inst => inst.type.name === name);
const tree = () => panel({ project: PROJECT, range: '7d', nonce: 0 }); const find = type => all(tree()).find(n => n.type === type);
const facts = () => text(tree()).split('token-requests =')[0]; const click = () => find('button').props.onClick();
const load = async () => { tree(); effects[0](); await new Promise(setImmediate); };
const bars = (draw = () => hbar(find(window.HBar).props)) => { const nodes = all(draw()), rows = nodes.filter(n => n.type === 'g'), tip = nodes.find(n => n.props.tip);
  return { labels: rows.map(g => g.kids[1].kids[0]), values: rows.map(g => text(g.kids.at(-1))),
    parts: rows.map(g => g.kids.filter(k => 'data-hover-target' in k.props).map(k => [k.props.x, k.props.width, k.props.fill])),
    tip: tip && tip.props.tip, hover: i => rows[i].props.onMouseEnter(), }; }; Promise.resolve().then(async () => { %s }).then(out => console.log(JSON.stringify(out)));
"""
_EMPTY = "[text(tree()).includes('in this range · only Claude Code transcripts are counted'), facts(), bars().labels]"


def _run(payload: object, steps: str, project: str = "", loaded: list[str] = LOADED, ready: str = "await load();"):
    script = _HARNESS % (json.dumps(payload), json.dumps(project), json.dumps(str(ROOT / "public/vendor/babel.min.js")), json.dumps(loaded), ready + steps)
    proc = run_node(["node"], input=script, capture_output=True, text=True, timeout=60, check=False)
    assert proc.returncode == 0, proc.stderr or proc.stdout
    return json.loads(proc.stdout)


def _payload(n: int, n_files: int, **over: object) -> dict:
    rows = [{"project": "p-id", "project_name": "atlas", "path": f"src/{'deep/' * 30}f{i}.py", "read_calls": 1200 + i, "read_chars": 3500.4, "instruction_requests": 7, "read_token_requests": (n - i) * 30.0, "instruction_token_requests": (n - i) * 10.0, "total_token_requests": (n - i) * 40.0} for i in range(n)]
    return {"rows": rows, "n_files": n_files, "input_tokens": 10_000, "read_token_requests": 2100.0, "instruction_token_requests": 1230.0, **over}


def test_the_dashboard_mounts_the_panel_for_a_signed_in_backend_page_only():
    view = (ROOT / "src" / "dashboard-view.jsx").read_text(encoding="utf-8")
    assert view.count("<window.ContextImpactPanel") == 1 and "{backendOn && !window.IS_GUEST && window.featureOn('context_impact') && (" in view[:view.index("<window.ContextImpactPanel")][-120:]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_the_header_says_how_much_of_the_window_the_drawn_files_are():
    now = "[bars().labels.length, facts(), text(find('button'))]"
    out = _run(_payload(10, 32_344), f"const shut = {now}; click(); const open = {now}; click(); return {{ shut, open, again: {now}, urls }};")
    tail = " · all files: reads 21.0%, instruction files 12.3% of input"
    assert out["shut"] == [8, "top 8 of 32,344 files carry 62.5% of the impact" + tail, "top 10 files"], out  # 40 * (10 + … + 3) of 3330
    assert out["again"] == out["shut"] and out["urls"] == ["/api/context-impact?range=7d"] and out["open"] == [10, "top 10 of 32,344 files carry 66.1% of the impact" + tail, "show fewer"], out
    assert _run(_payload(9, 9, input_tokens=0), "return [facts(), text(find('button')), bars().values[0]];") == ["top 8 of 9 files carry 52.9% of the impact", "all 9 files", "360"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_a_bar_is_its_two_parts_end_to_end_and_its_tooltip_is_the_row():
    payload = _payload(3, 3)
    payload["rows"][1].update(read_token_requests=0.01, instruction_token_requests=80.0)
    out = _run(payload, "bars().hover(0); const first = bars(); first.hover(1); return { ...first, second: bars().tip.accent };")
    for ((x1, w1, _), (x2, *_)), width in zip(out["parts"], (out["parts"][0][1][1] * 3, 2)):
        assert (x2, w1) == pytest.approx((x1 + w1, width)), out
    assert out["labels"][0].startswith("…") and out["labels"][0].endswith("deep/f0.py") and out["values"][0] == "120 1.20%", out
    assert out["tip"]["accent"] != out["second"] and [part[2] for part in out["parts"][0]] == [out["tip"]["accent"], out["second"]] and out["tip"]["title"] == "atlas: " + payload["rows"][0]["path"]
    assert {key: value for key, value, *_ in out["tip"]["lines"]} == {"project": "atlas", "read calls": "1,200", "characters read": "3,500", "read token-requests": "90", "requests that loaded it": "7", "instruction token-requests": "30", "total token-requests": "120 1.20%"}, out


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_the_panel_follows_the_selected_project_an_empty_window_and_a_failed_refetch():
    out = _run(_payload(1, 1, project="p-id"), "bars().hover(0); return [bars().tip.title, facts(), ...urls];", "p-id")
    assert out == [_payload(1, 1)["rows"][0]["path"], "1 file: reads 21.0%, instruction files 12.3% of input", "/api/context-impact?range=7d&project=p-id"]
    assert _run(_payload(0, 0, input_tokens=0), f"return {_EMPTY};") == [True, "", []]
    drawn = _run(_payload(3, 3), f"return {_EMPTY};")
    assert drawn[1] and drawn[2] and _run(_payload(3, 3), f"PAYLOAD = null; await load(); return {_EMPTY};") == drawn
    assert _run(_payload(3, 3), f"PAYLOAD = null; panel({{ project: PROJECT, range: '30d', nonce: 0 }}); effects.at(-1)(); await new Promise(setImmediate); return {_EMPTY};") == [False, "", []]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_a_row_without_the_new_fields_draws_one_bar_and_keeps_its_tooltip():
    out = _run({}, """const plain = mount(window.HBar), rows = [{ label: 'x'.repeat(90), value: 3, color: 'red' }, { label: 'b', value: 0, segments: [] }];
      const draw = () => plain({ title: 't', rows }); bars(draw).hover(0); return bars(draw);""")
    assert [len(row) for row in out["parts"]] == [1, 1], out
    (_, width, fill), (_, floor, _) = (row[0] for row in out["parts"])
    assert width > floor == 2 and fill == "red" and out["labels"][0].startswith("x") and out["labels"][0].endswith("\u2026") and out["tip"]["lines"] == [["value", "3"], ["share", "100.00%"]], out


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_a_list_that_shrinks_under_the_pointer_keeps_rendering():
    out = _run(_payload(10, 10), """click(); bars().hover(9); const over = bars().tip.title; click();
      const vbar = mount(window.VBar), draw = n => () => vbar({ title: 't', rows: Array(n).fill({ label: 'c', value: 1 }) });
      bars(draw(3)).hover(2); return [over.slice(-5), bars().labels.length, bars(draw(1)).labels.length];""")
    assert out == ["f9.py", 8, 1]
