"""The API Errors panel, run inside the page's own App under the stub React of test_context_impact_panel."""
from __future__ import annotations

import pytest

from backend import error_records
from tests.test_context_impact_panel import ROOT
from tests.test_context_panels_selection import _app, needs_node

# Draws ANS.panel in the App with only this panel on; bars come as [x, y, width, height, fill], in the order painted.
_DRAW = """
ON.clear(); ON.add('api_errors'); window.ProjectPicker = p => (PICK.project = p.onChange, null); Date.now = () => Date.UTC(2026, 0, 3); const DAY = 864e5, at = d => new Date(Date.UTC(2026, 0, d, 12)).toISOString(), b = (d, kind, n) => ({ ts: at(d), kind, n });
const body = (buckets, more) => ({ range: 'all', project: null, bucket_s: 86400, buckets, ...more });
const draw = async (buckets, more) => { live.clear(); ANS.panel = buckets && body(buckets, more); await boot(); return shot(); };
const tagged = type => all(TREE).filter(n => n.type === type), byRole = role => all(TREE).find(n => n.props['data-role'] === role);
const axis = i => (tagged('g').filter(n => n.props['data-role'] === 'axis')[i] || { kids: [] }).kids, mouse = () => all(TREE).find(n => n.props.onMouseMove).props;
const bars = () => tagged('rect').filter(n => 'data-error-kind' in n.props).map(({ props: p }) => [p.x, p.y, p.width, p.height, p.fill]);
const shot = () => ({ bars: bars(), plot: byRole('plot') && ['x', 'y', 'width', 'height'].map(k => byRole('plot').props[k]), note: ['no data loaded', 'no API errors in range'].filter(t => text(TREE).includes(t)),
  head: (text(TREE).match(/[\\d,]+ errors? · [\\d,]+ lost responses?/) || [null])[0], legend: tagged('label').map(text), ticked: tagged('input').map(n => n.props.checked), ticks: axis(0).map(text), days: axis(1).map(n => [text(n), n.props.x]),
  rows: tagged('tr').slice(1).map(r => r.kids.map(text)), buttons: tagged('button').map(text) });
const press = async label => { tagged('button').find(n => text(n).startsWith(label)).props.onClick(); await settle(); };
const tipAt = x => { mouse().onMouseMove({ clientX: x, clientY: 100, currentTarget: DOM }); flush(); return tip(); };
const tip = () => { const box = all(TREE).find(n => n.props.className === 'chart-tooltip'); return box ? box.kids[0].kids.map(n => n.kids.map(text)) : null; };
const tick = i => { tagged('input')[i].props.onChange(); flush(); };
"""
_UNKNOWN = """const g = (i, more) => ({ record: 'assistant', error: 'new', api_error: null, api_error_status: null, api_error_type: null, text: 't' + i, n: i + 1,
  first_ts: '2026-01-01T08:00:00+00:00', last_ts: '2026-01-02T09:30:00+00:00', session_id: 'session-number-' + i, project: 'p-id', project_name: 'atlas', ...more });"""


def _panel(steps: str):
    return _app(_DRAW + _UNKNOWN + steps)


@needs_node
def test_a_bucket_stacks_its_kinds_each_in_its_own_colour_over_the_lost_responses_and_spans_its_own_time():
    every = sorted({row.kind for row in error_records.KINDS} | {error_records.UNKNOWN})
    out, each = _panel(f"return [await draw([b(1, 'unknown', 1), b(1, 'rate_limit', 2), b(1, 'brand_new', 1), b(3, 'connection_lost', 4), b(3, 'unknown', 4)]), await draw({every}.map(k => b(1, k, 1)))];")
    x, y, w, h = out["plot"]
    assert out["legend"] == ["lost response(4)", "account rate limit(2)", "unknown(5)", "brand new(1)"] and out["head"] == "12 errors · 4 lost responses", out
    first, second = out["bars"][:3], out["bars"][3:]
    for stack, parts, day in ((first, (1, 1, 2), 0), (second, (4, 4), 2)):
        bottoms = [rect[1] + rect[3] for rect in stack]
        assert [rect[3] for rect in stack] == pytest.approx([h * n / 8 for n in parts]) and bottoms[-1] == pytest.approx(y + h), out
        assert bottoms[:-1] == pytest.approx([rect[1] for rect in stack[1:]]), out  # each part rests on the next one painted
        assert all(rect[0] + rect[2] / 2 == pytest.approx(x + w * (day + 0.5) / 3) and rect[2] == pytest.approx(w / 3 * 0.9) for rect in stack), out
    assert second[-1][4] == "var(--err)" and len({rect[4] for rect in out["bars"]}) == 4 and out["ticks"] == ["0", "2", "4", "6", "8"], out
    assert [day for day, _ in out["days"]] == ["Jan 2", "Jan 3", "Jan 4"] and [at for _, at in out["days"]] == pytest.approx([x + w * n / 3 for n in (1, 2, 3)]), out
    assert len(set(each["legend"])) == len({rect[4] for rect in each["bars"]} - {"var(--fg-2)"}) == len(every), each  # an unlisted kind is drawn var(--fg-2)


@needs_node
def test_unticking_a_kind_rescales_what_is_left_and_leaves_the_header_alone():
    before, after, none = _panel("const full = await draw([b(1, 'connection_lost', 3), b(1, 'rate_limit', 5000)]); tick(1); const one = shot(); tick(0); return [full, one, shot()];")
    assert [rect[3] for rect in before["bars"]][1] == 2 and before["bars"][1][1] + 2 == pytest.approx(before["plot"][1] + before["plot"][3]), before  # three of 5003 stay visible
    assert [rect[1::2] for rect in after["bars"]] == [before["plot"][1::2]] and after["ticks"] == ["0", "1", "2", "3"] and none["bars"] == [], after
    assert [s["ticked"] for s in (before, after, none)] == [[True, True], [True, False], [False, False]]
    assert {tuple(s["legend"]) + (s["head"],) for s in (before, after, none)} == {("lost response(3)", "account rate limit(5,000)", "5,003 errors · 3 lost responses")}


@needs_node
def test_the_tooltip_lists_the_ticked_kinds_of_the_bucket():
    out = _panel("""await draw([b(1, 'connection_lost', 3), b(1, 'rate_limit', 9), b(1, 'unknown', 2), b(3, 'unknown', 1)]); tick(1); const { x, width } = byRole('plot').props;
      const over = [0.1, 0.9, 0.5].map(part => tipAt(x + width * part)); tipAt(x + 9); mouse().onMouseLeave(); flush(); const gone = tip();
      const [[left, , thin]] = (await draw([{ ts: new Date(Date.now() - 90 * DAY).toISOString(), kind: 'unknown', n: 1 }], { range: '365d' })).bars, mid = left + thin / 2;
      return [over, gone, thin < 4, [-9, -7, 7, 9].map(px => !!tipAt(mid + px))];""")
    assert out[1:] == [None, True, [False, True, True, False]] and out[0] == [[["Jan 01 00:00 – Jan 02 00:00 UTC"], ["lost response", "3"], ["unknown", "2"], ["total ticked", "5"]], [["Jan 03 00:00 – Jan 04 00:00 UTC"], ["unknown", "1"], ["total ticked", "1"]], None]


@needs_node
def test_the_request_names_the_selection_and_is_sent_again_after_an_ingest():
    out = _panel("""ON.add('project_picker'); ON.add('live_updates'); await draw([b(1, 'unknown', 1)]); PICK.project('a&b/c'); await settle(); await pick('7d'); await refresh();
      return urls.filter(u => u.startsWith('/api/api-errors'));""")
    assert out == ["/api/api-errors?range=" + q for q in ("all", "all&project=a%26b%2Fc", "7d&project=a%26b%2Fc", "7d&project=a%26b%2Fc")]


@needs_node
def test_a_bounded_range_is_drawn_whole_and_an_empty_one_is_no_failure():
    late, empty, failed, unlisted = _panel("""const late = await draw([{ ts: new Date(Date.now() - 3 * DAY).toISOString(), kind: 'connection_lost', n: 1 }], { range: '30d' });
      const empty = await draw([]); return [late, empty, await draw(null), await draw([], { unknown: [g(0)] })];""")  # the list is read live, the chart from the rollup
    x, _, w, _ = late["plot"]
    (left, _, width, _, _), = late["bars"]
    assert left + width / 2 == pytest.approx(x + w * 27 / 30, abs=0.1) and width == pytest.approx(w / 30 * 0.9, abs=0.1) and (late["head"], late["ticks"]) == ("1 error · 1 lost response", ["0", "1"]), late
    assert (empty["note"], empty["head"], empty["bars"]) == (["no API errors in range"], None, []) and (failed["note"], failed["bars"]) == (["no data loaded"], []) and (unlisted["note"], unlisted["head"], len(unlisted["rows"])) == ([], None, 1), unlisted


@needs_node
def test_unknown_errors_are_listed_as_text_eight_first():
    shut, wide = _panel("""const groups = [...Array(50).keys()].map(i => g(i)); groups[1] = g(1, { record: 'system', error: null, api_error: 'k', api_error_status: '402', api_error_type: 'billing', text: '<b>x</b>' });
      groups[2] = g(2, { text: null }); const shut = await draw([b(1, 'unknown', 60)], { unknown: groups, unknown_omitted: 3 }); await press('show newest'); return [shut, shot()];""")
    assert len(shut["rows"]) == 8 and shut["rows"][:3] == [
        ["Jan 02 09:30", "Jan 01 08:00", "1", "assistant · error newt0", "atlassession-…"],
        ["Jan 02 09:30", "Jan 01 08:00", "2", "system · apiError k · status 402 · type billing<b>x</b>", "atlassession-…"],
        ["Jan 02 09:30", "Jan 01 08:00", "3", "assistant · error new", "atlassession-…"]], shut
    assert len(wide["rows"]) == 50 and (shut["buttons"], wide["buttons"]) == (["show newest 50"], ["show fewer"])
    assert "InnerHTML" not in (ROOT / "src" / "api-errors-panel.jsx").read_text(encoding="utf-8")


@needs_node
@pytest.mark.parametrize("n, omitted, more", [(1, 0, None), (8, 0, None), (9, 0, "1 more kind of error not shown"), (50, 3, "45 more kinds of error not shown")])
def test_the_list_says_how_much_it_leaves_out(n, omitted, more):
    out = _panel(f"await draw([b(1, 'unknown', 99)], {{ unknown: [...Array({n}).keys()].map(i => g(i)), unknown_omitted: {omitted} }}); return tagged('div').map(text).find(t => /^\\d+ more kind/.test(t)) || null;")
    assert out == more


@needs_node
def test_a_session_opens_in_the_inspector_only_where_that_is_on_and_a_guest_gets_the_chart_alone():
    off, on, guest = _panel("""const some = [b(1, 'unknown', 1)], list = { unknown: [g(0, { session_id: 'session-a#b?c%41 d/e' })], unknown_omitted: 0 }; const off = await draw(some, list); ON.add('inspector'); flush(); await press('session-');
      const asked = urls.at(-1); visit(0, 0, '?range=all'); window.IS_GUEST = true; return [off.buttons, asked, await draw(some)];""")
    assert off == [] and on == "/api/sessions/session-a%23b%3Fc%2541%20d%2Fe/transcript"
    assert len(guest["bars"]) == 1 and guest["rows"] == guest["buttons"] == [] and guest["head"] == "1 error · 0 lost responses"
