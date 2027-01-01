"""A bar's tooltip counts requests."""
from __future__ import annotations

import json

from tests.page_tips import tips_of
from tests.test_context_panels_selection import needs_node


@needs_node
def test_the_requests_of_a_bar_are_requests_not_rows_of_the_answer():
    shape = {"bucket_s": 300, "hourly": [{"hour": "2026-01-01T00:02:30Z", "model": m, "output_tokens": 50, "requests": n} for m, n in (("m-1", 40), ("m-2", 2))]}
    tips = tips_of(f"""createElement(() => {{ const d = window.backendDashToShape({json.dumps(shape)});
      return createElement(window.TimeSeriesPanel, {{ title: 'Output Tokens', events: d.events, valueKey: 'output_tokens', range: d.range, binMs: 300000 }}); }})""")
    assert tips and {tip[tip.index("requests") + 1] for tip in tips} == {"42"}
