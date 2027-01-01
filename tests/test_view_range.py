"""The ranges of the page: today and this week on its clock, two chosen instants, and a stretch dragged over in a chart."""
from __future__ import annotations

import json

import pytest

from tests.node_run import run_node
from tests.test_context_impact_panel import ROOT, _run
from tests.test_context_panels_selection import _app, needs_node

pytestmark = needs_node
# Thursday 00:30 in Prague, where clocks went forward on Sunday 2026-03-29.
_NOW = "2026-04-01T22:30:00Z"
_SETUP = f"""
const calls = {{}}, listen = on => {{ on.addEventListener = (name, f) => {{ calls[name] = f; }}; on.removeEventListener = name => {{ delete calls[name]; }}; return on; }};
global.window = listen(global); window.TIME_ZONE = 'Europe/Prague'; Date.now = () => Date.parse('{_NOW}');
for (const file of ['human-format', 'dashboard-binning', 'view-range']) require(`./src/${{file}}.js`);
"""


def _node(script: str):
    proc = run_node(["node", "-e", _SETUP + f"console.log(JSON.stringify((() => {{ {script} }})()));"], cwd=ROOT, capture_output=True, text=True, timeout=30, check=False)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_today_and_this_week_begin_at_midnight_and_on_monday_of_the_page_s_clock():
    assert _node("return ['today', 'week', '7d', 'all', 'x..y'].map(window.viewRange.asked);") == [
        "2026-04-01T22:00:00.000Z..", "2026-03-29T22:00:00.000Z..", "7d", "all", "x..y"]
    assert _node("Date.now = () => Date.parse('2026-03-29T12:00:00Z'); return window.viewRange.asked('week');") == "2026-03-22T23:00:00.000Z.."


def test_only_two_instants_in_order_are_a_range():
    good = _node("return ['2026-04-01T10:00Z..', '2026-04-01T10:00Z..2026-04-01T11:00Z'].map(r => [window.viewRange.ends(r), window.viewRange.label(r)]);")
    assert good == [[[1775037600000, None], "since Apr 01 12:00"], [[1775037600000, 1775041200000], "Apr 01 12:00 – Apr 01 13:00"]]
    assert _node("return ['7d', null, '', '..', '..2026-04-01T10:00Z', 'x..', '2026-04-01T10:00Z..x', '2026-04-01T10:00Z..2026-04-01T10:00Z', '1..2..3'].filter(window.viewRange.ends);") == []


@pytest.mark.parametrize(("down", "up", "asked"), [
    (110, 190, ["2026-03-29T22:00:00.000Z..2026-03-30T22:00:00.000Z"]),
    (450, 110, ["2026-03-29T22:00:00.000Z.."]),
    (210, 900, ["2026-03-30T22:00:00.000Z.."]),
    (110, 112, []), (50, 190, []),
], ids=["a-day", "backwards-to-now", "past-the-edge", "a-click", "beside-the-plot"])
def test_dragging_over_a_chart_asks_for_the_whole_buckets_passed_over(down, up, asked):
    """Four days of 100 pixels each, the last one today."""
    out = _node(f"""const asked = [], marks = new Set(); global.document = {{ createElement: () => {{ const mark = {{ style: {{}}, remove: () => marks.delete(mark) }}; return mark; }}, body: {{ append: mark => marks.add(mark) }} }};
      const plot = {{ getAttribute: () => `${{Date.parse('2026-03-29T22:00Z')}} ${{Date.parse('2026-04-01T22:00Z') + 86400000}} 86400000`, getBoundingClientRect: () => ({{ left: 100, right: 500, width: 400, top: 0, bottom: 50, height: 50 }}) }};
      const at = clientX => ({{ button: 0, clientX, clientY: 20, preventDefault() {{}}, target: {{ closest: () => ({{ querySelector: () => plot }}) }} }});
      const stop = window.viewRange.onDrag(listen({{}}), range => asked.push(range));
      calls.mousedown(at({down})); const held = marks.size; calls.mousemove(at({up})); calls.mouseup(at({up})); stop(); return [asked, held, marks.size, Object.keys(calls)];""")
    assert out == [asked, int(down >= 100), 0, []]


def _form(active: str, fields: dict[str, str]):
    loaded = [str(ROOT / "src" / f) for f in ("human-format.js", "dashboard-binning.js", "view-range.js", "app-navigation.jsx")]
    return _run({}, f"""const asked = []; Date.now = () => Date.parse('{_NOW}'); start(createElement(window.RangePicker, {{ active: {json.dumps(active)}, onChange: range => asked.push(range) }}));
      const button = () => all(TREE).find(n => n.type === 'button' && 'aria-expanded' in n.props), named = text(button()); button().props.onClick(); flush();
      const inputs = all(TREE).filter(n => n.type === 'input'), held = Object.fromEntries(inputs.map(n => [n.props.name, n.props.defaultValue])), typed = {{ ...held, ...{json.dumps(fields)} }};
      all(TREE).find(n => n.type === 'form').props.onSubmit({{ preventDefault() {{}}, target: {{ elements: Object.fromEntries(Object.entries(typed).map(([k, value]) => [k, {{ value }}])) }} }}); flush();
      return [named, held, asked, text(all(TREE).find(n => n.props.role === 'alert'))];""", loaded=loaded, ready="")


def test_a_day_alone_is_counted_whole_and_a_wrong_order_is_said():
    empty = {"from": "", "from time": "", "to": "", "to time": ""}
    assert _form("7d", {"from": "2026-03-01", "to": "2026-03-02"}) == ["from … to", empty, ["2026-03-01T00:00:00.000Z..2026-03-03T00:00:00.000Z"], ""]
    held = {"from": "2026-03-01", "from time": "16:05", "to": "", "to time": ""}
    assert _form("2026-03-01T16:05Z..", {"to": "2026-03-01", "to time": "17:00"}) == ["since Mar 01 16:05", held, ["2026-03-01T16:05:00.000Z..2026-03-01T17:00:00.000Z"], ""]
    assert _form("7d", {"from": "2026-03-02", "to": "2026-03-01"})[2:] == [[], '"to" is not after "from"']
    assert _form("7d", {"from": "2026-05-01"})[2:] == [[], '"from" has not come yet']


def test_every_request_of_the_page_names_the_same_two_instants():
    """The window tile prints both ends with their times, and the chart is cut at them."""
    asked, shown, tile, plot = _app(f"""ON.add('summary'); ON.add('usage_timeseries'); ON.add('tool_usage'); ON.add('api_errors'); Date.now = () => Date.parse('{_NOW}'); ANS.traces = {{ models: [] }};
      ANS.dash = {{ bucket_s: 900, range: '2026-04-01T10:05:00.000Z..2026-04-01T11:00:00.000Z', hourly: [10, 11].map(h => ({{ hour: `2026-04-01T${{h}}:07:30Z`, model: 'm-1', input_tokens: 5, cost_usd: 1 }})) }};
      await boot(); urls.length = 0; await pick(ANS.dash.range); const shown = location.search, asked = [...new Set(urls.filter(u => u.includes('range=')).map(u => new URLSearchParams(u.split('?')[1]).get('range')))];
      const tile = text(all(TREE).find(n => String(n.props.className).startsWith('stat ') && text(n).startsWith('window'))), plot = all(TREE).find(n => n.props['data-times']).props['data-times'].split(' ').map(t => t > 1e9 ? new Date(+t).toISOString() : t);
      await pick('today'); return [[asked, urls.at(-1).split('range=')[1].split('&')[0]], shown, tile, plot];""")
    assert asked == [["2026-04-01T10:05:00.000Z..2026-04-01T11:00:00.000Z"], "2026-04-01T00:00:00.000Z.."]
    assert "range=2026-04-01T10%3A05%3A00.000Z.." in shown
    assert tile == "windowApr 01 10:05 – Apr 01 11:00"
    assert plot == ["2026-04-01T10:05:00.000Z", "2026-04-01T11:00:00.000Z", "900000"]
