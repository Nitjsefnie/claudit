"""One file's API errors, and which copy of one counts."""
from __future__ import annotations

import psycopg

from backend import db, dims
from backend.ingest_scope import Scope

_COLUMNS = ("line_num", "ts", "is_system", "error", "api_error",
            "api_error_status", "api_error_type", "error_text")
_COPY = db.sql_text("COPY api_errors (file_id, api_error_kind_id, uuid, "
                    f"{', '.join(_COLUMNS)}) FROM STDIN")


def replace_rows(cur: psycopg.Cursor, file_id: int, rows: list[dict] | None) -> None:
    """None (collection off, Codex, legacy Kimi) leaves no rows."""
    cur.execute("DELETE FROM api_errors WHERE file_id = %s", (file_id,))
    if not rows:
        return
    kind_ids = dims.dim_ids(cur.connection, "dim_api_error_kind", [row["kind"] for row in rows])
    with cur.copy(_COPY) as copy:
        for row in rows:
            # '' once its NULs are stripped.
            copy.write_row((file_id, kind_ids[row["kind"]], row["uuid"] or None, *(row[name] for name in _COLUMNS)))


def settle_canonical(conn: psycopg.Connection, scope: Scope | None) -> int:
    """Ranks the whole table: it holds errors only, so it stays small."""
    flipped = conn.execute(
        """
        UPDATE api_errors e SET is_canonical = w.canon
          FROM (
            SELECT e.file_id, e.line_num, f.project_id,
                   (e.uuid IS NULL OR ROW_NUMBER() OVER (
                      PARTITION BY e.uuid ORDER BY f.file_key, e.line_num) = 1) AS canon
              FROM api_errors e JOIN files f ON f.file_id = e.file_id
          ) w
         WHERE e.file_id = w.file_id AND e.line_num = w.line_num
           AND e.is_canonical IS DISTINCT FROM w.canon
        RETURNING w.project_id, date_trunc('hour', e.ts)
        """).fetchall()
    if scope is not None:
        for project_id, hour in flipped:
            scope.add_hour(project_id, hour)
    return len(flipped)
