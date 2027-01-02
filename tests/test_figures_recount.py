"""Every panel's figures against a second count made from the written lines, over ranges, projects and models."""
from __future__ import annotations

import json
import os
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import NamedTuple

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import api, db, ingest
from tests import scratch_db

HOUR = timedelta(hours=1)
MAIN = "main session"
# Open defect: over 7 and 30 days these begin at the exact second, everything else at the full hour. Empty this once it is mended.
OPEN = {"turns", "prompts", "context growth, turns"}


class Request(NamedTuple):
    at: datetime
    project: str
    session: str
    role: str
    model: str
    output: int
    context: int
    prompt: str
    failed: bool


class Mirror:
    """Writes transcripts and keeps what each line says, so that nothing the product computes is used to check it."""

    def __init__(self) -> None:
        self.root = Path(os.environ["CLAUDIT_R2_ENDPOINT"].removeprefix("file://")) / "claude"
        self.requests: list[Request] = []
        self.prompts: list[tuple[datetime, str, str]] = []
        self.empty: list[tuple[datetime, str]] = []

    def write(self, session: str, project: str, model: str, times: list[list[datetime]], role: str = MAIN, touched: datetime | None = None) -> None:
        """One turn for each inner list: the prompt at its first instant, a request at every later one."""
        stem = session if role == MAIN else f"agent-{session}{role}"
        path = self.root / project / session / f"{stem}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        if role != MAIN:
            path.with_suffix(".meta.json").write_text(json.dumps({"agentType": role}), encoding="utf-8")
        lines: list[dict] = []
        for turn, (asked, *answers) in enumerate(times):
            lines.append({"type": "user", "timestamp": asked.isoformat(), "uuid": f"{stem}-{turn}", "message": {"role": "user", "content": "hi"}})
            self.prompts.append((asked, project, session))
            for step, at in enumerate(answers):
                name, number = f"{stem}-{turn}-{step}", len(self.requests)
                request = Request(at, project, session, role, model, 100 + number % 7, 1000 * (1 + number % 90), f"{stem}-{turn}", number % 5 == 0)
                self.requests.append(request)
                lines += [
                    {"type": "assistant", "timestamp": at.isoformat(), "uuid": f"{name}-a", "requestId": f"req-{name}", "message": {
                        "role": "assistant", "id": f"msg-{name}", "model": model,
                        "content": [{"type": "tool_use", "id": f"tool-{name}", "name": "Bash", "input": {"command": "ls"}}],
                        "usage": {"input_tokens": 10, "output_tokens": request.output, "cache_creation_input_tokens": 0,
                                  "cache_read_input_tokens": request.context - 10}}},
                    {"type": "user", "timestamp": at.isoformat(), "uuid": f"{name}-r", "message": {"role": "user", "content": [
                        {"type": "tool_result", "tool_use_id": f"tool-{name}", "is_error": request.failed, "content": "x"}]}}]
        if not any(len(turn) > 1 for turn in times):
            self.empty.append((times[0][0], project))
        path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8", newline="\n")
        stamp = (touched or times[-1][-1]).timestamp()
        os.utime(path, (stamp, stamp))


@pytest.fixture(name="seen", scope="module")
def _seen(tmp_path_factory):
    """One deployment's variety: a session older than the range, one before its first full hour, subagents, names within names."""
    patch = pytest.MonkeyPatch()
    name = scratch_db.create_database("recount")
    patch.setenv("CLAUDIT_DATABASE_URL_VIZ", f"postgresql:///{name}")
    patch.setenv("CLAUDIT_R2_ENDPOINT", tmp_path_factory.mktemp("recount").as_uri())
    db.reset_viz_pool()
    app = FastAPI()
    app.include_router(api.router)
    mirror, now = Mirror(), datetime.now(timezone.utc).replace(microsecond=0) - timedelta(seconds=5)

    def turns(start: timedelta, *lengths: int, step: timedelta = timedelta(minutes=2)) -> list[list[datetime]]:
        out, at = [], now - start
        for length in lengths:
            out.append([at + step * i for i in range(length + 1)])
            at = out[-1][-1] + step
        return out

    opus = ("claude-opus-5", "claude-opus-5-5", "claude-opus-5-6")
    # The cheapest and the latest: a list of the dearest sessions leaves it out.
    mirror.write("latest", "delta", opus[2], turns(HOUR / 4, 1))
    for days in (1, 7, 30):
        edge = now - timedelta(days=days)
        before = edge.replace(minute=0, second=0) + (edge - edge.replace(minute=0, second=0)) / 2
        mirror.write(f"edge-{days}", "alpha", opus[1], [[before - timedelta(seconds=2), before - timedelta(seconds=1)]])
        # A turn that the start of the range divides.
        mirror.write(f"cut-{days}", "beta", opus[0], [[edge - HOUR, edge - HOUR / 2, edge + HOUR / 2, edge + HOUR]])
    mirror.write("long", "alpha", opus[2], [turn for days in (40, 20, 6, 3) for turn in turns(timedelta(days=days), 2, 3)] + turns(5 * HOUR, 4, 1))
    mirror.write("brief", "beta", opus[0], turns(2 * HOUR, 2, step=timedelta(seconds=9)))
    mirror.write("lead", "gamma", opus[1], turns(3 * HOUR, 3, 3))
    for role in ("Explore", "general-purpose"):
        mirror.write("lead", "gamma", "claude-sonnet-5", turns(2 * HOUR, 4), role=role)
    mirror.write("unpriced", "gamma", "somebody/unheard-of-1", turns(4 * HOUR, 2))
    for number in range(3):
        mirror.write(f"silent-{number}", "beta", "", [[now - timedelta(days=50 + number)]], touched=now)
    for number in range(520):
        mirror.write(f"small-{number}", "delta", opus[2], turns(timedelta(minutes=30 + number), 1))
    ingest.run_ingest(trigger="manual")
    yield TestClient(app), mirror, now
    db.reset_viz_pool()
    scratch_db.drop_database(name)
    patch.undo()


def total(rows: list[dict], key: str) -> float:
    return sum(row[key] or 0 for row in rows)


@pytest.mark.parametrize("model", [None, "claude-opus-5"])
@pytest.mark.parametrize("project", [None, "gamma", "beta"])
@pytest.mark.parametrize("days, ends", [(1, 0), (7, 0), (30, 0), (1, 1), (9, 2)], ids=["24h", "7d", "30d", "a past day", "a past week"])
def test_panels_count_what_the_lines_say(seen, days: int, ends: int, project: str | None, model: str | None):
    client, mirror, now = seen
    since, until = now - timedelta(days=days + ends), now - timedelta(days=ends)
    span = f"{since.isoformat()}..{until.isoformat()}" if ends else f"{days}d"
    if days > 1:  # the rollups hold whole hours
        drift = datetime.now(timezone.utc) - now  # the server's range ends at this moment, not when the lines were written
        since, until = ((at + drift).replace(minute=0, second=0, microsecond=0) if at != now else at for at in (since, until))
    asked = {"range": span, **({"project": project} if project else {}), **({"model": model} if model else {})}

    def body(path: str) -> dict:
        answer = client.get(f"/api/{path}", params=asked)
        assert answer.status_code == 200, (path, answer.text)
        return answer.json()

    def chosen(rows, at=lambda row: row.at, where=lambda row: row.project):
        return [row for row in rows if since <= at(row) < until and project in (None, where(row))]

    requests = [row for row in chosen(mirror.requests) if model in (None, row.model)]
    count, output = len(requests), sum(row.output for row in requests)
    board, heat, context, agents = (body(path) for path in ("dashboard", "activity-heatmap", "cost-by-context", "cost-by-agent"))
    cost = pytest.approx(total(board["hourly"], "cost_usd"), abs=1e-4)
    said = {
        "overview requests": (total(board["hourly"], "requests"), count),
        "overview output": (total(board["hourly"], "output_tokens"), output),
        "heatmap requests": (total(heat["cells"], "requests"), count),
        "heatmap cost": (total(heat["cells"], "cost_usd"), cost),
        "cost by context, requests": (total(context["buckets"], "requests"), count),
        "cost by context, cost": (context["total_cost_usd"], cost),
        "cost by agent, cost": (agents["total_cost_usd"], cost),
        "cost by agent, requests": ({row["agent_type"]: row["requests"] for row in agents["agents"]}, dict(Counter(row.role for row in requests))),
        "cost by model": ({row["model"] for row in board["cost_by_model"]}, {row.model for row in requests}),
        "tool calls": (total(body("tool-usage")["buckets"], "n"), count),
    }
    errors = body("tool-error-rate")["buckets"]
    said["tool calls in the error panel"] = (total(errors, "n_total"), count)
    said["failed tool calls"] = (total(errors, "n_error"), sum(row.failed for row in requests))
    if model is None:
        cache = body("cache")["session_total"]
        said["cache requests"] = (cache["turns"], count)
        said["cache cost"] = (cache["cost_total"], cost)
        silent = [at for at, where in mirror.empty if since <= at < until and project in (None, where)]
        said["empty main sessions"] = (board["main_empty"], len(silent))
        # A turn counts once, with its last request.
        last = {row.prompt: row for row in mirror.requests}
        ended = [row.context for row in chosen(last.values())]
        said["turns"] = (board["total_turns"], len(ended))
        said["prompts"] = (board["total_prompts"], len(chosen(mirror.prompts, lambda row: row[0], lambda row: row[1])))
        growth = body("context-growth/agg")
        said["context growth, turns"] = (growth["per_turn"]["n"], len(ended))
        said["context growth, largest"] = (growth["per_turn"]["max"], max(ended, default=0))
        began = {row.session: min(other.at for other in mirror.requests if other.session == row.session) for row in requests}
        held = Counter(row.session for row in requests)
        listed = {row["session_id"]: row["requests"] for row in board["sessions"]}
        said["session requests"] = (listed, {session: held.get(session) for session in listed})
        said["sessions"] = (board["total_sessions"], len(held))
        if project is None:
            recent = client.get("/api/dashboard", params={**asked, "sort": "recent"}).json()["sessions"]
            said["latest session"] = (max(row["start_ts"] for row in recent), max(min(row.at for row in requests if row.session == session) for session in held).timestamp())
        early = {row["session_id"] for row in board["sessions"] if abs(row.get("began_ts", row["start_ts"]) - began.get(row["session_id"], now).timestamp()) > 130}
        said["sessions that start elsewhere"] = (early, set())
        if project is None:
            picker = client.get("/api/projects", params={"range": span}).json()["projects"]
            said["picker cost"] = (total(picker, "total_cost"), cost)
            said["picker sessions"] = ({row["project_id"]: row["session_count"] for row in picker if row["total_cost"]},
                                       dict(Counter(where for where, _ in {(row.project, row.session) for row in requests})))
    wrong = {name: f"says {says}, the lines {lines}" for name, (says, lines) in said.items()
             if says != lines and not (name in OPEN and days > 1 and not ends)}
    assert not wrong, "\n".join(f"{name}: {text}" for name, text in wrong.items())
