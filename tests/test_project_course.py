"""/api/project-course: the projects' columns over time and who led."""
from __future__ import annotations

from datetime import datetime, timedelta

from fastapi.testclient import TestClient

from backend import api_project_course
from tests.test_ingest import _fresh_db_fixture, _mini_r2_env_fixture  # noqa: F401  # pylint: disable=unused-import
from tests.test_window import _client_fixture  # noqa: F401  # pylint: disable=unused-import


def test_a_rolling_day_sums_the_seven_days_up_to_it(client: TestClient):
    def course(rng: str, **params):
        return client.get("/api/project-course", params={"range": rng, "measure": "tokens", **params}).raise_for_status().json()

    days, rolling = course("all"), course("all", rolling=True)
    assert (days["bucket_s"], days["rolling"], rolling["rolling"]) == (86400, False, True)
    spent = {column["ts"]: sum(column["parts"]) for column in days["columns"]}
    for column in rolling["columns"]:
        at = datetime.fromisoformat(column["ts"])
        window = [value for ts, value in spent.items() if timedelta(0) <= at - datetime.fromisoformat(ts) < timedelta(days=6.9)]
        assert sum(column["parts"]) == sum(window), at
    assert sum(row["n"] for row in days["led"]) == len(days["columns"])
    # A range that starts later still counts the days before it in its first columns.
    start = rolling["columns"][8]["ts"]
    later = course(f"{start}..{rolling['columns'][-1]['ts']}", rolling=True)["columns"][0]
    assert (later["ts"], sum(later["parts"])) == (start, sum(rolling["columns"][8]["parts"]))
    # Two days at the most are drawn in hours, where a rolling week says nothing.
    hours = course("2026-05-02T00:00Z..2026-05-03T00:00Z", rolling=True)
    assert (hours["bucket_s"], hours["rolling"]) == (3600, False)


def test_a_project_outside_the_largest_can_lead():
    one, two = datetime(2026, 5, 1), datetime(2026, 5, 2)
    body = api_project_course._columns({two: {"a": 3, "b": 4, "c": 9}, one: {"a": 5, "b": 0}}, ["a", "b"])  # pylint: disable=protected-access
    assert [(column["parts"], column["other"]) for column in body["columns"]] == [([5, 0], 0), ([3, 4], 9)]
    assert (body["others"], body["led"]) == (1, [{"project": "a", "n": 1}, {"project": "c", "n": 1}])
