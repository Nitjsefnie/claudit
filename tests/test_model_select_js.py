"""The single-chart model panels: selection rule and shape.

The Per-Session Context Growth and Tool Error Rate panels each draw ONE
chart with model checkboxes, on shared axes, so a panel's height does not
grow with the model count. The height pin lives here as a SELECTION rule
(the cheapest thing that would fail on regression): the default checked
set is the top 2 by the sort order given, whatever the model count — a
reintroduced per-model grid or an all-models default blows both.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from tests.node_run import run_node

ROOT = Path(__file__).resolve().parents[1]
MODEL_SELECT_JS = ROOT / "src" / "model-select.js"
RATE_SERIES_JS = ROOT / "src" / "rate-series.js"
TOOL_PANEL = ROOT / "src" / "tool-error-panel.jsx"
INDEX = ROOT / "public" / "index.html"


def _node(script: str):
    # Over STDIN, not -e, and the path embedded with repr(): on Windows a
    # raw backslash path inside a -e argv is eaten as JS escapes, and the
    # 32k CreateProcess ceiling looms (see test_panel_layout_js._node).
    # encoding="utf-8" is load-bearing: text=True alone decodes with the
    # locale encoding, cp1252 on a windows-latest runner.
    proc = run_node(
        ["node"], input=script, capture_output=True, text=True, timeout=60,
        check=False, encoding="utf-8", errors="strict",
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def _node_lists(expr: str):
    return _node(
        "global.window = {};\n"
        f"require({str(MODEL_SELECT_JS)!r});\n"
        f"console.log(JSON.stringify({expr}));\n"
    )


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_default_selection_is_top_two_whatever_the_model_count():
    """the default checked set is top-2, for 2.. 40 models.

    This is the height pin in its cheapest form: the panels render one
    chart whose height follows the CHECKED count, so an all-models
    default is the regression that grows a panel with its model count.
    A per-model grid reintroduced is caught by the rendered-layout guard in CI.
    """
    sizes = _node_lists(
        "Array.from({length: 39}, (_, i) => "
        "window.modelSelect.topDefaultSelection("
        "  Array.from({length: i + 2}, (_, j) => ({model: 'm' + j, count: j})), "
        "  {}, 2).size)")
    assert sizes == [2] * 39


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_an_override_layers_over_the_default():
    got = _node_lists(
        "Array.from(window.modelSelect.topDefaultSelection("
        "  [{model: 'a', count: 9}, {model: 'b', count: 8}, {model: 'c', count: 7}], "
        "  {c: true}, 2))")
    assert got == ["a", "b", "c"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_unchecking_a_default_model_removes_it():
    got = _node_lists(
        "Array.from(window.modelSelect.topDefaultSelection("
        "  [{model: 'a', count: 9}, {model: 'b', count: 8}], "
        "  {a: false}, 2))")
    assert got == ["b"]


def test_the_tool_panel_is_its_own_module_on_the_page():
    """the panel lives in its own module (dashboard-charts-extra
    .jsx sits at its measured size entry, so growth moves out first) and
    the page loads the module after the theme's file."""
    assert TOOL_PANEL.exists()
    html = INDEX.read_text(encoding="utf-8")
    tool_at = html.index("/src/tool-error-panel.jsx")
    charts_at = html.index("/src/dashboard-charts.jsx")
    app_at = html.index("/src/app.jsx")
    assert charts_at < tool_at < app_at
    assert html.index("/src/model-select.js") < tool_at


def test_the_shared_selection_helper_is_node_runnable_plain_js():
    """The selection rule lives in plain JS the suite can drive (the
    panels are JSX and node parses none of them), and the panels reach it
    through window at render time."""
    assert MODEL_SELECT_JS.exists()
    src = MODEL_SELECT_JS.read_text(encoding="utf-8")
    assert "window.modelSelect" in src
    assert "import" not in src.split("window.modelSelect")[0], (
        "model-select.js must stay plain JS (no imports) so node can "
        "require it")


def _rs(expr: str):
    return _node(
        "global.window = {};\n"
        f"require({str(RATE_SERIES_JS)!r});\n"
        f"console.log(JSON.stringify({expr}));\n"
    )


def _md():
    """One model's grouped data: two tools over three buckets, the third
    bucket sparse for t2 and empty for t1."""
    return """{
      buckets: [100, 200, 300, 400],
      perBucketTool: new Map([
        [100, new Map([['t1', {n_total: 10, n_error: 1}],
                       ['t2', {n_total: 4, n_error: 2}]])],
        [200, new Map([['t1', {n_total: 10, n_error: 0}]])],
        [300, new Map([['t1', {n_total: 5, n_error: 5}],
                       ['t9', {n_total: 1, n_error: 0}]])],
        [400, new Map([['t1', {n_total: 0, n_error: 0}]])],
      ]),
      totalsByTool: new Map([['t1', 25], ['t2', 4], ['t9', 1]]),
    }"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_aggregate_folds_every_tool_and_skips_sparse_buckets():
    got = _rs(
        f"Array.from(window.rateSeries.buildModelSeries({_md()},"
        "['t1', 't2'], ['t9'], '__OTHER__').get('__AGG__'))")
    # Bucket 100: 3/14; 200: 0/10; 300: 5/6 (t9 folds in). Bucket 400's
    # rows sum to n_total 0 — no rate exists there, so the aggregate
    # skips it (the aT > 0 branch) and so does the t1 series.
    assert [(p["rate"], p["n_total"]) for p in got] == [
        (3 / 14, 14), (0.0, 10), (5 / 6, 6)]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_a_tool_sequence_drops_buckets_without_settled_calls():
    got = _rs(
        f"Array.from(window.rateSeries.buildModelSeries({_md()},"
        "['t1', 't2'], ['t9'], '__OTHER__').get('t2'))")
    # t2 settled only at bucket 100 (2/4); 200 and 300 carry no t2 row.
    assert [(p["rate"], p["n_total"]) for p in got] == [(0.5, 4)]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_other_folds_the_tools_outside_the_picker():
    got = _rs(
        f"Array.from(window.rateSeries.buildModelSeries({_md()},"
        "['t1', 't2'], ['t9'], '__OTHER__').get('__OTHER__'))")
    assert [(p["rate"], p["n_total"]) for p in got] == [(0.0, 1)]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_the_other_series_is_absent_when_nothing_folds():
    keys = _rs(
        f"Array.from(window.rateSeries.buildModelSeries({_md()},"
        "['t1', 't2'], [], '__OTHER__').keys())")
    assert keys == ["__AGG__", "t1", "t2"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_ema_carries_the_first_point_and_recurses_with_alpha():
    got = _rs(
        "(() => { const m = new Map([['s', ["
        "{rate: 1}, {rate: 0}, {rate: 1}]]]); "
        "window.rateSeries.emaSeries(m, 0.5); "
        "return Array.from(m.get('s'), p => p.ema); })()")
    # ema[0] = 1 (carried, no warm-up); then 0.5*0 + 0.5*1 = 0.5;
    # 0.5*1 + 0.5*0.5 = 0.75.
    assert got == [1, 0.5, 0.75]
