#!/usr/bin/env python3
"""The application over sample sessions, with a user who can sign in, to look at a changed page.

    python scripts/local_app.py                          # serves until Ctrl-C and says how to sign in
    node scripts/local_look.mjs / pictures               # in another shell: the Overview at desk and phone width

It needs the Python of CONTRIBUTING.md's setup and PostgreSQL's own programs. The databases, a
private cluster and the sessions live in a temporary directory, which goes when it ends.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import signal
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend import auth, db  # noqa: E402  # pylint: disable=wrong-import-position

PASSWORD = "sample-pass"
MODELS = ("claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-4-5")
PROJECTS = ("-srv-alpha", "-srv-beta-with-a-long-name", "-srv-gamma")


def _lines(rng: random.Random, name: str, at: datetime, model: str, requests: int, side: bool) -> Iterator[dict]:
    context = 9000
    for n in range(requests):
        line = {"isSidechain": side, "timestamp": at.isoformat()}
        if n % 4 == 0:
            yield {**line, "type": "user", "uuid": f"{name}-p{n}", "message": {"role": "user", "content": f"sample prompt {n}"}}
        at += timedelta(seconds=rng.uniform(3, 50))
        written, output, tool = rng.randint(300, 6000), rng.randint(50, 2500), rng.choice(("Bash", "Read", "Edit", "Grep"))
        arguments = {"command": "ls"} if tool == "Bash" else {"file_path": "/srv/a.py", "old_string": "a\nb", "new_string": "a\nc\nd"}
        yield {**line, "type": "assistant", "timestamp": at.isoformat(), "uuid": f"{name}-a{n}", "requestId": f"{name}-r{n}", "message": {
            "role": "assistant", "id": f"{name}-m{n}", "model": model, "stop_reason": "tool_use",
            "content": [{"type": "text", "text": "x" * output * 3}, {"type": "tool_use", "id": f"{name}-t{n}", "name": tool, "input": arguments}],
            "usage": {"input_tokens": rng.randint(1, 900), "output_tokens": output, "cache_read_input_tokens": context, "cache_creation_input_tokens": written,
                      "cache_creation": {"ephemeral_5m_input_tokens": written // 2, "ephemeral_1h_input_tokens": written - written // 2}}}}
        context += written
        at += timedelta(seconds=rng.uniform(.2, 6))
        failed = rng.random() < .06
        yield {**line, "type": "user", "timestamp": at.isoformat(), "uuid": f"{name}-o{n}", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": f"{name}-t{n}", "is_error": failed, "content": "Exit code 1\nno such file" if failed else "done"}]}}


def write_sessions(bucket: Path, count: int, now: datetime) -> None:
    """`count` sessions over the 30 days before `now`, more of them lately, every ninth with a subagent."""
    rng = random.Random(7)
    for n in range(count):
        name = f"sample-{n:04}"
        folder = bucket / PROJECTS[n % len(PROJECTS)] / name
        folder.mkdir(parents=True)
        requests = rng.randint(2, 14)
        start = now - timedelta(minutes=15 + 30 * 24 * 60 * (n / count) ** 1.5)
        files = {f"{name}.jsonl": _lines(rng, name, start, rng.choice(MODELS), requests, False)}
        if n % 9 == 0:
            files[f"agent-{n:04x}.jsonl"] = _lines(rng, f"{name}-agent", start, MODELS[-1], 4, True)
        for file, lines in files.items():
            (folder / file).write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8", newline="\n")


def _serve(scratch: Path, port: int, sessions: int) -> None:
    write_sessions(scratch / "mirror" / "claude", sessions, datetime.now(timezone.utc))
    cluster = scratch / "pg"
    script = ROOT / "scripts" / "scratch_pg.sh"
    subprocess.run([script, "start", cluster, str(port)], check=True, stdout=subprocess.DEVNULL)
    try:
        # The script runs the cluster as postgres when root starts it.
        user = cluster.owner()
        urls = {name: f"postgresql:///{name}?host={cluster}&port={port}&user={user}" for name in ("postgres", "claudit", "claudit_auth")}
        with psycopg.connect(urls["postgres"], autocommit=True) as conn:
            conn.execute("CREATE DATABASE claudit")
            conn.execute("CREATE DATABASE claudit_auth")
        config: dict = {}
        auth.set_web_password(config, PASSWORD)
        with psycopg.connect(urls["claudit_auth"]) as conn:
            conn.execute("CREATE TABLE users (user_id BIGINT PRIMARY KEY, config JSONB NOT NULL DEFAULT '{}'::jsonb)")
            conn.execute("INSERT INTO users VALUES (1, %s)", (json.dumps(config),))
        os.environ.update({
            "CLAUDIT_DATABASE_URL_VIZ": urls["claudit"], "CLAUDIT_DATABASE_URL_AUTH": urls["claudit_auth"], "CLAUDIT_R2_BUCKET": "claude",
            "CLAUDIT_R2_ENDPOINT": f"{(scratch / 'mirror').as_uri()}/", "CLAUDIT_ADMIN_TOKEN": "sample", "CLAUDIT_COOKIE_SECURE": "0"})
        print(f"http://127.0.0.1:{port}  user 1, password: PASSWORD in {__file__}", flush=True)
        uvicorn.run("backend.app:app", host="127.0.0.1", port=port)  # a stop returns
        # Python cannot end cleanly with an open pool.
        db.reset_viz_pool()
        db.reset_auth_pool()
    finally:
        subprocess.run([script, "stop", cluster], check=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=8741, help="of the server, and the name of the cluster's socket")
    parser.add_argument("--sessions", type=int, default=200)
    args = parser.parse_args()
    # A stop by kill ends like Ctrl-C, so that the cluster goes too.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    with tempfile.TemporaryDirectory(prefix="claudit-local-") as scratch:
        if os.geteuid() == 0:
            shutil.chown(scratch, "postgres")  # scratch_pg.sh runs root's cluster as postgres
        _serve(Path(scratch), args.port, args.sessions)


if __name__ == "__main__":
    main()
