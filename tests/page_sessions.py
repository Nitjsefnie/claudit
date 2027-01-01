"""One-request Claude Code sessions written into a test's own transcript mirror."""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from pathlib import Path


def add_session(name: str, start: datetime, model: str = "claude-sonnet-4-5", project: str = "projA", answers: tuple[int, ...] = (1,)) -> None:
    """A prompt and its answers, each a Bash call, so many seconds later; the later, the larger its context."""
    def at(seconds: int) -> str:
        return (start + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    lines = [
        {"type": "user", "timestamp": at(0), "uuid": f"{name}-u", "message": {"role": "user", "content": "hi"}},
        *({"type": "assistant", "timestamp": at(s), "uuid": f"{name}-a{s}", "requestId": f"req-{name}-{s}", "message": {
            "role": "assistant", "id": f"msg-{name}-{s}", "model": model,
            "content": [{"type": "tool_use", "id": f"tool-{name}-{s}", "name": "Bash", "input": {"command": "ls"}}],
            "usage": {"input_tokens": 699 + s, "output_tokens": 900, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}}} for s in answers)]
    path = Path(os.environ["CLAUDIT_R2_ENDPOINT"].removeprefix("file://")) / "claude" / project / name / f"{name}.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8", newline="\n")
