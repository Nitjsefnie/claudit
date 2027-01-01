"""Draw one chart of the page and read every tooltip a pointer crossing it meets."""
from __future__ import annotations

import json

from tests.test_context_impact_panel import ROOT, _run
from tests.test_context_panels_selection import _APP, SRC

FILES = [*SRC, str(ROOT / "src/response-sizes-panel.jsx")]
READY = _APP + """const SESSIONS = false;
  // Every tooltip a pointer crossing the chart meets: title first, then its lines.
  const tips = () => { const seen = new Map(), move = all(TREE).find(n => n.props.onMouseMove).props.onMouseMove;
    for (let x = 60; x < 1200; x += 4) for (let y = 30; y < 300; y += 9) { move({ clientX: x, clientY: y, currentTarget: DOM }); flush();
      const box = all(TREE).find(n => n.props.className === 'chart-tooltip'); if (box) { const parts = all(box).filter(n => ['chart-tooltip-title', 'chart-tooltip-key', 'chart-tooltip-val'].includes(n.props.className)).map(text);
        seen.set(parts.join('|'), parts); } } return [...seen.values()]; };"""


def tips_of(element: str, answer: object = None) -> list[list[str]]:
    return _run({}, f"ANS.panel = {json.dumps(answer)}; start({element}); await settle(); return tips();", loaded=FILES, ready=READY)


TIMES = ["2026-01-01T09:02:30Z", "2026-01-01T09:07:30Z", "2026-01-01T17:32:30Z"]
PANELS = {
    "ToolUsagePanel": [{"ts": t, "tool": "Read", "n": 2} for t in TIMES],
    "ReplyLatencyPanel": [{"ts": t, "model": "m-1", "n": 9, "p10": 1, "p50": 4, "p90": 16} for t in TIMES],
    "ResponseSizesPanel": [{"ts": t, "model": "m-1", "n": 9, "p50": 40, "p90": 160} for t in TIMES],
}
