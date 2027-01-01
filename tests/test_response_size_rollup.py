"""response_sizes from response_size_rollup vs the live pass."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from math import floor

import pytest

from test_ingest import _fresh_db_fixture as ingest_fresh_db_fixture  # pylint: disable=unused-import
from backend import db, ingest, ingest_scope
from backend.api_dashboard import _dashboard_sources, _response_size_source
from backend.constants import LATENCY_BUCKETS
from backend.dashboard_queries import _dashboard_queries
from backend.ingest_rollup_latency import _bucket_start_sql
from backend.timing import Phases
from tests import dims_seed, plan_capture

UTC = timezone.utc
_START = datetime(2026, 3, 1, 5, 17, tzinfo=UTC)
# Every stored width's first bucket holds rows from before it.
_SINCE = _START + timedelta(minutes=97 * 19 + 10)
_MODELS = ("size-probe-alpha", "size-probe-beta")


def _seed() -> None:
    """Two projects x two models over four days, plus excluded rows."""
    with db.viz_conn() as conn:
        files = [dims_seed.seed_file(conn, f"{project}/s/{project}.jsonl", project) for project in ("size-pB", "size-pA")]
        models = [dims_seed.dim_id(conn, "dim_model", m) for m in _MODELS]
        calls = [(i, *call) for i in range(60) for call in ((0, (i * 37) % 500 + 1), (7, i * 11 + 3))]
        rows = [(files[i % 2], n, _START + timedelta(minutes=97 * i + offset), models[i % 3 == 0], chars, True)
                for n, (i, offset, chars) in enumerate(calls, 1)]
        extreme, at = 999_999, _START + timedelta(minutes=97 * 24)
        rows += [(files[0], 9001, at, models[1], extreme, False),
                 (files[0], 9002, at, models[1], 0, True), (files[0], 9003, None, models[1], extreme, True)]
        conn.cursor().executemany("INSERT INTO records (file_id, line_num, ts, model_id, text_chars, is_canonical) "
                                  "VALUES (%s, %s, %s, %s, %s, %s)", rows)
        conn.commit()


def _sizes(bucket_s: int, since: datetime, project: str | None, model: str | None,
           use_rollup: bool | None = None) -> list[tuple]:
    src = _dashboard_sources(project, model, since, bucket_s)
    if use_rollup is not None:
        src.update(_response_size_source(project, model, since, bucket_s, use_rollup))
    with db.viz_conn() as conn:
        return [tuple(row) for row in _dashboard_queries(conn, Phases("test"), bucket_s, src)["response_sizes"]]


def _floored(since: datetime, bucket_s: int) -> datetime:
    return datetime.fromtimestamp(floor(since.timestamp() / bucket_s) * bucket_s, UTC)


def test_rollup_serves_the_live_percentiles_at_every_stored_width(fresh_db):
    """The first bucket is served whole: live from the floored since. Empty until rebuilt; live below the widths."""
    _seed()
    assert _sizes(1800, _SINCE, None, None) and not _sizes(3600, _SINCE, None, None)
    ingest.rebuild_response_size_rollup()
    for bucket_s in LATENCY_BUCKETS:
        floored = _floored(_SINCE, bucket_s)
        assert floored < _SINCE
        per_project = {}
        for project in (None, "size-pA", "size-pB"):
            for model in (None, _MODELS[0]):
                live = _sizes(bucket_s, floored, project, model, False)
                served = _sizes(bucket_s, _SINCE, project, model)
                assert served == live, (bucket_s, project, model)
                assert live, (bucket_s, project, model)
                per_project.setdefault(project, live)
        assert {m for _b, m, *_ in per_project[None]} == set(_MODELS)
        assert len({b for b, *_ in per_project[None]}) >= 2
        assert per_project["size-pA"] != per_project["size-pB"]
        assert _sizes(bucket_s, _SINCE, None, None, False) != per_project[None]


def test_stored_buckets_are_epoch_floors_at_every_width(fresh_db, monkeypatch: pytest.MonkeyPatch):
    """In full and scoped runs, at bucket edges and before 1970 too; a full run reads `records` once."""
    stamps = {datetime.fromtimestamp(day * 86400 + edge, UTC) + timedelta(microseconds=offset)
              for day in (-731, -1, 0, 20514) for edge in (0, *LATENCY_BUCKETS) for offset in (-1, 0, 1, 500_000)}
    scope = ingest_scope.Scope(False, "buckets", 2000)
    scope.add_hours("p", (_floored(ts, 3600) for ts in stamps))
    with db.viz_conn() as conn:
        fid, model = dims_seed.seed_file(conn, "p/s"), dims_seed.dim_id(conn, "dim_model", "m")
        conn.execute("INSERT INTO records (file_id, line_num, ts, model_id, text_chars, reply_latency_s)"
                     " SELECT %s, n, ts, %s, n, n FROM unnest(%s::timestamptz[]) WITH ORDINALITY AS t(ts, n)",
                     (fid, model, sorted(stamps)))
        conn.commit()
    scans: list[str] = []

    def capture(conn, statement, params) -> None:
        if "records" in statement:
            plan = plan_capture.explain(conn, statement, params)["Plan"]
            scans.extend(n["Node Type"] for n in plan_capture.walk(plan) if n.get("Relation Name") == "records")

    plan_capture.watch_statements(monkeypatch, capture)
    for table in ("latency_rollup", "response_size_rollup"):
        for run in (None, scope):
            with db.viz_conn() as conn:
                conn.execute(f"TRUNCATE {table}")
                conn.commit()
                scans.clear()
                written = getattr(ingest, f"rebuild_{table}")(run)
                assert run or (len(scans), conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()) == (1, (written,)), (table, len(scans), conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone(), written)
                for width in LATENCY_BUCKETS:
                    stored, floors = (conn.execute(query, {"w": width}).fetchall() for query in (
                        f"SELECT proj_id > 0, bucket, n FROM {table} WHERE bucket_s = %(w)s ORDER BY 1, 2",
                        "SELECT p, to_timestamp(floor(EXTRACT(EPOCH FROM ts) / %(w)s) * %(w)s + %(w)s / 2),"
                        " COUNT(*) FROM records, unnest('{f,t}'::boolean[]) p GROUP BY 1, 2 ORDER BY 1, 2"))
                    assert stored == floors, (table, run and "scoped", width)


def test_date_bin_counts_from_an_edge_before_every_stored_time(fresh_db):
    """PostgreSQL before 16.3, 15.7 and 14.12 bins an edge before the origin one bucket early."""
    with db.viz_conn() as conn:
        for width in LATENCY_BUCKETS:
            origin = _bucket_start_sql(width).rpartition("r.ts, ")[2].removesuffix(")")
            assert conn.execute(db.sql_text(f"SELECT o < '0002-01-01 00:00+00', EXTRACT(EPOCH FROM o) % {width}"
                                            f" FROM (SELECT {origin}) AS t(o)")).fetchone() == (True, 0), origin
