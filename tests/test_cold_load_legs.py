"""Source pins for what keeps a slow first load from moving the page. On CI the
stylesheet and the projects arrive too fast for the browser guard to see one missing."""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "public" / "index.html"
CSS = ROOT / "public" / "app.css"
APP = ROOT / "src" / "app.jsx"
PICKER = ROOT / "src" / "picker.jsx"
PERF = ROOT / "src" / "perf.js"

FAMILIES = ("Inter", "JetBrains Mono")


def _css_rule(selector: str) -> str:
    css = CSS.read_text(encoding="utf-8")
    return css[css.index(selector + " {"):].partition("}")[0]


def test_both_faces_are_preloaded_at_parse_time():
    for family in FAMILIES:
        line = next(line for line in INDEX.read_text(encoding="utf-8").splitlines()
                    if 'rel="preload"' in line and f"/{family.lower().replace(' ', '')}/" in line)
        # A preload in another mode than the font's own fetch warms nothing.
        assert 'as="font"' in line and "crossorigin" in line, family


def test_the_css2_link_never_swaps_after_first_paint():
    link = next(line for line in INDEX.read_text(encoding="utf-8").splitlines() if "fonts.googleapis.com/css2" in line)
    assert "display=block" in link, "a late swap reflows every text"
    for family in FAMILIES:
        assert family.replace(" ", "+") in link, f"{family}'s preloaded file belongs to no family"


def test_perf_js_loads_the_faces_eagerly():
    src = PERF.read_text(encoding="utf-8")
    specs = src[src.index("document.fonts.load"):].partition(");")[0]
    for family in FAMILIES:
        assert family in specs, f"{family} loads only at the first paint"
    assert "'ABCXYZ" in src, "without the latin sample a subset may load that lacks the page's glyphs"


def test_the_picker_strip_mounts_before_the_list_lands():
    """A gate that waits for the projects inserts the strip late and pushes the page down."""
    src = APP.read_text(encoding="utf-8")
    i = src.index("<window.ProjectPicker")
    gate = src[max(0, i - 160):i]
    assert "backendOn && !isGuest && window.featureOn('project_picker') && (" in gate
    assert "projects" not in gate


def test_the_picker_placeholder_fills_the_loaded_box():
    """Before the projects land the strip renders from an empty list, so they fill it."""
    src = PICKER.read_text(encoding="utf-8")
    start = src.index("function ProjectPicker(")
    assert "projects || []" in src[start:start + 1600]
    assert "pp-btn" in src


def test_the_strip_is_one_fixed_height_row_at_every_width():
    """A strip that wraps, or chips that do, change its height once the projects land."""
    strip, chip = _css_rule(".project-picker"), _css_rule(".pp-btn")
    assert "flex-wrap: nowrap" in strip and "overflow-x: auto" in strip
    assert "flex-shrink: 0" in chip and "white-space: nowrap" in chip
