"""Layout-shift REGION attribution in src/perf.js, run by `test_perf_js`'s node driver."""
from __future__ import annotations

import pytest
from test_perf_js import _run

# Fake DOM nodes: one with no attribute, one naming a region, one naming a panel.
_NODES = """
const mk = (attrs, parent) => ({
  getAttribute: n => (n in attrs ? attrs[n] : null), parentElement: parent });
const bare = (parent = null) => mk({}, parent);
const region = (name, parent = null) => mk({ 'data-perf-region': name }, parent);
const panel = (name, parent = null) => mk({ 'data-panel': name }, parent);
const grid = region('panel_grid', region('panel_grid'));
"""


@pytest.mark.parametrize("cases", [
    pytest.param({
        "bare(bare(region('inspector')))": "inspector", "bare(region('inspector'))": "inspector",
        "null": "other", "{}": "other"}, id="nearest ancestor that names one"),
    # A named region outranks the panel; outside every panel it stays `other`.
    pytest.param({
        "bare(panel('Cost by Model'))": "panel_cost_by_model",
        "panel('Cost by Model')": "panel_cost_by_model",
        "bare(panel('Cost by Model', region('inspector')))": "inspector",
        "bare()": "other"}, id="nearest data-panel as fallback"),
    # The grid wraps every panel, so it names only what no panel does.
    pytest.param({
        "bare(panel('Reply Latency', grid))": "panel_reply_latency",
        "panel('Reply Latency', grid)": "panel_reply_latency",
        "bare(grid)": "panel_grid"}, id="panel before the grid around it"),
    pytest.param({
        "bare(region('topbar'))": "topbar", "bare(region('project_picker'))": "project_picker",
        "bare()": "other"}, id="topbar and project strip"),
    pytest.param({
        "bare(region('range_picker'))": "range_picker",
        "bare(region('project_picker'))": "project_picker",
        "bare(region('summary_strip', region('panel_grid')))": "summary_strip",
    }, id="range strip and summary strip"),
    # The sink answers an unknown term with a 400 for the whole batch.
    pytest.param({
        "panel('Brand New Panel', grid)": "panel_grid",
        "bare(panel('Brand New Panel', grid))": "panel_grid",
        "bare(panel('Reply Latency', panel('Brand New Panel', grid)))": "panel_reply_latency",
        "region('not-a-region')": "other"}, id="unknown name is not echoed"),
])
def test_region_names_where_a_node_sits(cases):
    out = _run(_NODES + f"console.log(JSON.stringify([{', '.join(cases)}]"
               ".map(node => window.perf.region(node))));", sendBeacon=True, observers=[])
    assert dict(zip(cases, out, strict=True)) == cases


@pytest.mark.parametrize("shifts", [
    pytest.param([(0.04, "[{node: bare(region('topbar'))}]", "topbar"),
                  (0.06, "[{node: bare(region('project_picker'))}]", "project_picker")],
                 id="topbar and project strip"),
    pytest.param([(0.02, "[{node: bare(region('range_picker'))}]", "range_picker"),
                  (0.03, "[{node: bare(region('summary_strip', grid))}]", "summary_strip")],
                 id="range strip and summary strip"),
    pytest.param([(0.3, "[{node: bare(panel('Cost by Model', grid))}]", "panel_cost_by_model")],
                 id="inside a panel"),
    pytest.param([(0.05, "[{node: region('not-a-region')}]", "other")], id="unknown region"),
    # `sources` is empty once the shifted nodes are detached.
    pytest.param([(0.02, "[]", "other"), (0.03, "undefined", "other"), (0.01, "[{}]", "other")],
                 id="no source node"),
    pytest.param([(0.697, "[{node: bare()}, {node: region('panel_grid')}]", "panel_grid")],
                 id="later source after a bare one"),
    pytest.param([(0.1, "[{node: region('panel_grid')}, {node: region('inspector')}]", "panel_grid")],
                 id="first source that resolves wins"),
    pytest.param([(0.2, "[{node: bare()}, {node: region('inspector')}]", "inspector")],
                 id="attached source behind a detached one"),
])
def test_a_shift_beacons_the_region_of_its_first_named_source(shifts):
    entries = ", ".join(f"{{ value: {value}, hadRecentInput: false, sources: {sources} }}"
                        for value, sources, _region in shifts)
    out = _run(_NODES + f"__emit('layout-shift', [{entries}]);"
               "__tick(); console.log(JSON.stringify({ beacons: beacons() }));",
               sendBeacon=True, observers=["layout-shift"])
    assert out["beacons"] == [
        {"metric": "layout_shift", "part": "shift", "value": value, "region": region,
         "phase": "pre_paint"} for value, _sources, region in shifts]
