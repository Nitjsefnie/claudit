"""Format sniffing, and the mapping of a lane parser's rows to claudit's columns."""
from __future__ import annotations

from typing import Callable, Literal

from claudit_json import JSONDecodeError, loads

from backend import parse_codex, parse_kimi, parse_collection
from backend.flags import ALL_COLLECTIONS_ON, CollectionPolicy
from backend.agent_types import canonical_agent_type
from backend.constants import DEFAULT_AGENT_TYPE
from backend.instruction_files import CONTEXT_FIELDS
from backend.parse_common import iter_lines

# parse.py re-exports this and sniff_format.
LANE_PARSERS: dict[str, Callable[..., dict]] = {
    "codex": parse_codex.parse,
    "kimi-code": parse_kimi.parse_kimi_code,
    "legacy": parse_kimi.parse_legacy,
}

# Claude's lines carry sessionId, which Kimi and Codex wires do not; its file-history records are the exception.
_CLAUDE_UNKEYED_TYPES = frozenset({
    "file-history-snapshot", "file-history-delta",
})


def _is_claude_line(obj: dict) -> bool:
    if obj.get("type") in _CLAUDE_UNKEYED_TYPES:
        return True
    return isinstance(obj.get("sessionId"), str)


def sniff_format(blob: bytes) -> Literal["claude", "codex", "kimi-code", "legacy"]:
    """The first line that one format's rung claims decides; a file none claims is Claude's, whose parser handles it."""
    for raw in iter_lines(blob):
        if not raw.strip():
            continue
        try:
            obj = loads(raw)
        except JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        # without a payload it is a truncated line, no evidence
        if obj.get("type") in parse_codex.RECORD_TYPES and isinstance(
                obj.get("payload"), dict):
            return "codex"
        if obj.get("type") == "metadata":
            return "kimi-code" if "created_at" in obj else "legacy"
        if obj.get("type") in {
            "context.append_message",
            "context.append_loop_event",
            "usage.record",
            "turn.prompt",
            "turn.steer",
        }:
            return "kimi-code"
        # No timestamp is required: a legacy StatusUpdate may have none. kimi-code's
        # llm.error carries a string message.
        msg = obj.get("message")
        if isinstance(msg, dict) and msg.get("type") in {
            "StatusUpdate", "TurnBegin", "ToolCall", "ContentPart"
        }:
            return "legacy"
        if _is_claude_line(obj):
            return "claude"
    return "claude"


# Each lane's name for "no role profile", which is DEFAULT_AGENT_TYPE here.
_LANE_DEFAULT_ROLES = {"codex": "default", "kimi-code": "agent"}


def lane_agent_type(fmt: str, role: str | None) -> str:
    """No role, or the lane's default profile, is DEFAULT_AGENT_TYPE; any other takes its canonical name."""
    if not role or role == _LANE_DEFAULT_ROLES.get(fmt):
        return DEFAULT_AGENT_TYPE
    return canonical_agent_type(role)


def lane_sidecar_agent_type(role: str) -> str:
    """The sidecars of the lane tree are Kimi's, whatever the wire beside one sniffs as: an empty legacy wire sniffs as Claude."""
    return lane_agent_type("kimi-code", role)


def refuse_unattributed(parsed: dict, fmt: str, file_key: str) -> dict:
    """A row without a model is a parser's error: the file fails loudly instead of storing a placeholder."""
    for row in parsed["records"] + parsed["tool_uses"]:
        if not row.get("model") or row["model"] in ("unknown", "(unknown)"):
            raise ValueError(
                f"{file_key}: a {fmt} row names no model; refusing the file "
                "rather than storing an unattributed one (issue #653, #688)")
    return parsed


def to_claudit(parsed: dict, fmt: str, *, collection: CollectionPolicy = ALL_COLLECTIONS_ON) -> dict:
    """Map one lane's rows to claudit's columns; what the format does not say is NULL or zero.
    
    A reasoning breakdown becomes ``thinking_tokens``, a subset of output
    (SV-SUBSET-TOKENS). A tool row keeps its ``model``: it shares its line with no
    record to join. A legacy call id is a sequence of its session ("tc1"), so it is
    prefixed with the file key: ingest groups calls by tool_use_id across files, and
    Codex's and kimi-code's ids are unique.
    """
    for r in parsed["records"]:
        r["thinking_tokens"] = r.pop("reasoning_output_tokens", 0)
        # A Codex fork's replayed rows are flagged by codex_fork.mark_replay; NULL ranks as an original.
        r.setdefault("is_replay", None)
        # "" means no request id: records_request_idx leaves it out
        r.update({
            "request_id": "",
            "stop_reason": None,
            "effort": None,
            "cli_version": None,
            "turn_flags": [],
            "turn_tool_results": 0,
            "eph5_tokens": 0,
            "eph1h_tokens": 0,
            # parse_file derives it
            "cache_write_tokens": 0,
        })
        r.setdefault("web_search_requests", None)
        r.setdefault("generation_s", None)
        r.setdefault("output_tokens_per_s", None)
    for tu in parsed["tool_uses"]:
        tc_id = str(tu.pop("tool_call_id", "") or "")
        if fmt == "legacy" and tc_id:
            tu["tool_use_id"] = f'{tu["file_key"]}:{tc_id}'
        else:
            tu["tool_use_id"] = tc_id or None
        # A failure already has its error_kind and error_text (SV-WHY-COLUMNS); the union
        # keeps what a row has and adds the missing keys.
        tu.update(dict.fromkeys((
            "error_kind", "error_text", "agent_type", "agent_model",
            "dispatch_prompt_chars", "dispatch_brief_ref",
        )) | tu)
        tu["dispatch_name"] = None
        tu.setdefault("is_replay", None)
        tu.update(dict.fromkeys((
            "read_kind", "read_targets", "write_targets", "patch_ids",
        )) | tu)
        tu.update(dict.fromkeys((
            "result_chars", "is_reread", "is_noop",
        )))
    out = dict(parsed) | dict.fromkeys(CONTEXT_FIELDS)
    extras = "file_extras" not in collection.disabled
    out["prompt_count"] = (parsed.get("prompt_count") or 0) if extras else None
    out["models"] = parse_collection.collected_models(parsed["records"]) if extras else None
    role = out.pop("agent_role", None)
    out["agent_type"] = lane_agent_type(fmt, role)
    # a meta.json sidecar fills in only for a transcript that names no role
    out["agent_type_in_band"] = role is not None
    return out
