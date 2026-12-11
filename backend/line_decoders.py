"""Per-format line decoders: every byte validated, unread members not built.

A shape leaves out (False) only a member no other backend module names and no
parser reaches by iterating its object; members it does not list are built.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from claudit_json import Decoder, JSONDecodeError

if TYPE_CHECKING:
    from claudit_json import Shape

__all__ = ["JSONDecodeError", "claude_loads", "codex_loads", "kimi_code_loads", "legacy_loads"]

CLAUDE: Shape = {
    "attachment": {"toolUseID": False}, "cacheControl": False,
    "message": {"content": [{"signature": False, "thinking": False}]},
    "params": False, "parentUuid": False, "rendered": False, "shape": False,
    "toolUseResult": False, "wireToolInputs": False,
}
CODEX: Shape = {"payload": {
    "base_instructions": False, "encrypted_content": False,
    "item": {"aggregated_output": False, "formatted_output": False, "parsed_cmd": False},
    "replacement_history": False, "state": {"agents_md": False, "host_skills": False},
}}
KIMI_CODE: Shape = {
    "event": {"display": False, "parentUuid": False, "part": {"think": False},
              "stepUuid": False, "traceId": False},
    "systemPromptHash": False, "toolsHash": False,
    "tools": [{"inputSchema": False, "parameters": {"properties": False}}],
}
LEGACY: Shape = {"message": {"payload": {
    "arguments_part": False, "return_value": {"display": False},
    "think": False, "user_input": False,
}}}
SHAPES = (CLAUDE, CODEX, KIMI_CODE, LEGACY)

claude_loads = Decoder(CLAUDE).loads
codex_loads = Decoder(CODEX).loads
kimi_code_loads = Decoder(KIMI_CODE).loads
legacy_loads = Decoder(LEGACY).loads
