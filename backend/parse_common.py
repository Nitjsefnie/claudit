"""Turns and the record/tool builders every lane parser shares.

Format decisions stay in the lane modules, which parse.py imports: here they would make an import cycle.
"""
from __future__ import annotations

import re
from collections.abc import Container, Iterator
from datetime import MAXYEAR, MINYEAR, datetime, timezone
from io import BytesIO
from itertools import pairwise, repeat
from typing import TYPE_CHECKING

from backend import pricing
from backend.agent_types import canonical_agent_type
from backend.ctx_turns import _ctx_turns_from_turns
from backend.tool_errors import ERROR_KIND_TOOL_ERROR, ERROR_TEXT_MAX, _pg_text, classify_lane_error

if TYPE_CHECKING:
    from backend.lane_state import _ParseState

_NO_ADJUSTMENTS = pricing.CostAdjustments()
_EDGE_YEARS = frozenset({MINYEAR, MAXYEAR})


def iter_lines(blob: bytes) -> Iterator[bytes]:
    """splitlines() for CR, LF and CRLF alone, without the list: a trailing fragment only if it is not empty."""
    if b"\r" not in blob or blob.count(b"\r") == blob.count(b"\r\n"):
        yield from map(bytes.rstrip, BytesIO(blob), repeat(b"\r\n"))
        return
    start = 0
    nl = blob.find(b"\n")
    cr = blob.find(b"\r")
    while start < len(blob):
        if nl != -1 and nl < start:
            nl = blob.find(b"\n", start)
        if cr != -1 and cr < start:
            cr = blob.find(b"\r", start)
        if cr != -1 and (nl == -1 or cr < nl):
            if cr == nl - 1:  # CRLF: one separator, not two
                yield blob[start:cr]
                start = nl + 1
            else:  # lone CR, or CR with a later LF
                yield blob[start:cr]
                start = cr + 1
        elif nl != -1:
            yield blob[start:nl]
            start = nl + 1
        else:
            yield blob[start:]
            return


def _to_dt(s: object, per_second: int = 1) -> datetime | None:
    """Every format's timestamp parser, in UTC; without an offset it is UTC.
    An edge year is no time: rollup intervals and time zones overflow it."""
    if not s:
        return None
    try:
        if isinstance(s, str):
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            if dt.tzinfo is not timezone.utc:
                dt = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
        elif isinstance(s, (int, float)) and s is not True:
            dt = datetime.fromtimestamp(s / per_second, timezone.utc)
        else:
            return None
    except (ValueError, OverflowError, OSError):
        return None
    return None if dt.year in _EDGE_YEARS else dt


def _close_turn(st: _ParseState, line_num: int, ts: datetime | None) -> None:
    if st.current_turn is not None:
        st.current_turn["end_line"] = line_num
        st.current_turn["end_ts"] = ts
        st.turns.append(st.current_turn)
        st.current_turn = None


def _start_turn(st: _ParseState, line_num: int, ts: datetime | None) -> None:
    st.current_turn = {
        "begin_line": line_num,
        "begin_ts": ts,
        "end_line": None,
        "end_ts": None,
        "status_lines": [],
    }
    st.reply_chars = 0


def _turn_boundary(st: _ParseState, line_num: int, ts: datetime | None) -> None:
    _close_turn(st, line_num, ts)
    _start_turn(st, line_num, ts)
    _arm_reply_anchor(st, ts)


def _arm_reply_anchor(st: _ParseState, ts: datetime | None) -> None:
    st.pending_turn_begin_ts = ts
    st.first_assistant_event_ts = None


def _end_turn(st: _ParseState, line_num: int, ts: datetime | None) -> None:
    """Disarms the reply-latency anchor: a turn without a billing record must not hand it to the next turn's request."""
    if st.current_turn is not None:
        _close_turn(st, line_num, ts)
        _arm_reply_anchor(st, None)


def _mark_assistant_event(st: _ParseState, ts: datetime | None) -> None:
    if (st.pending_turn_begin_ts is not None
            and st.first_assistant_event_ts is None):
        st.first_assistant_event_ts = ts


def _consume_reply_latency(st: _ParseState, ts: datetime | None) -> float | None:
    """Seconds from the turn's anchor to its first assistant output, once per turn; None for a negative gap.

    Not to the billing record, which can land far later (a cumulative counter stays
    flat while the model works); its own ts counts only without an assistant event before it.
    """
    latency = None
    if st.pending_turn_begin_ts is not None and ts is not None:
        end_ts = st.first_assistant_event_ts or ts
        delta_s = (end_ts - st.pending_turn_begin_ts).total_seconds()
        if delta_s >= 0:
            latency = delta_s
    _arm_reply_anchor(st, None)
    return latency


def _line_count(text: object) -> int:
    """Lines in an edit-payload string. A trailing newline terminates the
    last line rather than starting another, so "a\n" is 1 line; a final
    partial line still counts, so "a\nb" is 2."""
    if not isinstance(text, str) or not text:
        return 0
    n = text.count("\n")
    return n if text.endswith("\n") else n + 1


def _append_tool_use(st: _ParseState, line_num: int, ts: datetime | None,
                     tool_name: str, tool_call_id: str,
                     churn: tuple[int, int] = (0, 0), *,
                     model: str | None,
                     dispatch: tuple | None = None) -> None:
    """The Kimi callers pass model=None, which _attribute_tool_models overwrites.
    `dispatch` is a dispatching call's (agent_type, agent_model, prompt_chars, brief_ref).
    """
    added, deleted = churn
    row = {
        "file_key": st.file_key,
        "line_num": line_num,
        "idx": len(st.tool_uses),
        "ts": ts,
        "tool_name": tool_name,
        "model": model,
        "tool_call_id": tool_call_id,
        "is_error": None,
        "lines_added": added,
        "lines_deleted": deleted,
    }
    if dispatch is not None:
        (a_type, row["agent_model"], row["dispatch_prompt_chars"],
         row["dispatch_brief_ref"]) = dispatch
        row["agent_type"] = canonical_agent_type(a_type) if a_type else None
    st.tool_uses.append(row)


def _nonempty_str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _note_agent_role(st: _ParseState, role: object) -> None:
    """The first non-empty role wins: a file can declare it on several lines."""
    if st.agent_role is None:
        st.agent_role = _nonempty_str(role)


# A prompt that delegates to a written brief names it in its opening; a path further down is incidental.
BRIEF_REF_SCAN = 400

# An absolute POSIX or Windows path to a Markdown file, which is what a brief is written as.
BRIEF_REF_RE = re.compile(r"(?:/|[A-Za-z]:\\)[^\s`'\"]+\.md\b")


def _dispatch_prompt_shape(args: dict) -> tuple:
    """(prompt_chars, brief_ref): how much brief the call carries, and whether its opening names a written one.

    The prompt itself is not stored: it is unbounded and the most sensitive text in a transcript.
    """
    prompt = args.get("prompt")
    if not isinstance(prompt, str) or not prompt:
        return None, None
    head = prompt[:BRIEF_REF_SCAN]
    return len(prompt), BRIEF_REF_RE.search(head) is not None


def _append_usage_record(st: _ParseState, line_num: int,
                         ts: datetime | None, uuid: str | None,
                         model: str | None, toks: tuple[int, int, int, int],
                         *, reasoning: int = 0,
                         long_context: bool = False,
                         web_search_requests: int | None = None,
                         generation_s: float | None = None) -> None:
    """Append one billing record.

    `toks` is the billed partition (fresh, create, read, output), each token once.
    `reasoning` is a subset of `output`, stored and never added to the cost; 0 where
    a format does not report it. `model` is a canonical pricing label: how a model is
    attributed differs by format. `long_context` bills the whole record on that
    meter, which only Codex has.
    """
    fresh, create, read, output = toks
    # A lane has no TTL split: the write is billed as unsplit, at the row's create_1h.
    cost = pricing.compute_cost(
        model,
        fresh=fresh, output=output,
        eph5=0, eph1h=0, unsplit_create=create,
        read=read,
        adjustments=pricing.CostAdjustments(
            long_context=long_context,
            web_search_requests=web_search_requests,
        ) if long_context or web_search_requests else _NO_ADJUSTMENTS,
        # The record's own time: a request costs what it cost when it ran. Without one, today's price.
        res=pricing.resolve(model, ts, st.service_tier),
    )
    # Two maps, since CPython emits a MAP_ADD per field above 15 fields.
    st.records.append({
        "file_key": st.file_key,
        "line_num": line_num,
        "uuid": uuid,
        "ts": ts,
        "model": model,
        "provider": st.service_tier,
        "fresh_tokens": fresh,
        "cache_creation_tokens": create,
        "cache_read_tokens": read,
        "output_tokens": output,
        "reasoning_output_tokens": reasoning,
        # on records_price, for a cost breakdown derived later (SV-DATED-RATES)
        "long_context": long_context,
        "web_search_requests": web_search_requests,
        "cost_usd": round(cost, 6),
        "text_chars": st.reply_chars,
    } | {
        "reply_latency_s": _consume_reply_latency(st, ts),
        "generation_s": generation_s,
        "output_tokens_per_s": (output / generation_s
                                if generation_s and isinstance(output, (int, float)) else None),
        "ctx_input": fresh + create + read,
    })
    st.reply_chars = 0
    if st.current_turn is not None:
        st.current_turn["status_lines"].append(line_num)


def _settle_lane_tool_result(st: _ParseState, tc_id: object,
                             is_error: bool, text: str) -> None:
    """`text` is the readable failure text, empty for a success or a result without text."""
    st.tool_result_is_error[str(tc_id)] = bool(is_error)
    if not is_error:
        return
    st.tool_result_error_info[str(tc_id)] = (
        classify_lane_error(text),
        # NULL, not '': the drill-down groups by it
        (_pg_text(text)[:ERROR_TEXT_MAX] or None) if st.collect.error_text else None,
    )


def _resolve_tool_errors(tool_uses: list[dict],
                         tool_result_is_error: dict[str, bool],
                         error_info: dict[str, tuple[str, str | None]] | None
                         = None, exited: Container[str] = ()) -> None:
    """Settle each call's outcome. A failed call changed no lines, so its churn is zeroed,
    unless only a command in it failed (`exited`).

    A call that never ran loses its write targets too; a lane tool_error ran and keeps them.
    """
    for tu in tool_uses:
        tc_id = str(tu.get("tool_call_id") or "")
        if tc_id and tc_id in tool_result_is_error:
            tu["is_error"] = tool_result_is_error[tc_id]
            if tu["is_error"]:
                if tc_id not in exited:
                    tu["lines_added"] = tu["lines_deleted"] = 0
                if error_info and tc_id in error_info:
                    tu["error_kind"], tu["error_text"] = error_info[tc_id]
                if "write_targets" in tu and tu.get("error_kind") != ERROR_KIND_TOOL_ERROR:
                    tu["write_targets"] = []


def _finish_parse(st: _ParseState, end_line: int | None = None,
                  prompt_ts: list[datetime | None] | None = None) -> dict:
    if end_line is not None:
        _close_turn(st, end_line, None)
    elif st.current_turn is not None:
        st.turns.append(st.current_turn)
    _resolve_tool_errors(st.tool_uses, st.tool_result_is_error,
                         st.tool_result_error_info, st.exited_calls)
    ctx_turns = _ctx_turns_from_turns(st.turns, st.records)
    if prompt_ts is None:
        prompt_ts = [t["begin_ts"] for t in st.turns]
    return {
        "records": st.records,
        "ctx_turns": ctx_turns,
        "turn_count": len(ctx_turns) if st.collect.file_extras else None,
        # with or without a reply that reports usage
        "prompt_count": len(prompt_ts) if st.collect.file_extras else None,
        # index-aligned with prompt_count, for counting a range's prompts; the browser parser has no counterpart
        "prompt_ts": [ts.isoformat() if ts else None for ts in prompt_ts],
        "rate_limit_hits": st.rate_limit_hits,
        "api_errors": st.api_errors,
        "tool_uses": st.tool_uses,
        "agent_role": st.agent_role,
    }


def resolve_cache_writes(records: list[dict]) -> None:
    """Set each record's cache_write_tokens, which no price reads.

    On every lane input = cache_read + cache_write + the uncached rest. A lane that
    caches by itself bills its writes as fresh input and does not report them: they
    are the growth of cache_read_tokens in the next record of the file, at most this
    record's fresh input. A file's last record has no next one: 0.
    """
    for rec, nxt in pairwise(records):
        if rec["cache_creation_tokens"] > 0:
            rec["cache_write_tokens"] = rec["cache_creation_tokens"]
        else:
            growth = max(0, nxt["cache_read_tokens"] - rec["cache_read_tokens"])
            rec["cache_write_tokens"] = min(rec["fresh_tokens"], growth)
    if records:
        last = records[-1]
        if last["cache_creation_tokens"] > 0:
            last["cache_write_tokens"] = last["cache_creation_tokens"]
        else:
            last["cache_write_tokens"] = 0
