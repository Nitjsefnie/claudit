"""PRIVACY.md's SQL commands, run through psql as an operator runs them."""
from __future__ import annotations

import csv
import os
import re
import subprocess
from pathlib import Path

import pytest

from backend import db, ingest, key_layout, lane_markers, parser_version, session, web_metrics
from tests import scratch_db
from tests.persist_fact_fixture import persist_fact_fixture

TEXT = (Path(__file__).resolve().parents[1] / "PRIVACY.md").read_text(encoding="utf-8")
SQL_BLOCK = re.compile(r"^```sql\n(.*?)^```$", re.M | re.S)
BLOCKS = SQL_BLOCK.findall(TEXT)
ERASE = [b for b in BLOCKS if "DELETE FROM" in b]
VERIFY, = [b for b in BLOCKS if "count(*)" in b and b not in ERASE]
LOOKUP = [b for b in BLOCKS if b not in (*ERASE, VERIFY)]
COMMAND = r"(?:\\copy|COPY|WITH|SELECT|INSERT|UPDATE|DELETE|TRUNCATE)\s.*"

# The subject has a project of their own and one an alias folds into "shared", where
# the other person's files are too. Windows slugs, so keys and project ids differ in case.
OWN, FOLDED = "C--Users-Subject-Example-app", "C--Users-Subject-Example-lib"
OTHER, OTHER_OWN = "-home-bystander-lib", "-home-bystander-app"
SUBJECT_ID, OTHER_ID = 10**17 + 1, 10**17 + 2
SUBJECT = re.compile(rf"subject|third\.person|{SUBJECT_ID}", re.I)


def _key(slug: str, session_of: str) -> str:
    return f"claude/{slug}/s{session_of}/s{session_of}.jsonl"


# One session id is in both people's projects.
FILES = {_key(OWN, OWN): "third.person", _key(FOLDED, FOLDED): "third.person",
         _key(OTHER, OTHER): "fourth.person", _key(OTHER_OWN, FOLDED): "fourth.person"}
OTHERS_FILES = [key for key in FILES if "bystander" in key]

# What an operator puts in each <placeholder> of the document.
VALUES = {
    "project-slug": FOLDED, "session-id": f"s{OWN}", "user-id": str(SUBJECT_ID),
    "prefix": f"claude/{FOLDED}", "file-key-prefix": f"claude/{FOLDED}",
    "the file_key of a hit": _key(FOLDED, FOLDED), "bucket": "claude", "hash": "subject-hash",
}


@pytest.fixture(name="fresh_db")
def _fresh_db_fixture(monkeypatch):
    yield from scratch_db.scratch_viz_database(monkeypatch, "privacy")


@pytest.fixture(name="run")
def _run_fixture(fresh_db, monkeypatch, tmp_path):
    """Store both people's data, then run a block: the lines of each result and CSV file."""
    for key, person in FILES.items():
        obj, proj, parsed, _ = persist_fact_fixture(monkeypatch)
        obj.key, path = key, f"/home/{person}/notes"
        project = key_layout.canonical_project_id(key.split("/")[1])
        parsed.update(
            records=[{**parsed["records"][0], "uuid": key}],
            tool_uses=[{**parsed["tool_uses"][0], "tool_use_id": key, "is_error": OWN in key,
                        "error_text": person, "dispatch_name": person,
                        "read_targets": [path], "write_targets": [path]}],
            teammate_name=person, start_cwd=path, instruction_lines=[1], instruction_until=[None],
            instruction_paths=[f"/srv/{person}/CLAUDE.md"], instruction_chars=[9])
        ingest._persist(obj, {**proj, "project_id": project, "display_name": project},  # pylint: disable=protected-access
                        parsed, parser_version.PARSER_VERSION)
    with db.viz_conn() as conn:
        conn.cursor().executemany(
            "INSERT INTO project_aliases (pattern, project_id) VALUES (%s, %s)",
            [(FOLDED.lower(), "shared"), ("-never-%", FOLDED.lower()), (OTHER, "shared")])
        conn.execute("INSERT INTO suppressed_models (pattern) VALUES ('never-%')")
        for user_id in (SUBJECT_ID, OTHER_ID):
            web_metrics.store(conn, user_id, [("signin", "total", "", "", 1.0)])
        conn.commit()
    for user_id in (SUBJECT_ID, OTHER_ID):
        session.get_or_create_session_row(user_id, "fingerprint")
    markers: dict[str, tuple[str, str | None]] = {
        f"claude/sessions/{name}-hash/project.json": ("etag", f"C:/Users/{name.title()}.Example/lane")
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
        exported = [tmp_path / name for name in re.findall(r"^\\copy.* TO '(.*?)'", block, re.M)]
        return [text.splitlines() for text in (*results, *(path.read_text(encoding="utf-8") for path in exported))]
    return run


def _numbers(results: list[list[str]]) -> list[int]:
    return [int(n) for _header, *rows in results for row in rows for n in row.split("|")]


def test_every_sql_command_is_in_a_sql_block():
    outside = SQL_BLOCK.sub("", TEXT)
    assert not re.findall(rf"^[ \t]*{COMMAND}|[`\"'](?i:{COMMAND})", outside, re.M)


@pytest.mark.skipif(os.name == "nt", reason="the command is for a POSIX shell")
def test_the_cache_command_empties_the_cache_and_nothing_else(tmp_path):
    command, = re.findall(r"^find .*CLAUDIT_R2_BLOB_CACHE.*$", TEXT, re.M)
    entry, *others = (tmp_path / name for name in ("cache/ab/entry", "cache/README", "other/ab/entry"))
    for path in (entry, *others):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    for value, left in ((None, True), ("", True), (" ", True), (str(tmp_path / "cache"), False)):
        env = {k: v for k, v in os.environ.items() if k != "CLAUDIT_R2_BLOB_CACHE"}
        done = subprocess.run(["bash", "-c", command], cwd=tmp_path / "other", check=False, capture_output=True,
                              env=env if value is None else {**env, "CLAUDIT_R2_BLOB_CACHE": value})
        assert (done.returncode != 0, entry.exists()) == (left, left), done.stderr
        assert all(path.exists() for path in others)


def test_lookups_return_the_subject_and_nobody_else(run):
    results = [result for block in LOOKUP for result in run(block)]
    assert len(results) == 16
    for header, *rows in results:
        assert rows, header
        assert all(SUBJECT.search(row) for row in rows), (header, rows)


def test_exported_rows_carry_the_values_stored_in_other_tables(run):
    _files, records, calls = run(next(b for b in LOOKUP if "records.csv" in b))
    record, call = next(csv.DictReader(records)), next(csv.DictReader(calls))
    assert (record["file_key"], record["model"]) == (_key(FOLDED, FOLDED), "copy-model-雪")
    assert float(record["cost_usd"]) > 0
    assert (call["file_key"], call["tool_name"], call["error_kind"]) == (
        _key(FOLDED, FOLDED), "Read", "tool_error")


def test_erasure_removes_the_subject_and_nobody_else(run):
    prefixes = [f"claude/{slug}" for slug in (OWN, FOLDED)]
    for prefix in prefixes:
        *counts, leftover_sessions = _numbers(run(VERIFY, prefix=prefix))
        assert all(counts) and leftover_sessions == 0

    # Steps 1 and 2: the objects are gone from the bucket and an ingest runs.
    ingest._delete_orphans(set(OTHERS_FILES))  # pylint: disable=protected-access
    ingest._delete_orphan_projects()  # pylint: disable=protected-access
    others_marker = "claude/sessions/bystander-hash/project.json"
    lane_markers.save_markers({}, {others_marker})
    ingest._rebuild_derived_state()  # pylint: disable=protected-access
    assert _numbers(run(VERIFY))[-1] == 1

    assert [n for block in ERASE for n in _numbers(run(block))] == [0, 0]
    for prefix in prefixes:
        assert _numbers(run(VERIFY, prefix=prefix)) == [0] * 7
    with db.viz_conn() as conn:
        left = [sorted(conn.execute(f"SELECT {column} FROM {table}").fetchall()) for column, table in (  # noqa: S608
            ("file_key", "files"), ("project_id, session_id", "sessions JOIN projects USING (proj_id)"),
            ("pattern", "project_aliases"), ("pattern", "suppressed_models"), ("marker_key", "lane_markers"),
            ("user_id", "user_session"), ("user_id", "web_metrics"))]
    assert left == [
        [(key,) for key in sorted(OTHERS_FILES)], [(OTHER_OWN, f"s{FOLDED}"), ("shared", f"s{OTHER}")],
        [(OTHER,)], [("never-%",)], [(others_marker,)], [(OTHER_ID,)], [(OTHER_ID,)]]
