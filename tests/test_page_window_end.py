"""The Overview's window ends on the last day it has data for."""
from __future__ import annotations

import pytest

from tests.test_context_impact_panel import _run
from tests.test_context_panels_selection import _APP, SRC, needs_node


@needs_node
@pytest.mark.parametrize(("hour", "bucket_s"), [("2026-12-31T12:00:00Z", 86400), ("2026-12-31T18:00:00Z", 43200)])
def test_the_window_does_not_end_on_the_day_after_the_last_bucket(hour, bucket_s):
    window = _run({}, f"""Date.now = () => Date.UTC(2026, 11, 31, 20); ON.add('summary'); ANS.traces = {{ models: [] }};
      ANS.dash = {{ bucket_s: {bucket_s}, hourly: [{{ hour: '2026-12-01T12:00:00Z', model: 'm-1', input_tokens: 5, cost_usd: 1 }}, {{ hour: '{hour}', model: 'm-1', input_tokens: 5, cost_usd: 1 }}] }};
      await boot(); return text(all(TREE).filter(n => n.props.className && String(n.props.className).startsWith('stat ')).find(n => text(n).startsWith('window')));""",
                  loaded=SRC, ready=_APP + "const SESSIONS = false;")
    assert window == "windowDec 1 – Dec 31"
