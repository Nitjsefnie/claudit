"""The Inspector counts a session's own lines, not the request copies Claude Code writes beside them."""
from __future__ import annotations

import json
import shutil

import pytest

from backend import parse
from tests.test_parser_js_mirror import _node_json


def _line(kind: str, role: str, content: object, **extra: object) -> dict:
    return {"type": kind, "sessionId": "s", "message": {"role": role, "content": content}, **extra}


_CALL = {"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {"command": "true"}}
_RESULT = {"type": "tool_result", "tool_use_id": "toolu_1", "content": "no", "is_error": True}
_OWN = [
    _line("user", "user", "go", uuid="u1", timestamp="2026-12-30T12:00:00.000Z"),
    _line("assistant", "assistant", [_CALL], uuid="a1", requestId="r1", timestamp="2026-12-30T12:00:01.000Z"),
    _line("user", "user", [_RESULT], uuid="u2", timestamp="2026-12-30T12:00:02.000Z"),
]
_OWN[1]["message"] |= {"id": "m1", "model": "claude-opus-5-5", "usage": {"input_tokens": 1, "output_tokens": 1}}
# Claude Code repeats what it sent as api-request-blob lines, without uuid, timestamp or usage.
_COPIES = [_line("api-request-blob", o["message"]["role"], o["message"]["content"], hash=str(n))
           for n, o in enumerate(_OWN)]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_the_browser_parser_ignores_api_request_blob_lines():
    """The backend reads only user and assistant lines, and so must its mirror (SV-PARSER-SPEC)."""
    text = "".join(json.dumps(o) + "\n" for o in _OWN + _COPIES)
    parsed = parse.parse_file("claude/p/s/s.jsonl", text.encode())
    assert (len(parsed["tool_uses"]), parsed["prompt_count"]) == (1, 1)
    counts = _node_json(f"""
      const {{ events, meta }} = window.parseTranscript({json.dumps(text)});
      const s = window.computeSessionStats(events, meta);
      console.log(JSON.stringify([s.toolCalls, s.userMsgs, s.toolResults, s.errorResults]));
    """)
    assert counts == [1, 1, 1, 1]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_parallel_calls_are_those_of_one_request_however_far_apart_they_were_written():
    def call(n: int, second: int, **request) -> dict:
        line = _line("assistant", "assistant", [{**_CALL, "id": f"t{n}"}], uuid=f"u{n}", timestamp=f"2026-12-10T10:00:{second:02}.000Z", **request)
        return {**line, "message": {**line["message"], "id": f"m{n // 2}"}}
    # Two of one request, two of one message without a request's id, and two requests in one second.
    lines = [call(0, 0, requestId="r1"), call(1, 9, requestId="r1"), call(2, 10), call(3, 19), call(4, 20, requestId="r2"), call(6, 20, requestId="r3")]
    marks, batches, calls = _node_json(f"""const {{ events, meta }} = window.parseTranscript({json.dumps(chr(10).join(map(json.dumps, lines)))}), stats = window.computeSessionStats(events, meta);
      console.log(JSON.stringify([events.filter(e => e.batch_size > 1).map(e => `${{e.batch_index}}/${{e.batch_size}}`), stats.parallelBatches, stats.parallelCalls]));""")
    assert (marks, batches, calls) == (["1/2", "2/2"] * 2, 2, 4)
