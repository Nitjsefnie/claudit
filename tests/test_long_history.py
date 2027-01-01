"""No answer outgrows a long history."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from backend import api_cache, api_latency_rollup, api_tool_panels, cache, dashboard_queries, db, ingest
from backend.api_common import Phases
from backend.constants import WEEK_S
from backend.window import OPEN
from tests import dims_seed
from tests.test_ingest import _fresh_db_fixture, _mini_r2_env_fixture  # noqa: F401  # pylint: disable=unused-import
from tests.test_window import _client_fixture, _put, _turn  # noqa: F401  # pylint: disable=unused-import


def test_a_range_of_over_a_thousand_days_is_drawn_in_weeks(client: TestClient, mini_r2_env):
    """The run that first stores weeks fills all of them, though it reads one new file."""
    paths = {"dashboard": ("hourly", "requests"), "reply-latency": ("bands", "n"), "tool-usage": ("buckets", "n"),
             "tool-error-rate": ("buckets", "n_total"), "api-errors": ("buckets", "n")}

    def answers():
        bodies = {path: client.get(f"/api/{path}", params={"range": "all"}).raise_for_status().json() for path in paths}
        return {body["bucket_s"] for body in bodies.values()}, [sum(row[field] for row in bodies[path][key]) for path, (key, field) in paths.items()], bodies

    widths, days, _ = answers()
    assert widths == {86400}
    _put(mini_r2_env, "w-p/old", *_turn("old", datetime.now(timezone.utc) - timedelta(days=1100)))
    assert ingest.run_ingest("manual")["error"] is None
    widths, weeks, bodies = answers()
    assert widths == {WEEK_S}
    assert weeks == [n + n // 54 for n in days]
    starts = [datetime.fromisoformat(row["ts"]) - timedelta(seconds=WEEK_S / 2) for row in bodies["reply-latency"]["bands"]]
    assert {start.astimezone().isoweekday() for start in starts} == {1}


def test_the_dots_of_reply_latency_are_the_most_extreme_of_each_bucket(client: TestClient, monkeypatch):
    with db.viz_conn() as conn:
        conn.execute("INSERT INTO records (file_id, line_num, ts, model_id, reply_latency_s) SELECT %s, n, now(), %s, n FROM generate_series(1001, 1600) n",
                     (dims_seed.seed_file(conn, "p/many"), dims_seed.dim_id(conn, "dim_model", "many")))
        conn.commit()
    ingest.rebuild_latency_rollup()
    for most, cap, shown in ((8000, None, 12), (4, 2, 4)):
        monkeypatch.setattr(api_latency_rollup, "MAX_OUTLIERS", most)
        cache.response_cache.clear()
        for rng in ("7d", "1d"):
            body = client.get("/api/reply-latency", params={"range": rng, "model": "many"}).json()
            assert (body["outlier_cap"], len(body["outliers"])) == (cap, shown), rng
    assert [dot["latency_s"] for dot in body["outliers"]] == [1600, 1599, 1002, 1001]


def test_the_dashboard_sends_the_newest_rate_limit_hits_and_counts_all(client: TestClient, monkeypatch):
    monkeypatch.setattr(dashboard_queries, "MAX_RATE_LIMIT_HITS", 2)
    with db.viz_conn() as conn:
        conn.execute("UPDATE files SET rate_limit_hits = jsonb_build_array(jsonb_build_object('ts', '2026-05-0' || n || 'T00:00:00Z'), '{\"ts\": \"x\"}'::jsonb)"
                     " FROM (SELECT file_id, row_number() OVER () AS n FROM files) AS numbered WHERE numbered.file_id = files.file_id")
        conn.commit()
    body = client.get("/api/dashboard", params={"range": "all"}).json()
    assert ([hit["ts"][:10] for hit in body["rate_limit_hits"]], body["rate_limit_total"]) == (["2026-05-03", "2026-05-02"], 3)


def test_the_tools_called_least_are_counted_as_one():
    calls = {"a": 9, "b": 8, "c": 7, "d": 6, "e": 5, "f": 4, "g": 3}
    rows = [(day, "m", tool, n, 1) for day in (1, 2) for tool, n in calls.items()]
    sums, others = api_tool_panels._fold_tools(rows)  # pylint: disable=protected-access
    assert others == 2 and len(sums) == 12 and sums[2, "m", "__OTHER__"] == (7, 2) and sums[1, "m", "e"] == (5, 1)


def test_the_ten_largest_requests_are_found_through_the_rollup(client: TestClient):
    """As reading every record finds them, whatever the filter, the requests without a time included."""
    with db.viz_conn() as conn:
        for project in ("p/one", "p/two"):
            conn.execute("INSERT INTO records (file_id, line_num, ts, model_id, output_tokens, cache_creation_tokens, cache_read_tokens)"
                         " SELECT %s, n, CASE WHEN n %% 50 > 0 THEN now() - n * interval '7 minutes' END, CASE WHEN n %% 3 = 0 THEN %s ELSE %s END,"
                         " n * 7919 %% 10007, n * 104729 %% 9973, n * 130363 %% 9967 FROM generate_series(5001, 9000) n",
                         (dims_seed.seed_file(conn, project, project), *(dims_seed.dim_id(conn, "dim_model", name) for name in ("top-a", "top-b"))))
        conn.execute("INSERT INTO records_price (file_id, line_num, cost_usd) SELECT file_id, line_num, 1 FROM records ON CONFLICT DO NOTHING")
        conn.commit()
    ingest.rebuild_rollup()
    with db.viz_conn() as conn:
        for project, model in ((None, None), ("p/one", None), (None, "top-a"), ("p/two", "top-b")):
            args = {"project": project, "model": model, "since": datetime(2020, 1, 1, tzinfo=timezone.utc), "until": OPEN}
            for measure in ("output_tokens", "cache_creation_tokens", "cache_read_tokens"):
                where = api_cache._cache_filter(project, model)  # pylint: disable=protected-access
                found, read = ([row[4] for row in api_cache._top(conn, Phases("test"), measure, measure, where, args, hours)]  # pylint: disable=protected-access
                               for hours in (True, False))
                assert found == read and len(read) == 10, (project, model, measure)
