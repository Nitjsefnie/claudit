"""Source-level pins for the bar panels' one hover treatment and the crosshair's snap.

Bars rest at 0.3 and the hovered one lifts to 0.85. The dashed crosshair stands at the x of the datum the tooltip
describes, never at the cursor. The guards are per-file lists: a new panel with a dashed vertical extends them.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHARTS = ROOT / "src" / "dashboard-charts.jsx"
EXTRA = ROOT / "src" / "dashboard-charts-extra.jsx"
REPLY = ROOT / "src" / "reply-latency-panel.jsx"
RSIZES = ROOT / "src" / "response-sizes-panel.jsx"
TTL = ROOT / "src" / "cache-ttl-panel.jsx"
TOOLERR = ROOT / "src" / "tool-error-panel.jsx"
COMPARISON = ROOT / "src" / "context-growth-comparison.jsx"
CTXVIEW = ROOT / "src" / "context-growth-view.jsx"

# The treatment's two levels, as the reference spells them.
FIELD = "fillOpacity={isHover ? 0.85 : 0.3}"
# The other family's marker -- the brighten-to-1.0-with-a-white-stroke
# treatment this issue retires. Banned on every bar mark.
HOVER_STROKE = "stroke={isHover ? '#fff' : 'none'}"


def _strip_line_comments(src: str) -> str:
    """Drop `//` line comments, so that prose about a mistake is not read as the mistake; spares `https://`."""
    return re.sub(r"(?<![:'\"\w])//.*$", "", src, flags=re.M)


def _panel(path: Path, name: str) -> str:
    """One component's body, up to the next top-level `function`/`window.` line."""
    src = _strip_line_comments(path.read_text(encoding="utf-8"))
    start = src.index(f"function {name}(")
    nxt = re.search(r"^(?:function |window\.)", src[start + 1:], re.M)
    return src[start:start + 1 + nxt.start() if nxt else len(src)]


# Every dashed-vertical crosshair in the scanned panels carries
# strokeDasharray="2,3"; nothing else in these panels does.
_CROSSHAIR = re.compile(r"<line ([^>]*strokeDasharray=\"2,3\"[^>]*)/>", re.S)


def _crosshair_x1(src: str, panel: str) -> str:
    """The one crosshair's x1 expression; a second dashed vertical would leave one of them unchecked."""
    hits = _CROSSHAIR.findall(src)
    assert len(hits) == 1, (
        f"{panel}: expected exactly one dashed crosshair, found {len(hits)}")
    m = re.search(r"x1=\{([^}]*)\}", hits[0])
    assert m, f"{panel}: crosshair carries no x1"
    return m.group(1).strip()


def test_every_bar_panel_carries_the_one_field_treatment():
    """No bar mark keys a white stroke on hover: the white ring is the halo of the cumulative line."""
    tsp = _panel(CHARTS, "TimeSeriesPanel")
    hbar = _panel(CHARTS, "HBar")
    vbar = _panel(CHARTS, "VBar")
    ttl = _strip_line_comments(TTL.read_text(encoding="utf-8"))
    cbc = _panel(EXTRA, "CostByContextPanel")

    # The reference itself, so a treatment move is caught at its source.
    assert FIELD in tsp, "TimeSeriesPanel is the reference treatment; reread it"
    assert FIELD in hbar, "HBar bars must rest at 0.3 and lift to 0.85 on hover"
    assert FIELD in vbar, "VBar bars must rest at 0.3 and lift to 0.85 on hover"
    assert ttl.count(FIELD) == 2, (
        "both stacked TTL segments must carry the field treatment")
    # Cost by Context spells the levels through its module constants;
    # their values are pinned by test_panel_wiring.py.
    assert "BAR_OPACITY_HOVER : BAR_OPACITY" in cbc

    for panel, src in (("TimeSeriesPanel", tsp), ("HBar", hbar),
                       ("VBar", vbar), ("CacheTTLPanel", ttl),
                       ("CostByContextPanel", cbc)):
        assert HOVER_STROKE not in src, (
            f"{panel} keys a white stroke on hover; bars mark it by the 0.85 lift alone")


def test_crosshairs_snap_to_the_hovered_datum_not_the_cursor():
    """The bucket or bar centre on a bucketed panel, the interpolated point on a line panel."""
    tsp = _panel(CHARTS, "TimeSeriesPanel")
    ttl = _strip_line_comments(TTL.read_text(encoding="utf-8"))
    cbc = _panel(EXTRA, "CostByContextPanel")
    rs = _strip_line_comments(RSIZES.read_text(encoding="utf-8"))
    tu = _panel(EXTRA, "ToolUsagePanel")
    rl = _strip_line_comments(REPLY.read_text(encoding="utf-8"))

    # Bucketed panels: the crosshair sits on the hovered bucket/bar centre.
    assert _crosshair_x1(tsp, "TimeSeriesPanel") == "tip.cx"
    assert _crosshair_x1(cbc, "CostByContextPanel") == "padL + tip.idx * bw + bw / 2"
    assert _crosshair_x1(ttl, "CacheTTLPanel") == "xScale(bins[tip.idx].start) + barW / 2"
    # ..and the reference's cx is the hovered bar's centre, not the cursor.
    assert "cx: bar.x + bar.width / 2," in tsp

    # Line panels snap to the interpolated point (the outlier branch to
    # the outlier dot). The tooltip keeps following the cursor; the
    # crosshair does not.
    for name, src, snaps in (
        ("ResponseSizesPanel", rs, ["cx: xScale(best.ts),"]),
        ("ToolUsagePanel", tu, [("cx: xScale(grid.ts[bIdx]),", 2)]),
        ("ReplyLatencyPanel", rl,
         ["cx: xScale(best.ts),", "cx: xScale(bestO.tsMs),"]),
    ):
        assert _crosshair_x1(src, name) == "tip.cx", (
            f"{name}: the crosshair must read the snapped cx, not the cursor")
        for snap in snaps:
            if isinstance(snap, tuple):
                # Both branches of the hover handler snap: the "Other" band and a promoted tool.
                expr, n = snap
                assert src.count(expr) == n, (
                    f"{name}: expected {expr!r} at exactly {n} site(s), "
                    f"found {src.count(expr)}")
            else:
                assert snap in src, (
                    f"{name}: no snap computation for {snap!r} -- the tip must "
                    f"carry the datum's x the crosshair draws at")

    # The tool panel marks its position by the hovered bucket's hit column, keyed on the same snapped tip.
    terr = _strip_line_comments(TOOLERR.read_text(encoding="utf-8"))
    cmp_ = _strip_line_comments(COMPARISON.read_text(encoding="utf-8"))
    assert "tip.bi === i ? 0.12 : 0" in terr, (
        "ToolErrorRatePanel: the hit columns must key the hovered union "
        "bucket's lift on the snapped tip, not the cursor")
    assert "const ts = best.ts, bi = hitBuckets.indexOf(best.ts);" in terr, (
        "ToolErrorRatePanel: the tip must carry the snapped bucket's "
        "union index")
    assert "cx: xs(ts + bucketMs / 2)," in terr, (
        "ToolErrorRatePanel: the tip must carry the snapped bucket centre")
    assert _crosshair_x1(cmp_, "ComparisonRow") == "tip.cx"
    assert "cx: xScale(turn)," in cmp_, (
        "ComparisonRow: the tip must carry the hovered turn's plotted x")

    # ContextGrowthView keys on a hoverIdx state rather than a tip object.
    ctxv = _strip_line_comments(CTXVIEW.read_text(encoding="utf-8"))
    assert _crosshair_x1(ctxv, "ContextGrowthView") == "xScale(hoverIdx)", (
        "ContextGrowthView: the crosshair must stay snapped to the "
        "hovered turn, not the cursor")
