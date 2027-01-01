"""A panel's model filter shows the model picked, not every model whose id contains its name."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from backend import ingest
from tests.page_sessions import add_session
from tests.test_api import _app_with_fresh_data_fixture  # noqa: F401  pylint: disable=unused-import

_COUNTS = {
    "/api/cost-by-context": lambda body: sum(row["requests"] for row in body["buckets"]),
    "/api/cost-by-agent": lambda body: sum(row["requests"] for row in body["agents"]),
    "/api/activity-heatmap": lambda body: sum(row["requests"] for row in body["cells"]),
    "/api/tool-usage": lambda body: sum(row["n"] for row in body["buckets"]),
    "/api/dashboard": lambda body: body["total_sessions"],
    "/api/cache": lambda body: sum(row["turns"] for row in body["per_model"]),
    "/api/reply-latency": lambda body: sum(row["n"] for row in body["bands"]),
}


def test_picking_a_model_leaves_out_the_models_whose_names_begin_with_its_name(app_with_fresh_data):
    start = datetime(2026, 5, 8, 10, tzinfo=timezone.utc)
    add_session("sess-old", start, "claude-opus-5")
    add_session("sess-dated", start, "claude-opus-5-20260301")
    for i in range(3):
        add_session(f"sess-new-{i}", start, "claude-opus-5-5")
    ingest.run_ingest(trigger="manual")
    options = {row["model"] for row in app_with_fresh_data.get("/api/models").json()["models"]}
    assert {"claude-opus-5", "claude-opus-5-5"} <= options  # two entries of the same dropdown
    shown = {url: count(app_with_fresh_data.get(f"{url}?range=all&model=claude-opus-5").json())
             for url, count in _COUNTS.items()}
    assert shown == pytest.approx(dict.fromkeys(_COUNTS, 2))
