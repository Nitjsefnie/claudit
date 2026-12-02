"""Smoke scratch databases are cleaned up after failed provisioning."""
from __future__ import annotations

import sys
from contextlib import closing

import psycopg
import pytest

from scripts.ci import smoke as ci_smoke
from tests import scratch_db


def _exists(name: str) -> bool:
    with closing(scratch_db.admin_connection()) as conn:
        return conn.execute("SELECT 1 FROM pg_database WHERE datname = %s",
                            (name,)).fetchone() is not None


def _failing_provision(monkeypatch):
    """Replace ci_smoke.provision with one that really creates one of this
    run's scratch databases and then fails, like a broken schema apply."""
    def provision():
        scratch_db.create_database("smoke")
        raise ci_smoke.SmokeFailure("schema apply exploded")

    monkeypatch.setattr(ci_smoke, "provision", provision)


def _argv(*extra: str):
    old = sys.argv
    sys.argv = ["smoke.py", *extra]
    return old


@pytest.mark.db
@pytest.mark.parametrize("extra, kept", [
    ((), False),
    (("--keep-databases",), True),
], ids=["cleanup", "keep-databases"])
def test_failed_run_database_cleanup(monkeypatch, capsys, extra, kept):
    _failing_provision(monkeypatch)
    name = scratch_db.db_name("smoke")
    old = _argv(*extra)
    try:
        assert ci_smoke.main() == 1
        assert _exists(name) is kept
    finally:
        sys.argv = old
        if kept:
            scratch_db.drop_database(name)
    capsys.readouterr()


@pytest.mark.db
def test_a_cleanup_failure_never_masks_the_exit_code(monkeypatch, capsys):
    _failing_provision(monkeypatch)

    def broken_drop():
        raise psycopg.OperationalError("server went away mid-cleanup")

    monkeypatch.setattr(scratch_db, "drop_run_databases", broken_drop)
    name = scratch_db.db_name("smoke")
    old = _argv()
    try:
        assert ci_smoke.main() == 1
    finally:
        sys.argv = old
    scratch_db.drop_database(name)      # the broken cleanup leaked it
    capsys.readouterr()
