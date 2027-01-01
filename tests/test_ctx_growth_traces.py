"""Fetch per-file context traces separately from the dashboard response.
Cache the models endpoint so repeated opens avoid full GROUP BY work, and
filter it by canonical records (SV-CANONICAL-FLAG)."""
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import os
import shutil
import tempfile

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import api, api_cache, api_ctx_growth, cache, db, ingest, window
from tests import dims_seed, scratch_db
from tests.plan_capture import explain, walk, watch_statements

_REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module", name="client")
def _client_fixture():
    mp = pytest.MonkeyPatch()
    test_db = scratch_db.create_database("ctx_growth_traces")
    mp.setenv("CLAUDIT_DATABASE_URL_VIZ", f"postgresql:///{test_db}")
    src = _REPO_ROOT / "fixtures/r2_mini"
    tmp = tempfile.mkdtemp(prefix="sv-ctx-traces-")
    shutil.copytree(src, Path(tmp) / "r2")
    mp.setenv("CLAUDIT_R2_ENDPOINT", f"file://{tmp}/r2/")
    db.reset_viz_pool()
    ingest.run_ingest(trigger="manual")
    a = FastAPI()
    a.include_router(api.router)
    yield TestClient(a)
    db.reset_viz_pool()
    shutil.rmtree(tmp)
    scratch_db.drop_database(test_db)
    mp.undo()


def test_models_response_is_cached(client):
    """A second /api/models call returns the cached dict without a second query."""
    first = api.list_models()
    second = api.list_models()
    assert second is first


def test_models_excludes_non_canonical_rows(client):
    """The counts are of canonical records (SV-CANONICAL-FLAG), so a model
    seen only by a losing duplicate is not offered in the dropdown."""
    with closing(psycopg.connect(os.environ["CLAUDIT_DATABASE_URL_VIZ"])) as conn, \
            conn.cursor() as cur:
        mid = dims_seed.dim_id(cur, "dim_model", "zzz-only-on-dupes")
        cur.execute(
            "INSERT INTO records (file_id, line_num, fallback, ts, model_id, "
            "output_tokens, is_canonical) "
            "SELECT file_id, 9001, 'uuid-644-noncanon', now(), %s, "
            "1, FALSE FROM files LIMIT 1",
            (mid,),
        )
        cur.execute(
            "INSERT INTO records_price (file_id, line_num, cost_usd) "
            "SELECT file_id, 9001, 0.0 FROM files LIMIT 1")

        def listed(change: str) -> int | None:
            cur.execute(db.sql_text(change))
            conn.commit()
            ingest.rebuild_rollup()  # an ingest rebuilds it and invalidates the cache
            cache.response_cache.clear()
            models = client.get("/api/models").json()["models"]
            return {m["model"]: m["n"] for m in models}.get("zzz-only-on-dupes")

        row = "WHERE fallback = 'uuid-644-noncanon'"
        assert listed("SELECT 1") is None
        assert listed("UPDATE records SET is_canonical = TRUE " + row) == 1
        assert listed("UPDATE records SET ts = NULL " + row) == 1, "no hour of the rollup holds it"


def test_cache_page_counts_the_range_to_the_second_without_reading_its_records(client, monkeypatch):
    """Whole hours come from the rollup, the hour a day's range starts in from records, and a join below
    a LIMIT would look up every record. A range of whole hours holds what the Overview counts."""
    with db.viz_conn() as conn:
        mid = dims_seed.dim_id(conn, "dim_model", "zzz-range-start")
        conn.execute(
            "INSERT INTO records (file_id, line_num, fallback, ts, model_id, output_tokens, web_search_requests) "
            "SELECT min(file_id), 9300 + n + days, 'start-' || n || days, now() - days * interval '1 day' + n * interval '5 minutes', "
            "%s, 7, 2 FROM files, generate_series(-2, 2) AS n, unnest(ARRAY[1, 30]) AS days GROUP BY n, days", (mid,))
        conn.execute("INSERT INTO records_price (file_id, line_num, cost_usd) SELECT file_id, line_num, 1 "
                     "FROM records WHERE model_id = %s", (mid,))
        conn.commit()
    ingest.rebuild_rollup()
    below = []

    def watch(conn, statement, params):
        if "LIMIT 10" in statement:
            below.extend({node.get("Relation Name") for node in walk(limit)} - {None}
                         for limit in walk(explain(conn, statement, params)["Plan"]) if limit["Node Type"] == "Limit")

    watch_statements(monkeypatch, watch)
    body = client.get("/api/cache?range=1d&model=zzz-range-start").json()
    assert [(m["turns"], m["output"], m["cost_total"]) for m in body["per_model"]] == [(2, 14, 2.0)]
    assert below == [{"records", "dim_model"}] * 3
    month, hourly = (client.get(f"/api/{page}?range=30d&model=zzz-range-start").json() for page in ("cache", "dashboard"))
    assert month["session_total"]["turns"] == sum(row["requests"] for row in hourly["hourly"])
    with db.viz_conn() as conn:
        rows = api_cache._cache_queries(  # pylint: disable=protected-access
            conn, api_cache.Phases("test"), api_cache._cache_filter(None, "x"),  # pylint: disable=protected-access
            {"since": datetime.fromtimestamp(0, timezone.utc), "until": window.OPEN, "project": None, "model": "zzz-range-start"})
    assert [(row[4], row[8], row[11]) for row in rows.per_model_rows] == [(10, 70, 20)], "the searches too"


def test_context_growth_traces_serves_the_panel_rows(client):
    """Project per-file traces as {model, step, turns}, flattening turns to ctx ints.
    Every session with ctx_at_end must have a trace ending at that value,
    because the fold and panel read one source."""
    traces = client.get(
        "/api/context-growth/traces?range=all&sessions=1").json()["traces"]
    assert traces, "fixture produced no traces"
    for t in traces:
        assert set(t) == {"model", "step", "turns"} and t["step"] == 1
        assert all(isinstance(v, int) for v in t["turns"])

    body = client.get("/api/dashboard?range=all").json()
    endings = {s["ctx_at_end"] for s in body["sessions"]
               if s["ctx_at_end"] is not None}
    last_turns = {t["turns"][-1] for t in traces if t["turns"]}
    assert endings <= last_turns, \
        "a session's ctx_at_end has no matching trace"


def test_context_growth_traces_bad_range_400(client):
    assert client.get(
        "/api/context-growth/traces?range=banana").status_code == 400


def test_traces_model_fold_ignores_non_canonical_rows(client):
    """The file_models CTE scans records for the per-file dominant model;
    a read over records filters is_canonical (SV-CANONICAL-FLAG). A
    model present ONLY on losing duplicate rows must not win the fold
    even when it outnumbers the canonical rows."""
    with closing(psycopg.connect(os.environ["CLAUDIT_DATABASE_URL_VIZ"])) as conn, \
            conn.cursor() as cur:
        cur.execute(
            "SELECT file_key FROM files "
            "WHERE cardinality(ctx_input) > 0 LIMIT 1"
        )
        row = cur.fetchone()
        assert row is not None, "fixture has no traced file"
        (file_key,) = row
        fid = dims_seed.file_id(cur, file_key)
        mid = dims_seed.dim_id(cur, "dim_model", "zzz-dupe-only-model")
        cur.execute(
            "INSERT INTO records (file_id, line_num, fallback, ts, model_id, "
            "output_tokens, is_canonical) "
            "SELECT %s, 9100 + n, 'uuid-644-cte-' || n, now(), "
            "%s, 1, FALSE "
            "FROM generate_series(1, 3) AS n",
            (fid, mid),
        )
        cur.execute(
            "INSERT INTO records_price (file_id, line_num, cost_usd) "
            "SELECT %s, 9100 + n, 0.0 FROM generate_series(1, 3) AS n",
            (fid,))
        conn.commit()
        cache.response_cache.clear()

        traces = client.get(
            "/api/context-growth/traces?range=all&sessions=1").json()["traces"]
        models = {t["model"] for t in traces
                  if t["model"] == "zzz-dupe-only-model"}
        assert not models, \
            "a model existing only on non-canonical rows won the fold"


def test_a_file_of_one_model_is_named_without_counting_its_records(client, monkeypatch):
    """Only a file of several models has its records counted, and one whose
    canonical records are gone still has no name."""
    read = []

    def watch(conn, statement, params):
        if "scoped_files" in statement:
            read.append(sum((node["Actual Rows"] + node.get("Rows Removed by Filter", 0)) * node["Actual Loops"]
                            for node in walk(explain(conn, statement, params)["Plan"])
                            if node.get("Relation Name") == "records" and "Scan" in node["Node Type"]))

    with closing(psycopg.connect(os.environ["CLAUDIT_DATABASE_URL_VIZ"], autocommit=True)) as conn:
        [(key, model)] = conn.execute("SELECT file_key, models[1] FROM files WHERE cardinality(ctx_input) > 0 "
                                      "AND cardinality(models) = 1 ORDER BY file_key LIMIT 1").fetchall()
        fid = dims_seed.file_id(conn, key)
        conn.execute("INSERT INTO records (file_id, line_num, fallback, ts, model_id, output_tokens) "
                     "SELECT %s, 20000 + n, 'many-' || n, now(), %s, 1 FROM generate_series(1, 1000) AS n",
                     (fid, dims_seed.dim_id(conn, "dim_model", model)))
        conn.execute("VACUUM (ANALYZE) records, files")
        watch_statements(monkeypatch, watch)
        names = []
        for canonical in (True, False):
            conn.execute("UPDATE records SET is_canonical = %s WHERE file_id = %s", (canonical, fid))
            with db.viz_conn() as c:
                rows = api_ctx_growth.ctx_traces_rows(c, window.since(datetime.fromtimestamp(0, timezone.utc)))
            names += [name for file_key, _sid, _main, name, _turns in rows if file_key == key]
    assert names == [model, ""]
    assert read[0] < 500
