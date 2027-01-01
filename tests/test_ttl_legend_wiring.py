"""Source-level pins for the Prompt-Cache TTL Split legend, which stands below the plot; the browser guard (scripts/ci/panel_layout.mjs) reads the drawn boxes."""
from __future__ import annotations

import re
from pathlib import Path

from tests.test_panel_wiring import _strip_line_comments

ROOT = Path(__file__).resolve().parents[1]
CHARTS = ROOT / "src" / "dashboard-charts.jsx"
EXTRA = ROOT / "src" / "dashboard-charts-extra.jsx"
TTL = ROOT / "src" / "cache-ttl-panel.jsx"


def _ttl_module() -> Path:
    """The one module that defines CacheTTLPanel."""
    hits = [p for p in (CHARTS, EXTRA, TTL) if p.exists() and re.search(
        r"\bfunction CacheTTLPanel\b", p.read_text(encoding="utf-8"))]
    assert len(hits) == 1, (
        f"CacheTTLPanel must be defined in exactly one module, found "
        f"{[p.name for p in hits]}")
    return hits[0]


def _ttl_src() -> str:
    return _strip_line_comments(_ttl_module().read_text(encoding="utf-8"))


def test_the_page_loads_the_module_that_defines_the_ttl_panel():
    """Without its script tag window.CacheTTLPanel is undefined and the panel silently absent."""
    index = (ROOT / "public" / "index.html").read_text(encoding="utf-8")
    assert f"/src/{_ttl_module().name}" in index, (
        f"index.html does not load /src/{_ttl_module().name}, where "
        "CacheTTLPanel is defined")


def test_the_ttl_legend_anchors_below_the_share_strip_not_in_the_plot():
    """Inside the plot it covers the bars it explains and runs past the right edge of a narrow panel."""
    m = re.search(
        r"data-role=\"legend\"[^>]*transform=\{`translate\(\$\{padL[^,]*,"
        r"\s*\$\{(\w+)", _ttl_src())
    assert m, "the TTL legend carries no padL-anchored transform at all"
    assert m.group(1) == "shareBot", (
        f"the TTL legend anchors to {m.group(1)!r} -- back inside the "
        "plot, over the bars (#633)")


def test_the_ttl_legend_band_is_sized_from_its_row_count():
    """A wrapped row claims height instead of escaping the panel."""
    src = _ttl_src()
    assert re.search(r"padB = 36 \+ legRows\.length \* LEG_ROW_H", src), (
        "padB is a fixed padding again -- the legend band must grow with "
        "the legend's row count")
    assert "legRows.push([])" in src, (
        "the legend never wraps, so the row-count-sized band is dead "
        "arithmetic and a narrow viewport overflows instead")
