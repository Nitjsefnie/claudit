"""A lane re-key that deletes the source project leaves the rollups right.

The rekey UPDATEs a stale hash project's files onto the folded marker
project and DELETEs the hash project's row once no file references it.
That DELETE cascades: sessions and every
proj_id-keyed rollup row go with it. The moved files' contributions must
reappear under the TARGET project, which only happens if the run's
rebuild sees the move — ingest promotes the scope to full when a rekey
moved files, and it has to: the files' etags and parser version did not
change, so no file is reparsed and an incremental run captures no dirty
hour at all, while the source project's rows have already died with the
cascade.

So this pins the end state of a marker-arrival run: no orphan rows, no
source project, and the target's rollups equal both what the source
carried before the move and what the records themselves say.
"""
from __future__ import annotations

import json
import lzma
from collections.abc import Callable
from datetime import datetime, timezone

import psycopg
import pytest

# The fixtures register on import; pylint only sees names nobody calls.
from test_ingest import (  # pylint: disable=unused-import
    _FIX_ROOT, _fresh_db_fixture, _scalar,
)

from backend import db, ingest, key_layout, lane_projects
from tests import scratch_db

_MARKER = "project.json"
_HASH = "aaaa1111"
_PATH = "/home/me/alpha"

# Every rollup keyed by proj_id (the FK list, plus sessions' own).
_ROLLUPS = ("usage_rollup", "tool_rollup", "tool_error_rollup", "api_error_rollup",
            "dispatch_rollup", "dispatch_brief_rollup", "ctx_cost_rollup",
            "agent_rollup", "context_impact_rollup", "latency_rollup", "response_size_rollup")


def _lane(bucket, proj: str, marker: str | None = None) -> None:
    lane = bucket / "sessions" / proj / "s-1"
    lane.mkdir(parents=True)
    (lane / "wire.jsonl.xz").write_bytes(
        lzma.compress((_FIX_ROOT / "parser" / "codex_min.jsonl").read_bytes()))
    if marker is not None:
        (bucket / "sessions" / proj / _MARKER).write_text(marker)


def _seed_lanes(markers: dict[str, tuple[str, str]]) -> Callable[[], int]:
    """One file per hash, a day apart, under its stored id; returns the rekey."""
    with db.viz_conn() as conn:
        for day, (lane_hash, (stored_id, _)) in enumerate(markers.items(), start=1):
            when = datetime(2026, 9, day + 1, tzinfo=timezone.utc)
            conn.execute("INSERT INTO projects VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
                         (stored_id, stored_id, when.replace(day=1), when))
            conn.execute(
                "INSERT INTO files (file_key, project_id, session_id, is_main, r2_etag, "
                "r2_size_bytes, r2_last_modified, parsed_at, parser_version) "
                "VALUES (%s, %s, 's', TRUE, 'e', 1, %s, %s, '0')",
                (f"claude/sessions/{lane_hash}/s/wire.jsonl", stored_id, when, when))
        conn.commit()
    paths = {lane_hash: path for lane_hash, (_, path) in markers.items()}
    return lambda: lane_projects.rekey_stale_lane_projects(paths, lane_projects.stored_lane_ids())


def _usage_totals(conn, project_id: str) -> tuple:
    row = conn.execute(
        "SELECT COALESCE(SUM(u.requests), 0), "
        "       COALESCE(SUM(u.fresh_tokens), 0), "
        "       COALESCE(SUM(u.output_tokens), 0), "
        "       COALESCE(SUM(u.cost_usd), 0) "
        "  FROM usage_rollup u "
        "  JOIN projects p ON p.proj_id = u.proj_id "
        " WHERE p.project_id = %s", (project_id,)).fetchone()
    assert row is not None
    return tuple(float(v) for v in row)


def _record_totals(conn, project_id: str) -> tuple:
    """What the raw facts say for one project id, in usage_rollup's
    terms: canonical rows with a timestamp (the rebuild's own filter)."""
    row = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(r.fresh_tokens), 0), "
        "       COALESCE(SUM(r.output_tokens), 0), "
        "       COALESCE(SUM(rp.cost_usd), 0) "
        "  FROM records r "
        "  JOIN files f ON f.file_id = r.file_id "
        "  JOIN records_price rp ON rp.file_id = r.file_id "
        "                       AND rp.line_num = r.line_num "
        " WHERE f.project_id = %s AND r.is_canonical AND r.ts IS NOT NULL",
        (project_id,)).fetchone()
    assert row is not None
    return tuple(float(v) for v in row)


def _rollup_rows(conn, project_id: str) -> dict[str, int]:
    counts = {}
    for table in _ROLLUPS:
        counts[table] = _scalar(
            conn,
            f"SELECT COUNT(*) FROM {table} t "  # noqa: S608
            "JOIN projects p ON p.proj_id = t.proj_id "
            "WHERE p.project_id = %s",
            (project_id,),
        )
    return counts


def _orphans(conn) -> dict[str, int]:
    """Rows pointing at no project — what a missed cascade would leave."""
    found = {}
    for table in _ROLLUPS + ("sessions",):
        found[table] = _scalar(
            conn,
            f"SELECT COUNT(*) FROM {table} t "  # noqa: S608
            "LEFT JOIN projects p ON p.proj_id = t.proj_id "
            "WHERE p.proj_id IS NULL",
        )
    return found


@pytest.mark.db
def test_a_rekey_that_deletes_the_source_project_rebuilds_the_target(
        fresh_db, tmp_path, monkeypatch):
    bucket = tmp_path / "r2" / "claude"
    _lane(bucket, _HASH)  # no marker yet: the run stores it hash-keyed
    monkeypatch.setenv("CLAUDIT_R2_ENDPOINT", f"file://{tmp_path}/r2/")
    slug = key_layout.canonical_project_id(key_layout.project_slug(_PATH))

    first = ingest.run_ingest(trigger="manual")
    assert first["error"] is None
    with db.viz_conn() as conn:
        assert _scalar(conn, "SELECT COUNT(*) FROM files "
                             "WHERE project_id = %s", (_HASH,)) == 1
        source_usage = _usage_totals(conn, _HASH)
        source_rows = _rollup_rows(conn, _HASH)
        assert source_usage[0] > 0, "the source project must carry usage"
        assert source_rows["usage_rollup"] > 0
        assert all(count == 0 for count in _orphans(conn).values())
        # The rekey's own projects insert is an allocation site: this
        # run must spend exactly the one value its target row takes.
        proj_seq_before = scratch_db.seq_used(conn, "projects_proj_id_seq")

    # The marker arrives: the stored mapping is stale, so this run rekeys
    # the files onto the slug and drops the hash project's row.
    (bucket / "sessions" / _HASH / _MARKER).write_text(
        json.dumps({"path": _PATH}))
    second = ingest.run_ingest(trigger="manual")
    assert second["error"] is None
    assert second["reparsed"] == 0, (
        "no reparse: an incremental rebuild would capture no dirty hour, "
        "so the promote-to-full on a rekey is what restores the target's "
        "rows")

    with db.viz_conn() as conn:
        assert _scalar(conn, "SELECT COUNT(*) FROM projects "
                             "WHERE project_id = %s", (_HASH,)) == 0
        assert _scalar(conn, "SELECT COUNT(*) FROM projects "
                             "WHERE project_id = %s", (slug,)) == 1
        assert scratch_db.seq_used(conn, "projects_proj_id_seq") - proj_seq_before == 1, (
            "the rekey inserted one target row and must have spent "
            "exactly one proj_id")
        assert _scalar(conn, "SELECT COUNT(*) FROM files "
                             "WHERE project_id = %s", (slug,)) == 1
        # Nothing survived the cascade under an id that no longer exists.
        assert all(count == 0 for count in _orphans(conn).values()), (
            _orphans(conn))
        # The target carries exactly what the source carried before the
        # move, row for row, and the records agree with it.
        target_rows = _rollup_rows(conn, slug)
        assert target_rows == source_rows, (source_rows, target_rows)
        assert _usage_totals(conn, slug) == source_usage
        assert _usage_totals(conn, slug) == _record_totals(conn, slug)


# hash -> (stored id, marker path), then the owner each file ends under and
# the (display name, first day, last day) of each project left; 0 is a kept row.
_REKEYS = {
    "nul-in-path": ({"h1": ("h1", "/home/me/\x00gamma")},
                    {"h1": "-home-me-gamma"}, {"-home-me-gamma": ("/home/me/gamma", 1, 1)}),
    "fileless-target": ({"h1": ("h1", "/x")}, {"h1": "-x"}, {"-x": ("-x", 0, 0)}),
    "swap": ({"h1": ("-a", "/b"), "h2": ("-b", "/a")},
             {"h1": "-b", "h2": "-a"}, {"-b": ("-b", 0, 2), "-a": ("/a", 2, 2)}),
    "shared-target": ({"h1": ("h1", "/x.y"), "h2": ("h2", "/x-y")},
                      {"h1": "-x-y", "h2": "-x-y"}, {"-x-y": ("/x.y", 1, 1)}),
    "shared-source": ({"h1": ("-a", "/b"), "h2": ("-a", "/c"), "h3": ("h3", "/a")},
                      {"h1": "-b", "h2": "-c", "h3": "-a"},
                      {"-b": ("/b", 1, 1), "-c": ("/c", 2, 2), "-a": ("/a", 3, 3)}),
    "wildcard": ({"h_": ("-a", "/b"), "h2": ("-c", "/a")},
                 {"h_": "-b", "h2": "-a"}, {"-b": ("/b", 1, 2), "-a": ("/a", 2, 2)}),
}


@pytest.mark.db
@pytest.mark.parametrize("case", _REKEYS)
def test_each_marker_sees_what_the_ones_before_it_moved(fresh_db, case):
    """A dropped source needed again as a target returns as a new row, the
    first marker to need a target names it with its path less any NUL, and
    a target the store already holds, files or not, costs no proj_id."""
    markers, owners, projects = _REKEYS[case]
    rekey = _seed_lanes(markers)
    with db.viz_conn() as conn:
        if case == "fileless-target":
            conn.execute("INSERT INTO projects VALUES ('-x', '-x', '2026-09-01Z', '2026-09-01Z')")
            conn.commit()
        spent = scratch_db.seq_used(conn, "projects_proj_id_seq")
    assert rekey() == len(markers) + (case == "wildcard")
    with db.viz_conn() as conn:
        assert scratch_db.seq_used(conn, "projects_proj_id_seq") - spent == sum(
            first > 0 for _, first, _ in projects.values())
        assert dict(conn.execute("SELECT split_part(file_key, '/', 3), project_id "
                                 "FROM files").fetchall()) == owners
        assert {pid: (name, first.day - 1, last.day - 1) for pid, name, first, last in conn.execute(
            "SELECT project_id, display_name, first_seen_at, last_seen_at FROM projects "
            "WHERE project_id <> ''").fetchall()} == projects


@pytest.mark.db
def test_the_rekey_sends_as_many_statements_for_many_markers_as_for_two(fresh_db, monkeypatch):
    sent: list = []
    execute = psycopg.Cursor.execute

    def counted(self, query, *args, **kwargs):
        sent.append(query)
        return execute(self, query, *args, **kwargs)

    monkeypatch.setattr(psycopg.Cursor, "execute", counted)
    counts: dict[int, list[int]] = {2: [], 20: []}
    for size, sizes in counts.items():
        rekey = _seed_lanes({f"{size}h{n}": (f"{size}h{n}", f"/{size}/{n}") for n in range(size)})
        for moved in (size, 0):
            sent.clear()
            assert rekey() == moved
            sizes.append(len(sent))
    assert counts[20] == counts[2]
