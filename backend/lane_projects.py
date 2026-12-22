"""Lane project marker -> stored id -> hash resolution and stale-id rekey.

The stored mapping preserves project identity when a marker fetch fails.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import NamedTuple

import psycopg

from backend import db, key_layout, project_aliases, r2
from backend.ingest_persist import _strip_nul

log = logging.getLogger("claudit.ingest")


def stored_lane_ids() -> dict[str, str]:
    """Lane hash -> the project id its files are currently stored under.

    The mapping a run consults when a project's marker was NOT read
    (missing, malformed, or its GET failed): the stored mapping keeps
    the slug a marker run chose, so a transient marker-fetch failure
    cannot flip a slug-keyed project back to its hash and split one
    project into two ids per hash. The mapping is read back from the
    files rows themselves - a lane file_key's object part is
    sessions/<hash>/... - so no extra table is needed; a hash with no
    stored rows (first sight) falls back to the hash.

    If a crash ever left one hash's files split across two ids, the
    choice is deterministic: prefer the slug form, then the side holding
    more files, then the id itself - so a marker-failed run consolidates
    onto the same side every time.
    """
    counts: dict[str, dict[str, int]] = {}
    with db.viz_conn() as c:
        rows = c.execute(
            "SELECT file_key, project_id FROM files "
            "WHERE file_key LIKE '%/sessions/%'"
        ).fetchall()
    for file_key, project_id in rows:
        parts = r2.split_key(file_key)[1].split("/")
        if len(parts) < 2 or parts[0] != key_layout.LANE_ROOT:
            continue
        ids = counts.setdefault(parts[1], {})
        ids[project_id] = ids.get(project_id, 0) + 1
    return {
        lane_hash: preferred_stored_id(ids)
        for lane_hash, ids in counts.items()
    }


def preferred_stored_id(ids: dict[str, int]) -> str:
    """Slug form first, then the side holding more files, then the id.

    A module-level function rather than a closure over the dict
    comprehension's loop variable: a lambda capturing a loop variable
    trips pylint's cell-var-from-loop, and the preference rule is a
    policy worth naming anyway. Windows slugs (a drive letter + '--')
    rank like hash ids here — none starts with '-' — and whichever side
    wins, resolve_lane_project folds it to the canonical form, so two
    sides differing only in case still resolve onto one id.
    """
    return min(
        ids,
        key=lambda pid: (not pid.startswith("-"), -ids[pid], pid),
    )


def resolve_lane_project(lane_hash: str, marker_path: str | None,
                         stored_lane: dict[str, str]) -> str:
    """Resolve a lane hash by current marker path, then stored mapping, then hash.

    Canonicalize marker and stored ids through project_slug, including
    Windows case folding. Legacy Kimi has no marker; a never-stored hash
    has no mapping to preserve."""
    if marker_path is not None:
        return key_layout.canonical_project_id(
            key_layout.project_slug(marker_path))
    return key_layout.canonical_project_id(
        stored_lane.get(lane_hash, lane_hash))


class _Move(NamedTuple):
    """One marker whose files are stored under another id than it names."""
    lane_hash: str
    marker_path: str
    stored_id: str
    target_id: str


class _LaneFile(NamedTuple):
    file_id: int
    project_id: str
    modified: datetime


class _Outcome(NamedTuple):
    """What the moves leave behind: file id -> new project id, the projects
    rows to insert (id -> display_name, first seen, last seen), the ids to
    drop, and the files moved. An id both inserted and dropped loses its
    old row to a new one."""
    owners: dict[int, str]
    inserted: dict[str, tuple[str, datetime, datetime]]
    dropped: set[str]
    moved: int


def _stale_moves(c: psycopg.Connection, project_paths: dict[str, str],
                 stored_lane: dict[str, str]) -> list[_Move]:
    # The path is marker content: strip NUL before it derives the slug AND
    # the display_name, so neither text column sees the byte.
    paths = {lane_hash: _strip_nul(path)
             for lane_hash, path in project_paths.items()
             if lane_hash in stored_lane}
    # Windows marker paths canonicalize to lowercase. A stored mixed-case
    # id compares unequal and must re-key to the folded destination.
    slugs = {lane_hash: key_layout.canonical_project_id(
        key_layout.project_slug(path)) for lane_hash, path in paths.items()}
    targets = project_aliases.resolve_chains(c, slugs.values())
    return [_Move(lane_hash, path, stored_lane[lane_hash],
                  targets[slugs[lane_hash]])
            for lane_hash, path in paths.items()
            if stored_lane[lane_hash] != targets[slugs[lane_hash]]]


def _files_by_hash(c: psycopg.Connection,
                   moves: list[_Move]) -> dict[str, list[_LaneFile]]:
    """The files each move's `%/sessions/<hash>/%` matches, from one scan.

    A plain hash is looked up among the key's own segments; only one
    holding a LIKE metacharacter is matched against every key.
    """
    found: dict[str, list[_LaneFile]] = {move.lane_hash: [] for move in moves}
    wildcards = [h for h in found if any(ch in h for ch in "%_\\")]
    plain = found.keys() - set(wildcards)
    for file_key, matched, *row in c.execute(
            """
            SELECT f.file_key,
                   ARRAY(SELECT h FROM unnest(%s::text[]) AS h
                          WHERE f.file_key LIKE '%%/sessions/' || h || '/%%'),
                   f.file_id, f.project_id, f.r2_last_modified
              FROM files f
             WHERE f.file_key LIKE '%%/sessions/%%'
            """, (wildcards,)):
        parts = file_key.split("/")
        named = {lane_hash for root, lane_hash in zip(parts[1:-2], parts[2:-1])
                 if root == key_layout.LANE_ROOT}
        for lane_hash in (named & plain).union(matched):
            found[lane_hash].append(_LaneFile(*row))
    return found


def _replay(moves: list[_Move], files: dict[str, list[_LaneFile]],
            held: dict[str, int]) -> _Outcome:
    """Apply the moves in marker order to `held` (stored project id -> its
    file count), so each sees what the ones before it moved, inserted and
    dropped."""
    owners: dict[int, str] = {}
    inserted: dict[str, tuple[str, datetime, datetime]] = {}
    dropped: set[str] = set()
    moved = 0
    for move in moves:
        matched = files[move.lane_hash]
        if matched and move.target_id not in held:
            seen = [file.modified for file in matched]
            inserted[move.target_id] = (move.marker_path, min(seen), max(seen))
            held[move.target_id] = 0
        for file in matched:
            held[owners.get(file.file_id, file.project_id)] -= 1
            held[move.target_id] += 1
            owners[file.file_id] = move.target_id
        moved += len(matched)
        if held.get(move.stored_id) == 0:
            del held[move.stored_id]
            inserted.pop(move.stored_id, None)
            dropped.add(move.stored_id)
    return _Outcome(owners, inserted, dropped, moved)


def _insert_projects(c: psycopg.Connection, rows: list[tuple]) -> None:
    if rows:
        c.execute(
            """
            INSERT INTO projects (project_id, display_name,
              first_seen_at, last_seen_at)
            SELECT * FROM unnest(%s::text[], %s::text[],
                                 %s::timestamptz[], %s::timestamptz[])
            ON CONFLICT (project_id) DO NOTHING
            """, [list(column) for column in zip(*rows)])


def _set_owners(c: psycopg.Connection, owners: dict[int, str]) -> None:
    if owners:
        c.execute(
            """
            UPDATE files f
               SET project_id = m.project_id
              FROM unnest(%s::int[], %s::text[]) AS m(file_id, project_id)
             WHERE f.file_id = m.file_id
            """, (list(owners), list(owners.values())))


def _store(c: psycopg.Connection, outcome: _Outcome) -> None:
    """Write the outcome in an order that never drops a project holding files.

    Files bound for a project that is dropped and inserted anew wait on the
    reserved row (project_id '') while its row is replaced."""
    anew = outcome.dropped & outcome.inserted.keys()
    rows = [(project_id, *row) for project_id, row in outcome.inserted.items()]
    _insert_projects(c, [row for row in rows if row[0] not in anew])
    _set_owners(c, {file_id: "" if owner in anew else owner
                    for file_id, owner in outcome.owners.items()})
    if outcome.dropped:
        c.execute(
            "DELETE FROM projects p WHERE p.project_id = ANY(%s) "
            "AND NOT EXISTS (SELECT 1 FROM files f "
            "WHERE f.project_id = p.project_id)", (sorted(outcome.dropped),))
    _insert_projects(c, [row for row in rows if row[0] in anew])
    _set_owners(c, {file_id: owner
                    for file_id, owner in outcome.owners.items()
                    if owner in anew})


def rekey_stale_lane_projects(project_paths: dict[str, str],
                              stored_lane: dict[str, str]) -> int:
    """Re-key files when a lane hash's marker mapping changes independently of etag.

    Without this pass, a successful marker read after a failed one would
    leave unchanged files under the hash and reparsed files under the
    slug. Markers apply in order: each moves every sessions/<hash>/ row to
    the end of its slug's alias chain (project_aliases.resolve_chains),
    creates that project if it is missing, with the marker display path and
    the moved files' first/last seen, then drops the source if unreferenced.
    The order is replayed in memory, so the statements sent do not grow with
    the markers. A marker-failed run has no project_paths entry and re-keys
    nothing. Return moved files."""
    moved = 0
    with db.viz_conn() as c:
        moves = _stale_moves(c, project_paths, stored_lane)
        if moves:
            held = dict(c.execute(
                """
                SELECT p.project_id, COALESCE(f.n, 0)
                  FROM projects p
                  LEFT JOIN (SELECT project_id, COUNT(*) AS n
                               FROM files GROUP BY project_id) f
                       USING (project_id)
                """).fetchall())
            outcome = _replay(moves, _files_by_hash(c, moves), held)
            _store(c, outcome)
            moved = outcome.moved
        c.commit()
    log.info("ingest: re-keyed %d file(s) onto their folded marker project",
             moved)
    return moved
