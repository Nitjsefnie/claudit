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


@needs_node
def test_a_row_names_its_project_last_request_context_and_further_models():
    chosen, every, opened = _page("""Date.now = () => 10_000_000; ANS.dash = { sessions: [
        { session_id: 's-old', project_id: 'p-1', model: 'm-1', models_used: ['m-1'], start_ts: 9000, end_ts: 9100, requests: 1, cost_usd: 1, ctx_at_end: null },
        { session_id: 's-new', project_id: 'p-2', model: 'm-1', models_used: ['m-1', 'm-2'], start_ts: 1000, end_ts: 9880, requests: 2, cost_usd: 1, ctx_at_end: 120000 }] };
      const show = async project => { start(createElement(window.SessionsList, { backendOn: true, project, range: '7d', nonce: 0, onOpen() {}, projects: [{ project_id: 'p-2', display_name: 'widgets' }] })); await settle();
        return all(TREE).filter(n => String(n.props.className).startsWith('srow')).map(row => row.kids.slice(0, -3).map(text)); };
      const chosen = await show('p-2'), every = await show('');
      all(TREE).find(n => n.props.className === 'more-models').props.onClick(); flush(); return [chosen, every, [text(TREE).includes('m-1 +1m-2'), urls]];""")
    assert every[0][:4] == ["project", "id", "last active", "started"] and chosen[0][0] == "id"
    assert [[row[i] for i in (0, 1, 2, 5, 6)] for row in every[1:]] == [["widgets", "s-new", "2 min ago", "120K", "m-1 +1"], ["p-1", "s-old", "15 min ago", "–", "m-1"]]
    assert opened[0] and all("sort=active" in url for url in opened[1])
