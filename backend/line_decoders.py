"""Per-format line decoders: every byte validated, unread members not built.

A shape leaves out (False) only a member that no other backend module names
(tests/test_line_decoders.py) and whose object no parser was seen to iterate,
copy or size in a trace over the fixtures and an archive sample; members it
does not list are built, unless a None key gives their shape.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from claudit_json import Decoder, JSONDecodeError

if TYPE_CHECKING:
    from claudit_json import Shape

__all__ = ["JSONDecodeError", "claude_loads", "codex_loads", "kimi_code_loads", "legacy_loads"]

CLAUDE: Shape = {
    "agentId": False, "cacheControl": False, "entrypoint": False, "gitBranch": False, "hash": False,
    "isSidechain": False, "lastPrompt": False, "params": False, "parentUuid": False,
    "permissionDecision": False, "promptId": False, "rendered": False, "requestDigest": False,
    "requestRef": False, "shape": False, "shapeHash": False, "snapshot": False,
    "sourceToolAssistantUUID": False, "userType": False, "wireToolInputs": False,
    "toolUseResult": {"structuredPatch": True, "searchCount": True, None: False},
    "attachment": {"addedLines": False, "entries": False, "hookEvent": False, "hookName": False,
                   "names": False, "toolUseID": False, "turnReminder": False},
    "message": {"content": [{"signature": False, "thinking": False}]},
}
CODEX: Shape = {"payload": {
    "base_instructions": False, "encrypted_content": False, "replacement_history": False,
    "thread_token_usage": False, "turn_token_usage": False,
    "item": {"aggregated_output": False, "formatted_output": False, "parsed_cmd": False},
    "rate_limits": {"credits": False}, "state": {"agents_md": False, "host_skills": False},
}}
KIMI_CODE: Shape = {
    "modelAlias": False, "systemPromptHash": False, "toolsHash": False,
    "event": {"args": {"todos": False}, "display": False, "messageId": False, "parentUuid": False,
              "part": {"think": False}, "stepUuid": False, "traceId": False},
    "tools": [{"inputSchema": False, "parameters": {"$schema": False, "properties": False}}],
}
LEGACY: Shape = {"message": {"payload": {
    "arguments_part": False, "context_usage": False, "return_value": {"display": False},
    "think": False, "user_input": False,
}}}
SHAPES = (CLAUDE, CODEX, KIMI_CODE, LEGACY)

claude_loads = Decoder(CLAUDE).loads
codex_loads = Decoder(CODEX).loads
kimi_code_loads = Decoder(KIMI_CODE).loads
legacy_loads = Decoder(LEGACY).loads
