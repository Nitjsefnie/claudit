"""Postgres connection pools: viz_pool on claudit's own database, auth_pool on the external
users database, read-only, for the password hashes. They never join.
"""
from __future__ import annotations

import hashlib
import logging
import selectors
import threading
import time
from contextlib import closing, contextmanager
from typing import LiteralString, cast

import psycopg
from psycopg.pq import ExecStatus, TransactionStatus
from psycopg_pool import ConnectionPool

from backend import pool_reset_debug
# pylint: disable=unused-import
from backend.env_config import load_dotenv, require_env
from backend.schema_files import (  # noqa: F401
    SCHEMA_PATH, SCHEMA_PATHS, read_schema,
)
from backend.schema_indexes import startup_schema

log = logging.getLogger("claudit.db")

_VIZ: ConnectionPool | None = None
_AUTH: ConnectionPool | None = None
_POOL_LOCK = threading.Lock()

# Checked-out connections, whose statements teardown cancels. All traffic passes viz_conn.
_VIZ_ACTIVE: set = set()
_VIZ_ACTIVE_LOCK = threading.Lock()


def track_viz_conn(conn) -> None:
    with _VIZ_ACTIVE_LOCK:
        _VIZ_ACTIVE.add(conn)


def untrack_viz_conn(conn) -> None:
    with _VIZ_ACTIVE_LOCK:
        _VIZ_ACTIVE.discard(conn)


def sql_text(query: str) -> LiteralString:
    """Mark an assembled query as executable.

    Only for SQL built from our own fragments and integer bucket widths; user input
    reaches SQL as %s parameters alone.
    """
    return cast(LiteralString, query)


def _probe_first_connection(dsn: str, env_var: str, label: str) -> None:
    """Connect once before a pool opens, so that a rejected DSN names its cause.

    The pool connects in background workers: a wrong password or a missing database would
    reach the first client as a bare PoolTimeout without the reason. Here the server's error
    aborts the boot, chained to the variable to check (SV-SCHEMA-FAIL-FAST).
    """
    try:
        with closing(psycopg.connect(dsn, connect_timeout=CONNECT_TIMEOUT_S)):
            pass
    except Exception as exc:
        log.error(
            "the %s pool could not make its first connection: %s — "
            "check %s (host, port, database name, credentials)",
            label, exc, env_var)
        raise RuntimeError(
            f"the {label} pool could not make its first connection: {exc}"
            f" — check {env_var} (host, port, database name, credentials)"
        ) from exc


CONNECT_TIMEOUT_S = 5
CHECK_TIMEOUT_S = 3.0


def check_connection(conn: psycopg.Connection) -> None:
    """Raise unless the server answers an empty query within CHECK_TIMEOUT_S.

    ConnectionPool.check_connection waits without end for a server that accepts the query
    and never answers, whatever the pool's own timeout.
    """
    pgconn = conn.pgconn
    if pgconn.transaction_status != TransactionStatus.IDLE:
        raise psycopg.OperationalError("the connection is not idle")
    deadline = time.monotonic() + CHECK_TIMEOUT_S
    pgconn.send_query(b"")
    with selectors.DefaultSelector() as ready:
        ready.register(pgconn.socket, selectors.EVENT_READ)
        while pgconn.flush() or pgconn.is_busy():
            if not ready.select(max(0.0, deadline - time.monotonic())):
                raise psycopg.OperationalError("the server does not answer")
            pgconn.consume_input()
    while (result := pgconn.get_result()) is not None:
        if result.status != ExecStatus.EMPTY_QUERY:
            raise psycopg.OperationalError("the connection is not usable")


def viz_pool() -> ConnectionPool:
    global _VIZ
    with _POOL_LOCK:
        if _VIZ is None:
            dsn = require_env("CLAUDIT_DATABASE_URL_VIZ")
            _probe_first_connection(dsn, "CLAUDIT_DATABASE_URL_VIZ", "viz")
            _VIZ = ConnectionPool(
                dsn,
                # A dashboard sends its queries at once, each on a thread of FastAPI's pool.
                min_size=2, max_size=20, timeout=10,
                kwargs={"autocommit": False, "connect_timeout": CONNECT_TIMEOUT_S},
                # The implicit default is deprecated in psycopg_pool.
                open=True,
                **pool_reset_debug.pool_options(check_connection),
            )
        return _VIZ


def reset_viz_pool() -> None:
    """For tests: the next viz_pool() reads CLAUDIT_DATABASE_URL_VIZ again."""
    global _VIZ
    with _POOL_LOCK:
        if _VIZ is not None:
            try:
                _VIZ.close()
            except Exception:
                pass
        _VIZ = None


def viz_pool_statistics() -> dict:
    """Gauges for /health; {} without a pool, which must not fail it. requests_waiting is the queue."""
    try:
        stats = viz_pool().get_stats()
    except Exception:  # noqa: BLE001 - a readout must not fail the readout
        return {}
    return {k: stats[k] for k in
            ("pool_available", "pool_max", "pool_size", "requests_waiting")}


def auth_pool() -> ConnectionPool:
    global _AUTH
    with _POOL_LOCK:
        if _AUTH is None:
            dsn = require_env("CLAUDIT_DATABASE_URL_AUTH")
            _probe_first_connection(dsn, "CLAUDIT_DATABASE_URL_AUTH", "auth")
            _AUTH = ConnectionPool(
                dsn,
                min_size=1, max_size=4, timeout=10,
                kwargs={"autocommit": True, "connect_timeout": CONNECT_TIMEOUT_S,
                        # Enforced by the server, and sent with each connect, so reconnects have
                        # it too: a write raises ReadOnlySqlTransaction.
                        "options": "-c default_transaction_read_only=on"},
                check=check_connection,
                open=True,
            )
        return _AUTH


def reset_auth_pool() -> None:
    """For tests: the next auth_pool() reads CLAUDIT_DATABASE_URL_AUTH again."""
    global _AUTH
    with _POOL_LOCK:
        if _AUTH is not None:
            try:
                _AUTH.close()
            except Exception:
                pass
        _AUTH = None


@contextmanager
def viz_conn(timeout: float | None = None):
    with viz_pool().connection(timeout) as conn:
        track_viz_conn(conn)
        try:
            yield conn
        finally:
            untrack_viz_conn(conn)


def cancel_viz_queries() -> None:
    """Cancel every statement in flight on a checked-out viz connection.

    For teardown, after the abort request: no bounded step fires inside one long statement,
    such as a rollup rebuild. The driver raises QueryCanceled, which the run books as the
    abort. Best effort: a connection already gone must not break teardown.
    """
    with _VIZ_ACTIVE_LOCK:
        active = list(_VIZ_ACTIVE)
    for conn in active:
        try:
            conn.cancel()
        except Exception:  # noqa: BLE001
            log.warning("cancel_viz_queries: cancelling a connection failed",
                        exc_info=True)


@contextmanager
def auth_conn():
    with auth_pool().connection() as conn:
        yield conn


# Any fixed number. IF NOT EXISTS does not keep two processes that start together from
# deadlocking on the same index.
_SCHEMA_LOCK_KEY = 0x5356_4D49

# For each single lock of a migration. Without it a long transaction on `records` (a
# pg_dump, an analysis in psql) blocks the boot, and every reader queued behind it. In
# code, never in the environment, like each version constant here.
_SCHEMA_LOCK_TIMEOUT = "5s"


def _stamp_version(c) -> str | None:
    """None, which forces the DDL, without the stamp table or its row."""
    row = c.execute(
        "SELECT to_regclass('public.schema_stamp')").fetchone()
    if row is None or row[0] is None:
        return None
    have = c.execute("SELECT version FROM schema_stamp").fetchone()
    return have[0] if have is not None else None


def apply_schema() -> None:
    """Bring schema and index policy to the script's state in one transaction.

    schema_stamp holds the SHA256 of the whole effective script. An equal stamp skips the
    DDL and its lock; otherwise it is read again under the advisory lock, then applied and
    stamped at once. lock_timeout bounds the lock waits, not an index build, which can block
    boot and writers. Failed DDL rolls back before the unlock, so a retry converges.

    An older binary keeps working on a newer schema: columns are only added or widened, and
    it never parses again what a newer parser wrote. It may create removed indexes again;
    its other stamp makes the next newer boot drop them. The stamp proves that the script
    ran, not the catalog's state since: clear it after damage from outside.
    """
    ddl = startup_schema(read_schema())
    stamp = hashlib.sha256(ddl.encode("utf-8")).hexdigest()
    with viz_conn() as c:
        if _stamp_version(c) == stamp:
            # No DDL and no exclusive lock.
            c.commit()
            return
        # Local to the transaction; covers the advisory lock and every DDL lock.
        c.execute("SELECT set_config('lock_timeout', %s, true)",
                  (_SCHEMA_LOCK_TIMEOUT,))
        locked = False
        committed = False
        try:
            c.execute("SELECT pg_advisory_lock(%s)", (_SCHEMA_LOCK_KEY,))
            locked = True
            if _stamp_version(c) == stamp:
                # Another boot was first; READ COMMITTED shows its commit.
                return
            c.execute(sql_text(ddl))
            c.execute(
                "INSERT INTO schema_stamp (singleton, version) "
                "VALUES (TRUE, %s) ON CONFLICT (singleton) DO UPDATE "
                "SET version = EXCLUDED.version, applied_at = now()",
                (stamp,))
            c.commit()
            committed = True
        except psycopg.errors.LockNotAvailable as exc:
            log.error(
                "schema migration gave up on the %s lock timeout; a "
                "long-running transaction is blocking startup DDL. The "
                "transaction aborted whole — nothing applied, the "
                "advisory lock is released, and systemd restarts the "
                "boot: %s", _SCHEMA_LOCK_TIMEOUT, exc)
            raise RuntimeError(
                "schema migration could not take its locks within "
                f"{_SCHEMA_LOCK_TIMEOUT} (a long-running transaction "
                "holds a conflicting lock — end it, or apply "
                "backend/schema.sql out of band); nothing was applied"
            ) from exc
        finally:
            try:
                # An aborted transaction would refuse the unlock.
                if not committed:
                    c.rollback()
                if locked:
                    c.execute("SELECT pg_advisory_unlock(%s)",
                              (_SCHEMA_LOCK_KEY,))
                    c.commit()
            except Exception as exc:  # noqa: BLE001
                # Must not hide the DDL's own error. The lock cannot stay behind: it dies with
                # its session, and a failed migration ends this process.
                log.warning(
                    "schema advisory-lock unlock failed; the migration's "
                    "own error, if any, is preserved: %s", exc)


# The columns the app reads. The rest the login needs (`web_password_hash`, ...) are keys
# INSIDE config, never columns: do not add them here.
AUTH_COLUMNS: dict[str, tuple[tuple[str, ...], str]] = {
    "user_id": (
        ("smallint", "integer", "bigint"),
        "an integer type (smallint, integer or bigint)",
    ),
    "config": (("jsonb",), "JSONB"),
}


def schema_check() -> None:
    """Raise RuntimeError at startup when a database lacks what the app reads: `files` in
    claudit, AUTH_COLUMNS with a usable type in the auth database's `users`.

    A column that information_schema does not show has three causes, told apart before one
    is named: no `users` table (wrong or empty database), no SELECT on it (which hides its
    columns there), or the column is missing.
    """
    with viz_conn() as c:
        row = c.execute(
            "SELECT to_regclass('public.files')"
        ).fetchone()
        if row is None or row[0] is None:
            raise RuntimeError(
                "claudit.files missing — run backend/schema.sql"
            )
    with auth_conn() as c:
        found = dict(c.execute(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_schema='public' AND table_name='users' "
            "AND column_name = ANY(%s)",
            (list(AUTH_COLUMNS),),
        ).fetchall())
        missing = [name for name in AUTH_COLUMNS if name not in found]
        if missing:
            exists = c.execute(
                "SELECT to_regclass('public.users')"
            ).fetchone()
            if exists is None or exists[0] is None:
                raise RuntimeError(
                    "auth DB: no 'users' table visible — is "
                    "CLAUDIT_DATABASE_URL_AUTH pointing at the right database?"
                )
            priv_row = c.execute(
                "SELECT has_table_privilege(current_user, 'public.users', "
                "'SELECT'), current_user"
            ).fetchone()
            granted = bool(priv_row and priv_row[0])
            role = str(priv_row[1]) if priv_row else ""
            if not granted:
                raise RuntimeError(
                    f"auth DB: role '{role}' lacks SELECT on 'users' — "
                    f"grant SELECT ON users TO {role} (a table without "
                    "SELECT is invisible in information_schema.columns, "
                    "which is why this looked like a missing column)"
                )
            if len(missing) == 1:
                raise RuntimeError(
                    f"auth DB users table has no '{missing[0]}' column"
                )
            quoted = " and ".join(f"'{name}'" for name in missing)
            raise RuntimeError(
                f"auth DB users table has no {quoted} columns"
            )
        for name, (types, expected) in AUTH_COLUMNS.items():
            if found[name] not in types:
                raise RuntimeError(
                    f"auth DB users.{name} must be {expected}, "
                    f"got {found[name]!r}"
                )
