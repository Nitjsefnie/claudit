"""the Inspector timeline selection when a search shrinks it.

node cannot parse JSX and nothing here renders React, so the selection
semantics live in the plain-JS helper src/timeline-selection.js (node
executes it, the same boundary as test_dashboard_binning.py).
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from tests.node_run import run_node

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "src" / "timeline-selection.js"


def _run_helper(script: str) -> dict:
    proc = run_node(
        ["node", "-e", script],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_selection_recovers_when_a_search_shrinks_the_timeline():
    """The sequence: row 3 of four selected, then a search leaves two
    rows. The active option, the selected row and the detail row derive
    from ONE clamped index -- the second visible row -- and ArrowUp moves
    from IT (to the first visible row), not from the stale index two rows
    past the end. An in-range selection is untouched (identity).
    """
    script = f"""
      global.window = {{}};
      require({str(HELPER)!r});
      // select row 3 of 4, then the search leaves 2 rows visible
      const active = window.activeTimelineIndex(3, 2);
      console.log(JSON.stringify({{
        active,
        up: window.moveTimelineIndex(active, 2, -1),
        down: window.moveTimelineIndex(active, 2, 1),
        enter: active,
        inRangeUntouched: window.activeTimelineIndex(2, 4),
        topClamp: window.moveTimelineIndex(0, 4, -1),
        bottomClamp: window.moveTimelineIndex(3, 4, 1),
        step: window.moveTimelineIndex(3, 4, -1),
        empty: window.activeTimelineIndex(0, 0),
        emptyMove: window.moveTimelineIndex(0, 0, 1),
      }}));
    """
    result = _run_helper(script)
    assert result == {
        "active": 1,             # the second visible row, not nothing
        "up": 0,                 # ArrowUp lands on the FIRST visible row
        "down": 1,               # ArrowDown recovers the active row
        "enter": 1,
        "inRangeUntouched": 2,   # unfiltered semantics unchanged
        "topClamp": 0,
        "bottomClamp": 3,
        "step": 2,
        "empty": -1,             # no rows -> no active option
        "emptyMove": -1,
    }
