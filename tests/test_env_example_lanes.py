"""backend/.env.example says of the lane formats what the parsers store for them."""
from __future__ import annotations

import json
from pathlib import Path

from backend import parse

_TEXT = (Path(__file__).resolve().parents[1] / "backend/.env.example").read_text(encoding="utf-8").splitlines()


def _comment(switch: str) -> str:
    return _TEXT[next(i for i, line in enumerate(_TEXT) if line.startswith(f"#{switch}=")) - 1]


def _lines(*objs: dict) -> bytes:
    return b"".join(json.dumps(o).encode() + b"\n" for o in objs)


def test_api_errors_of_a_kimi_code_transcript_are_not_denied():
    parsed = parse.parse_file("kimi/p/s/wire.jsonl", _lines(
        {"type": "metadata", "created_at": 1787882700000},
        {"type": "llm.error", "kind": "overloaded", "statusCode": 529, "message": "x", "time": 1787882714646}))
    assert len(parsed["api_errors"]) == 1
    assert "the other lanes have none" not in _comment("CLAUDIT_COLLECT_API_ERRORS")


def test_generation_speed_of_a_kimi_code_transcript_is_not_denied():
    parsed = parse.parse_file("kimi/p/s/wire.jsonl", _lines(
        {"type": "metadata", "created_at": 1787882700000},
        {"type": "turn.prompt", "input": [{"type": "text", "text": "go"}], "time": 1787882710000},
        {"type": "context.append_loop_event", "event": {"type": "step.begin", "turnId": "t"}, "time": 1787882710001},
        {"type": "context.append_loop_event", "time": 1787882714000,
         "event": {"type": "content.part", "part": {"type": "text", "text": "ok"}}},
        {"type": "usage.record", "model": "kimi-code/k3", "time": 1787882714646,
         "usage": {"inputOther": 10, "output": 5, "inputCacheRead": 0, "inputCacheCreation": 0}}))
    assert parsed["records"][0]["generation_s"] is not None
    assert "other lanes store NULL" not in _comment("CLAUDIT_COLLECT_GENERATION_SPEED")
