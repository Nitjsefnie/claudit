"""What a forked Codex rollout repeats and from whom, and the model it opens on.

A fork's file repeats its ancestors' history, which ranks below an original of
the same uuid (SV-CANONICAL-FLAG). Its session_meta lines, youngest thread
first, say when each thread was created; a task_started keeps its started_at in
a copy. So a thread's part begins at the first task_started since its creation,
the fork's own history with the last part. src/parser-codex.js mirrors this
module (SV-PARSER-SPEC).
"""
from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from claudit_json import JSONDecodeError, loads

from backend.json_shape import as_dict
from backend.parse_common import _nonempty_str, _to_dt

if TYPE_CHECKING:
    from backend.lane_state import _CodexState


def head_scan(blob: bytes) -> str | None:
    """The file's first declared model, or None when it declares none.

    It attributes the records before the first declaration. Finding the
    needles and decoding only their lines costs a common file a few C
    searches and one decode; the reparse bench gates that work (SV-CI-RATCHETS).
    """
    ti = blob.find(b'"turn_context"')
    si = blob.find(b'"thread_settings_applied"')
    while ti >= 0 or si >= 0:
        is_turn = ti >= 0 and (si < 0 or ti < si)
        at = ti if is_turn else si
        end = blob.find(b"\n", at)
        if end < 0:
            end = len(blob)
        if is_turn:
            ti = blob.find(b'"turn_context"', end)
        else:
            si = blob.find(b'"thread_settings_applied"', end)
        try:
            obj = loads(blob[blob.rfind(b"\n", 0, at) + 1:end])
        except JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        payload = as_dict(obj.get("payload"))
        if obj.get("type") == "turn_context":
            name = payload.get("model")
        elif payload.get("type") == "thread_settings_applied":
            name = as_dict(payload.get("thread_settings")).get("model")
        else:
            continue
        if name:
            return str(name)
    return None


def note_thread(st: _CodexState, payload: dict) -> None:
    """Read a session_meta: the file's own thread first, then a fork's ancestors.

    A fork's history opens with the oldest thread known, whose own session_meta
    the file may lack.
    """
    thread_id = _nonempty_str(payload.get("id"))
    if not st.thread_seen:
        st.thread_seen = True
        st.thread_id = thread_id
        st.based = payload.get("history_base") is not None
    elif not st.lineage:
        return
    parent = _nonempty_str(payload.get("forked_from_id"))
    st.owner = parent or thread_id
    if parent:
        st.lineage.append((_to_dt(payload.get("timestamp")), thread_id))
        st.fork_line = sys.maxsize


def note_task(st: _CodexState, line_num: int, started_at: object) -> bool:
    """Hand a fork's history on to each thread created by the time a turn started, if any."""
    started = _to_dt(started_at)
    waiting = len(st.lineage)
    while st.lineage and started is not None:
        created, thread_id = st.lineage[-1]
        # started_at has no fraction of a second.
        if created is None or created.replace(microsecond=0) > started:
            break
        st.owner = thread_id
        st.lineage.pop()
        if not st.lineage:
            st.fork_line = line_num
    return len(st.lineage) < waiting


def begin_own_history(st: _CodexState, line_num: int) -> None:
    """Start the fork's own history here, whatever was created when."""
    st.owner = st.thread_id
    st.lineage.clear()
    st.fork_line = line_num


# The response_items Codex sends besides messages; any other is the model's.
_SENT = frozenset({"agent_message", "function_call_output", "custom_tool_call_output",
                   "tool_search_output", "additional_tools", "configuration_update"})


def _answers(raw: bytes) -> bool:
    """Is a line written for a request the model answered?"""
    try:
        obj = loads(raw)
    except JSONDecodeError:
        return False
    if not isinstance(obj, dict):
        return False
    if obj.get("type") != "response_item":
        return obj.get("type") == "token_usage_record"
    item = as_dict(obj.get("payload"))
    kind = str(item.get("type") or "")
    return item.get("role") == "assistant" if kind == "message" else kind not in _SENT


def repeats_base(st: _CodexState, line_num: int, last: dict) -> bool:
    """Is the first snapshot's last request one of the rollout this one goes on from?

    Codex writes such a snapshot when a request is refused, as by the usage
    limit. The output it counts is then nowhere in this file."""
    return bool(last.get("output_tokens")) and not any(map(_answers, st.lines[:line_num - 1]))


def mark_replay(parsed: dict, fork_line: int) -> None:
    """Flag each record and tool row of a fork: is it before the fork's own history?

    Rows of a file that is not a fork (fork_line 0) keep no flag, and
    to_claudit stores NULL, which ranks as an original.
    """
    if not fork_line:
        return
    for row in parsed["records"] + parsed["tool_uses"]:
        row["is_replay"] = bool(row["line_num"] < fork_line)
