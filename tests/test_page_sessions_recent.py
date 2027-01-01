"""The Sessions page's default order, recent, begins with the newest session of the range."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from backend import dashboard_queries, ingest
from tests.page_sessions import add_session
from tests.test_api import _app_with_fresh_data_fixture  # noqa: F401  pylint: disable=unused-import


def test_the_newest_session_is_listed_when_the_range_holds_more_than_the_list(app_with_fresh_data, monkeypatch):
    start = datetime(2026, 12, 1, 10, tzinfo=timezone.utc)
    for i in range(3):
        add_session(f"sess-dear-{i}", start + timedelta(hours=i), "claude-opus-4-8")
    add_session("sess-newest", start + timedelta(days=1), "claude-haiku-4-5")
    ingest.run_ingest(trigger="manual")
    # 500 sessions are too many to build here: the same query with room for three.
    body = _dashboard_with_limit(app_with_fresh_data, monkeypatch, 3)
    assert body["total_sessions"] > len(body["sessions"]) == 3
    assert max(body["sessions"], key=lambda row: row["start_ts"])["session_id"] == "sess-newest"
    dear = _dashboard_with_limit(app_with_fresh_data, monkeypatch, 3, "&sort=cost")["sessions"]
    costs = [row["cost_usd"] for row in dear]
    assert costs == sorted(costs, reverse=True) and "sess-newest" not in {row["session_id"] for row in dear}


def _dashboard_with_limit(client, monkeypatch, limit: int, query: str = "") -> dict:
    execute = dashboard_queries.Phases.execute

    def limited(self, name, c, sql, *args):
        return execute(self, name, c, sql.replace("LIMIT 500", f"LIMIT {limit}") if name == "sessions" else sql, *args)

    monkeypatch.setattr(dashboard_queries.Phases, "execute", limited)
    return client.get(f"/api/dashboard?range=all{query}").json()
