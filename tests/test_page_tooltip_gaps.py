"""A tooltip over a stretch without data gives no count for it."""
from __future__ import annotations

import json

import pytest

from tests.page_tips import PANELS, tips_of
from tests.test_context_panels_selection import needs_node


@needs_node
@pytest.mark.parametrize(("panel", "label"), [("ReplyLatencyPanel", "replies"), ("ResponseSizesPanel", "responses")])
def test_a_day_without_replies_is_not_given_a_count(panel, label):
    rows = [{**row, "ts": f"2026-01-{day}T12:00:00Z", "n": n} for row, day, n in zip(PANELS[panel], ("01", "02", "20"), (30, 30, 10))]
    tips = tips_of(f"createElement(window.{panel}, {{ models: [], project: '', range: '30d', nonce: 0, bucketS: 86400, data: {json.dumps(rows)} }})",
                   {"bucket_s": 86400, "outliers": [], "bands": rows})
    invented = {tip[0]: tip[tip.index(label) + 1] for tip in tips if "2026-01-04" <= tip[0][-10:] <= "2026-01-18"}
    assert not invented
