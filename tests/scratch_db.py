"""The one place a test database is named, created or dropped.

The name `claudit_test_run_<epoch>_<pid>_<hex>[_<label>]` is this process's own, so two
suites can share a server. Import it as `tests.scratch_db` only: a second path would
draw another tag. No `backend` import at load: conftest imports this before it sets
CLAUDIT_DATABASE_URL_VIZ, which backend.app would read first.
"""
from __future__ import annotations

import itertools
import os
import re
import secrets
import subprocess
import time
from collections.abc import Collection
from contextlib import closing
from pathlib import Path

import psycopg
from psycopg import sql

NAME_ROOT = "claudit_test"
RUN_PREFIX = f"{NAME_ROOT}_run_"
# A leftover younger than this may belong to a run still in progress.
STALE_AFTER_S = 6 * 3600

# Equal to backend.schema_files.SCHEMA_PATHS, element for element: a missing table looks like a
# bug of the product.
SCHEMA = (
    Path(__file__).resolve().parents[1] / "backend" / "schema.sql",
    Path(__file__).resolve().parents[1] / "backend" / "schema_web_metrics.sql",
    Path(__file__).resolve().parents[1] / "backend" / "schema_request_fee.sql",
    Path(__file__).resolve().parents[1] / "backend" / "schema_replay.sql",
    Path(__file__).resolve().parents[1] / "backend" / "schema_web_search.sql",
    Path(__file__).resolve().parents[1] / "backend" / "schema_cache_write.sql",
    Path(__file__).resolve().parents[1] / "backend" / "schema_collection.sql",
    Path(__file__).resolve().parents[1] / "backend" / "schema_widths.sql",
    Path(__file__).resolve().parents[1] / "backend" / "schema_dims.sql",
    Path(__file__).resolve().parents[1] / "backend" / "schema_types.sql",
    Path(__file__).resolve().parents[1] / "backend"
    / "schema_records_price.sql",
    Path(__file__).resolve().parents[1] / "backend" / "schema_timelines.sql",
    Path(__file__).resolve().parents[1] / "backend"
    / "schema_response_sizes.sql",
    Path(__file__).resolve().parents[1] / "backend" / "schema_rollup_pair.sql",
    Path(__file__).resolve().parents[1] / "backend" / "schema_meter_components.sql",
    Path(__file__).resolve().parents[1] / "backend" / "schema_api_errors.sql",
    Path(__file__).resolve().parents[1] / "backend" / "schema_scale.sql",
    Path(__file__).resolve().parents[1] / "backend" / "schema_limits.sql",
)

# Without the migration's files, the last of SCHEMA_PATHS: the start for a test that migrates
# a database of the old shape.
OLD_SCHEMA = tuple(
    p for p in SCHEMA
    if p.name not in ("schema_widths.sql", "schema_dims.sql",
                      "schema_types.sql", "schema_records_price.sql",
                      "schema_timelines.sql", "schema_response_sizes.sql",
                      "schema_rollup_pair.sql", "schema_meter_components.sql", "schema_api_errors.sql", "schema_scale.sql", "schema_limits.sql"))

_RUN_NAME = re.compile(
    rf"^(?P<base>{RUN_PREFIX}(?P<epoch>\d+)_(?P<pid>\d+)_[0-9a-f]{{8}})"
    r"(?:_[a-z0-9_]+)?$")
_LABEL = re.compile(r"^[a-z0-9_]+$")


def draw_run_tag() -> str:
    return f"{int(time.time())}_{os.getpid()}_{secrets.token_hex(4)}"


RUN_TAG = draw_run_tag()
# See hold_run_lease.
_lease: list[psycopg.Connection] = []


def db_name(label: str = "") -> str:
    """This run's database name for `label` (this run's base name if empty)."""
    if label and not _LABEL.match(label):
        raise ValueError(f"label must match {_LABEL.pattern}: {label!r}")
    name = f"{RUN_PREFIX}{RUN_TAG}" + (f"_{label}" if label else "")
    if len(name.encode()) > 63:
        raise ValueError(f"database name over Postgres's 63 bytes: {name}")
    return name


def is_run_database(name: str) -> bool:
    return _RUN_NAME.match(name) is not None


def admin_connection(**kwargs) -> psycopg.Connection:
    """To `postgres`, or to `template1` as createdb falls back."""
    try:
        return psycopg.connect("postgresql:///postgres", autocommit=True,
                               connect_timeout=5, **kwargs)
    except psycopg.OperationalError:
        return psycopg.connect("postgresql:///template1", autocommit=True,
                               connect_timeout=5, **kwargs)


def table_columns(conn, table: str) -> set[str]:
    return {row[0] for row in conn.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = %s", (table,)
    ).fetchall()}


def seq_used(conn, sequence: str) -> int:
    """Values the sequence has handed out; a fresh one has spent none."""
    last, called = conn.execute(
        f"SELECT last_value, is_called FROM {sequence}"  # noqa: S608
    ).fetchone()
    return last - 1 + (1 if called else 0)


def seed_projects_with_file(conn, project_ids, file_key, session_id, ts,
                            alias=None) -> None:
    """Two projects and one file tying source to target for alias-fold and rekey tests."""
    for pid in project_ids:
        conn.execute(
            "INSERT INTO projects (project_id, display_name, "
            "first_seen_at, last_seen_at) VALUES (%s, %s, %s, %s)",
            (pid, pid, ts, ts))
    conn.execute(
        "INSERT INTO files (file_key, project_id, session_id, is_main, "
        "r2_etag, r2_size_bytes, r2_last_modified, parsed_at, "
        "parser_version) VALUES (%s, %s, %s, TRUE, 'e', 1, %s, %s, '0')",
        (file_key, project_ids[0], session_id, ts, ts))
    if alias is not None:
        conn.execute(
            "INSERT INTO project_aliases (pattern, project_id) "
            "VALUES (%s, %s)", (alias, project_ids[1]))


def hold_run_lease() -> None:
    """Hold one connection named after this run until the process exits.

    The sweep skips a run with a live lease, the only sign that crosses hosts and PID
    namespaces and lasts between tests. It has a small database of its own: an open
    connection to a template makes Postgres refuse every CREATE DATABASE.
    """
    if _lease and not _lease[0].closed:
        return
    create_empty_database(db_name("lease"))
    conn = psycopg.connect(dbname=db_name("lease"), application_name=db_name(),
                           autocommit=True, connect_timeout=5)
    try:
        # pylint misreads psycopg.connect's return type once kwargs pass through.
        conn.execute("SET idle_session_timeout = 0")  # pylint: disable=no-member
    except psycopg.errors.UndefinedObject:
        pass  # before Postgres 14 there is no such timeout to disable
    _lease[:] = [conn]


def _drop(conn: psycopg.Connection, name: str, force: bool) -> None:
    stmt = sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(name))
    conn.execute(stmt + sql.SQL(" WITH (FORCE)") if force else stmt)


def create_empty_database(name: str) -> None:
    """From template0, which nobody can be connected to (hold_run_lease)."""
    with closing(admin_connection()) as conn:
        _drop(conn, name, force=True)
        conn.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(
            sql.Identifier(name)))


def create_database(label: str, schema=SCHEMA) -> str:
    """This run's database for `label`. `schema` is a path, several, or None; all go to psql at
    once, so that none is half applied.
    """
    hold_run_lease()
    name = db_name(label)
    create_empty_database(name)
    if schema is not None:
        files = [schema] if isinstance(schema, Path) else list(schema)
        if not files:
            raise ValueError("schema must name at least one file, or be None")
        ddl = None
        if tuple(files) == SCHEMA:
            from tests.schema_policy import fixture_ddl  # pylint: disable=import-outside-toplevel

            ddl = fixture_ddl(files)
        file_args = ["-f", "-"] if ddl is not None else list(
            itertools.chain.from_iterable(("-f", str(f)) for f in files))
        proc = subprocess.run(
            ["psql", "-q", "-X", "-v", "ON_ERROR_STOP=1", "-d", name,
             *file_args], input=ddl, capture_output=True, text=True, encoding="utf-8", check=False)
        if proc.returncode:
            raise RuntimeError(f"applying schema to {name} failed:\n{proc.stderr}")
    return name


def drop_database(name: str) -> None:
    with closing(admin_connection()) as conn:
        _drop(conn, name, force=True)


def scratch_viz_database(monkeypatch, label: str):
    """Fixture body: a fresh database as CLAUDIT_DATABASE_URL_VIZ for the test."""
    from backend import db  # pylint: disable=import-outside-toplevel
    name = create_database(label)
    monkeypatch.setenv("CLAUDIT_DATABASE_URL_VIZ", f"postgresql:///{name}")
    db.reset_viz_pool()
    try:
        yield name
    finally:
        db.reset_viz_pool()
        drop_database(name)


def drop_run_databases() -> list[str]:
    """For the end of the session: fixtures may not have reached their own teardown."""
    with closing(admin_connection()) as conn:
        # First, since WITH (FORCE) on the lease's database would end our own
        # backend.
        if _lease and not _lease[0].closed:
            _lease[0].close()
        rows = conn.execute(
            "SELECT datname FROM pg_database WHERE starts_with(datname, %s)",
            (db_name(),)).fetchall()
        names = [n for (n,) in rows if is_run_database(n)]
        for name in names:
            _drop(conn, name, force=True)
    return names


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def sweep_stale_databases(max_age_s: int = STALE_AFTER_S,
                          names: Collection[str] | None = None) -> list[str]:
    """Drop leftovers of killed runs, optionally only among `names`.

    A candidate is run-named, owned by a role this one can act as, older
    than `max_age_s`, its run holds no lease, its PID is gone here, and
    nobody is connected to it."""
    cutoff = time.time() - max_age_s
    dropped = []
    with closing(admin_connection()) as conn:
        rows = conn.execute(
            "SELECT datname FROM pg_database WHERE starts_with(datname, %s)"
            " AND pg_has_role(datdba, 'USAGE')", (RUN_PREFIX,)).fetchall()
        leased = {a for (a,) in conn.execute(
            "SELECT application_name FROM pg_stat_activity")}
        for (name,) in rows:
            m = _RUN_NAME.match(name)
            if m is None or (names is not None and name not in names):
                continue
            if (int(m["epoch"]) > cutoff or m["base"] in leased
                    or pid_alive(int(m["pid"]))):
                continue
            try:
                # Unforced: Postgres refuses while anyone is connected.
                _drop(conn, name, force=False)
            except (psycopg.errors.ObjectInUse,
                    psycopg.errors.InsufficientPrivilege):
                continue
            dropped.append(name)
    return dropped
