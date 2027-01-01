"""A request a second model took over after the first one declined it."""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timezone

import pytest

from backend import parse, pricing
from tests.test_parser_js_lanes import FIX_PARSER

_FIRST, _SECOND = "claude-fable-5", "claude-opus-4-8"


def _call(kind: str, model: str, read: int, output: int) -> dict:
    return {"type": kind, "model": model, "input_tokens": 2, "output_tokens": output,
            "cache_read_input_tokens": read, "cache_creation_input_tokens": 0}


def test_each_attempt_of_a_fallback_counts_and_costs_as_its_own_model():
    """usage.iterations[] holds each attempt, billed at the prices of the model that ran it."""
    declined, answered = _call("message", _FIRST, 127_000, 26), _call("fallback_message", _SECOND, 116_000, 397)
    blob = json.dumps({
        "type": "assistant", "uuid": "u1", "requestId": "r1", "sessionId": "s", "timestamp": "2026-07-02T17:24:58.787Z",
        "message": {"id": "m1", "role": "assistant", "model": _SECOND, "content": [
            {"type": "fallback", "from": {"model": _FIRST}, "to": {"model": _SECOND}}],
            "usage": {**{k: v for k, v in answered.items() if k not in ("type", "model")},
                      "iterations": [declined, answered]}}}).encode()
    got: dict[str, list[float]] = defaultdict(lambda: [0, 0, 0.0])
    for r in parse.parse_file("claude/p/s/s.jsonl", blob)["records"]:
        got[r["model"]] = [a + b for a, b in zip(got[r["model"]], (r["cache_read_tokens"], r["output_tokens"], r["cost_usd"]))]
    ts = datetime(2026, 7, 2, 17, 24, tzinfo=timezone.utc)
    for call in (declined, answered):
        rates = pricing.resolve(call["model"], ts).rates
        cost = (2 * rates["fresh"] + call["cache_read_input_tokens"] * rates["read"] + call["output_tokens"] * rates["output"]) / 1e6
        assert got[call["model"]] == [call["cache_read_input_tokens"], call["output_tokens"], pytest.approx(cost, abs=1e-6)]


def test_a_decline_before_any_output_counts_in_the_billed_categories_alone():
    blob = (FIX_PARSER / "fallback.jsonl").read_bytes()
    parsed = parse.parse_file("claude/p/s/s.jsonl", blob)
    assert [(r["uuid"], r["model"], r["fresh_tokens"], r["cache_read_tokens"]) for r in parsed["records"]] == [
        ("f1", _SECOND, 2, 44_000), ("f2", _SECOND, 3, 44_600), ("f2:1", _FIRST, 7, 45_000)]
    assert len(parsed["ctx_turns"]) == 1
