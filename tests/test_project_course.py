"""/api/project-course: the projects' columns over time and who led."""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from backend import api_project_course
from tests.test_context_panels_selection import _app, needs_node
from tests.test_ingest import _fresh_db_fixture, _mini_r2_env_fixture  # noqa: F401  # pylint: disable=unused-import
from tests.test_window import _client_fixture  # noqa: F401  # pylint: disable=unused-import


def test_a_rolling_day_sums_the_seven_days_up_to_it(client: TestClient):
    def course(rng: str, **params):
        return client.get("/api/project-course", params={"range": rng, "measure": "tokens", **params}).raise_for_status().json()

    days, rolling = course("all"), course("all", rolling=True)
    assert (days["bucket_s"], days["rolling"], rolling["rolling"]) == (86400, False, True)
    spent = {column["ts"]: sum(column["parts"]) for column in days["columns"]}
    for column in rolling["columns"]:
        at = datetime.fromisoformat(column["ts"])
        window = [value for ts, value in spent.items() if timedelta(0) <= at - datetime.fromisoformat(ts) < timedelta(days=6.9)]
        assert sum(column["parts"]) == sum(window), at
    assert sum(row["n"] for row in days["led"]) == len(days["columns"])
    # A range that starts later still counts the days before it in its first columns.
    start = rolling["columns"][8]["ts"]
    later = course(f"{start}..{rolling['columns'][-1]['ts']}", rolling=True)["columns"][0]
    assert (later["ts"], sum(later["parts"])) == (start, sum(rolling["columns"][8]["parts"]))
    # Two days at the most are drawn in hours, where a rolling week says nothing.
    hours = course("2026-05-02T00:00Z..2026-05-03T00:00Z", rolling=True)
    assert (hours["bucket_s"], hours["rolling"]) == (3600, False)


def test_a_project_outside_the_largest_can_lead():
    one, two = datetime(2026, 5, 1), datetime(2026, 5, 2)
    body = api_project_course._columns({two: {"a": 3, "b": 4, "c": 9}, one: {"a": 5, "b": 0}}, ["a", "b"])  # pylint: disable=protected-access
    assert [(column["parts"], column["other"]) for column in body["columns"]] == [([5, 0], 0), ([3, 4], 9)]
    assert (body["others"], body["led"]) == (1, [{"project": "a", "n": 1}, {"project": "c", "n": 1}])


_DRAW = """
ON.clear(); ON.add('project_comparison'); ON.add('project_picker'); ON.add('live_updates'); Date.now = () => Date.UTC(2026, 0, 4); window.ProjectPicker = p => (PICK.project = p.onChange, null);
const COURSE = { range: 'all', rolling: false, bucket_s: 86400, projects: ['site', 'widgets'], others: 1, led: 'abcdef'.split('').map((project, i) => ({ project, n: i ? 1 : 2 })).concat({ project: 'g', n: 3 }),
  columns: [['2026-01-01T12:00Z', [3, 1], 0], ['2026-01-03T12:00Z', [0, 4], 4]].map(([ts, parts, other]) => ({ ts, parts, other })) };
const dashed = bucket_s => ({ bucket_s, hourly: hourly('hm-1'), cost_by_project: [{ project: 'widgets', cost_usd: 3 }, { project: 'site', cost_usd: 1 }], tokens_by_project: [{ project: 'site', total_tokens: 8 }, { project: 'free', total_tokens: 5 }, { project: 'widgets', total_tokens: 4 }] });
const buttons = () => all(TREE).filter(n => n.type === 'button' && 'aria-pressed' in n.props), press = async i => { buttons()[i].props.onClick(); await settle(); };
const fills = key => all(TREE).filter(n => n.type === 'rect' && key in n.props).map(({ props: p }) => p.fill), asked = () => urls.filter(u => u.includes('project-course'));
const rects = () => all(TREE).filter(n => n.type === 'rect' && 'data-project' in n.props).map(({ props: p }) => [p['data-project'], p.y, p.height, p.x + p.width / 2]);
"""


@needs_node
def test_the_switch_draws_the_course_in_the_colours_of_the_totals():
    out = _app(_DRAW + """ANS.dash = dashed(86400); ANS.panel = COURSE; await boot(); const totals = fills('data-hover-target'), none = asked().length, labels = buttons().map(text), marks = all(TREE).filter(n => n.type === 'text').map(text).filter(t => /^[$(]/.test(t)); await press(4);
      const plot = all(TREE).find(n => n.props['data-times']).props, move = all(TREE).find(n => n.props.onMouseMove && n.type === 'div' && all(n).some(k => 'data-project' in k.props)).props.onMouseMove;
      const shot = [rects(), fills('data-project'), plot.y + plot.height, plot.height, plot.width, plot.x]; move({ clientX: plot.x + plot.width - 9, clientY: 90, currentTarget: DOM }); flush();
      const tip = all(TREE).find(n => n.props.className === 'chart-tooltip').kids[0].kids.map(n => n.kids.map(text)), led = all(TREE).filter(n => n.type === 'div').map(text).filter(t => t.startsWith('led on')).at(-1);
      await press(5); return { totals, none, labels, marks, shot, tip, led, asked: asked() };""")
    widgets, site, *tokens = out["totals"]
    assert tokens[::2] == [site, widgets] and len({*out["totals"]}) == 3 and (out["none"], out["labels"]) == (0, ["total", "per day", "rolling 7 days"] * 2), out
    assert out["marks"] == ["$3.00", "(75.0%)", "$1.00", "(25.0%)", "(47.1%)", "(29.4%)", "(23.5%)"], out
    rects, fills, bottom, height, width, left = out["shot"]
    assert fills[:2] == [widgets, site] and fills[3] == widgets and [rect[0] for rect in rects] == ["widgets", "site", "Other (1 project)", "widgets"], out
    assert [rect[2] for rect in rects] == pytest.approx([height * n / 8 for n in (1, 3, 4, 4)]) and rects[1][1] + rects[1][2] == pytest.approx(bottom) == rects[3][1] + rects[3][2], out
    assert rects[0][1] + rects[0][2] == pytest.approx(rects[1][1]) and [rect[3] for rect in rects[1:3]] == pytest.approx([left + width / 6, left + width * 5 / 6]), out
    assert out["tip"] == [["Jan 03 00:00 \u2013 Jan 04 00:00"], ["widgets", "4"], ["Other (1 project)", "4"], ["total", "8"]], out
    assert out["led"] == "led on: a 2 days \u00b7 b 1 day \u00b7 c 1 day \u00b7 d 1 day \u00b7 e 1 day \u00b7 2 more 4 days"
    assert out["asked"] == ["/api/project-course?range=all&measure=tokens" + more for more in ("", "&rolling=true")]


@needs_node
def test_a_range_of_hours_or_weeks_has_no_rolling_days_and_one_project_no_panel():
    out = _app(_DRAW + """ANS.dash = dashed(300); ANS.panel = null; await boot(); const hours = buttons().slice(0, 2).map(text); await press(1); const failed = text(TREE).includes('no data loaded'); ANS.dash = dashed(604800); ANS.panel = { ...COURSE, columns: [] };
      await pick('365d'); const weeks = buttons().map(text), empty = text(TREE).includes('no cost in range'); ANS.dash = dashed(86400); await refresh(); await press(2); ANS.dash = dashed(300); await pick('1d');
      const back = buttons().slice(0, 2).map(n => n.props['aria-pressed']); PICK.project('site'); await settle(); return [hours, failed, weeks, empty, back, asked().at(-1), buttons().length];""")
    assert out == [["total", "per hour"], True, ["total", "per week"] * 2, True, [False, True], "/api/project-course?range=1d&measure=cost", 0], out
