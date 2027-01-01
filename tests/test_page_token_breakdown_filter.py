"""The Token Breakdown panel draws what its model filter says."""
from __future__ import annotations

from tests.test_context_impact_panel import ROOT, _run
from tests.test_context_panels_selection import _APP, SRC, needs_node

_READY = _APP + """const SESSIONS = false; ON.add('token_breakdown'); ANS.traces = { traces: [] };
  const box = () => all(TREE).find(n => n.type === 'select' && n.props['aria-label'] === 'Token Breakdown model filter');
  // A browser shows the first option of a select whose value none of them has.
  const chosen = () => { const names = box().kids.map(o => o.props.value); return names.includes(box().props.value) ? box().props.value : names[0]; };
  const bars = () => all(TREE).filter(n => n.type === 'svg' && n.props['data-panel'] === 'Token Breakdown — by tokens').flatMap(all).filter(n => n.type === 'g').length;"""


@needs_node
def test_a_model_that_leaves_the_range_does_not_leave_an_empty_panel_under_the_choice_all():
    picked, after = _run({}, """ANS.dash = { hourly: [...hourly('m-1'), ...hourly('m-22')] }; await boot();
      box().props.onChange({ target: { value: 'm-22' } }); flush(); const picked = [chosen(), bars()];
      ANS.dash = { hourly: hourly('m-1') }; await pick('1d'); return [picked, [chosen(), bars()]];""",
                         loaded=[*SRC, str(ROOT / "src/token-breakdown.js")], ready=_READY)
    assert picked == ["m-22", 1]
    assert after == ["", 1]
