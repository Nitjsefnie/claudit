"""Project grouping by the operator's project_aliases table (pattern -> target id).

The table ships empty. It is applied at ingest: to a parsed file before it is stored
(`fold_tracked`), and to every stored id by the fold pass (`rekey_folded_projects`).

- Matching is SQL LIKE, case-sensitive as POSIX slugs are; key_layout has already
  folded Windows ones. The first match in lexicographic `pattern` order names the
  target.
- A pass moves an id one hop. Repeated passes reach the chain's end, unless the
  aliases form a cycle: then ids go round it, one hop an ingest, and the table has
  to be fixed.
- `resolve_chains` walks the whole chain at once, for a file before it is stored and
  for a lane marker's slug.
- Deleting a row stops folding new files. Folded ones stay at the target until a
  reparse derives the raw id again, or the next ingest re-keys a marker-backed lane.
"""
from __future__ import annotations

import logging
from collections.abc import Collection
from typing import Any

import psycopg

from backend import db
from backend.ingest_scope import add_alias_move_contributions, current_scope

log = logging.getLogger("claudit.ingest")


def resolve_chains(c: psycopg.Connection,
                   project_ids: Collection[str]) -> dict[str, str]:
    """Each id -> the end of its alias chain.

    The walk stops at an id no pattern matches, before one already visited, or after
    eight hops, so after a cycle the result may still match an alias.
    """
    current = {project_id: project_id for project_id in project_ids}
    visited = {project_id: {project_id} for project_id in current}
    for _ in range(8):
        if not visited:
            break
        # The CTE reads the aliases once per statement. From PostgreSQL 17 the planner uses
        # its order (release notes, Optimizer), so a lookup ends at its first match.
        targets: dict[str, str | None] = dict(c.execute(
            """
            WITH a AS MATERIALIZED (
                SELECT pattern, project_id
                  FROM project_aliases
                 ORDER BY pattern)
            SELECT i.project_id,
                   (SELECT a.project_id
                      FROM a
                     WHERE i.project_id LIKE a.pattern
                     ORDER BY a.pattern
                     LIMIT 1)
              FROM unnest(%s::text[]) AS i(project_id)
            """,
            (sorted({current[start] for start in visited}),)).fetchall())
        for start, seen in list(visited.items()):
            target = targets[current[start]]
            if target is None or target in seen:
                del visited[start]
                continue
            seen.add(target)
            current[start] = target
    return current


def fold_tracked(tracked: Collection[dict[str, Any]]) -> None:
    """Name each walked project by the end of its alias chain. Otherwise a parsed file is
    stored under the raw id, in a project row that the fold pass then empties and drops.
    """
    projects = {proj["project_id"]: proj for proj in tracked}
    with db.viz_conn() as c:
        ends = resolve_chains(c, projects)
    for raw, proj in projects.items():
        if ends[raw] != raw:
            proj.update(project_id=ends[raw], display_name=ends[raw], display_name_set=False)


def folded_pairs(c: psycopg.Connection) -> dict[str, str]:
    """Stored id -> target, for the ids that move. One query over the ids as they stand
    before the fold: neither chains nor the order of application change the result.
    """
    rows = c.execute(
        """
        SELECT f.project_id,
               (SELECT a.project_id
                  FROM project_aliases a
                 WHERE f.project_id LIKE a.pattern
                 ORDER BY a.pattern
                 LIMIT 1)
          FROM (SELECT DISTINCT project_id FROM files) f
        """
    ).fetchall()
    return {src: tgt for src, tgt in rows
            if tgt is not None and tgt != src}


def rekey_folded_projects() -> int:
    """Fold aliased project ids onto their targets; return the rows changed.

    It runs before "canonical": the rollups are built from folded ids. The NOT EXISTS
    guard keeps an emptied source that is another move's target, since files cascade on a
    project's delete. A missing target is found by an anti-join, because the DEFAULT
    nextval takes a proj_id even where ON CONFLICT refuses the row.

    Every target's display_name is set to its id, in a pass without moves too. The return
    value counts these: a new label also has to invalidate the response cache. Moved files
    go to the active incremental scope with their old and new project-hour keys.
    """
    scope = current_scope()
    moved_files: dict[str, tuple[str, str]] = {}
    with db.viz_conn() as c:
        row = c.execute(
            "SELECT EXISTS (SELECT 1 FROM project_aliases)").fetchone()
        if not row or not row[0]:
            return 0
        moves = folded_pairs(c)
        relabeled = 0
        with c.cursor() as cur:
            if moves:
                for src in sorted(moves):
                    tgt = moves[src]
                    cur.execute(
                        """
                        INSERT INTO projects (project_id, display_name,
                          first_seen_at, last_seen_at)
                        SELECT %s, %s, MIN(r2_last_modified),
                               MAX(r2_last_modified)
                          FROM files
                         WHERE project_id = %s
                           AND NOT EXISTS (SELECT 1 FROM projects p
                                            WHERE p.project_id = %s)
                        HAVING COUNT(*) > 0
                        ON CONFLICT (project_id) DO NOTHING
                        """,
                        (tgt, tgt, src, tgt))
                if scope is not None and not scope.full:
                    rows = cur.execute(
                        """
                        SELECT f.file_key, f.project_id, m.tgt
                          FROM files f
                          JOIN unnest(%(srcs)s::text[], %(tgts)s::text[])
                               AS m(src, tgt) ON f.project_id = m.src
                        """,
                        {"srcs": sorted(moves),
                         "tgts": [moves[s] for s in sorted(moves)]},
                    ).fetchall()
                    moved_files.update({
                        file_key: (source, target)
                        for file_key, source, target in rows
                    })
                # One statement: the join reads the ids as they were, so a row folded onto a project
                # that is itself aliased stops there.
                cur.execute(
                    """
                    UPDATE files f
                       SET project_id = m.tgt
                      FROM unnest(%(srcs)s::text[], %(tgts)s::text[])
                           AS m(src, tgt)
                     WHERE f.project_id = m.src
                    """,
                    {"srcs": sorted(moves),
                     "tgts": [moves[s] for s in sorted(moves)]})
                cur.execute(
                    """
                    DELETE FROM projects p
                     WHERE p.project_id = ANY(%s)
                       AND NOT EXISTS (SELECT 1 FROM files f
                                        WHERE f.project_id = p.project_id)
                    """,
                    (sorted(moves),))
            cur.execute(
                """
                UPDATE projects p
                   SET display_name = p.project_id
                 WHERE p.display_name IS DISTINCT FROM p.project_id
                   AND p.project_id IN (
                       SELECT a.project_id FROM project_aliases a)
                """
            )
            relabeled = cur.rowcount
        c.commit()
    if scope is not None and moved_files:
        add_alias_move_contributions(scope, moved_files)
    if moves:
        log.info("rekey_folded_projects: %d project id(s) folded", len(moves))
    if relabeled:
        log.info("rekey_folded_projects: %d alias target label(s) reset",
                 relabeled)
    return len(moves) + relabeled
