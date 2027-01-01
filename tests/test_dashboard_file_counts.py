"""The dashboard's file counts cost what the files in range cost."""
from __future__ import annotations

from typing import Any

import pytest

import test_ingest_incremental_plan as corpus
from test_ingest import _fresh_db_fixture as ingest_fresh_db_fixture  # pylint: disable=unused-import
from backend import api_dashboard, cache, db
from tests import plan_capture

# Session s holds files s*5+k, k=0 the main one; odd s is in project p<s % 40>.
_IN_RANGE = (10, 20, 40, 50, 60, 31, 16, 17, 26)
_KEYS = ("main_w_usage", "main_empty", "subagent_files", "subagent_only_sessions",
         "total_prompts", "total_turns")


def test_file_counts_probe_only_the_files_in_range(fresh_db, monkeypatch: pytest.MonkeyPatch) -> None:
    corpus._seed_corpus()  # pylint: disable=protected-access
    with db.viz_conn() as conn:
        conn.execute("UPDATE files SET r2_last_modified = now() - interval '60 days'"
                     " WHERE NOT file_id = ANY(%s)", (list(_IN_RANGE),))
        # Main 40 was only written again; mains 20 and 60 are empty, 60 since before the range; sessions 3 and 5 lose their main, and 5 its records too.
        conn.execute("DELETE FROM files WHERE file_id IN (15, 25)")
        conn.execute("DELETE FROM records WHERE file_id IN (20, 60, 26)")
        conn.execute("UPDATE records SET is_canonical = FALSE WHERE file_id IN (16, 17)")
        conn.execute("UPDATE records SET ts = now() - CASE file_id WHEN 40 THEN interval '60 days' ELSE '1 hour' END")
        conn.execute("UPDATE files SET prompt_ts = array_fill(now(), '{6}') || NULL::timestamptz"
                     " || (now() - interval '60 days') WHERE file_id = 10")
        conn.execute("UPDATE files SET ctx_ts = array_fill(now(), '{10}') || NULL::timestamptz"
                     " || (now() - interval '60 days'), ctx_line = array_fill(1, '{12}'),"
                     " ctx_input = array_fill(1, '{12}'), ctx_output = array_fill(1, '{12}') WHERE file_id = 16")
        conn.execute("UPDATE files SET prompt_ts = ARRAY[now() - CASE file_id WHEN 60 THEN interval '60 days' ELSE '1 hour' END]"
                     " WHERE file_id IN (20, 60)")
        conn.execute("ANALYZE files")
        conn.execute("ANALYZE records")
        conn.commit()
    plans: list[dict[str, Any]] = []

    def capture(conn: Any, statement: str, params: Any) -> None:
        if "AS main_w_usage" in statement:
            plans.append(plan_capture.explain(conn, statement, params))

    plan_capture.watch_statements(monkeypatch, capture)
    monkeypatch.setattr(corpus, "_SOURCES", ("files", "records"))
    for project, counts in ((None, (2, 1, 3, 1, 8, 11)), ("p3", (0, 0, 2, 1, 0, 11))):
        cache.response_cache.clear()
        body = api_dashboard.dashboard(rng="1d", project=project, model=None, fresh=0)
        assert tuple(body[key] for key in _KEYS) == counts, project
    reads = corpus._source_reads(list(plan_capture.walk(plans[0]["Plan"])))  # pylint: disable=protected-access
    assert sum(rows for *_, rows in reads) <= 5 * len(_IN_RANGE), reads
    assert not [scan for _, scan, _ in reads if scan.endswith("Seq Scan")], reads
