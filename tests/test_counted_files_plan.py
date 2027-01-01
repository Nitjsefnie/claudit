"""counted_files lists the sessions in range once, however the planner joins them."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from backend import api_common, db, window
from tests.plan_capture import explain, walk
from tests.test_api import _app_with_fresh_data_fixture  # noqa: F401  pylint: disable=unused-import

_FILES = 300


class _Reads:
    """Count the files rows the first statement's scans read."""

    def __init__(self, conn) -> None:
        self.conn, self.rows = conn, None

    def execute(self, statement, params=None):
        if self.rows is None:
            self.rows = sum((node["Actual Rows"] + node.get("Rows Removed by Filter", 0)) * node["Actual Loops"]
                            for node in walk(explain(self.conn, statement, params)["Plan"])
                            if node.get("Relation Name") == "files" and "Scan" in node["Node Type"])
        return self.conn.execute(statement, params)


def test_a_session_of_many_files_is_not_read_once_per_file(app_with_fresh_data):
    """Joined to the unlisted files in range, each of a session's old files
    reads the session again until it meets one in range."""
    now = datetime.now(timezone.utc)
    with db.viz_conn() as c:
        c.execute("INSERT INTO projects (project_id, display_name, first_seen_at, last_seen_at) VALUES ('many', 'many', now(), now())")
        c.execute(
            "INSERT INTO files (file_key, project_id, session_id, is_main, r2_etag, r2_size_bytes, r2_last_modified, parsed_at, parser_version) "
            "SELECT 'claude/many/' || s || '/subagents/agent-' || n || '.jsonl', 'many', s, FALSE, 'e', 1, t, now(), 'test' FROM ("
            "SELECT 's' AS s, n, CASE WHEN n = %(files)s THEN %(now)s ELSE %(old)s END AS t FROM generate_series(1, %(files)s) AS n "
            "UNION ALL SELECT 'other-' || n, n, %(now)s FROM generate_series(1, %(files)s) AS n) AS rows",
            {"files": _FILES, "now": now, "old": now - timedelta(days=60)})
        c.execute("ANALYZE files")
        for method in ("hashjoin", "mergejoin", "hashagg", "material"):  # the nested loop a large table gets
            c.execute(f"SET LOCAL enable_{method} = off")
        reads = _Reads(c)
        counted = api_common.counted_files(reads, window.since(now - timedelta(days=30)))
        stored = c.execute("SELECT count(*) FROM files").fetchall()[0][0]
        found = c.execute(f"SELECT count(*) FROM files f WHERE {counted.where} AND f.session_id = 's'", counted.args).fetchall()
    assert found == [(1,)]
    assert reads.rows <= 3 * stored
