"""The project picker fits its chips to the strip instead of scrolling.

The page size is measured, not fixed: only the chips that fit the strip's
current width render, the rest page through the existing prev/next
controls, and no horizontal scrollbar or overflow may remain. Nothing
below the strip may move while paging or re-fitting.

The tests cover the current packing path and retained legacy arithmetic:

- `src/picker-pages.js` packs each measured suffix and resolves selected
  projects to their variable pages, using picker-fit.js's `fitCount`.
  The old `computeFit` reader also retains node regression coverage;
  its stub models that reader's inputs, not the active sizing path.

- `src/picker.jsx` and `src/picker-measure.jsx` wiring is checked at source
  level: the measurement row, layout effect, refit triggers and cut-off.
  scripts/ci/panel_layout_rules.mjs verifies the rendered component.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from tests.node_run import run_node
from tests.test_context_impact_panel import _run

ROOT = Path(__file__).resolve().parents[1]
FIT_JS = ROOT / "src" / "picker-fit.js"
PAGES_JS = ROOT / "src" / "picker-pages.js"
APP = ROOT / "src" / "app.jsx"
PICKER = ROOT / "src" / "picker.jsx"
INDEX = ROOT / "public" / "index.html"


def _node(body: str) -> dict:
    script = f"""
      global.window = {{}};
      require({str(FIT_JS)!r});
      {body}
    """
    # Over STDIN, not -e: the payload embeds JSON, and Windows refuses a
    # CreateProcess command line over 32k (WinError 206).
    proc = run_node(
        ["node"], input=script, capture_output=True, text=True, timeout=60,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def _pages_node(body: str):
    script = f"""
      global.window = {{ getComputedStyle: () => ({{}}) }};
      require({str(FIT_JS)!r});
      if (require('node:fs').existsSync({str(PAGES_JS)!r})) {{
        require({str(PAGES_JS)!r});
      }}
      {body}
    """
    proc = run_node(
        ["node"], input=script, capture_output=True, text=True, timeout=60,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_fit_counts_how_many_chips_fit_with_gaps_and_reserve():
    """Gaps count between chips only; the reserve is consumed first."""
    out = _node("""
      const f = window.pickerFit.fitCount;
      console.log(JSON.stringify({
        all: f(1000, [100, 100, 100, 100], 6, 0),
        gap: f(300, [100, 100, 100], 6, 0),
        reserve: f(300, [100, 100, 100], 6, 100),
      }));
    """)
    assert out["all"] == 4
    # 100 + 6 + 100 = 206 fits; + 6 + 100 = 312 > 300: two chips, and the
    # gap before the one that did not fit is not consumed.
    assert out["gap"] == 2
    # The pager reserve eats one chip's worth: 300-100 = 200 room, one chip
    # (100) fits, the next step to 206 breaks.
    assert out["reserve"] == 1


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_fit_boundary_is_exact_fits_and_over_breaks():
    """A chip whose width lands exactly on the remaining room fits; one
    pixel over does not. `>` breaks, `>=` would drop exact fits and leave
    a dead margin every load."""
    out = _node("""
      const f = window.pickerFit.fitCount;
      console.log(JSON.stringify({
        exact: f(206, [100, 100], 6, 0),
        over: f(205, [100, 100], 6, 0),
        zeroAvail: f(0, [100], 6, 0),
        zeroWidth: f(50, [0], 6, 0),
      }));
    """)
    # 100 + 6 + 100 = 206 == 206: fits.
    assert out["exact"] == 2
    # One pixel less than the pair's cost: the second step 206 > 205 breaks.
    assert out["over"] == 1
    assert out["zeroAvail"] == 0
    assert out["zeroWidth"] == 1


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_fit_of_no_chips_is_zero():
    out = _node("console.log(JSON.stringify({ n: window.pickerFit.fitCount(100, [], 6, 0) }));")
    assert out["n"] == 0


def _stub_strip(inner=400, gap=6, widths=(100, 100, 100), all_w=40,
                pager_core=None, jump_w=0):
    """Exercise the retained computeFit reader's fixed-prefix measurement.
    This is legacy coverage, not a model of computePages or control sizing.
    An unregistered selector raises so a reader/stub mismatch fails."""
    node = shutil.which("node")
    assert node, "node not available"
    payload = json.dumps({
        "clientWidth": inner, "computed": {
            "paddingLeft": "10px", "paddingRight": "22px",
            "columnGap": f"{gap}px"},
        "all": all_w + 0.5,        # fractional: offsetWidth would round it
        "widths": [w + 0.5 for w in widths],
        "pager": pager_core, "jump": jump_w,
    })
    script = f"""
      global.window = {{ getComputedStyle: () => spec.computed }};
      require({str(FIT_JS)!r});
      const spec = {payload};
      // Legacy reader inputs: the reader consults
      // only querySelector/querySelectorAll/getComputedStyle and reads
      // fractional widths off getBoundingClientRect.
      function rectEl(w) {{ return {{ getBoundingClientRect: () => ({{ width: w }}) }}; }}
      const chipEls = spec.widths.map(rectEl);
      const measure = {{
        querySelectorAll: (sel) => {{
          if (sel === '.pp-proj') return chipEls;
          if (sel === '.pp-jump') return spec.jump ? [rectEl(spec.jump)] : [];
          throw new Error('unexpected selector ' + sel);
        }},
        querySelector: (sel) => (sel === '.pp-jump' && spec.jump
          ? rectEl(spec.jump) : null),
      }};
      const navs = [rectEl(26.4), rectEl(26.4)];
      const countEl = rectEl(Math.max(0, spec.pager - 52.8));
      const pagerEl = spec.pager ? {{
        querySelectorAll: (sel) => {{
          if (sel === '.pp-nav, .pp-count') return [...navs, countEl];
          throw new Error('unexpected selector ' + sel);
        }},
      }} : null;
      const strip = {{
        clientWidth: spec.clientWidth,
        querySelector: (sel) => {{
          if (sel === '.pp-measure') return measure;
          if (sel === '.pp-pager') return pagerEl;
          if (sel === '.pp-all') return rectEl(spec.all);
          throw new Error('unexpected selector ' + sel);
        }},
      }};
      console.log(JSON.stringify(window.pickerFit.computeFit(strip)));
    """
    proc = run_node([node], input=script, capture_output=True, text=True,
                    timeout=60, check=False)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_compute_fit_reads_padding_gap_all_and_chips():
    """The reader maps the strip onto fitCount's inputs: inner width is
    clientWidth minus BOTH paddings minus the slack, the gap comes from
    computed style, and chip widths come from the measure row, not the
    real chips (the real strip renders only the fitted slice, so its own
    widths would shrink the fit to itself)."""
    r = _stub_strip(inner=400, gap=6, widths=(100,) * 5, all_w=40)
    # inner = 400 - 10 - 22 - 1 slack = 367; room after All + gap = 321;
    # each chip costs 106 → 3 fit.
    assert r == 3


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_compute_fit_everything_fit_means_no_pager():
    """When every chip fits without a pager there is nothing to reserve:
    the page size is the whole list, so the pager never renders and can
    never eat a slot on wide screens."""
    r = _stub_strip(inner=400, gap=6, widths=(100, 100, 100), all_w=40)
    assert r == 3


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_compute_fit_reserves_the_rendered_pager_core():
    """Once paging is real the strip must still hold the pager: its nav
    buttons and count (jump excluded — the jump is reserved separately)
    are measured off the rendered pager and consumed before any chip."""
    r = _stub_strip(inner=400, gap=6, widths=(100,) * 6,
                    all_w=40, pager_core=100)
    # room after All + gap = 321; reserve = 100 core + 2 inner pager gaps
    # = 112; 209 left → chip 100.5, then 100.5+6+100.5 = 207 fits too, the
    # third does not: 2 chips. Without the pager the same widths fit 3 —
    # the reserve is what cost the slot.
    assert r == 2
    r0 = _stub_strip(inner=400, gap=6, widths=(100,) * 6, all_w=40)
    assert r0 == 3


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_compute_fit_reserves_the_jump_from_the_measure_row():
    """A selected project reserves its jump chip from the measure row's
    replica, whether or not the pager currently renders it — the reserve
    must not swing with what the current page shows, or the fit
    oscillates between jump-shown and jump-hidden states."""
    r = _stub_strip(inner=400, gap=6, widths=(100,) * 6,
                    all_w=40, pager_core=100, jump_w=90)
    # reserve = 100 core + 90 jump + 3 gaps = 208; 113 left → 1 chip.
    assert r == 1


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_compute_fit_returns_zero_when_nothing_fits():
    """The legacy reader reports zero when no chip fits. Current packing's
    one-chip floor is covered separately; it does not consume this reader."""
    r = _stub_strip(inner=400, gap=6, widths=(500,), all_w=40,
                    pager_core=100)
    assert r == 0


def test_picker_floors_the_degenerate_page_at_one_pinched_chip():
    """a strip too narrow for any full chip still pages one project
    at a time and never shows NaN. The packer advances by at least one
    project, marks that page pinched, and the JSX shrink-to-fit style
    applies only to that forced chip."""
    body = _picker_body()
    packing = PAGES_JS.read_text(encoding="utf-8")
    assert "Math.max(1, count)" in packing, (
        "page packing does not advance at least one chip when none fit")
    assert "ends[safePage] < 0" in body, (
        "ProjectPicker does not apply the pinched style to a forced page")
    assert "pinched ? {" in body, (
        "ProjectPicker does not gate the pinched chip's style on the "
        "pinched state — the forced chip renders at its natural width and "
        "overflows the strip")
    assert "textOverflow" in body, (
        "the pinched chip's style does not ellipsize — a long project name "
        "overflows the strip instead of truncating")
    # Scoped to the .pp-btn rule, not the file: a file-global pin is
    # satisfied by a sibling occurrence and survives the rule losing it.
    btn = _css()[_css().index(".pp-btn {"):]
    assert "flex-shrink: 0" in btn, (
        "plain chips lost flex-shrink: 0 — a squeezed chip wraps (#643) "
        "and the rendered guard's seeded chips would stop overflowing")


def _app() -> str:
    return APP.read_text(encoding="utf-8")


def _picker_body() -> str:
    """The component lives in src/picker.jsx (extracted from app.jsx in
    this change: app.jsx sat at its size baseline and entries never
    rise)."""
    src = PICKER.read_text(encoding="utf-8")
    start = src.index("function ProjectPicker(")
    return src[start:]


def _css() -> str:
    return (ROOT / "public" / "app.css").read_text(encoding="utf-8")


def test_picker_measures_in_a_layout_effect():
    """The fit pass must commit before the browser paints: the measure is
    in useLayoutEffect, never useEffect. A passive effect lets one frame
    of the full chip row paint — a visible reflow on every load."""
    body = _picker_body()
    assert "useLayoutEffect" in body, (
        "ProjectPicker fits outside useLayoutEffect — the pre-fit row can "
        "paint before the fit pass runs")
    # The measure call sits inside that effect, not beside it.
    eff = body[body.index("useLayoutEffect"):]
    assert "computePages" in eff, (
        "ProjectPicker does not pack page boundaries in its layout effect")


def test_picker_refits_on_resize_and_fonts():
    """Width changes re-fit. The strip is
    observed with a ResizeObserver (disconnected on unmount), and the
    webfont landing late re-measures — JetBrains Mono changes every chip
    width the fallback measured."""
    body = _picker_body()
    assert "ResizeObserver" in body, (
        "ProjectPicker does not observe the strip — a window resize keeps "
        "the stale page size and over- or under-fills")
    assert "disconnect" in body, (
        "ProjectPicker's ResizeObserver is never disconnected")
    assert "fonts.ready" in body, (
        "ProjectPicker does not re-fit when the webfonts land — every chip "
        "width was measured with the fallback face")


def test_picker_overflow_is_cut_off_not_scrolled():
    """No horizontal scrolling: the project strip cuts overflow off
    (overflow-x hidden), scoped to the project picker alone — the shared
    .project-picker class keeps its overflow for the range strip."""
    body = _picker_body()
    assert "overflowX" in body and "'hidden'" in body, (
        "ProjectPicker's strip does not cut overflow off — a fit slip "
        "renders a scrollbar again")
    assert 'data-picker="projects"' in body, (
        "ProjectPicker's strip carries no data-picker marker — the "
        "rendered guard cannot tell it from the range strip")


def test_picker_uses_the_pages_module_and_index_loads_it_first():
    """The measured boundaries live in plain JS, loaded before the Babel
    component that consumes them."""
    body = _picker_body()
    assert "pickerPages.computePages" in body, (
        "ProjectPicker does not drive src/picker-pages.js")
    html = INDEX.read_text(encoding="utf-8")
    fit_i = html.index('src="/src/picker-fit.js"')
    pages_i = html.index('src="/src/picker-pages.js"')
    comp_i = html.index('src="/src/picker.jsx"')
    app_i = html.index('src="/src/app.jsx"')
    assert fit_i < pages_i < comp_i < app_i, (
        "index.html loads picker page packing after the component that uses it")


def test_picker_measures_a_hidden_full_row_not_the_real_chips():
    """The measure row holds every chip, hidden: the real strip renders
    only the fitted slice, so measuring it would shrink the fit to the
    current page — a resize wider could never grow the page back."""
    body = _picker_body()
    body += (ROOT / "src/picker-measure.jsx").read_text()
    assert "pp-measure" in body, "ProjectPicker renders no hidden measure row"
    assert "aria-hidden" in body, (
        "ProjectPicker's measure row is not aria-hidden — a full hidden "
        "copy of every chip enters the accessibility tree and the tab order")


def test_picker_paging_math_survives_the_fit():
    """The pager keeps its clamped page and resolves a selected project's
    actual page from the variable boundaries."""
    body = _picker_body()
    assert "safePage" in body, "ProjectPicker lost the clamped page"
    assert "pp-jump" in body, "ProjectPicker lost the off-page jump chip"
    assert "pageForIndex" in body, (
        "ProjectPicker still derives the jump from a fixed page size")


def test_picker_exposes_project_ids_for_full_walk_verification():
    body = _picker_body() + (ROOT / "src/picker-measure.jsx").read_text()
    assert body.count("data-project-id={p.project_id}") == 2, (
        "visible and measured chips must both expose the same project id")


def test_picker_space_and_measurement_modules_are_loaded():
    html = INDEX.read_text(encoding="utf-8")
    assert html.index('/src/picker-space.js') < html.index('/src/picker-pages.js')
    assert html.index('/src/picker-measure.jsx') < html.index('/src/picker.jsx')
    assert 'window.PickerMeasure' in _picker_body()
    assert "padding: '4px 0'" in _picker_body()


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_pack_pages_measures_each_suffix_and_floors_a_pinched_page():
    """Every greedy page starts at the next unplaced chip. When no full
    chip fits beside the reserve, its signed end marks the one-chip floor."""
    out = _pages_node("""
      const p = window.pickerPages;
      console.log(JSON.stringify(p ? {
        ends: p.packPages([40, 40, 40, 100, 100], 130, 10, 30),
        pinched: p.packPages([200], 130, 10, 30),
      } : null));
    """)
    assert out == {"ends": [2, 3, 4, 5], "pinched": [-1]}


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_page_for_index_uses_variable_page_boundaries():
    out = _pages_node("""
      const p = window.pickerPages;
      console.log(JSON.stringify(p ? [
        p.pageForIndex([2, 5, 8], 1),
        p.pageForIndex([2, 5, 8], 4),
        p.pageForIndex([2, 5, 8], 7),
      ] : null));
    """)
    assert out == [0, 1, 2]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_compute_pages_reserves_the_hidden_jump_and_pager_gap():
    """The DOM reader uses the same pager reserve on every page, including
    the off-page jump replica when the selected project is not shown."""
    out = _pages_node("""
      const el = w => ({ getBoundingClientRect: () => ({ width: w * zoom }) }); let zoom = 1;
      const few = [];
      function read(jump, clientWidth = 400) {
        const chips = Array.from({length: 6}, () => el(70));
        const layer = {
          querySelectorAll: (s) => s === '.pp-proj' ? chips : [],
          querySelector: (s) => s === '.pp-jump' && jump ? el(90) : null,
        };
        const navs = [el(26), el(26), el(48)];
        const pager = { querySelectorAll: () => navs };
        const strip = {
          clientWidth, currentCSSZoom: zoom, classList: { toggle: (name, on) => few.push([name, on]) },
          querySelector: (s) => s === '.pp-measure' ? layer
            : s === '.pp-pager' ? pager
              : s === '.pp-all' ? el(40) : null,
        };
        window.getComputedStyle = () => ({
          paddingLeft: '10px', paddingRight: '22px', columnGap: '6px',
        });
        return window.pickerPages.computePages(strip);
      }
      console.log(JSON.stringify(window.pickerPages ? {
        withJump: read(true), withoutJump: read(false), zoomed: (zoom = 2.4, read(false)),
        wide: [read(false, 500), read(true, 500), read(false, 700)], few,
      } : null));
    """)
    assert out == {
        "withJump": [1, 2, 3, 4, 5, 6],
        "withoutJump": [2, 4, 6], "zoomed": [2, 4, 6],
        # Four fit without the jump button: a strip, also once a chosen project's button leaves room for two.
        "wide": [[4, 6], [2, 4, 6], [6]], "few": [["pp-few", True]] * 3 + [["pp-few", False]] * 3,
    }


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_the_list_names_every_project_with_its_usage_of_the_range_and_chooses_it():
    projects = [{"project_id": f"p-{name}", "display_name": name, "session_count": n, "total_cost": cost}
                for name, n, cost in (("widgets", 9, 30), ("site", 1, 9.5), ("free", 2, 0), ("older", 0, 0))]
    out = _run({}, f"""const chosen = [], draw = range => start(createElement(window.ProjectPicker,
        {{ projects: {json.dumps(projects)}, active: 'p-site', range, onChange: id => chosen.push(id) }}));
      draw('1d'); const list = all(TREE).find(n => n.type === 'select'); list.props.onChange({{ target: {{ value: 'p-older' }} }}); list.props.onChange({{ target: {{ value: '' }} }});
      return {{ value: list.props.value, chosen, options: list.kids.map(text), titles: all(TREE).filter(n => n.props['data-project-id'] && n.props.title).map(n => n.props.title), all: (draw('all'), text(all(TREE).find(n => n.type === 'option'))) }};""",
               loaded=[str(ROOT / f"src/{name}") for name in ("view-range.js", "picker-measure.jsx", "picker.jsx")], ready="")
    usage = ["9 sessions · $30.00", "1 session · $9.50", "2 sessions · $0.00", "no usage in 24h"]
    assert out == {"value": "p-site", "chosen": ["p-older", ""], "titles": usage, "all": "All · all time · 12 sessions · $39.50",
                   "options": ["All · 24h · 12 sessions · $39.50", *(f"{p['display_name']} · {u}" for p, u in zip(projects, usage))]}
