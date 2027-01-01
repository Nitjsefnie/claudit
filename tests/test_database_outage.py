"""A database that is down or silent delays only the requests that need it."""
from __future__ import annotations

import asyncio
import json
import os
import socket
import threading
from contextlib import closing
from types import SimpleNamespace

import anyio.to_thread
import httpx2 as httpx
import psycopg
import pytest
from fastapi import FastAPI
from psycopg.pq import TransactionStatus
# The fixtures register on import; pylint only sees names nobody calls.
from test_ingest import (  # pylint: disable=unused-import
    _fresh_db_fixture, _mini_r2_env_fixture,
)

from backend import app as app_mod
from backend import db, ingest, ingest_progress, session
from backend import login as login_mod

_COOKIE = {"Cookie": f"session={session.make_session_token(7, 'secret', generation=0)}"}
_ORIGIN = {"Origin": "http://testserver"}


def _client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver")


@pytest.mark.parametrize("query,method,path", [
    ("load_session_row", "GET", "/api/me"),
    ("load_session_row", "GET", "/logout"),
    ("load_user_config", "POST", "/login"),
])
def test_waiting_session_query_leaves_other_requests_alone(
        monkeypatch, query, method, path):
    app = FastAPI()
    app.middleware("http")(session.auth_middleware)
    app.include_router(login_mod.router)
    login_mod.reset_login_rate_limits()
    waiting, release, done = (threading.Event() for _ in range(3))

    def silent_database(_user_id):
        waiting.set()
        release.wait(5)
        done.set()

    monkeypatch.setattr(session, query, silent_database)

    async def scenario() -> int:
        async with _client(app) as client:
            blocked = asyncio.create_task(client.request(
                method, path, headers={**_COOKIE, **_ORIGIN},
                data={"user_id": "7", "password": "x"} if method == "POST" else None))
            await asyncio.to_thread(waiting.wait, 5)
            answer = await client.get("/login")
            assert not done.is_set(), f"/login waited for {path}"
            release.set()
            await blocked
        return answer.status_code

    try:
        assert asyncio.run(scenario()) == 200
    finally:
        release.set()
        login_mod.reset_login_rate_limits()


def test_health_answers_while_every_route_thread_waits(monkeypatch):
    timeouts = []

    def refused(timeout=None):
        timeouts.append(timeout)
        raise psycopg.OperationalError("connection refused")

    monkeypatch.setattr(db, "viz_conn", refused)

    async def scenario() -> int:
        threads = anyio.to_thread.current_default_thread_limiter()
        threads.total_tokens = 1
        async with threads, _client(app_mod.app) as client:
            return (await asyncio.wait_for(client.get("/health"), 10)).status_code

    assert asyncio.run(scenario()) == 503
    assert timeouts[0] is not None and timeouts[0] < 5


def test_check_gives_up_on_a_server_that_never_answers(monkeypatch):
    monkeypatch.setattr(db, "CHECK_TIMEOUT_S", 0.05)
    ours, theirs = socket.socketpair()
    with ours, theirs:
        silent = SimpleNamespace(
            transaction_status=TransactionStatus.IDLE, socket=ours.fileno(), send_query=lambda _query: None,
            flush=lambda: 0, is_busy=lambda: True)
        with pytest.raises(psycopg.OperationalError, match="does not answer"):
            db.check_connection(SimpleNamespace(pgconn=silent))  # type: ignore[arg-type]


def test_check_tells_a_live_connection_from_a_terminated_one(fresh_db):
    with closing(psycopg.connect(os.environ["CLAUDIT_DATABASE_URL_VIZ"])) as conn:
        db.check_connection(conn)
        assert conn.execute("SELECT 1").fetchone() == (1,)
        conn.rollback()
        with db.viz_conn() as other:
            other.execute(
                "SELECT pg_terminate_backend(%s, 5000)", (conn.info.backend_pid,))
        with pytest.raises(psycopg.OperationalError):
            db.check_connection(conn)


def test_slow_config_read_keeps_what_a_login_stored_meanwhile(monkeypatch):
    def read_overtaken_by_a_login(user_id):
        session.remember_user_config(user_id, {"web_password_hash": "new"})
        return {"web_password_hash": "old"}

    monkeypatch.setattr(session, "load_user_config", read_overtaken_by_a_login)
    monkeypatch.setattr(session, "_USER_CONFIG_CACHE", {})
    for _ in range(2):
        assert session._cached_user_config(7) == {  # pylint: disable=protected-access
            "web_password_hash": "new"}


def test_run_that_cannot_close_its_row_is_shown_as_failed(
        fresh_db, mini_r2_env, monkeypatch, caplog):
    def gone(*_args):
        raise psycopg.OperationalError("connection refused")

    with monkeypatch.context() as patch:
        patch.setattr(ingest, "_close_run", gone)
        with pytest.raises(psycopg.OperationalError):
            ingest.run_ingest("manual")

    health = json.loads(bytes(ingest_progress.health().body))
    assert health["ingest_running"] is False
    assert health["last_ingest"]["finished_at"] is not None
    assert health["last_ingest"]["error"].startswith("OperationalError")

    assert ingest.run_ingest("manual")["error"] is None
    assert "graceful stop" not in caplog.text
    with db.viz_conn() as conn:
        row = conn.execute("SELECT finished_at, error, r2_listed FROM ingest_runs "
                           "ORDER BY id LIMIT 1").fetchone()
    assert row is not None and row[0] is not None and row[2] > 0
    assert row[1].startswith("OperationalError")
    assert not ingest_progress.UNCLOSED
