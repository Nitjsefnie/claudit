"""PRIVACY.md's SQL commands, run through psql as an operator runs them."""
from __future__ import annotations

import csv
import lzma
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from backend import db, ingest, key_layout, lane_markers, parser_version, session, web_metrics
from backend.flag_registry import COLLECTION_SPECS
from tests import scratch_db
from tests.persist_fact_fixture import persist_fact_fixture
from tests.test_storage_widths import DIM_ID_COLUMNS

TEXT = (Path(__file__).resolve().parents[1] / "PRIVACY.md").read_text(encoding="utf-8")
SQL_BLOCK = re.compile(r"^```sql\n(.*?)^```$", re.M | re.S)
BLOCKS = SQL_BLOCK.findall(TEXT)
RENAME = [b for b in BLOCKS if "'<alias-target>'" in b]
ERASE = [b for b in BLOCKS if "DELETE FROM" in b and b not in RENAME]
VERIFY, = [b for b in BLOCKS if "count(*)" in b and b not in ERASE]
LOOKUP = [b for b in BLOCKS if b not in (*ERASE, *RENAME, VERIFY)]
COMMAND = r"(?:\\copy|COPY|WITH|SELECT|INSERT|UPDATE|DELETE|TRUNCATE)\s.*"

# The subject has a project of their own and one an alias folds into "shared", where
# the other person's files are too. FOLDED is a Windows slug, so its keys and project id differ in case.
OWN, FOLDED = "-home-Subject-Example-Third-Person-app", "C--Users-Subject-Example-Third-Person-lib"
OTHER, OTHER_OWN = "-home-bystander-lib", "-home-bystander-app"
CASED = FOLDED.upper()  # another person's alias, which differs from the subject's only in case
SUBJECT_ID, OTHER_ID = 10**17 + 1, 10**17 + 2
ERROR_FIELDS = ("error_text", "error", "api_error", "api_error_status", "api_error_type")  # one row names the person in each
SUBJECT = re.compile(rf"subject|third\.person|{SUBJECT_ID}", re.I)


# The path each lane marker names. OWN names third.person in its project id only, this lane in its display name only.
LANES = {"subject-hash": "C:/Users/Subject.Example/Third.Person", "bystander-hash": "C:/Users/Bystander.Example/lane"}
_key = "claude/{0}/{1}/{1}.jsonl".format  # of a project slug and a session id

# Session id s2 is in both people's projects.
FILES = {_key(OWN, "s1"): "third.person", _key(FOLDED, "s2"): "third.person",
         "claude/sessions/subject-hash/s4/wire.jsonl": "third.person",
         _key(OTHER, "s3"): "fourth.person", _key(OTHER_OWN, "s2"): "fourth.person",
         "claude/sessions/bystander-hash/s5/wire.jsonl": "fourth.person"}
OTHERS_FILES = [key for key in FILES if "bystander" in key]

# What an operator puts in each <placeholder> of the document.
VALUES = {
    "project-slug": FOLDED.lower(), "session-id": "s1", "user-id": str(SUBJECT_ID),
    "prefix": f"claude/{FOLDED}", "file-key-prefix": f"claude/{FOLDED}", "bucket": "claude", "hash": "subject-hash",
    "the file_key of a hit": _key(FOLDED, "s2"), "the project_id of a hit": OWN, "alias-target": "shared", "neutral-id": "neutral",
    "model": "third.person model",
}


@pytest.fixture(name="fresh_db")
def _fresh_db_fixture(monkeypatch):
    yield from scratch_db.scratch_viz_database(monkeypatch, "privacy")


def _store(monkeypatch, key: str, person: str) -> None:
    obj, proj, parsed, _ = persist_fact_fixture(monkeypatch)
    obj.key, path = key, f"/home/{person}/notes"
    project = key_layout.canonical_project_id(key.split("/")[-3])
    # Each person's own project has labels only they use; "shared" has common ones.
    own = "-app/" in key
    labels = {label: f"{person} {label}" for label in ("tool_name", "agent_type", "agent_model", "model")}
    parsed.update(
        records=[{**parsed["records"][0], "uuid": key, **({"model": labels["model"]} if own else {})}] if key != OTHERS_FILES[1] else [],
        tool_uses=[{**parsed["tool_uses"][0], "tool_use_id": key, "is_error": own,
                    "error_text": person, "dispatch_name": person,
                    "read_targets": [path], "write_targets": [path], **(labels if own else {})},
                   {**parsed["tool_uses"][2], "tool_use_id": f"{key} plain"}],  # its labels are NULL
        api_errors=[{"line_num": 31 + n, "uuid": key, "ts": obj.last_modified, "is_system": False, "kind": "unknown",
                     **dict.fromkeys(ERROR_FIELDS), field: person} for n, field in enumerate(ERROR_FIELDS)],
        agent_type=f"{person} role" if own else "explorer", teammate_name=person,
        start_cwd=path, instruction_lines=[1], instruction_until=[None],
        instruction_paths=[f"/srv/{person}/CLAUDE.md"], instruction_chars=[9])
    ingest._persist(obj, {**proj, "project_id": project, "display_name": LANES.get(project, project)},  # pylint: disable=protected-access
                    parsed, parser_version.PARSER_VERSION)


@pytest.fixture(name="run")
def _run_fixture(fresh_db, monkeypatch, tmp_path):
    """Store both people's data, then run a block: the lines of each result and CSV file."""
    for key, person in FILES.items():
        _store(monkeypatch, key, person)
    with db.viz_conn() as conn:
        conn.cursor().executemany(
            "INSERT INTO project_aliases (pattern, project_id, note) VALUES (%s, %s, %s)",
            [(FOLDED.lower().replace("d-p", "d%p"), "shared", None), ("-never-%", FOLDED.lower(), None), (CASED, "shared", None),
             (OTHER, "shared", "seen by Subject.Example, Third.Person"), ("-rare-%", CASED, None), ("-spare-%", "spare", "seen by Fourth.Person")])
        conn.execute("INSERT INTO suppressed_models (pattern) VALUES ('never-%')")
        for user_id in (SUBJECT_ID, OTHER_ID):
            web_metrics.store(conn, user_id, [("signin", "total", "", "", 1.0)])
            session.get_or_create_session_row(user_id, "fingerprint")
        conn.execute("INSERT INTO limit_reading SELECT unnest(%s::text[]), 1, now(), now(), 1", (["Subject.Example", "bystander"],))
        conn.commit()
    markers: dict[str, tuple[str, str | None]] = {
        f"claude/sessions/{lane}/project.json": ("etag", path) for lane, path in LANES.items()}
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


def test_every_name_the_document_uses_is_in_the_schema(fresh_db):
    with db.viz_conn() as conn:
        columns = set(conn.execute("SELECT table_name, column_name FROM information_schema.columns "
                                   "WHERE table_schema = 'public'").fetchall())
    named = re.findall(r"`(\w+)\.(\w+)`", SQL_BLOCK.sub("", TEXT))
    assert set(named) - columns == {("meta", "json"), ("project", "json")}

    inventory = TEXT.split("\n## Inventory: ")[1].split("\n## ")[0]
    stores = " ".join(re.findall(r"^\| (.*?) \|", inventory, re.M))
    assert set(re.findall(r"`(\w+)`", stores)) - {"users", "CLAUDIT_R2_BLOB_CACHE"} == {t for t, _ in columns}

    switches = {env: (set(re.findall(r"`(\w+(?:\.\w+)?)`", fields)), set(re.findall(r"`(\w+)`", rollups)))
                for env, fields, rollups in re.findall(r"^\| `(CLAUDIT_COLLECT_\w+)` \| (.*?) \| (.*?) \|$", TEXT, re.M)}
    assert switches == {spec.env: (
        {field if field == "api_errors" else f"{table}.{field}" if (table, field) in columns else f"{table}.{field}_id" for table, fields in (
            ("records", spec.record_fields), ("tool_uses", spec.tool_fields), ("files", spec.file_fields)) for field in fields},
        set(spec.rollup_tables)) for spec in COLLECTION_SPECS}


def test_every_sql_command_is_in_a_sql_block():
    outside = SQL_BLOCK.sub("", TEXT)
    assert not re.findall(rf"^[ \t]*{COMMAND}|[`\"'](?i:{COMMAND})", outside, re.M)


def test_a_label_delete_spares_the_ids_of_every_column_that_holds_one():
    for delete, label in re.findall(r"^(DELETE FROM dim_(\w+).*?;)$", "".join(ERASE), re.M | re.S):
        assert set(re.findall(rf"SELECT {label}_id FROM (\w+)", delete)) == {t for t, c in DIM_ID_COLUMNS if c == f"{label}_id"}


@pytest.mark.skipif(os.name == "nt", reason="the command is for a POSIX shell")
def test_the_cache_command_empties_the_cache_and_nothing_else(tmp_path):
    command, = re.findall(r"^find .*CLAUDIT_R2_BLOB_CACHE.*$", TEXT, re.M)
    entry, *others = (tmp_path / name for name in ("cache/ab/entry", "cache/README", "other/ab/entry"))
    for path in (entry, *others):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    (tmp_path / "link").symlink_to(tmp_path / "cache")
    for value, left in ((None, True), ("", True), (" ", True), (str(tmp_path / "cache"), False),
                        (str(tmp_path / "link"), False)):
        entry.touch()
        env = {k: v for k, v in os.environ.items() if k != "CLAUDIT_R2_BLOB_CACHE"}
        done = subprocess.run(["bash", "-c", command], cwd=tmp_path / "other", check=False, capture_output=True,
                              env=env if value is None else {**env, "CLAUDIT_R2_BLOB_CACHE": value})
        assert (done.returncode != 0, entry.exists()) == (left, left), done.stderr
        assert all(path.exists() for path in others)


@pytest.mark.skipif(os.name == "nt" or not shutil.which("xz"), reason="needs a POSIX shell and xz")
def test_the_bucket_search_reads_every_transcript_and_sidecar(tmp_path):
    search, = re.findall(r"^(find \./mirror .*?)^```$", TEXT, re.M | re.S)
    keys = [key + xz for key in ("p/s/s.jsonl", "p/s/subagents/agent-a.meta.json", "sessions/h/s/wire.jsonl",
                                 "sessions/h/s/subagents/a/meta.json") for xz in ("", ".xz")] + ["sessions/h/project.json"]
    for key in keys:
        assert key_layout.classify(key) or key_layout.sidecar_stem(key) or key_layout.project_marker(key)
        (tmp_path / "mirror" / key).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "mirror" / key).write_bytes(lzma.compress(b"third.person") if key.endswith(".xz") else b"third.person")
    found = subprocess.run(["bash", "-c", search], cwd=tmp_path, check=False, capture_output=True, text=True)
    assert sorted(found.stdout.split()) == sorted(f"./mirror/{key}" for key in keys), found.stderr


def test_lookups_return_the_subject_and_nobody_else(run):
    results = [result for block in LOOKUP for result in run(block, **{"project-slug": FOLDED})]
    assert len(results) == 25, "a lookup or export was added or dropped: if that is meant, set the new number"
    for header, *rows in results:
        assert rows, header
        assert all(SUBJECT.search(row) for row in rows), (header, rows)
    found = {header: [len(rows) for name, *rows in results if name == header] for header, *_ in results}
    assert (found["project_id|display_name"], found["pattern|project_id|note"]) == ([2], [5, 5]), "each OR arm finds rows the other misses"
    assert [n for header, n in found.items() if header.startswith("file_key|line_num|error|")] == [[3 * len(ERROR_FIELDS)]], "a searched column is lost"


def test_an_alias_target_is_renamed_for_good(run):
    move, clean = RENAME
    for block in (move * 2, clean):  # a repeated rename is harmless
        run(block)
        ingest._rebuild_derived_state()  # pylint: disable=protected-access
        with db.viz_conn() as conn:
            ids = sorted(project_id for project_id, in conn.execute("SELECT project_id FROM projects"))
            aliases = dict(conn.execute("SELECT project_id, count(*) FROM project_aliases GROUP BY 1").fetchall())
        assert ids == ["", OWN, OTHER_OWN, "bystander-hash", "neutral", "subject-hash"]
        assert aliases == {"neutral": 3 + (block != clean), FOLDED.lower(): 1, CASED: 1, "spare": 1}


def test_exported_rows_carry_the_values_stored_in_other_tables(run):
    _files, records, calls, errors = run(next(b for b in LOOKUP if "records.csv" in b))
    error = next(csv.DictReader(errors))
    assert (error["file_key"], error["api_error_kind"], error["error_text"]) == (_key(FOLDED, "s2"), "unknown", "third.person")
    record, call = next(csv.DictReader(records)), next(c for c in csv.DictReader(calls) if c["error_kind"])
    assert (record["file_key"], record["model"]) == (_key(FOLDED, "s2"), "copy-model-雪")
    assert float(record["cost_usd"]) > 0
    assert (call["file_key"], call["tool_name"], call["error_kind"]) == (_key(FOLDED, "s2"), "Read", "tool_error")


def test_erasure_removes_the_subject_and_nobody_else(run):
    prefixes = [f"claude/{slug}" for slug in (OWN, FOLDED)]
    for prefix in prefixes:
        counts = _numbers(run(VERIFY, prefix=prefix))
        assert all(counts[:6]) and counts[6:] == [0] * 4

    # Steps 1 and 2: the objects are gone from the bucket and an ingest runs.
    ingest._delete_orphans(set(OTHERS_FILES))  # pylint: disable=protected-access
    labels = [block for block in ERASE if "DELETE FROM dim_" in block]
    for block in labels:  # the rollups still hold the subject's labels, so the VERIFY below counts them all
        run(block)
    ingest._delete_orphan_projects()  # pylint: disable=protected-access
    others_marker = "claude/sessions/bystander-hash/project.json"
    lane_markers.save_markers({}, {others_marker})
    ingest._rebuild_derived_state()  # pylint: disable=protected-access
    assert _numbers(run(VERIFY))[6:] == [1, 2, 1, 1]

    assert [n for block in ERASE for n in _numbers(run(block))] == [0, 0, 0]
    run(labels[1], model="fourth.person model")
    for prefix in prefixes:
        # The two left are the other person's aliases, for the operator to judge.
        assert _numbers(run(VERIFY, prefix=prefix)) == [0] * 5 + [2] + [0] * 4
    with db.viz_conn() as conn:
        left = [sorted(conn.execute(db.sql_text(f"SELECT {column} FROM {table}")).fetchall()) for column, table in (
            ("file_key", "files"), ("project_id, session_id", "sessions JOIN projects USING (proj_id)"),
            ("pattern", "project_aliases"), ("pattern", "suppressed_models"), ("marker_key", "lane_markers"),
            ("user_id", "user_session"), ("user_id", "web_metrics"), ("account", "limit_reading"), ("value", "dim_agent_type"),
            ("value", "dim_agent_model"), ("value", "dim_tool_name"), ("value", "dim_model"), (f"concat({', '.join(ERROR_FIELDS)})", "api_errors"))]
    assert left == [
        [(key,) for key in sorted(OTHERS_FILES)], [(OTHER_OWN, "s2"), ("bystander-hash", "s5"), ("shared", "s3")],
        [(OTHER,), ("-rare-%",), ("-spare-%",), (CASED,)], [("never-%",)], [(others_marker,)], [(OTHER_ID,)], [(OTHER_ID,)], [("bystander",)],
        [("",), ("explorer",), ("fourth.person agent_type",), ("fourth.person role",)],
        [("",), ("copy-agent-猫",), ("fourth.person agent_model",)], [("Read",), ("fourth.person tool_name",)],
        [("",), ("copy-model-雪",), ("fourth.person model",)],
        [("fourth.person",)] * 3 * len(ERROR_FIELDS)]
