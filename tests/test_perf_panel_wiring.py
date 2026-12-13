"""Source-level guards for the page-performance panel.

Same boundary as `tests/test_panel_wiring.py` (node cannot parse JSX, nothing renders React). `tests/test_perf_js.py` covers the client that EMITS the beacons; this file covers the panel that reads them back and the call sites that wire them up.

The panel is a READOUT: it shows the percentiles `series` carries and never re-derives one, says so when `exact` is false (the rollup pass blends per-bucket percentiles), hides entirely when `series` is empty, and renders a part the client never measured as an em dash, not a zero. The second half pins the four journeys' call sites: a journey opened and never closed reports nothing, and one closed on mount reports a page that rendered nothing.
"""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest
from test_perf_js import _run
from tests.test_a11y_wiring import _panel_src as _a11y_panel_src
from tests.test_panel_wiring import _strip_line_comments

ROOT = Path(__file__).resolve().parents[1]
PANEL = ROOT / "src" / "perf-panel.jsx"
APP = ROOT / "src" / "app.jsx"


# What an unmeasured part renders as.
EM_DASH = "\u2014"


def _panel_src(name: str) -> str:
    """ONE component's body, as test_panel_wiring._panel_src slices it (a whole-file search can check the wrong component)."""
    return _a11y_panel_src(name, _strip_line_comments(PANEL.read_text(encoding="utf-8")))


def _app_src() -> str:
    """The comment-stripped sources the app's wiring is spread over."""
    return _strip_line_comments("\n".join(p.read_text(encoding="utf-8") for p in (APP, APP.parent / "dashboard-view.jsx", APP.parent / "app-navigation.jsx")))


def test_the_panel_file_defines_the_panel_it_registers():
    """app.jsx mounts `window.WebMetricsPanel`; a rename touching only one side mounts `undefined`."""
    src = PANEL.read_text(encoding="utf-8")
    assert "function WebMetricsPanel(" in src, "perf-panel.jsx no longer defines WebMetricsPanel"
    assert "window.WebMetricsPanel = WebMetricsPanel;" in src, "perf-panel.jsx no longer registers the global app.jsx mounts"


def test_the_panel_hides_entirely_when_nothing_was_measured():
    """An unmeasured range must not look like a measured one full of zeros."""
    src = _panel_src("WebMetricsPanel")
    assert "if (!series.length) return null;" in src, "the panel renders with an empty series"
    # The emptiness test is on series, not on the response object: buckets without pooled rows are still unmeasured.
    assert re.search(r"const series = \(?.*\)?\.series\) \|\| \[\]", src) or re.search(r"const series = .*\|\| \[\]", src), "the panel must default a missing `series` key to []"


def test_the_readout_never_re_derives_a_percentile_in_the_browser():
    """`series` is pooled server-side (an n-weighted blend on the rollup pass); re-averaging it in the browser would invent a percentile."""
    src = _strip_line_comments(PANEL.read_text(encoding="utf-8"))
    for banned in ("percentile(", "sort((a, b) => a - b)", ".p50s", ".p75s"):
        assert banned not in src, f"the panel computes a percentile itself ({banned!r})"


def test_the_panel_says_when_its_percentiles_are_approximate():
    """`exact` is true only on the live pass; the rollup pass is a blend."""
    src = _panel_src("WebMetricsPanel")
    assert re.search(r"exact\b", src), "the panel never reads `exact`"
    assert re.search(r"!exact\b", src), "the panel never branches on exact being false"


def test_a_part_that_was_never_measured_renders_an_em_dash():
    """src/perf.js never sends a part it did not time, so a missing row renders an em dash, never a 0."""
    src = _strip_line_comments(PANEL.read_text(encoding="utf-8"))
    assert EM_DASH in src, "a missing series row must render an em dash, not a zero"
    # The em dash is what a MISSING row yields, not a measured zero: the condition reads the row, never the value.
    assert re.search(r"!row\s*\?\s*['\"]" + EM_DASH + r"['\"]", src), "the em dash is not wired to the missing-row branch"
    assert not re.search(r"!row\)\s*return\s*['\"]0", src), "a missing row renders a zero"


def test_the_panel_fetches_its_own_endpoint_through_the_same_origin_loader():
    """The sink is behind the auth middleware: `loadPanel` must send `credentials: 'same-origin'`."""
    assert "/api/web-metrics?range=" in _panel_src("WebMetricsPanel"), "the panel does not fetch /api/web-metrics"
    assert "dashboardFetch.loadPanel(" in _panel_src("WebMetricsPanel")
    assert "credentials: 'same-origin'" in (ROOT / "src" / "dashboard-fetch.js").read_text(encoding="utf-8"), "the shared loader drops the same-origin credentials"


def test_the_journey_rows_cover_all_three_journeys():
    """The endpoint's journey table is closed; a panel naming fewer omits rows."""
    src = _panel_src("WebMetricsPanel")
    for name in ("dashboard_open", "inspector_open", "signin"):
        assert f"'{name}'" in src, f"the readout omits the {name} journey"


def test_the_split_that_separates_server_from_browser_is_shown():
    """A total that regressed while its client share did not is a different problem: every part is read from the rows."""
    src = _panel_src("WebMetricsPanel")
    for part in ("'total'", "'fetch'", "'client'", "'network'", "'parse'", "'wait'"):
        assert part in src, f"the journey readout never reads the {part} part"


_SERIES = [{"metric": "dashboard_open", "part": part, "n": 4, "p50": v, "p75": v + 1}
           for part, v in (("total", 900), ("fetch", 400), ("client", 500),
                           ("network", 300), ("parse", 30), ("wait", 70))]
_SERIES.append({"metric": "inspector_open", "part": "total", "n": 2, "p50": 800, "p75": 801})


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_the_table_and_its_tooltip_render_the_payload():
    out = _run("""
      const Babel = require(%(babel)s); const code = Babel.transform(require('fs').readFileSync(%(panel)s, 'utf8'), { presets: [['react', { runtime: 'classic' }]] }).code;
      const slots = []; const effects = []; let slot = 0;
      global.React = { createElement: (type, props, ...kids) => ({ type, props: props || {}, kids: kids.flat(9) }), useState: init => { const i = slot++; if (!(i in slots)) slots[i] = init;
          return [slots[i], v => { slots[i] = v; }]; }, useEffect: f => effects.push(f), useRef: init => ({ current: init }), };
      Object.assign(window, { perfFeatureVisible: () => true, DashTooltip: () => null, useChartA11y: () => ({ label: '', descId: 'd', descText: '' }) });
      fetch = () => Promise.resolve({ ok: true, text: () => Promise.resolve(JSON.stringify(%(payload)s)) }); require(%(gate)s); (0, eval)(code);
      const render = () => { slot = 0; return window.WebMetricsPanel({ range: '1d', nonce: 0 }); }; render(); effects.forEach(f => f());
      setImmediate(() => { const text = n => (n == null || typeof n === 'boolean') ? ''
          : typeof n !== 'object' ? String(n) : n.kids.map(text).join(''); const all = []; const walk = n => { if (n && typeof n === 'object') { all.push(n); n.kids.forEach(walk); } };
        walk(render()); const rows = {};
        for (const tr of all.filter(n => n.type === 'tr' && n.props['data-journey'])) { rows[tr.props['data-journey']] = tr.kids.filter(k => k && k.type === 'td').map(text); }
        const head = all.filter(n => n.type === 'th' && n.props.scope === 'col').map(text); const tips = {};
        for (const metric of ['dashboard_open', 'inspector_open']) { render().props.onMouseMove({ clientX: 1, clientY: 1, target: { closest: () => ({ getAttribute: () => metric }) },
            currentTarget: { getBoundingClientRect: () => ({ left: 0, top: 0 }) } }); const found = [];
          const find = n => { if (n && typeof n === 'object') { if (n.props.tip) found.push(n.props.tip.lines); n.kids.forEach(find); } }; find(render()); tips[metric] = found; }
        console.log(JSON.stringify({ head, rows, tips })); });
    """ % {"babel": json.dumps(str(ROOT / "public" / "vendor" / "babel.min.js")),
           "panel": json.dumps(str(PANEL)), "payload": json.dumps({"series": _SERIES}),
           "gate": json.dumps(str(ROOT / "src" / "dashboard-fetch.js"))},
        sendBeacon=True, observers=[])
    assert out["head"] == ["journey", "samples"] + [f"{q} {part}" for part in ("total", "fetch", "client") for q in ("p50", "p75")], out
    assert out["rows"]["dashboard_open"] == ["4"] + [cell for v in (900, 400, 500) for cell in (f"{v} ms / {v + 1} ms", f"{v + 1} ms")], out
    assert out["rows"]["inspector_open"] == ["2", "800 ms / 801 ms", "801 ms"] + [EM_DASH] * 4, out
    assert out["rows"]["signin"] == [EM_DASH] * 7, out
    parts = ["total", "fetch", "client", "network", "parse", "wait"]
    assert out["tips"]["dashboard_open"] == [[[part, f"4 \u00b7 p50 {v} ms / p75 {v + 1} ms"] for part, v in zip(parts, (900, 400, 500, 300, 30, 70))]], out
    assert out["tips"]["inspector_open"] == [[["total", "2 \u00b7 p50 800 ms / p75 801 ms"]] + [[part, EM_DASH] for part in parts[1:]]], out


def test_layout_shift_and_longtask_totals_are_summed_not_averaged():
    """A cumulative layout shift and a blocking figure are SUMS, not percentiles."""
    src = _panel_src("WebMetricsPanel")
    assert "layout_shift" in src and "longtask" in src, "the panel reports neither layout stability nor main-thread blocking"
    assert re.search(r"\.reduce\(", src), "the observed metrics are not summed"
    assert re.search(r"\.total\b", src), "the panel reads the rows' summed `total`, not their percentiles"


def test_the_observed_metrics_are_broken_down_by_region_and_phase():
    """The breakdown is which part of the page shifted, before first paint or after usable."""
    src = _panel_src("WebMetricsPanel")
    for key in ("region", "phase"):
        assert f"'{key}'" in src or f".{key}" in src, f"the observed metrics carry no {key} breakdown"


def test_the_panel_calls_the_a11y_helper():
    """Like every chart panel, label and description come from the shared useId-based helper."""
    src = _panel_src("WebMetricsPanel")
    assert "window.useChartA11y(" in src, "the panel skips useChartA11y, so it has no accessible label"
    assert "a11y.label" in src and "a11y.descId" in src, "useChartA11y's return value is computed and then unused"


def test_the_panel_adds_no_css():
    """The panel uses only classes public/app.css already defines."""
    src = PANEL.read_text(encoding="utf-8")
    assert "app.css" not in src, "the panel references a stylesheet"
    css = (ROOT / "public" / "app.css").read_text(encoding="utf-8")
    for name in re.findall(r'className="([a-z0-9 _-]+)"', src):
        for cls in name.split():
            assert re.search(rf"\.{re.escape(cls)}\b", css), f"the panel uses .{cls}, which app.css does not define"


def test_the_app_mounts_the_panel_once_with_the_other_backend_panels():
    """A self-fetching panel: it goes out in parallel with /api/dashboard."""
    src = _app_src()
    assert src.count("<window.WebMetricsPanel") == 1, "the panel is mounted more than once, or not at all"
    window = src[src.index("<window.WebMetricsPanel") - 260: src.index("<window.WebMetricsPanel")]
    assert "backendOn" in window, "the panel mounts with no backend guard"
    for prop in ("range={activeRange}", "nonce={dashNonce}"):
        assert prop in src[src.index("<window.WebMetricsPanel"): src.index("<window.WebMetricsPanel") + 260], f"the panel is mounted without {prop}"


def test_the_panel_mounts_only_for_an_operator():
    """The readout is operator-only: an ordinary user must not be offered a panel that fetches into a 403."""
    src = _app_src()
    window = src[src.index("<window.WebMetricsPanel") - 260: src.index("<window.WebMetricsPanel")]
    assert "window.IS_OPERATOR" in window, "the panel mounts for everyone"


def test_the_app_still_fetches_the_dashboard_exactly_once():
    """The wiring guards slice the one /api/dashboard effect; a second site would make the slice ambiguous."""
    src = _app_src()
    assert src.count("/api/dashboard?range=") == 1


# --- the call sites: the panel faithfully draws whatever the sink returns, so these are not catchable from its side ---

INDEX = ROOT / "public" / "index.html"


def _effect_for(marker: str, deps: str) -> str:
    """The effect around `marker`, comments stripped, up to its deps."""
    src = _app_src()
    i = src.index(marker)
    start = src.rindex("useEffect(", 0, i)
    return src[start:src.index(deps, i) + len(deps)]


def test_the_dashboard_journey_brackets_the_dashboard_fetch():
    """openJourney sits above the request, closeFetch in its success path after the supersede guard (a superseded run must not close its replacement's journey)."""
    src = _app_src()
    i = src.index("window.perf.openJourney('dashboard_open')")
    assert "window.dashboardFetch.load(" in src[i:i + 200], "the dashboard journey opens AFTER the fetch it is timing"
    fetch = src[i:src.index(".catch(err =>", i)]
    guard = fetch.index("if (!run.isCurrent()) return;")
    assert re.search(r"window\.dashboardFetch\.load\(\s*url\s*,\s*\{[^}]*\}\s*,\s*null\s*,\s*\(?(\w+)\)?\s*=>\s*\{?\s*parse\s*=\s*\1\b", fetch), (
        "the dashboard request no longer hands its parse time to `parse`")
    close_call = re.search(r"window\.perf\.closeFetch\(\s*'dashboard_open'\s*,\s*\{\s*url\s*,\s*parse\s*,?\s*\}\s*,?\s*\)", fetch)
    assert close_call, "closeFetch no longer passes the request url and its parse time"
    assert guard < close_call.start(), "closeFetch runs before the supersede guard, so an abandoned response ends the live journey"


def test_the_dashboard_journey_closes_on_the_first_data_bearing_render():
    """The dashboard mounts long before any data exists, so the close is keyed on the response having landed, not on mount or on a request that merely STARTED."""
    effect = _effect_for("window.perf.closeJourney('dashboard_open')", "[hasData, dashFetch]);")
    assert "if (dashFetch.status === window.dashboardFetch.LOADING) return;" in effect, "the effect fires while the request is still STARTING"
    assert "hasData && dashFetch.status === window.dashboardFetch.READY" in effect, "the close is not gated on a data-bearing READY"
    assert "window.perf.markUsable()" in effect, "the phase never leaves pre_paint"


def test_the_phase_leaves_pre_paint_on_a_range_with_no_rows():
    """markUsable is about the request RESOLVING, not data arriving: gating it on `hasData` leaves an empty deploy in pre-paint and an adopted sign-in journey never closing."""
    effect = _effect_for("window.perf.closeJourney('dashboard_open')", "[hasData, dashFetch]);")
    before, _, usable = effect.partition("window.perf.markUsable()")
    assert usable, "the effect does not reach markUsable at all"
    assert "hasData" not in before, "markUsable is gated on data existing"


def test_the_inspector_journey_brackets_the_transcript_load():
    src = _app_src()
    loader = src[src.index("makeTranscriptLoader({"): src.index("onStart: () => {")]
    assert "window.perf.closeFetch('inspector_open')" in loader, "the Inspector journey never records its network wait"
    assert "fetchText: fetchTranscriptText," in loader, "the loader stopped using the shared, checked transcript fetch"
    assert "window.perf.openJourney('inspector_open')" in src[src.index("function loadFromBackend("):src.index("function loadFromBackend(") + 300], "the Inspector journey does not open where the load is requested"


def test_the_inspector_journey_closes_after_its_early_return():
    """A hook added AFTER SessionView's early return changes the hook count between renders and React refuses to render."""
    src = _app_src()
    view = src[src.index("function SessionView("): src.index("function SessionHeader(")]
    guard = view.index("if (!tx) {")
    hook = view.index("window.perf.closeJourney('inspector_open')")
    assert hook < guard, "the close's hook sits after SessionView's `if (!tx)` early return"
    assert "useRef" in view[:hook] and "useEffect" in view[:hook], "the close has no ref/effect guarding it above the early return"


def test_the_sse_tick_moves_the_phase():
    """A shift during the SSE-driven repaint differs from one in the first paint: `ingest_done` moves the phase."""
    src = _app_src()
    handler = src[src.index("const onIngest = e => {"):]
    handler = handler[:handler.index("};")]
    assert "window.perf.sseUpdate()" in handler, "ingest_done does not move the observed-metric phase"


def test_the_regions_the_panel_groups_by_are_actually_marked_up():
    """`perf.region()` walks up to `data-perf-region`; a region nothing carries is attributed to `other`."""
    src = _app_src()
    picker_src = _strip_line_comments((ROOT / "src" / "picker.jsx").read_text(encoding="utf-8"))
    for region in ("panel_grid", "inspector", "topbar"):
        assert f'data-perf-region="{region}"' in src, f"the {region} carries no region, so its shifts are attributed to `other`"
    # The range and project strips each name their own term, so a beacon says which strip shifted.
    assert picker_src.count('data-perf-region="project_picker"') == 1, "the project strip carries no `project_picker` region, or carries it more than once"
    assert src.count('data-perf-region="project_picker"') == 0, "another mount still carries `project_picker`"
    assert src.count('data-perf-region="range_picker"') == 1, "the range preset strip carries no region of its own"
    # The summary strip renders in three places (app.jsx's numeric strip, OverviewStatus's two returns); exact counts per site, because a sum lets any ONE regress.
    summary_src = _strip_line_comments((ROOT / "src" / "dashboard-summary.jsx").read_text(encoding="utf-8"))
    assert src.count('data-perf-region="summary_strip"') == 1, "the numeric summary strip in app.jsx does not carry exactly one `summary_strip` region"
    assert summary_src.count('data-perf-region="summary_strip"') == 2, "OverviewStatus's two `.dash-summary` returns do not both carry `summary_strip`"


def test_the_client_and_the_panel_are_loaded_before_the_app():
    """Classic scripts load in order: a panel after app.jsx is undefined at first render, a client after the panels misses the first-paint entries."""
    html = INDEX.read_text(encoding="utf-8")
    for name in ("/src/perf.js", "/src/panel-gating.js", "/src/perf-panel.jsx", "/src/app.jsx"):
        assert f'"{name}"' in html, f"index.html never loads {name}"
    assert html.index("/src/perf.js") < html.index("/src/app.jsx"), "the telemetry client loads after the app that calls it"
    assert html.index("/src/perf-panel.jsx") < html.index("/src/app.jsx"), "the panel loads after the app that mounts it"
    assert html.index("/src/panel-gating.js") < html.index("/src/app.jsx"), "the relocated panel gates load after the app that calls them"


def test_the_relocated_helpers_are_still_the_ones_the_tree_uses():
    """These two live in a plain-JS module: every call site must go through the global."""
    app = _app_src()
    gating = (ROOT / "src" / "panel-gating.js").read_text(encoding="utf-8")
    for name in ("tokenPanels", "hasSeries"):
        assert f"window.{name} = {name};" in gating, f"panel-gating.js no longer publishes window.{name}"
        assert f"window.{name}(" in app, f"app.jsx calls {name} bare -- it moved out of the file"


def test_the_panel_surfaces_the_window_the_answer_was_read_over():
    """The endpoint clamps a range wider than the raw table and reports `since`; the panel must show it, or a 30-day label sits over 4 days of data."""
    src = _strip_line_comments(PANEL.read_text(encoding="utf-8"))
    assert "body.since" in src, "the panel never reads `since`"
    assert "window from" in src, "`since` is read but not rendered — the clamp is still invisible"


def test_the_panel_says_how_much_of_its_traffic_is_anonymous():
    """Disclosure, not exclusion: anonymous sessions share one `user_id`, so guests stay IN the readout and their share is rendered, making a skewed panel look skewed."""
    src = _strip_line_comments(PANEL.read_text(encoding="utf-8"))
    assert "body.guests" in src, "the panel never reads the guest count"
    assert "body.beacons" in src, "the panel never reads the total"
    assert "from guests" in src, "the guest share is computed but never shown"


def test_the_observed_blocks_are_labelled_as_sums():
    """A summed layout shift is not a CLS and summed blocking is not a per-view time: the labels say summed."""
    src = _strip_line_comments(PANEL.read_text(encoding="utf-8"))
    assert "layout shift, summed" in src, "the layout-shift block is not labelled as a sum"
    assert "main-thread blocking, summed" in src, "the blocking block is not labelled as a sum"


def test_the_panel_does_not_send_a_project_the_endpoint_ignores():
    """A parameter the server drops is worse than none: the URL claims a narrowing the answer lacks."""
    src = _strip_line_comments(PANEL.read_text(encoding="utf-8"))
    assert "project=" not in src, "the panel appends a project filter the endpoint silently ignores"
    assert "WebMetricsPanel({ range, nonce })" in src, "the panel still takes a `project` prop"
