"""`scripts/local_app.py` serves sample sessions to a user who can sign in, and leaves nothing behind."""
from __future__ import annotations

import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx2
import pytest

from tests.test_scratch_pg_script import _require_tools  # noqa: F401  # pylint: disable=unused-import

APP = Path(__file__).resolve().parents[1] / "scripts" / "local_app.py"
CHILD = "from tests import bounded_pricing; import runpy, sys; del sys.argv[0]; runpy.run_path(sys.argv[0], run_name='__main__')"


def _has_read_all(client: httpx2.Client) -> bool:
    try:
        return client.get("/health").json()["ingest_running"] is False
    except httpx2.TransportError:
        return False


@pytest.mark.db
@pytest.mark.skipif(os.name != "posix", reason="the private cluster's script needs POSIX")
def test_a_sample_instance_shows_its_sessions_and_removes_itself():
    with socket.create_server(("127.0.0.1", 0)) as probe:
        port = probe.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    # A short path: a socket's may have no more than 107 characters.
    with tempfile.TemporaryDirectory(dir="/tmp") as scratch, tempfile.TemporaryFile() as log:
        if os.geteuid() == 0:
            shutil.chown(scratch, "postgres")
        with subprocess.Popen([sys.executable, "-c", CHILD, str(APP), "--port", str(port), "--sessions", "10"],
                              cwd=APP.parents[1], env={**os.environ, "TMPDIR": scratch}, stdout=log, stderr=log) as app:
            try:
                with httpx2.Client(base_url=base, headers={"Origin": base}) as client:
                    stop = time.monotonic() + 90
                    while not _has_read_all(client):
                        assert app.poll() is None and time.monotonic() < stop, log.seek(0) or log.read().decode()
                        time.sleep(0.2)
                    assert client.post("/login", data={"user_id": "1", "password": "sample-pass"}).status_code == 303
                    answer = client.get("/api/dashboard", params={"range": "all"}).json()
                assert (answer["main_w_usage"], answer["subagent_files"]) == (10, 2)
                assert os.listdir(scratch)
            finally:
                app.send_signal(signal.SIGTERM)
                assert app.wait(timeout=60) == 0
        log.seek(0)
        assert b"Traceback" not in log.read()
        assert not os.listdir(scratch)
