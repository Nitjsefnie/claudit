"""PRIVACY.md's SQL commands, run through psql as an operator runs them."""
from __future__ import annotations

import csv
import re
import subprocess
from pathlib import Path

import pytest

from backend import db, ingest, lane_markers, parser_version, session, web_metrics
from tests import scratch_db
from tests.persist_fact_fixture import persist_fact_fixture

TEXT = (Path(__file__).resolve().parents[1] / "PRIVACY.md").read_text(encoding="utf-8")
SQL_BLOCK = re.compile(r"^```sql\n(.*?)^```$", re.M | re.S)
BLOCKS = SQL_BLOCK.findall(TEXT)
ERASE = [b for b in BLOCKS if "DELETE FROM" in b]
VERIFY, = [b for b in BLOCKS if "count(*)" in b and b not in ERASE]
EXPORT, = [b for b in BLOCKS if "\\copy" in b]
LOOKUP = [b for b in BLOCKS if b not in (*ERASE, VERIFY)]

# The subject has a project of their own and one an alias folds into "shared",
# where the other person's files are too.
OWN, FOLDED, OTHER = (f"-home-{name}" for name in (
    "subject-example-app", "subject-example-lib", "bystander-lib"))
SUBJECT_ID, OTHER_ID = 10**17 + 1, 10**17 + 2


def _key(slug: str) -> str:
    return f"claude/{slug}/s{slug}/s{slug}.jsonl"


# What an operator puts in each <placeholder> of the document.
VALUES = {
    "project-slug": FOLDED, "session-id": f"s{FOLDED}", "user-id": str(SUBJECT_ID),
    "prefix": f"claude/{FOLDED}", "file-key-prefix": f"claude/{FOLDED}",
    "the file_key of a hit": _key(FOLDED), "bucket": "claude", "hash": "subject-hash",
}


@pytest.fixture(name="fresh_db")
def _fresh_db_fixture(monkeypatch):
    yield from scratch_db.scratch_viz_database(monkeypatch, "privacy")


@pytest.fixture(name="run")
def _run_fixture(fresh_db, monkeypatch, tmp_path):
    """Store both people's data, then run a block: one list of rows per result."""
    for slug, person in ((OWN, "third.person"), (FOLDED, "third.person"), (OTHER, "fourth.person")):
        obj, proj, parsed, _ = persist_fact_fixture(monkeypatch)
        obj.key = _key(slug)
        path = f"/home/{person}/notes"
        parsed.update(
            records=[{**parsed["records"][0], "uuid": slug}],
            tool_uses=[{**parsed["tool_uses"][0], "tool_use_id": slug, "is_error": slug == OWN,
                        "error_text": person, "dispatch_name": person,
                        "read_targets": [path], "write_targets": [path]}],
            teammate_name=person, start_cwd=path, instruction_lines=[1], instruction_until=[None],
            instruction_paths=[f"/srv/{person}/CLAUDE.md"], instruction_chars=[9])
        ingest._persist(obj, {**proj, "project_id": slug, "display_name": slug},  # pylint: disable=protected-access
                        parsed, parser_version.PARSER_VERSION)
    with db.viz_conn() as conn:
        conn.cursor().executemany(
            "INSERT INTO project_aliases (pattern, project_id) VALUES (%s, %s)",
            [(FOLDED, "shared"), ("-never-%", FOLDED), (OTHER, "shared")])
        for user_id in (SUBJECT_ID, OTHER_ID):
            web_metrics.store(conn, user_id, [("signin", "total", "", "", 1.0)])
        conn.commit()
    for user_id in (SUBJECT_ID, OTHER_ID):
        session.get_or_create_session_row(user_id, "fingerprint")
    markers: dict[str, tuple[str, str | None]] = {
        f"claude/sessions/{name}-hash/project.json": ("etag", f"/home/{name}.example/lane")
        for name in ("subject", "bystander")}
    lane_markers.save_markers(markers, set(markers))
    ingest._rebuild_derived_state()  # pylint: disable=protected-access

    def run(block: str, **values: str) -> list[list[str]]:
        command = re.sub(r"<([a-z][^<>]*)>", lambda m: {**VALUES, **values}[m[1]], block)
        done = subprocess.run(
            ["psql", "-qAX", "-v", "ON_ERROR_STOP=1", "-d", fresh_db, "-f", "-"], input=command,
            cwd=tmp_path, capture_output=True, text=True, encoding="utf-8", check=False)
        assert done.returncode == 0, f"{done.stderr}\n{command}"
        results = re.split(r"^\(\d+ rows?\)\n", done.stdout, flags=re.M)[:-1]
        return [result.splitlines()[1:] for result in results]
    return run


def _numbers(results: list[list[str]]) -> list[int]:
    return [int(n) for rows in results for row in rows for n in row.split("|")]


def test_every_sql_command_is_in_a_sql_block():
    outside = SQL_BLOCK.sub("", TEXT)
    assert not re.findall(
        r"(?:^|`)[ \t]*(?:\\copy|COPY|WITH|SELECT|INSERT|UPDATE|DELETE|TRUNCATE)\s.*", outside, re.M)


def test_lookups_return_the_subject_and_nobody_else(run, tmp_path):
    for block in LOOKUP:
        results = run(block)
        if block is EXPORT:
            results = [path.read_text(encoding="utf-8").splitlines()[1:] for path in tmp_path.glob("*.csv")]
        assert results
        for rows in results:
            assert rows, block
            assert all("subject" in row or "third.person" in row for row in rows), (rows, block)


def test_exported_rows_carry_the_values_stored_in_other_tables(run, tmp_path):
    run(EXPORT)
    record, call = (next(csv.DictReader((tmp_path / name).open(encoding="utf-8")))
                    for name in ("records.csv", "tool_uses.csv"))
    assert (record["file_key"], record["model"]) == (_key(FOLDED), "copy-model-雪")
    assert float(record["cost_usd"]) > 0
    assert (call["file_key"], call["tool_name"], call["error_kind"]) == (_key(FOLDED), "Read", "tool_error")


def test_erasure_removes_the_subject_and_nobody_else(run):
    prefixes = [f"claude/{slug}" for slug in (OWN, FOLDED)]
    for prefix in prefixes:
        *counts, leftover_sessions = _numbers(run(VERIFY, prefix=prefix))
        assert all(counts) and leftover_sessions == 0

    # Steps 1 and 2: the objects are gone from the bucket and an ingest runs.
    ingest._delete_orphans({_key(OTHER)})  # pylint: disable=protected-access
    ingest._delete_orphan_projects()  # pylint: disable=protected-access
    lane_markers.save_markers({}, {"claude/sessions/bystander-hash/project.json"})
    ingest._rebuild_derived_state()  # pylint: disable=protected-access
    assert _numbers(run(VERIFY))[-1] == 1

    for block in ERASE:
        assert not any(_numbers(run(block))), block
    for prefix in prefixes:
        assert not any(_numbers(run(VERIFY, prefix=prefix)))
    with db.viz_conn() as conn:
        left = conn.execute(
            "SELECT array(SELECT session_id FROM sessions), array(SELECT file_key FROM files), "
            "array(SELECT pattern FROM project_aliases), array(SELECT user_id FROM user_session), "
            "array(SELECT user_id FROM web_metrics)").fetchone()
    assert left == ([f"s{OTHER}"], [_key(OTHER)], [OTHER], [OTHER_ID], [OTHER_ID])
