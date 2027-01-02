"""Codex tool rows, dispatch arguments and patch-result attribution."""
from __future__ import annotations

import json
import re
from datetime import datetime
from typing import TYPE_CHECKING

from backend.bash_churn import program_churn, program_targets
from backend.parse_common import _append_tool_use, _nonempty_str, _settle_lane_tool_result
from backend.json_shape import as_dict, as_list
from backend.lane_state import CodexCall
from backend.tool_errors import ERROR_KIND_FAILED
from backend.parse_collection import ALL_PARSE_COLLECTION, ParseCollection

if TYPE_CHECKING:
    from backend.parse_codex import _CodexState

# Every custom tool call is `exec`, a JS program calling tools.<api>({...}): the first
# api is the useful name.
_CODEX_API_RE = re.compile(r"tools\.([A-Za-z_][A-Za-z_0-9]*)\s*\(")

# The transcript's model id stays: an unknown one shows as estimated_rate
# (SV-RATE-ESTIMATES). Only case and the missing separator change (gpt5.6-sol ->
# gpt-5.6-sol). [0-9], never \d: Python's also takes Unicode digits, the JS mirror's
# does not (SV-PARSER-SPEC).
_CODEX_SEPARATED = re.compile(r"^gpt(?=[0-9.])")

# The payload has no status field: a failure is named in the output's first line.
_CODEX_FAILURE_HEADS = ("Script failed", "collab spawn failed")

_CODEX_DISPATCH_TOOLS = ("spawn_agent", "multi_agent_v1__spawn_agent")


def _codex_model(raw: str | None) -> str | None:
    """The stored model id; None, for which the file is refused, when nothing is named."""
    lowered = (raw or "").strip().lower()
    if not lowered:
        return None
    return _CODEX_SEPARATED.sub("gpt-", lowered)


def _codex_output_text(payload: dict) -> str:
    out = payload.get("output")
    if isinstance(out, str):
        return out
    if isinstance(out, list):
        parts = []
        for chunk in out:
            if isinstance(chunk, dict) and chunk.get("text"):
                parts.append(str(chunk["text"]))
            elif isinstance(chunk, str):
                parts.append(chunk)
        return "\n".join(parts)
    return ""


def _diff_churn(diff: object) -> tuple[int, int]:
    """(added, deleted) of a diff that Codex journals once applied: what was written, not asked for."""
    added = deleted = 0
    for line in str(diff or "").splitlines():
        if line.startswith("+") and not line.startswith("+++"):
            added += 1
        elif line.startswith("-") and not line.startswith("---"):
            deleted += 1
    return added, deleted


def _change_churn(change: dict) -> tuple[int, int]:
    """(added, deleted) of one file's change. An add or a delete carries the whole content
    instead of a unified_diff; an update without one is a pure rename.
    """
    if change.get("unified_diff") is not None:
        return _diff_churn(change.get("unified_diff"))
    lines = len(str(change.get("content") or "").splitlines())
    if change.get("type") == "add":
        return lines, 0
    if change.get("type") == "delete":
        return 0, lines
    return 0, 0


def _codex_dispatch_args(payload: dict, collect: ParseCollection = ALL_PARSE_COLLECTION) -> tuple | None:
    """(agent_type, agent_model, prompt_chars, brief_ref) a spawn_agent call asked for, None
    for another call. The brief in `message` is encrypted, so its length and reference
    are always None here.
    """
    if payload.get("type") != "function_call" or (
            payload.get("name") not in _CODEX_DISPATCH_TOOLS):
        return None
    args = payload.get("arguments")
    if isinstance(args, str):
        try:
            args = json.loads(args) if args else None
        except json.JSONDecodeError:
            args = None
    if not isinstance(args, dict):
        return None, None, None, None
    return (_nonempty_str(args.get("agent_type")),
            (_nonempty_str(args.get("model")) if collect.dispatch_analytics else None), None, None)


def _codex_tool_call(st: _CodexState, line_num: int, ts: datetime | None,
                     payload: dict) -> None:
    churn = (0, 0)
    targets = None
    if payload.get("type") == "custom_tool_call":
        program = str(payload.get("input") or "")
        apis = _CODEX_API_RE.findall(program)
        name = apis[0] if apis else str(payload.get("name") or "")
        churn = program_churn(program)
        if st.collect.context_intake:
            targets = program_targets(program)
    else:
        program = str(payload.get("arguments") or "")
        apis = [str(payload.get("name") or "")]
        name = apis[0]
        if payload.get("call_id") and (payload.get("namespace"), name) == ("web", "run"):
            st.web_run_calls.add(str(payload["call_id"]))
    call_id = str(payload.get("call_id") or "")
    st.calls[call_id] = st.open_calls[call_id] = CodexCall(program, _ms(ts))
    _append_tool_use(
        st, line_num, ts, name, str(payload.get("call_id") or ""), churn,
        model=_codex_model(st.model),
        dispatch=_codex_dispatch_args(payload, st.collect),
    )
    if targets is not None:
        row = st.tool_uses[-1]
        row["read_kind"], row["read_targets"], row["write_targets"] = targets
    if "apply_patch" in apis:
        metadata = as_dict(payload.get("internal_chat_message_metadata_passthrough"))
        turn_id = metadata.get("turn_id")
        st.patch_target = (len(st.tool_uses) - 1, turn_id)


def _ms(ts: datetime | None) -> float:
    return ts.timestamp() * 1000 if ts else 0.0


def end_calls(st: _CodexState, ts: datetime | None, *call_ids: str) -> None:
    for call_id in call_ids:
        if call := st.open_calls.pop(call_id, None):
            call.until = _ms(ts)


def _codex_tool_result(st: _CodexState, ts: datetime | None, payload: dict) -> None:
    """A script still in the background ("Script running with cell ID ...") has not failed."""
    call_id = payload.get("call_id")
    end_calls(st, ts, str(call_id or ""))
    if not call_id:
        return
    text = _codex_output_text(payload)
    head = text.split("\n", 1)[0] if text else ""
    is_err = head.startswith(_CODEX_FAILURE_HEADS)
    if not is_err and st.tool_result_is_error.get(call_id):
        return  # a failed patch or command already marked this call; a clean output keeps it
    st.exited_calls.discard(str(call_id))
    _settle_lane_tool_result(st, call_id, is_err, text if is_err else "")


def _codex_command(st: _CodexState, item: dict, started: object) -> None:
    """A command that exits with an error fails the call it ran in, whose output need not say so.

    The item names no call: it is the one that waited for its output when the command
    `started`, even if it ends after that; of several, the one whose program holds its text.
    """
    code = item.get("exit_code")
    if not code:
        return
    at = started if isinstance(started, (int, float)) else None
    ran_in = {call_id: call.program for call_id, call in (st.open_calls if at is None else st.calls).items()
              if at is None or call.since <= at and (call.until is None or at <= call.until)}
    if len(ran_in) > 1:
        command = str((as_list(item.get("command")) or [""])[-1])
        quoted = json.dumps(command, ensure_ascii=False)[1:-1]
        ran_in = {call_id: program for call_id, program in ran_in.items()
                  if command in program or quoted in program}
    if len(ran_in) != 1:
        return
    call_id, = ran_in
    if not st.tool_result_is_error.get(call_id):
        st.exited_calls.add(call_id)
        _settle_lane_tool_result(st, call_id, True, f"Exit code {code}\n{item.get('stdout') or ''}")


def _codex_patch(st: _CodexState, line_num: int, ts: datetime | None,
                 ok: bool, changes: object, turn_id: object, call_id: str | None) -> None:
    """Book an applied patch's churn on the call it belongs to.

    That is the call with its id, else the last apply_patch call of the same turn, which
    adds up several patches of one exec. Without either it gets a row of its own: a
    parent's rollout can hold a subagent's patch events without the calls. A failed patch
    adds zero. patch_ids rank a fork's replayed copy.
    """
    call_id = _nonempty_str(call_id)
    added = deleted = 0
    if ok and isinstance(changes, dict):
        for change in changes.values():
            if isinstance(change, dict):
                a, d = _change_churn(change)
                added += a
                deleted += d
    target = st.patch_target
    tool_use = None
    if call_id:
        tool_use = next((t for t in reversed(st.tool_uses) if t["tool_call_id"] == call_id), None)
        if tool_use is not None and not ok:
            # the call's own output does not say that it failed
            st.tool_result_is_error[call_id] = True
            st.tool_result_error_info.setdefault(call_id, (ERROR_KIND_FAILED, None))
    if tool_use is None and target is not None and target[1] == turn_id:
        tool_use = st.tool_uses[target[0]]
    if tool_use is not None:
        tool_use["lines_added"] += added
        tool_use["lines_deleted"] += deleted
        if call_id:
            tool_use.setdefault("patch_ids", []).append(call_id)
        return
    # Without a tool_call_id, so that _resolve_tool_errors leaves this is_error alone. No
    # output text says why a patch failed: its kind is `failed`.
    _append_tool_use(
        st, line_num, ts, "apply_patch", "", (added, deleted),
        model=_codex_model(st.model),
    )
    st.tool_uses[-1]["is_error"] = not ok
    st.tool_uses[-1]["error_kind"] = None if ok else ERROR_KIND_FAILED
    st.tool_uses[-1]["patch_ids"] = [call_id] if call_id else None
