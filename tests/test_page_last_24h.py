"""In the 24h range every panel covers the same 24 hours."""
from __future__ import annotations

from datetime import timedelta

import pytest

from backend import ingest
from tests.conftest import seam_now
from tests.page_sessions import add_session
from tests.test_api import _app_with_fresh_data_fixture  # noqa: F401  pylint: disable=unused-import


def test_the_heatmap_and_the_project_picker_add_no_usage_from_before_the_24_hours(app_with_fresh_data):
    now = seam_now()
    add_session("sess-in", now - timedelta(hours=2))
    # Older than 24 hours, but in the clock hour in which they begin.
    add_session("sess-before", (now - timedelta(hours=24)).replace(minute=0, second=0, microsecond=0) - timedelta(seconds=1))
    ingest.run_ingest(trigger="manual")

    def body(path: str) -> dict:
        return app_with_fresh_data.get(f"/api/{path}?range=1d").json()

    overview = body("dashboard")["hourly"]
    assert sum(row["requests"] for row in overview) == 1
    cost = sum(row["cost_usd"] for row in overview)
    assert {"heatmap requests": sum(cell["requests"] for cell in body("activity-heatmap")["cells"]),
            "heatmap cost": sum(cell["cost_usd"] for cell in body("activity-heatmap")["cells"]),
            "picker cost": sum(project["total_cost"] for project in body("projects")["projects"])} == pytest.approx(
                {"heatmap requests": 1, "heatmap cost": cost, "picker cost": cost})
