"""A search by Claude Code's WebSearch tool, which a request outside the transcript runs."""
from __future__ import annotations

import json
import shutil

import pytest

from backend import parse, pricing
from tests.test_parser_js_mirror import _node_json


def _transcript(counts: list[object], own: object) -> str:
    usage = {"input_tokens": 2, "output_tokens": 50, "server_tool_use": {"web_search_requests": own}}
    calls = [{"type": "assistant", "uuid": f"a{n}", "requestId": "r1", "timestamp": "2026-12-30T12:00:00.000Z", "message": {
        "role": "assistant", "model": "claude-opus-5-6", "usage": usage,
        "content": [{"type": "tool_use", "id": f"t{n}", "name": "WebSearch", "input": {}}]}} for n in range(len(counts))]
    results = [{"type": "user", "uuid": f"u{n}", "toolUseResult": {"searchCount": count}, "message": {
        "role": "user", "content": [{"type": "tool_result", "tool_use_id": f"t{n}"}]}} for n, count in enumerate(counts)]
    return "".join(json.dumps(line) + "\n" for line in calls + results * 2)  # each result line copied


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
@pytest.mark.parametrize(("counts", "own", "total"), [
    ([2, 1], 0, 3), ([2], 4, 6), ([2], "x", 2), ([0], 0, 0), ([True], 0, 0), ([None], None, None)])
def test_the_searches_of_a_websearch_call_count_and_cost_their_fee(counts, own, total):
    (record,) = parse.parse_file("claude/p/s/s.jsonl", _transcript(counts, own).encode())["records"]
    rates = pricing.resolve(record["model"], record["ts"]).rates
    assert record["cost_usd"] == pytest.approx((2 * rates["fresh"] + 50 * rates["output"]) / 1e6 + (total or 0) * rates.get("web_search", 0.0), abs=2e-6)
    script = f"const s = window.parseTranscript({json.dumps(_transcript(counts, own))}); console.log(window.computeSessionStats(s.events, s.meta).webSearchRequests);"
    assert (record["web_search_requests"], _node_json(script)) == (total, total or 0)
