"""From a lane's hash to its project id, and the re-keying of files stored under another."""
from __future__ import annotations

import logging
from datetime import datetime
from typing import NamedTuple

import psycopg

from backend import db, key_layout, project_aliases, r2
from backend.ingest_persist import _strip_nul

log = logging.getLogger("claudit.ingest")


def stored_lane_ids() -> dict[str, str]:
    """Lane hash -> the project id its files are stored under.

    It stands in for a marker that could not be read, so that a failed GET does not flip a
    project back to its hash and split it in two.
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
    """One of the ids a crash may have left one hash's files under: a slug first, then the
    one with more files, then by name, so every run picks the same. A Windows slug (a
    drive letter and '--') ranks as a hash does.
    """
    return min(
        ids,
        key=lambda pid: (not pid.startswith("-"), -ids[pid], pid),
    )


def resolve_lane_project(lane_hash: str, marker_path: str | None,
                         stored_lane: dict[str, str]) -> str:
    """By the marker, then the stored id, then the hash. Legacy Kimi has no marker."""
    if marker_path is not None:
        return key_layout.canonical_project_id(
            key_layout.project_slug(marker_path))
    return key_layout.canonical_project_id(
        stored_lane.get(lane_hash, lane_hash))


class _Move(NamedTuple):
    lane_hash: str
    marker_path: str
    stored_id: str
    target_id: str


class _LaneFile(NamedTuple):
    file_id: int
    project_id: str
    modified: datetime


class _Outcome(NamedTuple):
    """file id -> new project id, the projects rows to insert (id -> display_name, first seen,
    last seen), the ids to drop, the number of files moved. An id both inserted and dropped
    gets a new row in place of its old one.
    """
    owners: dict[int, str]
    inserted: dict[str, tuple[str, datetime, datetime]]
    dropped: set[str]
    moved: int


def _stale_moves(c: psycopg.Connection, project_paths: dict[str, str],
                 stored_lane: dict[str, str]) -> list[_Move]:
    # Before the slug and the display_name are made of it: PostgreSQL refuses NUL.
    paths = {lane_hash: _strip_nul(path)
             for lane_hash, path in project_paths.items()
             if lane_hash in stored_lane}
    # A Windows path folds to lower case, so an id stored in mixed case has to move.
    slugs = {lane_hash: key_layout.canonical_project_id(
        key_layout.project_slug(path)) for lane_hash, path in paths.items()}
    targets = project_aliases.resolve_chains(c, slugs.values())
    return [_Move(lane_hash, path, stored_lane[lane_hash],
                  targets[slugs[lane_hash]])
            for lane_hash, path in paths.items()
            if stored_lane[lane_hash] != targets[slugs[lane_hash]]]


def _files_by_hash(c: psycopg.Connection,
                   moves: list[_Move]) -> dict[str, list[_LaneFile]]:
    """The files each move's `%/sessions/<hash>/%` matches, from one scan. Only a hash with a
    LIKE metacharacter is matched against every key.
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
    """Apply the moves in marker order to `held` (stored project id -> its file count): each
    sees what those before it did.
    """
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
    """Write in an order that never drops a project holding files: those bound for a project
    that is dropped and inserted anew wait on the reserved row (project_id '').
    """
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
    """Move each marker's files to the end of its slug's alias chain; return how many moved.

    Ingest skips a file whose etag is unchanged, so after a failed marker read the files
    would stay under the hash. The moves are replayed in memory: the statements sent do not
    grow with the markers.
    """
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
