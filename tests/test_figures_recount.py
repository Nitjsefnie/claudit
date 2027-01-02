"""Every panel's figures against a second count made from the written lines, over ranges, projects and models.
A new panel adds its figures to one of the `_of_` functions."""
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

from backend import api, db, ingest, window
from tests import scratch_db

HOUR = timedelta(hours=1)
MAIN = "main session"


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


def _answer(request: Request, name: str) -> list[dict]:
    """A reply that calls one tool, and the tool's result."""
    at = request.at.isoformat()
    return [
        {"type": "assistant", "timestamp": at, "uuid": f"{name}-a", "requestId": f"req-{name}", "message": {
            "role": "assistant", "id": f"msg-{name}", "model": request.model,
            "content": [{"type": "tool_use", "id": f"tool-{name}", "name": "Bash", "input": {"command": "ls"}}],
            "usage": {"input_tokens": 10, "output_tokens": request.output, "cache_creation_input_tokens": 0, "cache_read_input_tokens": request.context - 10}}},
        {"type": "user", "timestamp": at, "uuid": f"{name}-r", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": f"tool-{name}", "is_error": request.failed, "content": "x"}]}}]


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
        lines = []
        for turn, (asked, *answers) in enumerate(times):
            lines.append({"type": "user", "timestamp": asked.isoformat(), "uuid": f"{stem}-{turn}", "message": {"role": "user", "content": "hi"}})
            self.prompts.append((asked, project, session))
            for at in answers:
                number = len(self.requests)
                self.requests.append(Request(at, project, session, role, model, 100 + number % 7, 1000 * (1 + number % 90), f"{stem}-{turn}", number % 5 == 0))
                lines += _answer(self.requests[-1], f"{stem}-{number}")
        if not any(len(turn) > 1 for turn in times):
            self.empty.append((times[0][0], project))
        path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8", newline="\n")
        touched = touched or times[-1][-1]
        os.utime(path, (touched.timestamp(), touched.timestamp()))


def _write_sessions(mirror: Mirror, now: datetime) -> None:
    """One deployment's variety: a session older than the range, one before its first full hour, subagents, names within names."""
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
    past = now - timedelta(days=2)  # in the hour in which the past week ends, after it does
    mirror.write("edge-2", "gamma", opus[1], [[past + (HOUR - (past - past.replace(minute=0, second=0))) * part for part in (0.5, 0.6)]])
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


@pytest.fixture(name="recounted", scope="module")
def _recounted(tmp_path_factory):
    patch = pytest.MonkeyPatch()
    name = scratch_db.create_database("recount")
    patch.setenv("CLAUDIT_DATABASE_URL_VIZ", f"postgresql:///{name}")
    patch.setenv("CLAUDIT_R2_ENDPOINT", tmp_path_factory.mktemp("recount").as_uri())
    db.reset_viz_pool()
    app = FastAPI()
    app.include_router(api.router)
    mirror, now = Mirror(), datetime.now(timezone.utc).replace(microsecond=0) - timedelta(seconds=5)
    # The ranges end when the lines do, also where the clock passes a full hour meanwhile.
    patch.setattr(window, "datetime", type("Clock", (datetime,), {"now": classmethod(lambda cls, tz=None: now)}))

    _write_sessions(mirror, now)
    ingest.run_ingest(trigger="manual")
    yield TestClient(app), mirror, now
    db.reset_viz_pool()
    scratch_db.drop_database(name)
    patch.undo()


def total(rows: list[dict], key: str) -> float:
    return sum(row[key] or 0 for row in rows)


class Asked(NamedTuple):
    """One question to the product, and the written lines that belong to it."""
    client: TestClient
    mirror: Mirror
    since: datetime
    until: datetime
    filters: dict

    def body(self, path: str, **more: str) -> dict:
        answer = self.client.get(f"/api/{path}", params={**self.filters, **more})
        assert answer.status_code == 200, (path, answer.text)
        return answer.json()

    def holds(self, at: datetime, project: str) -> bool:
        return self.since <= at < self.until and self.filters.get("project", project) == project

    def requests(self) -> list[Request]:
        return [row for row in self.mirror.requests if self.holds(row.at, row.project) and self.filters.get("model", row.model) == row.model]


def _of_requests(ask: Asked, board: dict, requests: list[Request], cost) -> dict[str, tuple]:
    """What a model can be chosen for."""
    heat, context, agents, errors = (ask.body(path) for path in ("activity-heatmap", "cost-by-context", "cost-by-agent", "tool-error-rate"))
    count = len(requests)
    return {
        "overview requests": (total(board["hourly"], "requests"), count),
        "overview output": (total(board["hourly"], "output_tokens"), sum(row.output for row in requests)),
        "heatmap requests": (total(heat["cells"], "requests"), count),
        "heatmap cost": (total(heat["cells"], "cost_usd"), cost),
        "cost by context, requests": (total(context["buckets"], "requests"), count),
        "cost by context, cost": (context["total_cost_usd"], cost),
        "cost by agent, cost": (agents["total_cost_usd"], cost),
        "cost by agent, requests": ({row["agent_type"]: row["requests"] for row in agents["agents"]}, dict(Counter(row.role for row in requests))),
        "cost by model": ({row["model"] for row in board["cost_by_model"]}, {row.model for row in requests}),
        "tool calls": (total(ask.body("tool-usage")["buckets"], "n"), count),
        "tool calls in the error panel": (total(errors["buckets"], "n_total"), count),
        "failed tool calls": (total(errors["buckets"], "n_error"), sum(row.failed for row in requests)),
    }


def _of_turns(ask: Asked, board: dict, requests: list[Request], cost) -> dict[str, tuple]:
    # A turn counts once, with its last request.
    last = {row.prompt: row for row in ask.mirror.requests}.values()
    ended = [row.context for row in last if ask.holds(row.at, row.project)]
    page, growth = ask.body("cache"), ask.body("context-growth/agg")["per_turn"]
    return {
        "cache requests": (page["session_total"]["turns"], len(requests)),
        # The page rounds each model's cost to four places.
        "cache cost": (page["session_total"]["cost_total"], pytest.approx(cost.expected, abs=5e-5 * (len(page["per_model"]) + 1))),
        "empty main sessions": (board["main_empty"], sum(ask.holds(*row) for row in ask.mirror.empty)),
        "turns": (board["total_turns"], len(ended)),
        "prompts": (board["total_prompts"], sum(ask.holds(at, project) for at, project, _ in ask.mirror.prompts)),
        "context growth, turns": (growth["n"], len(ended)),
        "context growth, largest": (growth["max"], max(ended, default=0)),
    }


def _of_sessions(ask: Asked, board: dict, requests: list[Request]) -> dict[str, tuple]:
    held = Counter(row.session for row in requests)
    began = {name: min(row.at for row in ask.mirror.requests if row.session == name).timestamp() for name in held}
    listed = {row["session_id"]: row for row in board["sessions"]}
    return {
        "session requests": ({name: row["requests"] for name, row in listed.items()}, {name: held.get(name) for name in listed}),
        "sessions": (board["total_sessions"], len(held)),
        "sessions that start elsewhere": ({name for name, row in listed.items() if abs(row.get("began_ts", row["start_ts"]) - began.get(name, 0)) > 130}, set()),
    }


def _of_projects(ask: Asked, requests: list[Request], cost) -> dict[str, tuple]:
    """The picker lists all projects, and the latest session may not be missing among 500."""
    picker, recent = ask.body("projects")["projects"], ask.body("dashboard", sort="recent")["sessions"]
    first = {row.session: row.at.timestamp() for row in sorted(requests, key=lambda row: row.at, reverse=True)}
    return {
        "latest session": (max(row["start_ts"] for row in recent), max(first.values())),
        "picker cost": (total(picker, "total_cost"), cost),
        "picker sessions": ({row["project_id"]: row["session_count"] for row in picker if row["total_cost"]},
                            dict(Counter(project for project, _ in {(row.project, row.session) for row in requests}))),
    }


@pytest.mark.parametrize("model", [None, "claude-opus-5"])
@pytest.mark.parametrize("project", [None, "gamma", "beta"])
@pytest.mark.parametrize("days, ends", [(1, 0), (7, 0), (30, 0), (1, 1), (9, 2)], ids=["24h", "7d", "30d", "a past day", "a past week"])
def test_panels_count_what_the_lines_say(recounted, days: int, ends: int, project: str | None, model: str | None):
    now = recounted[2]
    since, until = now - timedelta(days=days + ends), now - timedelta(days=ends)
    filters = {"range": f"{since.isoformat()}..{until.isoformat()}" if ends else f"{days}d", "project": project, "model": model}
    if days > 1:  # the rollups hold whole hours
        since, until = since.replace(minute=0, second=0), (until + timedelta(minutes=59, seconds=59)).replace(minute=0, second=0) if ends else until
    ask = Asked(recounted[0], recounted[1], since, until, {key: value for key, value in filters.items() if value})
    board, requests = ask.body("dashboard"), ask.requests()
    cost = pytest.approx(total(board["hourly"], "cost_usd"), abs=1e-4)
    said = _of_requests(ask, board, requests, cost)
    if model is None:
        said |= _of_turns(ask, board, requests, cost) | _of_sessions(ask, board, requests)
        if project is None:
            said |= _of_projects(ask, requests, cost)
    wrong = {name: f"says {says}, the lines {lines}" for name, (says, lines) in said.items() if says != lines}
    assert not wrong, "\n".join(f"{name}: {text}" for name, text in wrong.items())
