"""Each order of the Sessions page begins with that order's first session of the range."""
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


def test_a_long_session_leads_the_list_by_its_last_request_and_by_its_context(app_with_fresh_data, monkeypatch):
    start = datetime(2026, 12, 1, 10, tzinfo=timezone.utc)
    add_session("sess-long", start, project="projZ", answers=(1, 90_000))
    add_session("sess-short", start + timedelta(hours=1), project="projZ")
    ingest.run_ingest(trigger="manual")
    for sort, first in (("recent", "sess-short"), ("active", "sess-long"), ("context", "sess-long")):
        row, = _dashboard_with_limit(app_with_fresh_data, monkeypatch, 1, f"&project=projZ&sort={sort}")["sessions"]
        assert (row["session_id"], row["project_id"]) == (first, "projZ"), sort
    assert row["ctx_at_end"] == 90_699


def test_a_session_older_than_the_range_carries_its_true_start(app_with_fresh_data):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    add_session("sess-old", now - timedelta(days=2), answers=(1, 172_000))
    add_session("sess-new", now - timedelta(hours=1))
    ingest.run_ingest(trigger="manual")
    rows = {row["session_id"]: row for row in app_with_fresh_data.get("/api/dashboard?range=1d").json()["sessions"]}
    assert rows["sess-old"]["began_ts"] == (now - timedelta(days=2)).timestamp() + 1
    assert rows["sess-old"]["requests"] == 1 and "began_ts" not in rows["sess-new"]


def _dashboard_with_limit(client, monkeypatch, limit: int, query: str = "") -> dict:
    execute = dashboard_queries.Phases.execute

    def limited(self, name, c, sql, *args):
        return execute(self, name, c, sql.replace("LIMIT 500", f"LIMIT {limit}") if name == "sessions" else sql, *args)

    monkeypatch.setattr(dashboard_queries.Phases, "execute", limited)
    return client.get(f"/api/dashboard?range=all{query}").json()
