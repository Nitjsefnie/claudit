"""Watch the statements sent through db.viz_conn and read their plans."""
from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from backend import db


def walk(node: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield node
    for child in node.get("Plans", []):
        yield from walk(child)


def explain(conn: Any, statement: str, params: Any,
            options: str = "ANALYZE, FORMAT JSON") -> dict[str, Any]:
    """The statement's plan, its writes rolled back."""
    with conn.transaction(force_rollback=True):
        return conn.execute(f"EXPLAIN ({options}) {statement}", params).fetchone()[0][0]


class _WatchedConnection:
    def __init__(self, conn: Any, watch: Callable[[Any, str, Any], None]) -> None:
        self._conn = conn
        self._watch = watch

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)

    def execute(self, sql: Any, params: Any = None) -> Any:
        self._watch(self._conn, str(sql), params)
        return self._conn.execute(sql, params)


def watch_statements(monkeypatch: pytest.MonkeyPatch,
                     watch: Callable[[Any, str, Any], None]) -> None:
    """Call `watch(conn, statement, params)` before each statement runs."""
    original = db.viz_conn

    @contextmanager
    def watched() -> Iterator[Any]:
        with original() as conn:
            yield _WatchedConnection(conn, watch)

    monkeypatch.setattr(db, "viz_conn", watched)
