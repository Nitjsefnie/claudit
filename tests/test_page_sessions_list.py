"""The Sessions page says which sessions it lists."""
from __future__ import annotations

import pytest

from tests.test_context_impact_panel import ROOT, _run
from tests.test_context_panels_selection import _APP, SRC, needs_node

_READY = _APP + """const SESSIONS = false; let go; window.TopBar = p => (go = p.setRoute, null); ANS.traces = { traces: [] };
  const list = n => Array.from({ length: n }, (_, i) => ({ session_id: `s-${n}-${i}`, model: 'm-1', start_ts: 1000 + i, end_ts: 1060 + i, requests: 1, cost_usd: 1 }));
  const page = () => { const root = all(TREE).find(n => n.props.className === 'sessions-page');
    return root ? [text(all(root).find(n => String(n.props.className).includes('right'))), all(root).filter(n => n.props.className === 'srow').length] : null; };
  const open = async () => { await boot(); go('sessions'); flush(); await settle(); };"""


def _page(steps: str):
    return _run({}, steps, loaded=[*SRC, str(ROOT / "src/sessions-list.jsx")], ready=_READY)


@needs_node
@pytest.mark.parametrize(("listed", "total"), [(500, 7456), (424, 424)])
def test_the_count_names_the_rows_drawn_and_the_sessions_of_the_range(listed, total):
    heading, rows = _page(f"ANS.dash = {{ hourly: hourly('m-1'), sessions: list({listed}), total_sessions: {total} }}; await open(); return page();")
    assert str(rows) in heading and str(total) in heading.replace(",", ""), (heading, rows)


@needs_node
def test_a_range_that_fails_to_load_does_not_leave_the_previous_range_unmarked():
    before, after, words = _page("""ANS.dash = { hourly: hourly('m-1'), sessions: list(3), total_sessions: 3 }; await open(); const before = page();
      ANS.dash = null; await pick('30d'); return [before, page(), text(TREE)];""")
    assert before == ["showing 3 sessions", 3]
    assert after != before or "HTTP 500" in words
