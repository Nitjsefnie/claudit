"""A subagent's copy of its session's history (SV-CANONICAL-FLAG)."""
from __future__ import annotations

import psycopg

from backend import db, uuid_split

_UUID_PRESENT = uuid_split.uuid_present_sql("r")
_UUID_PARTITION = uuid_split.uuid_partition_sql("r")


def settle_repeated(conn: psycopg.Connection, files: list[int] | None) -> None:
    """Sets files.repeated_prompts and repeated_turns of `files`, None for all, from the settled
    flags: the history ends at the last row whose uuid counts in another file. An aside
    can also repeat an unanswered prompt, which the main file has at the same time.
    """
    scope = "" if files is None else "AND f.file_id = ANY(%(files)s)"
    fence = "" if files is None else "OFFSET 0"  # one index probe a file
    conn.execute(db.sql_text(f"""
        WITH behind AS MATERIALIZED (
          SELECT DISTINCT f.project_id, f.session_id FROM files f
           WHERE NOT f.is_main AND f.transcript_format = 'claude' {scope} AND EXISTS (
             SELECT FROM records r WHERE r.file_id = f.file_id AND NOT r.is_canonical {fence})
        ), copies AS (
          SELECT f.file_id, f.copy, r.line_num, r.ts, r.is_canonical,
                 max(f.copy) FILTER (WHERE r.is_canonical) OVER (
                   PARTITION BY f.project_id, f.session_id, {_UUID_PARTITION}) AS counted
            FROM behind JOIN files f USING (project_id, session_id) CROSS JOIN LATERAL (
              SELECT * FROM records r WHERE r.file_id = f.file_id AND {_UUID_PRESENT} {fence}) AS r
        ), history AS (
          SELECT DISTINCT ON (file_id) file_id, line_num, ts FROM copies
           WHERE copy <> '' AND NOT is_canonical AND counted <> copy
           ORDER BY file_id, line_num DESC
        ), repeated AS (
          SELECT f.file_id,
                 (SELECT COALESCE(max(p.n), 0) FROM unnest(f.prompt_ts) WITH ORDINALITY AS p(ts, n)
                   WHERE p.ts <= h.ts OR p.ts IN (
                     SELECT unnest(m.prompt_ts) FROM files m WHERE m.is_main
                        AND m.project_id = f.project_id AND m.session_id = f.session_id)) AS prompts,
                 (SELECT count(*) FROM unnest(f.ctx_line) AS line WHERE line <= h.line_num) AS turns
            FROM history h JOIN files f USING (file_id)
        )
        UPDATE files f SET repeated_prompts = n.prompts, repeated_turns = n.turns
          FROM (SELECT f.file_id, COALESCE(r.prompts, 0) AS prompts, COALESCE(r.turns, 0) AS turns
                  FROM files f LEFT JOIN repeated r USING (file_id)
                 WHERE (r.file_id IS NOT NULL OR f.repeated_prompts + f.repeated_turns > 0) {scope}) n
         WHERE f.file_id = n.file_id
           AND (f.repeated_prompts, f.repeated_turns) IS DISTINCT FROM (n.prompts, n.turns)
        """), {"files": files})
