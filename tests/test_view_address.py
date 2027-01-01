"""The address holds the page, range and project shown, through a sign-in too."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.node_run import run_node
from tests.test_context_panels_selection import _app, needs_node

ROOT = Path(__file__).resolve().parents[1]
_SETUP = r"""
const store = held => ({ getItem: k => k in held ? held[k] : null, setItem: (k, v) => { held[k] = v; }, removeItem: k => { delete held[k]; } });
const [search, local, session] = JSON.parse(process.argv[1]);
global.window = { location: { search }, localStorage: store(local), sessionStorage: store(session) };
"""


def _node(script: str, *args):
    result = run_node(["node", "-e", _SETUP + script, json.dumps(args)], cwd=ROOT, capture_output=True, text=True, check=False)
    return json.loads(result.stdout or json.dumps(result.stderr))


@pytest.mark.parametrize(("search", "local", "session", "shown"), [
    ("", {}, {}, "?range=7d"),
    ("", {"claudit.range": "1d"}, {}, "?range=1d"),
    ("?page=sessions&range=30d&project=-a-b", {"claudit.range": "1d"}, {}, "?page=sessions&range=30d&project=-a-b"),
    ("?page=session&range=all&session=s1", {}, {}, "?page=session&range=all&session=s1"),
    ("?page=nowhere&range=2d", {}, {}, "?range=7d"),
    ("?range=today", {"claudit.range": "1d"}, {}, "?range=today"),
    ("?range=2026-05-04..2026-05-04T14:00Z", {"claudit.range": "1d"}, {}, "?range=2026-05-04T00%3A00%3A00.000Z..2026-05-04T14%3A00%3A00.000Z"),
    ("?range=2026-05-04T14:00Z..2026-05-04T14:00Z", {"claudit.range": "1d"}, {}, "?range=1d"),
    ("", {}, {"claudit.signin.view": "?page=cache&range=all"}, "?page=cache&range=all"),
], ids=["first-time", "last-chosen", "address", "transcript", "unknown", "today", "instants", "empty-stretch", "after-sign-in"])
def test_the_view_comes_from_the_address_then_from_the_last_choice(search, local, session, shown):
    script = "require('./src/view-range.js'); require('./src/view-address.js'); const a = window.viewAddress; console.log(JSON.stringify(a.search(a.read())));"
    assert _node(script, search, local, session) == shown


def test_a_browser_that_refuses_storage_gets_the_default():
    script = """Object.defineProperty(window, 'localStorage', { get() { throw new Error('refused'); } });
    require('./src/view-range.js'); require('./src/view-address.js'); console.log(JSON.stringify(window.viewAddress.read().range));"""
    assert _node(script, "", {}, {}) == "7d"


def test_the_chosen_range_says_that_it_is_chosen():
    script = r"""
    const Babel = require('./public/vendor/babel.min.js');
    global.React = { useState: v => [v, () => {}], createElement: (type, props, ...kids) => ({ type, props, kids: kids.flat() }) };
    require('./src/view-range.js'); (0, eval)(Babel.transform(require('fs').readFileSync('src/app-navigation.jsx', 'utf8'), { presets: ['react'] }).code);
    const buttons = window.RangePicker({ active: '1d' }).kids.filter(k => k.type === 'button');
    console.log(JSON.stringify(buttons.map(b => [b.kids[0], b.props['aria-pressed']])));"""
    assert _node(script, "", {}, {}) == [["24h", True], ["7d", False], ["30d", False], ["90d", False], ["1y", False], ["all", False], ["today", False], ["this week", False]]


@needs_node
def test_a_transcript_in_the_address_is_loaded_and_its_failure_named_under_the_page_heading():
    first, then = _app("""ON.add('inspector'); ANS.dash = { hourly: [] }; visit(0, 0, '?page=session&range=7d&session=s1');
      const page = () => { const main = all(TREE).find(n => n.type === 'main'); return [all(main).filter(n => n.type === 'h1').map(text), text(main)]; };
      const answer = PAYLOAD; PAYLOAD = url => url.includes('/transcript') ? null : answer(url);
      start(createElement(window.App)); const first = page(); await settle(); return [first, page()];""")
    assert first == [["Inspector"], "Inspectorloading…"]
    assert then[0] == ["Inspector"] and "transcript fetch failed: HTTP 500" in then[1]


@needs_node
def test_the_back_button_returns_to_the_range_before():
    chosen, asked = _app("""ANS.dash = dash('m-1'); ANS.traces = { traces: [] }; await boot(); await pick('7d'); const chosen = location.search;
      visit(0, 0, '?range=all'); urls.length = 0; POP.at(-1)(); flush(); await settle(); return [chosen, urls.filter(u => u.startsWith('/api/dashboard'))];""")
    assert chosen == "?range=7d" and len(asked) == 1 and "range=all" in asked[0]
