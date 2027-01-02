"""What a forked Codex rollout repeats and from whom, and the model it opens on.

A fork's file repeats its ancestors' history, which ranks below an original of
the same uuid (SV-CANONICAL-FLAG). Its session_meta lines, youngest thread
first, say when each thread was created; a task_started keeps its started_at in
a copy. So a thread's part begins at the first task_started since its creation,
the fork's own history with the last part. src/parser-codex.js mirrors this
module but for _base_total and _repeated_lines, which read another file
(SV-PARSER-SPEC).
"""
from __future__ import annotations

import re
import sys
from collections.abc import Callable, Iterable
from itertools import takewhile
from typing import TYPE_CHECKING

from claudit_json import JSONDecodeError, loads

from backend.json_shape import as_dict
from backend.parse_common import _nonempty_str, _to_dt

if TYPE_CHECKING:
    from backend.lane_state import _CodexState

# what is stored for a thread; a parse fetches nothing itself
RolloutReader = Callable[[str], Iterable[bytes]]


def head_scan(blob: bytes) -> str | None:
    """The file's first declared model, for the records before the first declaration.

    Only the lines that hold a needle are decoded; the reparse bench gates that work (SV-CI-RATCHETS).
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
        st.base = payload.get("history_base")
        if st.base is not None:
            version = re.match(r"(\d+)\.(\d+)", str(payload.get("cli_version")))
            st.records_usage = version is not None and (int(version[1]), int(version[2])) >= (0, 153)
    elif not st.lineage:
        return
    parent = _nonempty_str(payload.get("forked_from_id"))
    st.owner = parent or thread_id
    if parent:
        st.lineage.append((_to_dt(payload.get("timestamp")), thread_id))
        st.fork_line = sys.maxsize


def note_task(st: _CodexState, line_num: int, started_at: object) -> bool:
    """Hand a fork's history on to each thread created by the time a turn started.

    Returns whether a search pending here may be an earlier thread's: a thread
    began, or one may have, since the turn does not say when it started."""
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
    return started is None or len(st.lineage) < waiting


def begin_own_history(st: _CodexState, line_num: int) -> bool:
    """Start an undated fork's own history here if a stored thread before it does not hold the line.

    The owner stays: a fork of this one cannot tell whose the requests are."""
    if st.repeated_to is None:
        st.repeated_to = _repeated_lines(st)
    if line_num <= st.repeated_to:
        return False
    st.lineage.clear()
    st.fork_line = line_num
    return True


# The response_items Codex sends besides messages; any other is the model's.
_SENT = frozenset({"agent_message", "function_call_output", "custom_tool_call_output",
                   "tool_search_output", "additional_tools", "configuration_update"})


def _line(raw: bytes) -> dict:
    try:
        return as_dict(loads(raw))
    except JSONDecodeError:
        return {}


def _record(raw: bytes) -> tuple[object, dict]:
    obj = _line(raw)
    return obj.get("type"), as_dict(obj.get("payload"))


def _content(raw: bytes) -> tuple[object, dict]:
    """What a copied line keeps: it gets a new timestamp, and a field without a value can appear."""
    rtype, payload = _record(raw)
    return rtype, {key: value for key, value in payload.items() if value is not None}


def _repeated_lines(st: _CodexState) -> int:
    """The last line an undated fork repeats of the nearest thread before it that is stored.

    Codex copied that thread's rollout behind the fork's own session_meta. 0 without one."""
    for at, thread_id in enumerate([*(thread for _, thread in st.lineage[1:]), st.owner], 1):
        for blob in st.read_rollout(thread_id) if st.read_rollout and thread_id else ():
            pairs = zip(st.lines[at:], blob.splitlines())
            return at + sum(1 for _ in takewhile(lambda pair: _content(pair[0]) == _content(pair[1]), pairs))
    return 0


def _turn_answered(st: _CodexState, line_num: int, last: dict) -> bool:
    """Did the model answer in the turn of a snapshot that no usage record explains?

    An answer of nothing but an item its Codex did not know stores no output.
    The turn then completes at once, where a refusal ends it with an error."""
    for raw in reversed(st.lines[:line_num - 1]):
        rtype, payload = _record(raw)
        kind = str(payload.get("type") or "")
        if rtype == "response_item" and (
                payload.get("role") == "assistant" if kind == "message" else kind not in _SENT):
            return True
        if rtype == "event_msg" and kind == "task_started":
            break
    rtype, payload = _record(b"".join(st.lines[line_num:line_num + 1]))
    return bool(rtype == "event_msg" and payload.get("type") == "task_complete"
                and not payload.get("error") and last.get("output_tokens"))


def _base_total(st: _CodexState) -> dict | None:
    """The last total of the history this rollout goes on from, None if not stored."""
    position, seen = st.base, {st.thread_id}
    while position is not None:
        base = as_dict(position)
        thread_id, end = _nonempty_str(base.get("thread_id")), base.get("end_byte_offset")
        if (st.read_rollout is None or thread_id is None or thread_id in seen
                or not isinstance(end, int)):
            return None
        seen.add(thread_id)
        for blob in st.read_rollout(thread_id):
            lines = blob[:end].splitlines()
            ordinal = _line(lines[-1]).get("ordinal") if lines else None
            if isinstance(ordinal, int) and ordinal + 1 == base.get("end_ordinal_exclusive"):
                break
        else:
            return None
        for raw in reversed(lines):
            if b'"token_count"' in raw:
                rtype, payload = _record(raw)
                total = as_dict(as_dict(payload.get("info")).get("total_token_usage"))
                if total and rtype == "event_msg" and payload.get("type") == "token_count":
                    return total
        position = _record(lines[0])[1].get("history_base")
    return {}


def first_usage(st: _CodexState, line_num: int, total: dict, last: dict) -> dict:
    """What the first snapshot books where its last usage may not be its request's.

    That counts nothing after an incomplete response, and after a refused request
    it is still that of the rollout this one goes on from."""
    if st.usage_record is not None:
        return as_dict(st.usage_record[2].get("usage"))
    if st.base is None:
        return last
    base = _base_total(st)
    if base is None:
        return last if not st.records_usage and _turn_answered(st, line_num, last) else {}
    before, latest = ({key: int(usage.get(key) or 0) for key in total} for usage in (base, last))
    if total == before or not total["input_tokens"]:
        return {}  # refused, or it exceeded the context window: Codex then sets the total alone
    if total == latest or any(total[key] < before[key] for key in total):
        return total  # the counter started again from zero
    return {key: total[key] - before[key] for key in total}


def own_turns(turns: list[dict], fork_line: int) -> list[dict]:
    """Without those that ended before the fork's own history: the thread that had them counts them."""
    return [turn for turn in turns if turn["begin_line"] >= fork_line or turn["end_line"] > fork_line]


def mark_replay(parsed: dict, fork_line: int) -> None:
    """Without a fork (fork_line 0) rows keep no flag, stored as NULL, which ranks as an original."""
    if not fork_line:
        return
    for row in parsed["records"] + parsed["tool_uses"]:
        row["is_replay"] = bool(row["line_num"] < fork_line)
    parsed["rate_limit_hits"] = [hit for hit in parsed["rate_limit_hits"] if hit["line"] >= fork_line]
