"""User-managed project grouping: the project_aliases fold pass.

Group worktree/scratch project ids by data: a per-deploy project_aliases
table (pattern → target project id, plus note),
shipped EMPTY in schema.sql, applied at ingest so every stored row and
rollup sees the target id: to a parsed file before it is stored
(`fold_tracked`), to every stored id by the fold pass. Every alias target is labelled with its own
id after every fold pass; other projects keep their existing labels.
Matching is SQL LIKE, case-sensitive — POSIX
project slugs are case-sensitive, and the Windows ones are already
case-folded by key_layout.canonical_project_id. In each pass, a stored
project id is resolved EXACTLY ONCE against the current alias list: the
first pattern in lexicographic `pattern` order that matches it names the
target, and aliases do not chain within that pass. A target that itself
matches another alias can advance one hop on a later pass. Repeated
passes converge without duplicating or losing files while the alias set
is acyclic on the ids it matches. A cyclic alias set is an operator
error: folded ids advance around the cycle on successive ingests, so fix
the table. A pass with no matching source ids moves nothing. A project
whose own id equals its matched target is never moved and never deleted
(the pass drops emptied source project rows, and files FK-cascade on
project delete).

Marker-backed lane reconciliation uses `resolve_chains` to find each
marker slug's bounded alias-chain destination before moving files: it
repeats the same first-match lookup and stops at an unmatched id, before
a revisited id, or at eight hops, so a stopped walk may return an id
that still matches an alias. The fold pass above remains one hop per
ingest pass.

Deleting a row stops folding new files. Already-folded rows stay at the
target only until another identity pass re-keys them: a reparse derives
the raw id from the object key, while marker-backed lane files follow the
reconciliation described above on the next ingest.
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
    """Each id -> the end of its first-match alias chain.

    One statement per hop looks up every id still walking, with the fold
    pass's case-sensitive LIKE and lexicographic first match. An id stops
    when no pattern matches or when the next id was already visited,
    keeping the last unseen id. Acyclic chains stop at their fixed point
    earlier; the eight-hop cap bounds pathological or cyclic chains.
    """
    current = {project_id: project_id for project_id in project_ids}
    visited = {project_id: {project_id} for project_id in current}
    for _ in range(8):
        if not visited:
            break
        # The CTE reads the aliases once per statement, not once per id. From
        # PostgreSQL 17 the planner also uses its sort order (release notes,
        # Optimizer), so a lookup ends at its first match.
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
    """Name each walked project by the end of its alias chain, before a file
    is stored under it.

    Without this every parsed file of an aliased project was stored under the
    raw id, in a project row the pass below then emptied and dropped."""
    projects = {proj["project_id"]: proj for proj in tracked}
    with db.viz_conn() as c:
        ends = resolve_chains(c, projects)
    for raw, proj in projects.items():
        if ends[raw] != raw:
            proj.update(project_id=ends[raw], display_name=ends[raw], display_name_set=False)


def folded_pairs(c: psycopg.Connection) -> dict[str, str]:
    """The moves this pass would make, resolved once per stored id.

    Every DISTINCT `files.project_id` is matched against the alias list
    IN SQL — the first pattern, in the PRIMARY KEY's own lexicographic
    order, that the id matches with a case-sensitive LIKE names the
    target. An id that matches no pattern, or whose matched target is
    the id itself, is absent from the map. Resolving the PRE-fold id
    set in one query is what makes this pass chain-free and independent
    of application order; a target can advance on a later pass.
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
    """Fold aliased project ids onto their targets across stored state.

    Runs in _rebuild_derived_state after "reprice" and before
    "canonical" — identity before any derived state, so the rollups
    rebuilt after it see only folded ids. Per move: insert the target
    `projects` row when the store lacks it — the anti-join keeps a
    target that already exists from costing a proj_id, since a
    DEFAULT nextval fires before ON CONFLICT rejects the row — move
    every file in ONE statement evaluated against
    the pre-fold ids, then drop each emptied source row — the NOT EXISTS
    guard keeps a project that is another move's target (its row freshly
    repopulated by this same pass) from being dropped. After the moves,
    every alias target's display_name is reset to its project id on every
    pass, including passes with no moves; non-target labels are untouched.

    Adding or editing a row re-keys stored rows on the next ingest;
    deleting one stops folding NEW files. Already-folded rows stay at
    the target only until another identity pass re-keys them: a reparse
    derives the raw id from the object key, while marker-backed lane
    files re-converge on the next ingest to the marker slug's bounded
    alias-chain destination (after deletion, the chain resolves under the
    remaining aliases — with all alias rows gone, that is the marker
    slug); the walk stops at an unmatched id, before a revisited id, or
    at eight hops, so a stopped walk may return an id that still matches
    an alias. Repeated passes converge one alias hop at a time without
    duplicating or losing files while the alias set is acyclic
    on the ids it matches. A cyclic alias set is an operator error:
    folded ids advance around the cycle on successive ingests, so fix
    the table. A pass that changes nothing moves 0. Needs no reparse,
    no R2 fetch, and no PARSER_VERSION bump:
    only stored identity moves; token columns and costs are untouched.
    Returns the rows the pass changed — project ids re-keyed plus alias
    targets relabelled — because a relabel-only pass still changes the
    project list a client sees and must gate the response-cache
    invalidation like a pass with moves. Moved files are
    reported to the active incremental scope with their old and new
    project-hour keys.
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
                # One statement over the whole moves map, not one UPDATE per
                # source: the join reads the pre-statement ids and each row
                # is updated at most once, so rows folded onto a project
                # that is itself aliased stop there instead of moving on.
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
