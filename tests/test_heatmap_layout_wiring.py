"""Pin the Activity Heatmap's responsive layout at source level.
The cell-width floor must not force the grid beyond a narrow panel. The
legend gradient must scale with its flex-shrunk SVG rather than overflow at
its fixed user-unit width. Source checks catch removal of those mechanisms;
the browser guard in scripts/ci/panel_layout.mjs checks rendered geometry."""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest
from tests.node_run import run_node

ROOT = Path(__file__).resolve().parents[1]
EXTRA = ROOT / "src" / "activity-heatmap-panel.jsx"


def _geometry_block() -> str:
    """The panel's own geometry lines, `const padL` to `sumRowY`: arithmetic
    restated here would stay green beside a panel that computes something else."""
    m = re.search("".join(rf"^  const {name} = [^\n]*\n" for name in
                          ("padL", "SUM_GAP", "cellW", "cellH", "h", "sumColX", "sumRowY")),
                  EXTRA.read_text(encoding="utf-8"), re.M)
    assert m, "the heatmap's geometry block moved or was renamed"
    return m.group(0).rstrip("\n")


def _geometry_at(widths: list[int]) -> dict:
    script = f"""const out = {{}};
for (const w of {json.dumps(widths)}) {{
{_geometry_block()}
  out[w] = {{ cellW, gridW: padL + 25 * cellW + 23 * gap + SUM_GAP + padR }};
}}
console.log(JSON.stringify(out));"""
    proc = run_node(
        ["node"], input=script, capture_output=True, text=True, timeout=60,
        check=False, encoding="utf-8", errors="strict",
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_the_grid_fits_the_measured_width_at_every_panel_width():
    """A cell-width floor that engages at a phone's width makes the grid wider than its panel."""
    for w, g in _geometry_at([240, 292, 320, 347, 375, 600, 1200]).items():
        assert g["cellW"] > 0 and g["gridW"] <= int(w), (w, g)


def test_the_legend_gradient_is_drawn_in_units_that_scale():
    """Without the viewBox a gradient of fixed width overflows the svg that the flex row shrinks."""
    src = EXTRA.read_text(encoding="utf-8")
    assert re.search(r'data-panel="Activity Heatmap — legend"[^>]*viewBox=\{`0 0 \$\{legendW\} 10`\}'
                     r'[^>]*preserveAspectRatio="none"', src)
    assert re.search(r'<rect data-role="legend" x="0" y="0" width=\{legendW\}', src)
