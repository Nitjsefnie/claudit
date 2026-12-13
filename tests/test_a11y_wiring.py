"""Source-level guards for the accessibility wiring, read from the sources directly (node cannot parse JSX and nothing here renders React).

1. the muted TEXT tokens meet WCAG AA (>= 4.5:1) on every surface muted text paints over;
2. every chart panel <svg> carries an accessible name derived from the data the panel already holds;
3. app.jsx carries the polite live region that announces the SSE ingest_done refetch, set only after the refetch completes, and never takes focus.
"""
from __future__ import annotations

import math
import re
from pathlib import Path

from tests.test_panel_wiring import _strip_line_comments

ROOT = Path(__file__).resolve().parents[1]
CSS = ROOT / "public" / "app.css"
CHARTS = ROOT / "src" / "dashboard-charts.jsx"
EXTRA = ROOT / "src" / "dashboard-charts-extra.jsx"
CGV = ROOT / "src" / "context-growth-view.jsx"
APP = ROOT / "src" / "app.jsx"
EVENT_HELPERS = ROOT / "src" / "event-helpers.jsx"


# Derived from src/**/*.jsx, so a chart svg moving to another file stays covered.
_SVG_FILES = tuple(sorted(path for path in (ROOT / "src").rglob("*.jsx") if "<svg" in path.read_text(encoding="utf-8")))

AA = 4.5


def _hex_token(name: str) -> str:
    m = re.search(rf"^\s*--{name}:\s*(#[0-9a-fA-F]{{6}})\s*;", CSS.read_text(encoding="utf-8"), re.M)
    assert m, f"no hex --{name} token in app.css"
    return m.group(1)


def _rel_lum(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    vals = []
    for i in (0, 2, 4):
        c = int(h[i:i + 2], 16) / 255
        vals.append(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * vals[0] + 0.7152 * vals[1] + 0.0722 * vals[2]


def _ratio(fg: str, bg: str) -> float:
    hi, lo = sorted((_rel_lum(fg), _rel_lum(bg)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def css_src() -> str:
    return CSS.read_text(encoding="utf-8")


def _surfaces() -> dict:
    """Every surface muted TEXT paints over, read from app.css (--bg-card under .drop-sub and the card headers, --code-bg under a <code> in the sessions footer; --panel-2 is the lightest, so the binding constraint for --muted)."""
    surfaces = {name: _hex_token(name) for name in ("bg", "bg-soft", "bg-card", "panel", "panel-2", "code-bg")}
    m = re.search(r"linear-gradient\(to bottom,\s*(#[0-9a-fA-F]{6})", css_src())
    assert m, "the topbar gradient's first stop is gone from app.css"
    surfaces["topbar-top"] = m.group(1)
    return surfaces


def test_muted_meets_aa_on_every_surface_muted_text_paints():
    muted = _hex_token("muted")
    for name, bg in _surfaces().items():
        r = _ratio(muted, bg)
        assert r >= AA, f"--muted {muted} over --{name} computes {r:.2f}:1, below the 4.5:1 AA text floor"
    # Upper bound on the lightest surface: muted is a dim step, not a foreground token.
    assert _ratio(muted, _hex_token("panel-2")) <= 6.0, "--muted has drifted far brighter than the AA floor needs"


def test_muted_stays_below_fg2_and_fg():
    muted, fg2, fg = (_hex_token(t) for t in ("muted", "fg-2", "fg"))
    for name, bg in _surfaces().items():
        m, f2, f = (_ratio(t, bg) for t in (muted, fg2, fg))
        assert m < f2 < f, f"contrast hierarchy broken over --{name}: muted {m:.2f}, fg-2 {f2:.2f}, fg {f:.2f}"


def test_fg2_meets_aa_where_it_paints_text():
    """.logout-btn and .open-btn paint --fg-2 over --bg-soft; .trow-one, .ctx-summary and the cache tables' first columns over --bg."""
    fg2 = _hex_token("fg-2")
    for name in ("bg", "bg-soft"):
        r = _ratio(fg2, _hex_token(name))
        assert r >= AA, (f"--fg-2 {fg2} over --{name} computes {r:.2f}:1, below AA")


def test_muted2_has_no_non_decorative_text_use():
    """--muted-2 stays below AA by design: its only text uses are decorative separators (WCAG 1.4.3's incidental-text exception); anything new painting it as real text fails here."""
    for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css_src()):
        if "var(--muted-2)" in body:
            assert sel.strip().endswith("::before"), f"a non-pseudo rule paints --muted-2: {sel.strip()!r}; recheck AA before widening its use"
    app = (ROOT / "src" / "dashboard-view.jsx").read_text(encoding="utf-8")
    for line in app.splitlines():
        if "--muted-2" in line:
            assert re.search(r"color: 'var\(--muted-2\)'\s*\}\}>\s*/\s*</span>", line), f"--muted-2 paints real text in app.jsx: {line.strip()!r}; only the decorative +/- separator may use it"


def test_theme_fallback_tracks_the_token_it_mirrors():
    """The chart theme's hardcoded --muted fallback must track the app.css token."""
    m = re.search(r"textDim: cssVar\('--muted',\s*'(#[0-9a-fA-F]{6})'\)", CHARTS.read_text(encoding="utf-8"))
    assert m, "the TH.textDim cssVar fallback moved; relocate this guard"
    assert m.group(1) == _hex_token("muted"), f"TH.textDim fallback {m.group(1)} disagrees with the --muted token {_hex_token('muted')}"


def _opening_tag(src: str, pos: int) -> str:
    """The opening tag at src[pos], JSX-aware: it ends at the first `>` outside {...} bindings and string literals (a handler's `=>` cannot end it)."""
    i = pos
    depth = 0
    quote = None
    while i < len(src):
        ch = src[i]
        if quote:
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        elif ch == ">" and depth == 0:
            break
        i += 1
    return src[pos:i + 1]


def _panel_src(name: str, src: str) -> str:
    """One component's body, from `function <name>(` to the next top-level `function`/`window.` (a sibling panel cannot satisfy a pin)."""
    start = src.index(f"function {name}(")
    nxt = re.search(r"^(?:function |window\.)", src[start + 1:], re.M)
    return src[start:start + 1 + nxt.start() if nxt else len(src)]


def _svg_tags(path):
    """Every <svg ...> opening tag with its 1-based line number."""
    src = _strip_line_comments(path.read_text(encoding="utf-8"))
    return [(src.count("\n", 0, m.start()) + 1, _opening_tag(src, m.start())) for m in re.finditer(r"<svg\b", src)]


def test_every_chart_svg_is_named_or_explicitly_hidden():
    """role="img" plus a data-bound aria-label on every chart svg; the heatmap legend bar is the one aria-hidden exception."""
    total = hidden = named = 0
    for path in _SVG_FILES:
        for line, tag in _svg_tags(path):
            total += 1
            if "aria-hidden" in tag:
                hidden += 1
                assert 'data-panel="Activity Heatmap' in tag and "legend" in tag, f"{path.name}:{line}: the only hidden svg must be the heatmap legend"
                continue
            named += 1
            assert 'role="img"' in tag, f"{path.name}:{line}: chart svg carries no role=\"img\""
            assert "aria-label={" in tag, f"{path.name}:{line}: aria-label is not a data binding"
    # A floor, not a census: adding SVGs must not weaken the naming guard.
    assert total >= 14, f"only {total} <svg> tags found -- the guard would pass vacuously"
    assert hidden <= 1, f"{hidden} svgs are aria-hidden -- only the heatmap legend may be"
    assert named >= 13, f"only {named} named chart svgs -- the guard would pass vacuously"
    assert total == named + hidden


def test_describedby_sites_have_a_hidden_summary_element():
    """Each aria-describedby points at a visually-hidden <span className="sr-only"> whose id is bound to the SAME expression, beside that svg."""
    sites = 0
    for path in _SVG_FILES:
        src = _strip_line_comments(path.read_text(encoding="utf-8"))
        for line, tag in _svg_tags(path):
            m = re.search(r"aria-describedby=\{([^}]+)\}", tag)
            if not m:
                continue
            sites += 1
            expr = m.group(1).strip()
            assert expr != "undefined", f"{path.name}:{line}: aria-describedby=undefined binds nothing"
            span_re = re.compile(r'<span className="sr-only" id=\{' + re.escape(expr) + r'\}>')
            assert span_re.search(src), f'{path.name}:{line}: aria-describedby={{{expr}}} has no <span className="sr-only" id={{{expr}}}> beside it'
    assert sites >= 8, f"only {sites} aria-describedby sites -- the guard would pass vacuously"


def test_labels_are_bound_not_stale_literals():
    """No chart svg carries a literal aria-label="..."; every label is a {binding}."""
    for path in _SVG_FILES:
        for line, tag in _svg_tags(path):
            assert 'aria-label="' not in tag, f"{path.name}:{line}: a literal aria-label goes stale; bind it to the panel data"


def test_description_ids_come_from_useid_not_from_titles():
    """A title-derived summary id collides when a panel family mounts twice; the id must come from React.useId() via the shared helper."""
    src = _strip_line_comments(CHARTS.read_text(encoding="utf-8"))
    m = re.search(r"function useChartA11y\([^)]*\) \{(.*?)\n\}", src, re.S)
    assert m, "the useChartA11y helper is missing from dashboard-charts.jsx"
    body = m.group(1)
    assert "React.useId()" in body, "useChartA11y derives the summary id from something collidable"
    assert "descText: description || null" in body, "useChartA11y must expose descText for the hidden summary"


def test_helper_is_reachable_where_scripts_load_out_of_order():
    """context-growth-view.jsx loads BEFORE dashboard-charts.jsx, so ContextChart must reach the helper through window at render time."""
    charts = CHARTS.read_text(encoding="utf-8")
    assert "window.useChartA11y = useChartA11y;" in charts
    html = (ROOT / "public" / "index.html").read_text(encoding="utf-8")
    assert re.search(
        r'<script[^>]*src="/src/context-growth-view\.jsx"[^>]*>'
        r'.*?<script[^>]*src="/src/dashboard-charts\.jsx"',
        html, re.S), "context-growth-view.jsx no longer loads before dashboard-charts.jsx; the window.useChartA11y rationale may be stale"
    assert "window.useChartA11y(" in CGV.read_text(encoding="utf-8"), "ContextChart must call window.useChartA11y(...)"


REGION_RE = re.compile(r'<div aria-live="polite" aria-atomic="true" className="sr-only">')


def test_live_region_exists_outside_the_panel_tree():
    """The region is part of App's own render, not a panel's (panels remount on every refetch): polite, atomic, no role="alert", no focus()."""
    src = APP.read_text(encoding="utf-8")
    assert REGION_RE.search(src), 'no <div aria-live="polite" aria-atomic="true" className="sr-only"> live region in app.jsx'
    assert 'role="alert"' not in src
    assert ".focus(" not in src
    start = src.index("function App(")
    end_m = re.search(r"^\}", src[start:], re.M)
    assert end_m is not None, "function App( has no closing brace"
    app_fn = src[start:end_m.start() + start]
    assert REGION_RE.search(app_fn), "the live region left App's own render; an unmounted region cannot announce"
    assert '<div className="app-root">' in app_fn


def test_live_region_announces_only_after_the_refetch_lands():
    """The announcement is set in the dashboard refetch effect; the SSE handler only records the pending line and bumps the nonce."""
    src = _strip_line_comments(APP.read_text(encoding="utf-8"))
    i = src.index("/api/dashboard?range=")
    start = src.rindex("useEffect(", 0, i)
    dep = "[backendOn, activeProject, activeRange, dashNonce]);"
    end = src.index(dep, i) + len(dep)
    effect = src[start:end]
    assert "setBackendDash(b)" in effect, "the dashboard refetch effect moved; relocate this guard with it"
    assert effect.index("setBackendDash(b)") < effect.index("refreshRef"), "the announcement fires before the refetch's data lands"
    j = src.index("addEventListener('ingest_done', onIngest)")
    sse_start = src.rindex("useEffect(", 0, j)
    sse_dep = "}, [backendOn]);"
    sse_end = src.index(sse_dep, j) + len(sse_dep)
    sse = src[sse_start:sse_end]
    assert "refreshRef.current = window.ingestChangeSummary(e)" in sse, "the SSE handler must record the pending what-changed line"
    assert "setDashNonce(n => n + 1)" in sse
    assert "setRefreshMsg" not in sse, "the SSE handler must not set the announcement itself"
    # A failed refetch must drop the pending line: a stale one would mislabel the NEXT announcement.
    catch_m = re.search(r"\.catch\(err => \{(.*?)\}\);", effect, re.S)
    assert catch_m, "the dashboard refetch lost its block-bodied catch"
    assert "refreshRef.current = null" in catch_m.group(1), "a failed refetch must clear refreshRef"


def test_ingest_change_summary_degrades_on_unknown_payloads():
    """Unreadable payloads omit the what-changed line without crashing SSE; app.jsx reaches the helper through window."""
    src = EVENT_HELPERS.read_text(encoding="utf-8")
    m = re.search(r"function ingestChangeSummary\(e\) \{(.*?)\n\}", src, re.S)
    assert m, "the ingestChangeSummary helper is missing from event-helpers.jsx"
    body = m.group(1)
    assert "try {" in body and "catch" in body
    assert "inserted" in body and "reparsed" in body and "deleted" in body
    assert "window.ingestChangeSummary" in APP.read_text(encoding="utf-8"), "app.jsx must reach the helper through window"


def test_sr_only_hides_visually_but_not_from_readers():
    body_m = re.search(r"\.sr-only\s*\{([^}]*)\}", css_src())
    assert body_m, "no .sr-only rule in app.css"
    for prop in ("position: absolute", "width: 1px", "height: 1px", "overflow: hidden", "clip:"):
        assert prop in body_m.group(1), f".sr-only lost {prop!r} -- it must hide visually only"


def test_sr_only_spans_exist_in_the_chart_files():
    sites = sum(path.read_text(encoding="utf-8").count('<span className="sr-only"') for path in _SVG_FILES)
    assert sites >= 8, f"only {sites} sr-only spans across the chart files -- the guard would pass vacuously"


def _timeline_container_tag() -> str:
    src = APP.read_text(encoding="utf-8")
    return _opening_tag(src, src.index('<div className="timeline"'))


def test_inspector_timeline_is_a_reachable_listbox():
    """The timeline is a Tab-reachable, named listbox whose aria-activedescendant names the highlighted option."""
    tag = _timeline_container_tag()
    for needle, why in (('role="listbox"', "rows are not exposed as a selectable collection"), ("tabIndex={0}", "the listbox is not in the tab order"),
                        ("aria-activedescendant={", "the listbox names no active option"), ('aria-label="', "the listbox carries no accessible name")):
        assert needle in tag, f"the timeline container lacks {needle}: {why}"


def test_inspector_rows_render_as_listbox_options():
    """Each TimelineRow is a listbox option: an id (what aria-activedescendant names), role="option" and an aria-selected binding."""
    src = APP.read_text(encoding="utf-8")
    start = src.index("function TimelineRow(")
    body = src[start:src.index("\n}", start)]
    assert re.search(r"\bid=\{", body), "TimelineRow renders no id -- aria-activedescendant names nothing"
    assert 'role="option"' in body, 'TimelineRow carries no role="option"'
    assert "aria-selected={" in body, "TimelineRow binds no aria-selected"


def test_inspector_keys_drive_the_click_selection_path():
    """Enter, Space and the arrows drive the SAME setSelected path as a row click, clamped against the last visible row."""
    tag = _timeline_container_tag()
    assert "onKeyDown={" in tag, "the timeline listbox binds no onKeyDown"
    src = APP.read_text(encoding="utf-8")
    handler_m = re.search(r"const onTimelineKeyDown = \(ev\) => \{(.*?)\n  \};", src, re.S)
    assert handler_m, "the onTimelineKeyDown handler moved; relocate this guard with it"
    handler = handler_m.group(1)
    for key in ("'ArrowDown'", "'ArrowUp'", "'Enter'", "' '"):
        assert key in handler, f"the timeline key handler never matches {key}"
    assert "setSelected" in handler, "the timeline key handler bypasses setSelected"
    assert handler.count("window.moveTimelineIndex(activeIdx, visible.length,") == 2, "the arrow moves no longer clamp against the last visible row"
    assert "revealRow(" in handler, "the arrow moves no longer reveal the active row"
    assert "onClick={() => setSelected(idx)}" in src, "the row click no longer routes through setSelected(idx)"


def test_every_select_has_an_accessible_name():
    """Every <select> in src/*.jsx carries an aria-label, an aria-labelledby, or an id a <label htmlFor> in the same file names."""
    total = 0
    for path in sorted((ROOT / "src").glob("*.jsx")):
        src = _strip_line_comments(path.read_text(encoding="utf-8"))
        for m in re.finditer(r"<select\b", src):
            total += 1
            line = src.count("\n", 0, m.start()) + 1
            tag = _opening_tag(src, m.start())
            if "aria-label=" in tag or "aria-labelledby=" in tag:
                continue
            id_attr = re.search(r'\bid=(?:"([^"]+)"|\{([^}]+)\})', tag)
            assert id_attr, f"{path.name}:{line}: <select> carries no aria-label, aria-labelledby or id"
            literal, bound = id_attr.group(1), id_attr.group(2)
            if literal is not None:
                named = re.search(r"<label[^>]*htmlFor=\"" + re.escape(literal) + "\"", src)
            else:
                named = re.search(r"<label[^>]*htmlFor=\{" + re.escape(bound) + r"\}", src)
            assert named, f"{path.name}:{line}: <select> id={id_attr.group(0)} is named by no <label htmlFor> in the same file"
    assert total >= 6, f"only {total} <select> elements found across src/*.jsx -- the guard would pass vacuously"


def _oklch_over_hex(L: float, C: float, h_deg: float, alpha: float, over_hex: str) -> str:
    """Composite an oklch(...) colour at `alpha` over an #rrggbb surface as browsers paint it (gamma-encoded source-over); returns #rrggbb."""
    h = math.radians(h_deg)
    a, b = C * math.cos(h), C * math.sin(h)
    # oklch -> oklab -> cubed LMS -> linear sRGB (Ottosson matrices).
    lms = [(L + 0.3963377774 * a + 0.2158037573 * b) ** 3, (L - 0.1055613458 * a - 0.0638541728 * b) ** 3, (L - 0.0894841775 * a - 1.2914855480 * b) ** 3]
    rgb = (4.0767416621 * lms[0] - 3.3077115913 * lms[1] + 0.2309699292 * lms[2], -1.2684380046 * lms[0] + 2.6097574011 * lms[1] - 0.3413193965 * lms[2], -0.0041960863 * lms[0] - 0.7034186147 * lms[1] + 1.7076147010 * lms[2])

    def enc(c):
        c = max(0.0, min(1.0, c))
        return 12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055

    over = [int(over_hex.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4)]
    comp = (round(alpha * enc(c) * 255 + (1 - alpha) * o) for c, o in zip(rgb, over))
    return "#" + "".join(f"{v:02x}" for v in comp)


def _selected_row_surface() -> str:
    """The selected transcript row's surface: the --accent-soft highlight over --bg, both read from app.css."""
    m = re.search(r"--accent-soft:\s*oklch\(\s*([\d.]+)\s+([\d.]+)\s+"
                  r"([\d.]+)\s*/\s*([\d.]+)\s*\)", css_src())
    assert m, "--accent-soft is no longer an oklch token; recompute the selected-row surface"
    L, C, h_deg, alpha = (float(g) for g in m.groups())
    return _oklch_over_hex(L, C, h_deg, alpha, _hex_token("bg"))


def test_selected_row_timestamp_meets_aa_on_the_highlight():
    """Whatever paints the timestamp on the SELECTED row must reach 4.5:1 against the composited highlight (--muted alone is 3.77:1)."""
    surface = _selected_row_surface()
    rule = re.search(r"\.trow\.sel \.trow-time\s*\{([^}]*)\}", css_src())
    if rule:
        color = re.search(r"color:\s*(?:var\(--([a-z0-9-]+)\)|"
                          r"(#[0-9a-fA-F]{6}))", rule.group(1))
        assert color, ".trow.sel .trow-time sets no color -- the timestamp inherits --muted (3.77:1)"
        fg = color.group(2) or _hex_token(color.group(1))
    else:
        # No selected-row override: the timestamp is --muted; compute the real pair so the failure names the ratio.
        fg = _hex_token("muted")
    r = _ratio(fg, surface)
    assert r >= AA, f"the selected-row timestamp {fg} over the composited highlight {surface} computes {r:.2f}:1, below the 4.5:1 AA floor"
