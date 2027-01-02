"""Codex requests that no token_count reports, and the web actions that are no search."""
from __future__ import annotations

from pathlib import Path

import pytest

from backend import parse

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "codex" / "rollout_cut_request.jsonl"


def _records(blob: bytes) -> list[dict]:
    return parse.parse_file("codex/p/t-9/wire.jsonl", blob)["records"]


def test_a_request_cut_before_its_token_count_is_booked_once():
    """At its own line, model and tier, whether the next total includes it or leaves it out."""
    assert [(r["uuid"], r["line_num"], r["model"], r["provider"], r["output_tokens"], r["web_search_requests"])
            for r in _records(FIXTURE.read_bytes())] == [
        ("t-9:91100", 5, "gpt-5.6-sol", None, 100, None), ("t-9:r2", 6, "gpt-5.6-sol", None, 200, 1),
        ("t-9:182850", 15, "gpt-5.6-luna", "priority", 50, None), ("t-9:r4", 16, "gpt-5.6-luna", "priority", 70, None),
        ("t-9:367300", 20, "gpt-5.6-luna", "priority", 80, None), ("t-9:r6", 21, "gpt-5.6-luna", "priority", 90, None),
        ("t-9:r7", 25, "gpt-5.6-luna", "priority", 60, None)]


@pytest.mark.parametrize("action, searches", [
    (b'{"type":"search"}', 1), (b"null", 1), (b'{"type":"open_page"}', None), (b'{"type":"other"}', None)])
def test_only_a_search_action_counts_as_a_search(action: bytes, searches: int | None):
    """OpenAI names a call cost for the action `search` alone; an event without an action stays one."""
    blob = FIXTURE.read_bytes().replace(b'{"type":"search"}', action)
    assert _records(blob)[1]["web_search_requests"] == searches
