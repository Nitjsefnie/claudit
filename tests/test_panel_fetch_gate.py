"""Panel requests wait for /api/dashboard to settle: the origin is one
worker. Node cannot parse JSX, so these checks read the sources."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

GATED = {
    ("src/activity-heatmap-panel.jsx", "/api/activity-heatmap"),
    ("src/api-errors-panel.jsx", "/api/api-errors"),
    ("src/context-impact-panel.jsx", "/api/context-impact"),
    ("src/cost-by-agent-panel.jsx", "/api/cost-by-agent"),
    ("src/dashboard-charts-extra.jsx", "/api/context-growth/traces"),
    ("src/dashboard-charts-extra.jsx", "/api/tool-usage"),
    ("src/dashboard-charts-extra.jsx", "/api/cost-by-context"),
    ("src/dashboard-summary.jsx", "/api/period-before"),
    ("src/limits-panel.jsx", "/api/limits"),
    ("src/perf-panel.jsx", "/api/web-metrics"),
    ("src/project-course-panel.jsx", "/api/project-course"),
    ("src/reply-latency-panel.jsx", "/api/reply-latency"),
    ("src/tool-error-panel.jsx", "/api/tool-error-rate"),
}

# Requests outside the dashboard's panels: the app shell's own, a click,
# the beacon, and the cache route's views.
UNGATED = {
    ("src/app.jsx", "/api/sessions/"),
    ("src/app.jsx", "/api/me"),
    ("src/app.jsx", "/api/projects"),
    ("src/app.jsx", "/api/models"),
    ("src/app.jsx", "/api/dashboard"),
    ("src/app.jsx", "/api/events"),
    ("src/app-navigation.jsx", "/api/export"),
    ("src/app-navigation.jsx", "/api/freshness"),
    ("src/perf.js", "/api/metrics"),
    ("src/sessions-list.jsx", "/api/dashboard"),
    ("src/views/cache-view.jsx", "/api/cache"),
    ("src/views/context-growth-view-v2.jsx", "/api/context-growth/agg"),
    ("src/views/context-growth-view-v2.jsx", "/api/context-growth/session/"),
}

# The Cache page's sections start at once and show loading and error text; they share the loader's guard, not its wait.
SECTIONS = {("src/sessions-list.jsx", "/api/dashboard"), ("src/views/cache-view.jsx", "/api/cache"), ("src/views/context-growth-view-v2.jsx", "/api/context-growth/agg"), ("src/views/context-growth-view-v2.jsx", "/api/context-growth/session/")}
SECTION = re.compile(r"return\s+window\.dashboardFetch\.ifCurrent(\()\s*window\.dashboardFetch\.getJson\(\s*$")
GATE = re.compile(r"return\s+window\.dashboardFetch\.loadPanel(\()\s*(\w+)\s*,\s*$")


def _strip_comments(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"(?<![:'\"\w])//.*$", "", src, flags=re.M)


def _closing_paren(src: str, start: int) -> int:
    depth, quote, i = 0, "", start
    while i < len(src):
        c = src[i]
        if quote:
            i += c == "\\"
            quote = "" if c == quote else quote
        elif c in "'\"`":
            quote = c
        else:
            depth += (c == "(") - (c == ")")
            if not depth:
                return i
        i += 1
    raise AssertionError(f"no closing parenthesis for offset {start}")


def _gate_ok(src: str, at: int) -> bool:
    """The url is loadPanel's second argument, the whole call is the effect's
    return, and its ref is declared in the same component."""
    gate = GATE.search(src[:at])
    if not gate:
        return False
    start = src.rfind("\nfunction ", 0, at)
    declared = re.search(rf"const {gate[2]} = (React\.)?useRef\(null\);", src[start:at])
    return bool(declared) and src[_closing_paren(src, gate.start(1)) + 1:].lstrip().startswith(";")


def _api_sites() -> dict[tuple[str, str], list[tuple[str, int]]]:
    files = subprocess.run(["git", "ls-files", "src/*.js", "src/*.jsx"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
    sites: dict[tuple[str, str], list[tuple[str, int]]] = {}
    for rel in files:
        src = _strip_comments((ROOT / rel).read_text(encoding="utf-8"))
        for m in re.finditer(r"[`'\"](/api/[\w/-]*)", src):
            sites.setdefault((rel, m.group(1)), []).append((src, m.start()))
    return sites


def test_every_api_request_in_the_served_scripts_is_classified():
    assert set(_api_sites()) == GATED | UNGATED


def test_every_panel_request_goes_through_loadPanel_with_its_own_ref_and_cancels_with_its_effect():
    sites = _api_sites()
    bad = sorted({site for site in GATED for at in sites[site] if not _gate_ok(*at)})
    assert not bad, f"not returned from the effect as loadPanel(ref, url, ...) with its own ref: {bad}"


def _panel_src(rel: str) -> str:
    return _strip_comments((ROOT / rel).read_text(encoding="utf-8"))


def test_the_cost_by_context_panels_share_one_request_and_the_heatmap_defaults_a_cleared_answer():
    assert re.search(r"loadPanel\(shown, `/api/cost-by-context.*?\}, u => window\.costByContext\.fetch\(u, nonce\)\);", _panel_src("src/dashboard-charts-extra.jsx"), re.S)
    assert "setCells(b.cells || [])" in _panel_src("src/activity-heatmap-panel.jsx")


def test_a_panel_without_an_answer_does_not_claim_an_empty_range():
    """A failed or first request leaves `shown.current` null: the empty-range text and the zero total are for an answer."""
    extra = "src/dashboard-charts-extra.jsx"
    for rel, phrase in [(extra, "no sessions in range"), (extra, "no tool data in range"), ("src/reply-latency-panel.jsx", "no reply-latency data in range"), ("src/tool-error-panel.jsx", "no tool calls in range"), ("src/api-errors-panel.jsx", "no API errors in range")]:
        assert re.search(rf"(?<![!\w.])shown\.current\s*\?\s*'{phrase}'\s*:\s*'no data loaded'", _panel_src(rel)), (rel, phrase)
    assert re.search(r"(?<![!\w.])shown\.current\s*\?\s*`Total: \$\{[^`]*`\s*:\s*'Total: \u2014'", _panel_src(extra))


def test_a_tooltip_neither_outlives_its_answer_nor_describes_a_panel_without_one():
    sites = _api_sites()
    for site in GATED - {("src/limits-panel.jsx", "/api/limits"), ("src/context-impact-panel.jsx", "/api/context-impact"), ("src/project-course-panel.jsx", "/api/project-course"), ("src/dashboard-summary.jsx", "/api/period-before"), ("src/cost-by-agent-panel.jsx", "/api/cost-by-agent"), ("src/dashboard-charts-extra.jsx", "/api/context-growth/traces")}:
        src, at = sites[site][0]
        gate = GATE.search(src[:at])
        assert gate, site
        open_paren = gate.start(1)
        assert "setTip(null)" in src[open_paren:_closing_paren(src, open_paren)], site
    for rel in ["src/activity-heatmap-panel.jsx", "src/dashboard-charts-extra.jsx"]:
        assert re.search(r"\{tip && shown\.current && <window\.DashTooltip", _panel_src(rel)), rel
    comparison = _panel_src("src/context-growth-comparison.jsx")
    assert re.search(r"useEffect\(\(\) => \{\s*setTip\(null\);\s*\}, \[byModel, models\]\);", comparison) and "{tip && series.length > 0 && <window.DashTooltip" in comparison


def test_every_cache_page_request_returns_the_loaders_guard_from_its_effect():
    sites = _api_sites()
    for site in SECTIONS:
        assert len(sites[site]) == 1, site
        src, at = sites[site][0]
        gate = SECTION.search(src[:at])
        assert gate and src[_closing_paren(src, gate.start(1)) + 1:].lstrip().startswith(";"), site
    for rel, n in [("src/views/cache-view.jsx", 1), ("src/views/context-growth-view-v2.jsx", 2)]:
        assert all(_panel_src(rel).count(effect) == n for effect in ["setData(null);", "setErr(null);", "e => setErr(e.message)"]), rel
