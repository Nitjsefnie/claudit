from __future__ import annotations

import importlib.util
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from backend import api_export, ingest
from tests.page_sessions import add_session
from tests.test_api import _app_with_fresh_data_fixture  # noqa: F401  pylint: disable=unused-import

_REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_plot_db_module(monkeypatch, request):
    path = _REPO_ROOT / "scripts/plots/ccusage_plot_db.py"
    helper_names = ("ccusage_plot_render", "ccusage_plot_timeline")
    present_before = set(sys.modules).intersection(helper_names)
    for name in helper_names:
        if name not in present_before:
            request.addfinalizer(
                lambda name=name: sys.modules.pop(name, None))
        monkeypatch.delitem(sys.modules, name, raising=False)
    monkeypatch.syspath_prepend(str(path.parent))
    spec = importlib.util.spec_from_file_location("ccusage_plot_db", path)
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_build_export_argv_all_and_no_project():
    argv = api_export.build_export_argv("all", None, "/tmp/out.png")
    assert "--all" in argv
    assert "-p" not in argv
    assert "--period=" not in argv
    assert "--project" not in argv
    assert "--db-url" not in argv


def test_build_export_argv_dash_slug_survives_plot_parser(monkeypatch, request):
    """Dash-leading project slugs stay values through the real plot parser."""
    mod = _load_plot_db_module(monkeypatch, request)
    for slug in ("-root-claudit", "--double-dash-project"):
        argv = api_export.build_export_argv("7d", slug, "/tmp/out.png")
        args = mod._build_parser().parse_args(  # pylint: disable=protected-access
            argv[2:])
        assert args.project == slug


@pytest.fixture(name="counts")
def _counts_fixture(app_with_fresh_data, monkeypatch, request):
    """How many requests the page and the picture count between two instants."""
    plot, seen = _load_plot_db_module(monkeypatch, request), []
    load = plot.load_events

    def note(*args, **kwargs):
        seen.append(len(load(*args, **kwargs)))
        raise SystemExit(0)
    monkeypatch.setattr(plot, "load_events", note)

    def counts(start: datetime, until: datetime, project: str | None = None) -> tuple[int, int]:
        span = f"{start:%Y-%m-%dT%H:%M:%SZ}..{until:%Y-%m-%dT%H:%M:%SZ}"
        monkeypatch.setattr(sys, "argv", api_export.build_export_argv(span, project, "unused.png")[1:])
        with pytest.raises(SystemExit):
            plot.main()
        page = app_with_fresh_data.get("/api/dashboard", params={"range": span, **({"project": project} if project else {})}).json()
        return sum(row["requests"] for row in page["hourly"]), seen[-1]
    return counts


def test_the_picture_begins_and_ends_with_the_page(counts):
    hour = datetime(2026, 12, 10, 10, tzinfo=timezone.utc)
    add_session("sess-edge", hour + timedelta(minutes=10), answers=(0, 1))
    add_session("sess-last", hour + timedelta(days=7), answers=(0,))
    ingest.run_ingest(trigger="manual")
    assert counts(hour + timedelta(minutes=20), hour + timedelta(days=7)) == (2, 2)


def test_the_picture_counts_a_repeated_request_where_the_page_does(counts):
    """A fork agent's file repeats the answer that launched it; a fork in another project, its original's request."""
    session, other = "20000000-0000-4000-8000-000000000001", "10000000-0000-4000-8000-000000000002"

    def line(number: int, request: str, **more) -> dict:
        return {"type": "assistant", "sessionId": session, "uuid": f"00000000-0000-4000-8000-00000000001{number}", "requestId": request,
                "timestamp": f"2026-12-12T01:00:0{number}.000Z", **more,
                "message": {"id": f"msg_{request}", "role": "assistant", "model": "claude-opus-5-6", "stop_reason": "end_turn",
                            "content": [{"type": "text", "text": "example"}], "usage": {"input_tokens": 10, "output_tokens": 100}}}
    root = Path(os.environ["CLAUDIT_R2_ENDPOINT"].removeprefix("file://")) / "claude"
    agent = {"agentId": "a1", "isSidechain": True}
    for path, lines in ((f"launch-p/{session}/{session}.jsonl", [line(1, "r1")]),
                        (f"launch-p/{session}/subagents/agent-a1.jsonl", [line(2, "r1", **agent), line(3, "r2", **agent)]),
                        (f"fork-q/{other}/{other}.jsonl", [line(1, "r1", forkedFrom={"sessionId": session, "messageUuid": "example"}), line(4, "r3")])):
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text("".join(json.dumps(row) + "\n" for row in lines), encoding="utf-8", newline="\n")
    ingest.run_ingest(trigger="manual")
    start = datetime(2026, 12, 12, 1, tzinfo=timezone.utc)
    assert [counts(start, start + timedelta(hours=1), project) for project in ("launch-p", "fork-q")] == [(2, 2), (1, 1)]
