"""Suppression, cross-file canonical flags, replayed-model adoption and
teammate role resolution."""
from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime

import psycopg

from backend import db, uuid_split
from backend.constants import DEFAULT_AGENT_TYPE
from backend.ingest_api_errors import settle_canonical
from backend.ingest_model_adoption import adopt_original_models
from backend.ingest_repeated import settle_repeated
from backend.ingest_scope import Scope, current_scope

log = logging.getLogger("claudit.ingest")

# _UUID_PROBE reaches a run's partitions through the identity indexes, and the parts of
# _UUID_PARTITION are equal iff the texts are (schema CHECKs). A NULL uuid is always
# canonical.
_UUID_PROBE = uuid_split.uuid_probe_sql("r")
_UUID_PARTITION = uuid_split.uuid_partition_sql("r")
_UUID_ABSENT = uuid_split.uuid_absent_sql("r")
_UUID_PRESENT = uuid_split.uuid_present_sql("r")

# Not <>: the planner expects that to flip every row, and scans the table for them.
_FLIPS = "w.canon = (NOT w.is_canonical)"

# In lockstep with the browser's isAttributed (SV-CANONICAL-FLAG). Stored placeholders
# outlive the parsers that wrote them; <synthetic> is a harness stub. `dm` is the
# joined dim_model; tool_uses.model_id is nullable.
_UNATTRIBUTED_SQL = ("(COALESCE(dm.value, '')"
                     " IN ('', 'unknown', '(unknown)', '<synthetic>'))")

# A fork's prefix repeats its parent's requests under a declared model: without this
# rank both tie and a subagent's key can win. NULL is_replay ranks as an original.


def _replay_last(fact_alias: str) -> str:
    return f"({fact_alias}.is_replay IS TRUE)"


def _winner_order(fact_alias: str) -> str:
    """The tie-break chain. It ends in file_key's text, not the fact's file_id: that is
    first-seen order, and the browser's record-dedup.js has arrival order stand in for
    the files' ranks. A subagent's key can sort before its session's.
    """
    return (f"{_replay_last(fact_alias)}, {_UNATTRIBUTED_SQL}, "
            f"NOT f.is_main, f.file_key, {fact_alias}.line_num")


def _record_winners_sql(where: str = "TRUE") -> str:
    """Canonical is the row that wins its uuid and then its request within the session: a
    fork agent's file repeats the answer that launched it under a new uuid. Uuid winners
    rank first there, so a request with one never loses every row.
    """
    return f"""
        SELECT u.file_id, u.line_num, u.project_id, u.is_canonical,
               u.won AND (u.request IS NULL OR ROW_NUMBER() OVER (
                 PARTITION BY u.request, u.session_id, u.project_id, u.seq
                 ORDER BY u.won DESC, u.replay, u.unanswered, u.ts, u.file_key, u.line_num
               ) = 1) AS canon
          FROM (
            SELECT r.file_id, r.line_num, r.seq, r.ts, r.is_canonical,
                   f.project_id, f.session_id, f.file_key,
                   CASE WHEN {_UUID_PRESENT} THEN NULLIF(r.request_id, '') END AS request,
                   {_replay_last('r')} AS replay, r.output_tokens = 0 AS unanswered,
                   {_UUID_ABSENT} OR ROW_NUMBER() OVER (
                     PARTITION BY {_UUID_PARTITION} ORDER BY {_winner_order('r')}
                   ) = 1 AS won
              FROM records r
              JOIN files f ON f.file_id = r.file_id
              JOIN dim_model dm ON dm.id = r.model_id
             WHERE {where}
          ) u
        """


def _patch_winners_sql(scoped: bool) -> str:
    """An id-less row with patch ids is canonical iff it wins each of them: a row with a
    tool_use_id outranks it, then _winner_order. Scoped, the rows carrying %(patch_ids)s
    are ranked against every row that shares one.
    """
    cand = "AND t.patch_ids && %(patch_ids)s::text[]" if scoped else ""
    shared = ("AND t.patch_ids && (SELECT array_agg(DISTINCT x.id) FROM cand,"
              " unnest(cand.patch_ids) AS x(id))") if scoped else ""
    return f"""
        WITH cand AS (
          SELECT t.file_id, t.line_num, t.idx, t.patch_ids FROM tool_uses t
           WHERE t.tool_use_id IS NULL AND t.patch_ids IS NOT NULL {cand}
        ), ranked AS (
          SELECT t.file_id, t.line_num, t.idx, ROW_NUMBER() OVER (
                   PARTITION BY p.id
                   ORDER BY t.tool_use_id IS NULL, {_winner_order('t')}, t.idx
                 ) = 1 AS won
            FROM tool_uses t
            CROSS JOIN LATERAL unnest(t.patch_ids) AS p(id)
            JOIN files f ON f.file_id = t.file_id
            LEFT JOIN dim_model dm ON dm.id = t.model_id
           WHERE t.patch_ids IS NOT NULL {shared}
        ), winners AS (
          SELECT c.file_id, c.line_num, c.idx, bool_and(r.won) AS canon
            FROM cand c JOIN ranked r USING (file_id, line_num, idx)
           GROUP BY c.file_id, c.line_num, c.idx
        )
        UPDATE tool_uses t SET is_canonical = w.canon
          FROM winners w JOIN files f ON f.file_id = w.file_id
         WHERE t.file_id = w.file_id AND t.line_num = w.line_num
           AND t.idx = w.idx AND t.is_canonical IS DISTINCT FROM w.canon
        RETURNING f.project_id, date_trunc('hour', t.ts)
        """


def _phase_scope(scope: Scope | None) -> Scope | None:
    return scope if scope is not None else current_scope()


def purge_suppressed(scope: Scope | None = None) -> int:
    scope = _phase_scope(scope)
    incremental_scope = (
        scope if scope is not None and not scope.full else None)
    incremental = incremental_scope is not None
    file_keys = (sorted(incremental_scope.dirty_files)
                 if incremental_scope is not None else None)
    if incremental_scope is not None and not file_keys:
        return 0
    with db.viz_conn() as conn:
        row = conn.execute(
            "SELECT EXISTS (SELECT 1 FROM suppressed_models)"
        ).fetchone()
        if not row or not row[0]:
            return 0
        deleted = 0
        filter_sql = (" AND tu.file_id IN (SELECT file_id FROM files "
                      "WHERE file_key = ANY(%(file_keys)s))") if incremental else ""
        params = {"file_keys": file_keys} if incremental else None
        cur = conn.execute(
            f"""
            DELETE FROM tool_uses tu
             WHERE EXISTS (SELECT 1 FROM dim_model dm
                            WHERE dm.id = tu.model_id
                              AND EXISTS (SELECT 1 FROM suppressed_models s
                                           WHERE dm.value ILIKE s.pattern))
               {filter_sql}
            RETURNING 1
            """, params)
        deleted += len(cur.fetchall())
        cur = conn.execute(
            f"""
            DELETE FROM tool_uses tu
             USING records r
             WHERE tu.model_id IS NULL
               AND tu.file_id = r.file_id
               AND tu.line_num = r.line_num
               AND EXISTS (SELECT 1 FROM dim_model dm
                            WHERE dm.id = r.model_id
                              AND EXISTS (SELECT 1 FROM suppressed_models s
                                           WHERE dm.value ILIKE s.pattern))
               {filter_sql}
            RETURNING 1
            """, params)
        deleted += len(cur.fetchall())
        filter_sql = (" AND r.file_id IN (SELECT file_id FROM files "
                      "WHERE file_key = ANY(%(file_keys)s))") if incremental else ""
        cur = conn.execute(
            f"""
            DELETE FROM records r
             WHERE EXISTS (SELECT 1 FROM dim_model dm
                            WHERE dm.id = r.model_id
                              AND EXISTS (SELECT 1 FROM suppressed_models s
                                           WHERE dm.value ILIKE s.pattern))
               {filter_sql}
            RETURNING 1
            """, params)
        deleted += len(cur.fetchall())
        conn.commit()
    if deleted:
        log.info("purge_suppressed: %d rows dropped", deleted)
    return deleted


def _teammate_roles_sql(scoped: bool) -> str:
    """A teammate's role is the one its session's last fitting dispatch names. Scoped, the
    %(mates)s files and the dispatches in their sessions' %(files)s are read once each,
    however many share a session or a name.
    """
    ctes, teammates, lead = "", "files", "p"
    source = """JOIN files p ON p.project_id = f.project_id
                            AND p.session_id = f.session_id
                JOIN tool_uses tu ON tu.file_id = p.file_id"""
    started = first_record = """COALESCE(
                       (SELECT min(r.ts) FROM records r
                         WHERE r.file_id = f.file_id),
                       'infinity')"""
    if scoped:
        ctes = f"""mates AS MATERIALIZED (
              SELECT f.file_key, f.project_id, f.session_id, f.teammate_name,
                     {first_record} AS started
                FROM files f WHERE f.file_id = ANY(%(mates)s)
            ), dispatches AS MATERIALIZED (
              SELECT p.project_id, p.session_id, tu.agent_type_id, tu.dispatch_name,
                     tu.is_error, tu.is_canonical, tu.ts, tu.line_num, p.file_key, tu.idx
                FROM tool_uses tu JOIN files p ON p.file_id = tu.file_id
               WHERE tu.file_id = ANY(%(files)s) AND tu.dispatch_name IS NOT NULL
            ), """
        teammates, lead, started = "mates", "tu", "f.started"
        source = """JOIN dispatches tu ON tu.project_id = f.project_id
                                 AND tu.session_id = f.session_id"""
    return f"""
            WITH {ctes}resolved AS (
              SELECT DISTINCT ON (f.file_key) f.file_key,
                     COALESCE(dt.value, %(default)s) AS agent_type
                FROM {teammates} f
                {source}
                LEFT JOIN dim_agent_type dt ON dt.id = tu.agent_type_id
               WHERE f.teammate_name IS NOT NULL
                 AND tu.dispatch_name = f.teammate_name
                 AND tu.is_error IS NOT TRUE
                 -- SV-CANONICAL-FLAG: a compaction sidecar replays the lead's dispatch; the original and twin share the role and timestamp.
                 AND tu.is_canonical
                 AND tu.ts <= {started}
               ORDER BY f.file_key, tu.ts DESC, tu.line_num DESC, {lead}.file_key, tu.idx DESC
            )
            UPDATE files f SET agent_type = resolved.agent_type
              FROM resolved
             WHERE f.file_key = resolved.file_key
               AND f.agent_type <> resolved.agent_type
            RETURNING f.file_key
            """


def _affected_teammates(conn: psycopg.Connection, scope: Scope) -> dict[str, list[int]]:
    """The teammate files whose role the run can have changed, and every file of their sessions."""
    sessions = sorted(scope.tool_sessions)
    row = conn.execute(
        """
        SELECT array_agg(DISTINCT f.file_id), array_agg(DISTINCT p.file_id)
          FROM files f JOIN files p ON p.project_id = f.project_id
                                   AND p.session_id = f.session_id
         WHERE f.teammate_name IS NOT NULL
           AND (f.file_key = ANY(%s) OR (f.project_id, f.session_id) IN (
                  SELECT * FROM unnest(%s::text[], %s::text[])))
        """, (sorted(scope.dirty_files), [project_id for project_id, _ in sessions],
              [session_id for _, session_id in sessions])).fetchone()
    assert row is not None
    return {"mates": row[0] or [], "files": row[1] or []}


def resolve_teammate_agent_types(scope: Scope | None = None) -> int:
    scope = _phase_scope(scope)
    incremental_scope = (
        scope if scope is not None and not scope.full else None)
    if incremental_scope is not None and not (
            incremental_scope.dirty_files or incremental_scope.tool_sessions):
        return 0
    with db.viz_conn() as conn:
        affected = (_affected_teammates(conn, incremental_scope)
                    if incremental_scope is not None else {})
        cur = conn.execute(
            db.sql_text(_teammate_roles_sql(incremental_scope is not None)),
            {"default": DEFAULT_AGENT_TYPE, **affected})
        changed_files = {row[0] for row in cur.fetchall()}
        if incremental_scope is not None and changed_files:
            for project_id, hour in conn.execute(
                """
                SELECT f.project_id, date_trunc('hour', r.ts)
                  FROM records r JOIN files f ON f.file_id = r.file_id
                 WHERE f.file_key = ANY(%s)
                """, (list(changed_files),),
            ).fetchall():
                incremental_scope.add_hour(project_id, hour)
        conn.commit()
    changed = len(changed_files)
    log.info("resolve_teammate_agent_types: %d rows", changed)
    return changed


def _updated_record_rows(
        scope: Scope,
        rows: list[tuple[str, datetime | None, int]]) -> None:
    for project_id, hour, file_id in rows:
        scope.add_hour(project_id, hour)
        scope.flipped_files.add(file_id)


def _updated_tool_hours(
        scope: Scope,
        rows: list[tuple[str, datetime | None]]) -> None:
    for project_id, hour in rows:
        scope.add_hour(project_id, hour)


def _record_identities(conn: psycopg.Connection, scope: Scope) -> dict[str, list]:
    """The uuids to rank: the run's, and in the sessions they reach those of every request with
    several rows or a row that lost to one now gone. No index has request_id, so the sessions'
    `files` are read.
    """
    probe = uuid_split.uuid_probe_params(scope.affected_uuids)
    sessions = sorted(scope.request_sessions)
    row = conn.execute(db.sql_text(f"""
        WITH reached AS MATERIALIZED (
          SELECT DISTINCT r.file_id FROM records r WHERE {_UUID_PROBE} AND r.request_id <> ''
        )
        SELECT array_agg(file_id) FROM files WHERE (project_id, session_id) IN (
          SELECT f.project_id, f.session_id FROM files f JOIN reached USING (file_id)
           UNION SELECT * FROM unnest(%(projects)s::text[], %(sessions)s::text[]))
        """), {**probe, "projects": [project_id for project_id, _ in sessions],
               "sessions": [session_id for _, session_id in sessions]}).fetchone()
    files = (row[0] if row else None) or []
    shared = conn.execute(db.sql_text(f"""
        SELECT uuid FROM (
          SELECT {uuid_split.uuid_text_sql("r")} AS uuid, r.is_canonical, count(*) OVER (
                   PARTITION BY r.request_id, f.session_id, f.project_id, r.seq) AS copies
            FROM records r JOIN files f ON f.file_id = r.file_id
           WHERE r.file_id = ANY(%s) AND r.request_id <> '' AND {_UUID_PRESENT}
        ) AS asked WHERE copies > 1 OR NOT is_canonical
        """), (files,)).fetchall() if files else []
    return {"files": files, **uuid_split.uuid_probe_params(
        scope.affected_uuids.union(uuid for uuid, in shared))}


def recompute_canonical(
        scope: Scope | None = None,
        should_stop: Callable[[], bool | None] | None = None) -> int:
    """Set canonical flags, in a scope only for the identities the run touched; then each
    losing replayed copy adopts its original's model. Returns reflagged and adopted rows
    together.
    """
    scope = _phase_scope(scope)
    incremental_scope = (
        scope if scope is not None and not scope.full else None)
    incremental = incremental_scope is not None
    if incremental_scope is not None and not (
            incremental_scope.affected_uuids
            or incremental_scope.affected_tool_use_ids
            or incremental_scope.affected_patch_ids
            or incremental_scope.request_sessions
            or incremental_scope.dirty_files):
        return 0
    changed = 0
    files = None
    with db.viz_conn() as conn:
        conn.execute("SET LOCAL work_mem = '64MB'")
        if not incremental:
            cur = conn.execute(db.sql_text(f"""
                UPDATE records r SET is_canonical = w.canon
                  FROM ({_record_winners_sql()}) w
                 WHERE r.file_id = w.file_id AND r.line_num = w.line_num
                   AND r.is_canonical IS DISTINCT FROM w.canon
                """))
            changed += cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
            cur = conn.execute(db.sql_text(f"""
                UPDATE tool_uses t SET is_canonical = w.canon
                  FROM (
                    SELECT t.file_id, t.line_num, t.idx,
                           (t.tool_use_id IS NULL OR ROW_NUMBER() OVER (
                              PARTITION BY t.tool_use_id
                              ORDER BY {_winner_order('t')}, t.idx
                            ) = 1) AS canon
                      FROM tool_uses t
                      JOIN files f ON f.file_id = t.file_id
                      LEFT JOIN dim_model dm ON dm.id = t.model_id
                     WHERE t.tool_use_id IS NOT NULL OR t.patch_ids IS NULL
                  ) w
                 WHERE t.file_id = w.file_id AND t.line_num = w.line_num
                   AND t.idx = w.idx
                   AND t.is_canonical IS DISTINCT FROM w.canon
                """))
            changed += cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
            changed += len(conn.execute(db.sql_text(_patch_winners_sql(False))).fetchall())
        else:
            assert incremental_scope is not None
            identities = _record_identities(conn, incremental_scope)
            files = identities["files"]
            if identities["uuid_cols"] or identities["uuid_fallbacks"]:
                # A uuid's copy in a session the run left alone stands without the rest of its request.
                rows = conn.execute(db.sql_text(f"""
                    WITH winners AS ({_record_winners_sql(_UUID_PROBE)}
                       WHERE u.request IS NULL OR u.file_id = ANY(%(files)s)
                    ), changed AS (
                      UPDATE records r SET is_canonical = w.canon
                        FROM winners w
                       WHERE r.file_id = w.file_id AND r.line_num = w.line_num
                         AND {_FLIPS}
                      RETURNING w.project_id, date_trunc('hour', r.ts) AS hour, r.file_id
                    ) SELECT project_id, hour, file_id FROM changed
                    """), identities,
                ).fetchall()
                _updated_record_rows(incremental_scope, rows)
                changed += len(rows)
            if incremental_scope.dirty_files:
                rows = conn.execute(
                    f"""
                    UPDATE records r SET is_canonical = TRUE
                      FROM files f
                     WHERE r.file_id = f.file_id
                       AND f.file_key = ANY(%s) AND {_UUID_ABSENT}
                       AND r.is_canonical IS DISTINCT FROM TRUE
                    RETURNING f.project_id, date_trunc('hour', r.ts) AS hour, r.file_id
                    """, (sorted(incremental_scope.dirty_files),),
                ).fetchall()
                _updated_record_rows(incremental_scope, rows)
                changed += len(rows)

            if incremental_scope.affected_tool_use_ids:
                rows = conn.execute(db.sql_text(f"""
                    WITH winners AS (
                      SELECT t.file_id, t.line_num, t.idx, f.project_id, f.session_id, t.is_canonical,
                             ROW_NUMBER() OVER (
                               PARTITION BY t.tool_use_id
                               ORDER BY {_winner_order('t')}, t.idx
                             ) = 1 AS canon
                        FROM tool_uses t
                        JOIN files f ON f.file_id = t.file_id
                        LEFT JOIN dim_model dm ON dm.id = t.model_id
                       WHERE t.tool_use_id = ANY(%s)
                    ), changed AS (
                      UPDATE tool_uses t SET is_canonical = w.canon
                        FROM winners w
                       WHERE t.file_id = w.file_id
                         AND t.line_num = w.line_num AND t.idx = w.idx
                         AND {_FLIPS}
                      RETURNING w.project_id, w.session_id,
                                date_trunc('hour', t.ts) AS hour
                    ) SELECT project_id, session_id, hour FROM changed
                    """), (sorted(incremental_scope.affected_tool_use_ids),),
                ).fetchall()
                # The other updates flip no dispatch outside a dirty file: rows with patch ids name none.
                for project_id, session_id, hour in rows:
                    incremental_scope.add_hour(project_id, hour)
                    incremental_scope.tool_sessions.add((project_id, session_id))
                changed += len(rows)
            if incremental_scope.affected_patch_ids:
                rows = conn.execute(db.sql_text(_patch_winners_sql(True)), {
                    "patch_ids": sorted(incremental_scope.affected_patch_ids)}).fetchall()
                _updated_tool_hours(incremental_scope, rows)
                changed += len(rows)
            if incremental_scope.dirty_files:
                rows = conn.execute(
                    """
                    UPDATE tool_uses t SET is_canonical = TRUE
                      FROM files f
                     WHERE t.file_id = f.file_id
                       AND f.file_key = ANY(%s) AND t.tool_use_id IS NULL
                       AND t.patch_ids IS NULL
                       AND t.is_canonical IS DISTINCT FROM TRUE
                    RETURNING f.project_id, date_trunc('hour', t.ts)
                    """, (sorted(incremental_scope.dirty_files),),
                ).fetchall()
                _updated_tool_hours(incremental_scope, rows)
                changed += len(rows)
        settle_repeated(conn, files)
        changed += settle_canonical(conn, incremental_scope)
        conn.commit()
    if changed:
        log.info("recompute_canonical: %d rows reflagged", changed)
    return changed + adopt_original_models(scope, should_stop=should_stop)
