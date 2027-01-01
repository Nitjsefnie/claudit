"""A page that is told of a finished ingest draws that ingest, not the one before it."""
from __future__ import annotations

import time
from datetime import datetime, timezone

import pytest

from backend import cache, events, ingest, ingest_warm
from tests.page_sessions import add_session
from tests.test_api import _app_with_fresh_data_fixture  # noqa: F401  pylint: disable=unused-import


@pytest.mark.parametrize("url", ["/api/dashboard?range=all", "/api/cost-by-context?range=all"])
def test_the_request_an_ingest_event_triggers_is_answered_with_the_new_figures(app_with_fresh_data, monkeypatch, url):
    def requests() -> int:
        body = app_with_fresh_data.get(url).json()
        return sum(row["requests"] for row in body.get("hourly") or body["buckets"])

    monkeypatch.setenv("CLAUDIT_WARM_CACHE", "1")
    monkeypatch.setattr(ingest_warm, "WARM_RANGES", ("all",))
    before, seen = requests(), []
    # A page asks once per event.
    monkeypatch.setattr(events, "broadcast_threadsafe", lambda _event, _summary: seen.append(requests()))
    add_session("sess-new", datetime(2026, 5, 8, 10, tzinfo=timezone.utc))
    try:
        assert ingest.run_ingest(trigger="manual")["inserted"] == 1
    finally:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and (cache._refreshing or cache._refresh_pool._work_queue.qsize()):  # pylint: disable=protected-access
            time.sleep(0.05)
    assert seen == [before + 1]
