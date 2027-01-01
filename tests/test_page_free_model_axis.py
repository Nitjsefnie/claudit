"""Cost by Context Size labels its axis in amounts that exist."""
from __future__ import annotations

from tests.test_context_impact_panel import _run
from tests.test_context_panels_selection import _APP, SRC, needs_node


@needs_node
def test_a_model_that_costs_nothing_gets_no_axis_of_billionths_of_a_dollar():
    labels = _run({}, """ANS.cost = { bucket_width: 50000, bucket_max: 1000000, total_cost_usd: 0, total_tokens: 90, buckets: [{ ctx_bucket: 0, requests: 3, total_tokens: 90, cost_usd: 0 }] };
      start(createElement(window.CostByContextPanel, { models: [], project: '', range: 'all', nonce: 0 })); await settle();
      return all(TREE).filter(n => n.type === 'text' && /^\\$/.test(text(n))).map(text);""", loaded=SRC, ready=_APP + "const SESSIONS = false;")
    # The label is drawn right-aligned in a 54 px gutter: nine characters.
    assert [label for label in labels if len(label) > 9] == []
