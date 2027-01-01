"""Source-level guards for the Overview accessibility requirements.

Same boundary as test_a11y_wiring.py and test_panel_wiring.py (node cannot parse JSX, nothing renders React); these guards read the sources and pin:

1. the Overview legend checkbox rows never dim their TEXT through an opacity binding on the row's <label> (muted is 4.84:1 over --bg-card at full opacity, 2.51:1 at 0.6);
2. the legend checkbox box stays in proportion with the 11px legend text, no larger than the 14px panel title, and the 24x24 target of SC 2.5.8 is met by the SPACING exception (centres at least 24px apart) on every container;
3. each TopBar nav button carries `aria-current` bound to its own route equality;
4. the CSS mechanisms that keep the Overview inside 320 px.
"""
from __future__ import annotations

import re
from pathlib import Path

from tests.test_a11y_wiring import _opening_tag, _panel_src
from tests.test_panel_wiring import _strip_line_comments

ROOT = Path(__file__).resolve().parents[1]
EXTRA = ROOT / "src" / "dashboard-charts-extra.jsx"
TOOL_PANEL = ROOT / "src" / "tool-error-panel.jsx"
REPLY_PANEL = ROOT / "src" / "reply-latency-panel.jsx"
RSIZES_PANEL = ROOT / "src" / "response-sizes-panel.jsx"
ERRORS_PANEL = ROOT / "src" / "api-errors-panel.jsx"
HEATMAP_PANEL = ROOT / "src" / "activity-heatmap-panel.jsx"
APP = ROOT / "src" / "app.jsx"
CSS = ROOT / "public" / "app.css"


def _legend_srcs() -> list[str]:
    """Every module that may hold legend checkbox rows; a handwritten row must not hide in one."""
    return [_strip_line_comments(path.read_text(encoding="utf-8")) for path in (EXTRA, TOOL_PANEL, REPLY_PANEL, RSIZES_PANEL, ERRORS_PANEL)]


def _checkbox_row() -> tuple[str, str]:
    """The shared legend row's (label tag, input tag); exactly one row shape may exist across the modules."""
    rows = []
    for src in _legend_srcs():
        for m in re.finditer(r'<input type="checkbox"', src):
            open_lt = src.rindex("<label", 0, m.start())
            label_tag = _opening_tag(src, open_lt)
            if not src[open_lt + len(label_tag):m.start()].strip():
                rows.append((label_tag, _opening_tag(src, m.start())))
    assert len(rows) == 1, f"expected the 1 shared LegendCheckboxRow shape, found {len(rows)} -- a hand-rolled legend row appeared; reuse the shared component"
    return rows[0]


def _legend_call_sites() -> int:
    # The bare spelling is a same-file call; the window-qualified one is how every other file reaches the shared row.
    return sum(src.count("<LegendCheckboxRow") + src.count("<window.LegendCheckboxRow") for src in _legend_srcs())


# -- Legend text is never dimmed below AA ------------------------------

def test_legend_rows_never_dim_their_text():
    """Any `opacity` on the row <label> is banned: --muted over --bg-card has no room to dim (full opacity 4.84:1, 0.95 drops to 4.51:1 and 0.9 to 4.15:1, under AA's 4.5:1)."""
    label_tag = _checkbox_row()[0]
    assert "opacity" not in label_tag, f"a legend row label dims its text: {label_tag.strip()!r}; the on/off affordance belongs on the checkbox"
    assert _legend_call_sites() == 8, f"{_legend_call_sites()} of the 8 legend rows use the shared LegendCheckboxRow"


def test_legend_rows_keep_a_nontext_state_affordance():
    """The checkbox IS the colour key: the row holds exactly TWO spans (series name and count), so a re-added swatch or decorative span fires."""
    body = _panel_src("LegendCheckboxRow", _strip_line_comments(EXTRA.read_text(encoding="utf-8")))
    assert body.count("<span") == 2, f"the shared legend row holds {body.count('<span')} spans, expected 2 -- a swatch came back"
    # The accent binding must sit on the INPUT tag: a substring search over the body would also match a swatch's background.
    input_tag = _checkbox_row()[1]
    assert "accentColor: color" in input_tag, f"the legend checkbox does not carry the series colour: {input_tag.strip()!r}"
    assert "checked={checked}" in input_tag, f"the legend checkbox no longer binds `checked`: {input_tag.strip()!r}"
    assert "opacity" not in body, "the shared legend row dims something"


# -- Checkbox targets are at least 24x24 -------------------------------

# SC 2.5.8's spacing exception requires the 24px circles around undersized
# targets not to touch; 25px centre separation leaves a margin over tangency.
_LEGEND_MIN_CENTRE_SEP_PX = 25
# Checkboxes must not exceed the panel title's 14px font size.
_LEGEND_TITLE_PX = 14


def _legend_box_px(input_tag: str) -> int:
    """The legend checkbox's rendered edge, read off its inline style; width and height must be one literal."""
    w = re.search(r"width: (\d+)", input_tag)
    h = re.search(r"height: (\d+)", input_tag)
    assert w and h, f"the legend checkbox {input_tag.strip()!r} sets no explicit px width/height"
    assert w.group(1) == h.group(1), f"the legend checkbox is {w.group(1)}x{h.group(1)} -- a non-square target"
    return int(w.group(1))


def _legend_container_gaps(src: str) -> list[tuple[int, int]]:
    """Every legend container's (row, column) gap pair, in source order.

    A legend container is the BLOCK-level `display: 'flex'` row with `flexWrap: 'wrap'` and `fontSize: 11` (the toolbars beside it are `inline-flex`); the gap is read from THAT style object's own braces, so no sibling's `gap` leaks in.
    """
    pairs = []
    for m in re.finditer(re.escape("flexWrap: 'wrap'"), src):
        open_brace = src.rindex("{", 0, m.start())
        close_brace = src.index("}", m.end())
        style = src[open_brace:close_brace]
        if "display: 'flex'" not in style or "fontSize: 11" not in style:
            continue  # an inline-flex toolbar, not a legend container
        g = re.search(r"gap: '(\d+)px(?:\s+(\d+)px)?'", style)
        assert g, f"a legend container sets no explicit px gap: {style.strip()!r}"
        row, col = g.group(1), g.group(2) or g.group(1)
        pairs.append((int(row), int(col)))
    return pairs


def test_legend_checkboxes_are_proportionate_to_the_legend_text():
    """The box must not exceed the 14px panel title above the 11px legend text."""
    box = _legend_box_px(_checkbox_row()[1])
    assert box <= _LEGEND_TITLE_PX, f"the legend checkbox is {box}x{box}px -- larger than the {_LEGEND_TITLE_PX}px panel title above it"


def test_legend_rows_keep_the_sc_2_5_8_spacing_exception():
    """The 24px circles around undersized targets must not touch: consecutive centres at least 25px apart, taking the checkbox edge as the band (a taller child only adds separation); the column gap is bounded the same way."""
    box = _legend_box_px(_checkbox_row()[1])
    gaps = [g for src in _legend_srcs() for g in _legend_container_gaps(src)]
    # Eight call sites share seven containers (ToolUsagePanel shares one for per-tool and Other rows).
    assert len(gaps) == 7, f"{len(gaps)} of the 7 legend containers read as a wrapping flex row with an explicit px gap"
    for row_gap, col_gap in gaps:
        assert box + row_gap >= _LEGEND_MIN_CENTRE_SEP_PX, f"a legend container spaces its rows {row_gap}px ({box}px box), under the {_LEGEND_MIN_CENTRE_SEP_PX}px SC 2.5.8 spacing exception"
        assert box + col_gap >= _LEGEND_MIN_CENTRE_SEP_PX, f"a legend container spaces its columns {col_gap}px ({box}px box), under the {_LEGEND_MIN_CENTRE_SEP_PX}px SC 2.5.8 spacing exception"


# -- The nav exposes its current page ----------------------------------

def test_topbar_nav_buttons_carry_aria_current():
    """Each TopBar nav button binds aria-current to its OWN route equality (the .on class alone is invisible to assistive technology)."""
    src = _strip_line_comments((APP.parent / "app-navigation.jsx").read_text(encoding="utf-8"))
    start = src.index("function TopBar(")
    nxt = re.search(r"^function ", src[start + 1:], re.M)
    topbar = src[start:start + 1 + nxt.start() if nxt else len(src)]
    buttons = re.findall(r"<button\b", topbar)
    assert len(buttons) == 4, f"TopBar renders {len(buttons)} nav buttons, expected 4"
    for route in ("dashboard", "sessions", "cache", "session"):
        assert re.search(r"aria-current=\{route === '" + route + r"' \? 'page' : undefined\}", topbar), f"the {route!r} nav button binds no aria-current for its route"
    assert topbar.count("aria-current=") == 4, "aria-current leaked onto a non-nav element of TopBar"


# -- The Overview fits 320 px ------------------------------------------

def test_panel_toolbars_wrap_below_320():
    """Panel toolbars and header rows must wrap to avoid horizontal overflow."""
    src = _strip_line_comments(EXTRA.read_text(encoding="utf-8"))
    heat = _strip_line_comments(HEATMAP_PANEL.read_text(encoding="utf-8"))
    for panel, psrc in (("ToolUsagePanel", src), ("ActivityHeatmapPanel", heat), ("CostByContextPanel", src)):
        body = _panel_src(panel, psrc)
        assert "flexWrap: 'wrap'" in body, f"{panel} carries no flexWrap: 'wrap' anywhere -- one of its rows overflows 320 px"
        header_m = re.search(r"borderBottom: `1px solid \$\{TH_X\.border\}`, display: 'flex', alignItems: 'center', gap: 16[^}]*", body)
        assert header_m, f"{panel}'s header row moved -- relocate this guard with it"
        assert "flexWrap: 'wrap'" in header_m.group(0), f"{panel}'s header row does not wrap and overflows 320 px"
        tool_m = re.search(r"display: 'inline-flex'[^{}]*gap: 6,[^{}]*", body)
        assert tool_m, f"{panel}'s toolbar moved -- relocate this guard with it"
        assert "flexWrap: 'wrap'" in tool_m.group(0), f"{panel}'s toolbar does not wrap and overflows 320 px"
    app = _strip_line_comments((APP.parent / "dashboard-view.jsx").read_text(encoding="utf-8"))
    row_m = re.search(r"display: 'flex', alignItems: 'center', justifyContent: 'flex-end'[^{}]*", _panel_src("TokenBreakdownPanel", app))
    assert row_m, "TokenBreakdownPanel's filter row moved; relocate this guard"
    assert "flexWrap: 'wrap'" in row_m.group(0), "TokenBreakdownPanel's model filter row does not wrap and overflows 320 px"


def test_context_growth_panel_is_one_chart_on_a_measured_width():
    """The panel measures its own box and renders exactly one ComparisonRow, with no per-model cell geometry left to overflow a 320 px card."""
    src = _strip_line_comments(EXTRA.read_text(encoding="utf-8"))
    assert "ContextSubPanel" not in src, "the per-model sub-panel grid is back -- relocate the 320 px guards onto it (#649)"
    panel = _panel_src("ContextGrowthPanel", src)
    assert "cellW" not in panel and "cellH" not in panel, "per-model cell geometry survives the grid's removal"
    assert "ResizeObserver(" in panel, "ContextGrowthPanel no longer measures its own box"
    assert panel.count("<window.ComparisonRow") == 1, "the comparison chart is not mounted exactly once"


def test_topbar_stacks_instead_of_overflowing():
    """The 3-column topbar grid has a ~760px min-content; below 800px it must stack: one column, every row wrapping."""
    css = CSS.read_text(encoding="utf-8")
    m = re.search(r"@media \(max-width: 800px\)[^{]*\{(.*?)\n\}", css, re.S)
    assert m, "no @media (max-width: 800px) block in app.css -- the 3-column topbar overflows below ~760px"
    block = m.group(1)
    assert re.search(r"\.topbar\s*\{[^}]*grid-template-columns: 1fr", block), "the narrow topbar keeps its 3-column grid"
    assert "height: auto" in block, "the stacked topbar keeps height: 52px -- the stacked rows clip"
    for sel in (".topnav", ".topbar-left", ".topbar-right"):
        assert re.search(re.escape(sel) + r"[^{}]*\{[^}]*flex-wrap: wrap", block), f"{sel} does not wrap inside the stacked topbar"
