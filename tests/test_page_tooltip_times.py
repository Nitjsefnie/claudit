"""A panel of buckets shorter than a day says so and names their times."""
from __future__ import annotations

import json

import pytest

from tests.page_tips import FILES, PANELS, READY, tips_of
from tests.test_context_impact_panel import _run
from tests.test_context_panels_selection import needs_node


@needs_node
@pytest.mark.parametrize("panel", PANELS)
def test_five_minute_buckets_of_one_day_have_distinct_titles(panel):
    rows = PANELS[panel]
    tips = tips_of(f"createElement(window.{panel}, {{ models: [], project: '', range: '1d', nonce: 0, bucketS: 300, data: {json.dumps(rows)} }})",
                   {"bucket_s": 300, "outliers": [], "buckets": rows, "bands": rows})
    assert len({tip[0] for tip in tips}) >= 2, {tip[0] for tip in tips}


@needs_node
@pytest.mark.parametrize(("panel", "word"), [("ToolUsagePanel", "per day"), ("ResponseSizesPanel", "daily")])
def test_a_panel_of_five_minute_buckets_does_not_call_them_days(panel, word):
    rows = PANELS[panel]
    drawn = _run({}, f"""ANS.panel = {json.dumps({"bucket_s": 300, "buckets": rows})};
      start(createElement(window.{panel}, {{ models: [], project: '', range: '1d', nonce: 0, bucketS: 300, data: {json.dumps(rows)} }})); await settle(); return text(TREE);""",
                 loaded=FILES, ready=READY)
    assert word not in drawn


@needs_node
def test_a_tool_error_bucket_is_named_by_its_start_not_by_its_middle():
    rows = [{"ts": f"2026-12-{day}T18:00:00Z", "model": "m-1", "tool": "Read", "n_total": 10, "n_error": 2} for day in (29, 30, 31)]
    titles = {tip[0] for tip in tips_of("createElement(window.ToolErrorRatePanel, { project: '', range: '90d', nonce: 0 })", {"bucket_s": 43200, "buckets": rows})}
    assert titles and [title for title in titles if "12:00" not in title] == []  # each covers 12:00 to 24:00
