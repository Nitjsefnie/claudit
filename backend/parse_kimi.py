"""Parse legacy kimi-cli and kimi-code wires, with the fallback ladder for a record's model."""
from __future__ import annotations

from bisect import bisect_right
from datetime import datetime, timezone
from typing import TYPE_CHECKING
from backend.line_decoders import JSONDecodeError, kimi_code_loads, legacy_loads

from backend.flags import ALL_COLLECTIONS_ON, CollectionPolicy
from backend.kimi_tool_rows import (  # pylint: disable=unused-import
    _args_to_dict, _edit_churn, _kimi_dispatch_args, _legacy_tool_call, _legacy_tool_result)
from backend.parse_common import (_append_tool_use, _append_usage_record,
                                  _arm_reply_anchor, _close_turn,
                                  _end_turn, _finish_parse,
                                  _mark_assistant_event, _nonempty_str,
                                  _note_agent_role,
                                  _settle_lane_tool_result, _start_turn,
                                  _to_dt, _turn_boundary)
from backend.kimi_content import (_count_content_text, _kc_parse_tool_call)
from backend.tool_errors import _flatten_result_text
from backend.json_shape import as_dict, as_list, dict_list
from backend.error_records import kimi_code_error_row

if TYPE_CHECKING:
    from backend.lane_state import _KimiCodeState, _ParseState


# The wire's model id decides where it names one model. The dates are for what it
# cannot say: legacy transcripts carry no model at all, and "kimi-for-coding" was
# both k2.6 and k2.7-code. An instant at a cutoff belongs to the newer model.

MODEL_CUTOFF_EPOCH = 1781217035
# only for records without a model id, see _model_for
K3_CUTOFF_EPOCH = 1784213155
MODEL_CUTOFF_DT = datetime.fromtimestamp(MODEL_CUTOFF_EPOCH, tz=timezone.utc)
K3_CUTOFF_DT = datetime.fromtimestamp(K3_CUTOFF_EPOCH, tz=timezone.utc)

# Only ids that name one pricing model: "kimi-for-coding" does not.
_WIRE_MODEL_MAP = {"k3": "kimi-k3"}


def _canonical_model(wire_model: str | None) -> str | None:
    """None where the id alone cannot settle it.
    
    pricing.rate_for matches keys from the start of an id: a raw "kimi-code/k3"
    would match none and bill at the generic fallback.
    """
    if not wire_model:
        return None
    if wire_model.strip().lower().startswith("local/"):
        return wire_model
    return _WIRE_MODEL_MAP.get(wire_model.rsplit("/", 1)[-1])


def _model_for(wire_model: str | None, ts: datetime | None) -> str:
    """The pricing model of one record: a session can switch models.
    
    What is unknown never resolves to k3, whose rates are about three times as high:
    a record without a time is old history, and an unknown id says only that the
    model is not k3.
    """
    canonical = _canonical_model(wire_model)
    if canonical is not None:
        return canonical

    if ts is None:
        return "kimi-k2-7-code"

    if ts < MODEL_CUTOFF_DT:
        return "kimi-k2-6"

    if wire_model:
        return "kimi-k2-7-code"

    if ts < K3_CUTOFF_DT:
        return "kimi-k2-7-code"
    return "kimi-k3"


# --------------------------------------------------------------------------
# Legacy kimi-cli format
# --------------------------------------------------------------------------


def _legacy_content_part(st: _ParseState, ts: datetime | None,
                         payload: dict) -> None:
    if payload.get("type", "") == "text":
        st.text_chars_since_turn += len(str(payload.get("text", "")))
    _mark_assistant_event(st, ts)


def _legacy_status_update(st: _ParseState, line_num: int,
                          ts: datetime | None, payload: dict) -> None:
    tu = payload.get("token_usage")
    if not isinstance(tu, dict) or not tu:
        return
    toks = (
        int(tu.get("input_other", 0) or 0),
        int(tu.get("input_cache_creation", 0) or 0),
        int(tu.get("input_cache_read", 0) or 0),
        int(tu.get("output", 0) or 0),
    )
    _append_usage_record(
        st, line_num, ts, payload.get("message_id") or None,
        _model_for(None, ts or st.first_event_ts), toks,
        generation_s=(st.lane_generation.bind() if st.lane_generation is not None else None),
    )


def _legacy_dispatch(st: _ParseState, msg_type: str, line_num: int,
                     ts: datetime | None, payload: dict) -> None:
    clock = st.lane_generation
    if msg_type in ("TurnBegin", "SteerInput"):
        if clock is not None:
            clock.anchor_line(ts)
        _turn_boundary(st, line_num, ts)
    elif msg_type == "TurnEnd":
        _end_turn(st, line_num, ts)
    elif msg_type == "ContentPart":
        if clock is not None:
            clock.response_line(ts)
        _legacy_content_part(st, ts, payload)
    elif msg_type == "ToolCall":
        if clock is not None:
            clock.response_line(ts)
        _legacy_tool_call(st, line_num, ts, payload)
    elif msg_type == "ToolResult":
        if clock is not None:
            clock.anchor_line(ts)
        _legacy_tool_result(st, payload)
    elif msg_type == "StatusUpdate":
        _legacy_status_update(st, line_num, ts, payload)
    elif msg_type == "ToolCallPart" and clock is not None:
        clock.response_line(ts)


def parse_legacy(file_key: str, blob: bytes, *, collection: CollectionPolicy = ALL_COLLECTIONS_ON) -> dict:
    from backend.lane_state import _ParseState  # pylint: disable=import-outside-toplevel
    st = _ParseState(file_key, collection=collection)
    for line_num, raw in enumerate(blob.splitlines(), 1):
        if not raw:
            continue
        try:
            obj = legacy_loads(raw)
        except JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue

        ts_dt = _to_dt(obj.get("timestamp"))
        if ts_dt is not None and st.first_event_ts is None:
            st.first_event_ts = ts_dt

        msg = as_dict(obj.get("message"))
        payload = as_dict(msg.get("payload"))
        _legacy_dispatch(
            st, msg.get("type", ""), line_num, ts_dt, payload
        )

    _attribute_tool_models(st)
    return _finish_parse(st)


def _attribute_tool_models(st: _ParseState) -> None:
    """Both wires write a step's calls before the usage record that closes it: a call
    takes the model of the first record after it, or the last record's where the file
    ends inside a step.
    """
    record_lines = [r["line_num"] for r in st.records]
    for tu in st.tool_uses:
        at = bisect_right(record_lines, tu["line_num"])
        if at < len(st.records):
            tu["model"] = st.records[at]["model"]
        elif st.records:
            tu["model"] = st.records[-1]["model"]
        else:
            tu["model"] = _model_for(None, tu["ts"] or st.first_event_ts)


# --------------------------------------------------------------------------
# kimi-code format
# --------------------------------------------------------------------------


def _kc_event_ts(st: _ParseState, ts_ms: object) -> datetime | None:
    ts_dt = None if isinstance(ts_ms, str) else _to_dt(ts_ms, 1000)
    if ts_dt is not None and st.first_event_ts is None:
        st.first_event_ts = ts_dt
    return ts_dt


def _kc_append_message(st: _KimiCodeState, line_num: int,
                       ts: datetime | None, obj: dict) -> None:
    msg = as_dict(obj.get("message"))
    role = msg.get("role")
    clock = st.lane_generation
    if role == "assistant":
        if clock is not None:
            clock.response_line(ts)
        content = as_list(msg.get("content") or [])
        st.text_chars_since_turn += _count_content_text(
            content
        )
        for tc in dict_list(msg.get("toolCalls") or []):
            name, raw_args, tcid = _kc_parse_tool_call(tc)
            args = _args_to_dict(raw_args)
            _append_tool_use(st, line_num, ts, name, tcid,
                             _edit_churn(name, args), model=None,
                             dispatch=_kimi_dispatch_args(name, args, st.collect))
        _mark_assistant_event(st, ts)
    elif role == "tool":
        if clock is not None:
            clock.anchor_line(ts)
        tcid = msg.get("toolCallId", "")
        if tcid:
            is_err = bool(msg.get("isError"))
            text = (_flatten_result_text(msg.get("content"))
                    if is_err else "")
            _settle_lane_tool_result(st, tcid, is_err, text)
    elif role == "user":
        _kc_deliver_steer(st, ts, msg.get("content"))


def _kc_input(st: _KimiCodeState, line_num: int, ts: datetime | None,
              obj: dict) -> None:
    """Only a user input or a subagent task opens a turn; the next step.begin gives an open one its turnId."""
    origin = as_dict(obj.get("origin"))
    kind = origin.get("kind")
    if kind is None or kind == "user" or (
            kind == "system_trigger" and origin.get("name") == "subagent"):
        _close_turn(st, line_num, ts)
        _start_turn(st, line_num, ts)
        st.prompt_ts.append(ts)
    st.adopt_turn_id = True


def _kc_steer(st: _KimiCodeState, line_num: int, ts: datetime | None,
              obj: dict) -> None:
    """Queue a steer until it is delivered into context.
    
    It arms no reply-latency anchor yet: the step in flight, whose record answers
    the earlier request, can still run for minutes.
    """
    _kc_input(st, line_num, ts, obj)
    steer_input = obj.get("input")
    if isinstance(steer_input, list) and steer_input:
        st.pending_steers.append(steer_input)


def _kc_deliver_steer(st: _KimiCodeState, ts: datetime | None,
                      content: object) -> None:
    """Anchor reply latency where a queued steer arrives in context, first in, first out.
    
    Other user content (prompts, a Skill's instructions) is none. Each delivery arms
    again, so a batch is timed from its last message.
    """
    for i, pending in enumerate(st.pending_steers):
        if content == pending:
            del st.pending_steers[:i + 1]
            _arm_reply_anchor(st, ts)
            if st.lane_generation is not None:
                st.lane_generation.anchor_line(ts)
            return


def _kc_step_begin(st: _KimiCodeState, line_num: int, ts: datetime | None,
                   turn_id: str | None) -> None:
    if st.adopt_turn_id:
        st.adopt_turn_id = False
        if st.current_turn is not None:
            st.current_turn_id = turn_id
            return
    if turn_id != st.current_turn_id:
        _close_turn(st, line_num, ts)
        st.current_turn_id = turn_id
        _start_turn(st, line_num, ts)


def _kc_loop_event(st: _KimiCodeState, line_num: int, ts: datetime | None,
                   obj: dict) -> None:
    ev = as_dict(obj.get("event"))
    et = ev.get("type")
    clock = st.lane_generation
    if et == "step.begin":
        _kc_step_begin(st, line_num, ts, ev.get("turnId"))
    elif et == "content.part":
        if clock is not None:
            clock.response_line(ts)
        part = ev.get("part")
        if isinstance(part, dict) and part.get("type") == "text":
            st.text_chars_since_turn += len(str(part.get("text", "")))
        _mark_assistant_event(st, ts)
    elif et == "tool.call":
        if clock is not None:
            clock.response_line(ts)
        name = str(ev.get("name", ""))
        args = _args_to_dict(ev.get("args"))
        _append_tool_use(
            st, line_num, ts, name, str(ev.get("toolCallId", "")),
            _edit_churn(name, args), model=None, dispatch=_kimi_dispatch_args(name, args, st.collect),
        )
        _mark_assistant_event(st, ts)
    elif et == "tool.result":
        if clock is not None:
            clock.anchor_line(ts)
        res = as_dict(ev.get("result"))
        tcid = ev.get("toolCallId", "")
        if tcid:
            is_err = bool(res.get("isError"))
            text = (_flatten_result_text(res.get("output"))
                    if is_err else "")
            _settle_lane_tool_result(st, tcid, is_err, text)
    # step.end leaves the turn open


def _kc_usage_record(st: _ParseState, line_num: int, ts: datetime | None,
                     obj: dict) -> None:
    usage = as_dict(obj.get("usage"))
    toks = (
        int(usage.get("inputOther") or 0),
        int(usage.get("inputCacheCreation") or 0),
        int(usage.get("inputCacheRead") or 0),
        int(usage.get("output") or 0),
    )
    _append_usage_record(
        st, line_num, ts, f"{st.file_key}:{line_num}",
        _model_for(_nonempty_str(obj.get("model")), ts or st.first_event_ts), toks,
        generation_s=(st.lane_generation.bind() if st.lane_generation is not None else None),
    )


def _kc_llm_error(st: _KimiCodeState, line_num: int, ts: datetime | None,
                  obj: dict) -> None:
    """Book a failed provider request as an API error, and a hard quota stop also as a rate-limit hit.
    
    kimi-code writes every failure that was no abort as `llm.error` with its own
    `kind` (Nitjsefnie-OSC/kimi-code@e7bb820). `rate_limit` is the provider shaping
    traffic and clears itself: no hit, as on the Claude path.
    """
    if st.lane_generation is not None:
        st.lane_generation.fail()
    if st.collect.api_errors and st.api_errors is not None:
        st.api_errors.append(kimi_code_error_row(obj, line_num, ts))
    if obj.get("kind") != "quota_exhausted":
        return
    st.rate_limit_hits.append({
        "line": line_num,
        "ts": ts.isoformat() if ts is not None else "",
        "content": str(obj.get("message") or "")[:500],
    })


def _kc_dispatch(st: _KimiCodeState, typ: object, line_num: int,
                 ts: datetime | None, obj: dict) -> None:
    if typ == "turn.prompt":
        if st.lane_generation is not None:
            st.lane_generation.anchor_line(ts)
        _kc_input(st, line_num, ts, obj)
        _arm_reply_anchor(st, ts)
    elif typ == "turn.steer":
        _kc_steer(st, line_num, ts, obj)
    elif typ == "context.append_message":
        _kc_append_message(st, line_num, ts, obj)
    elif typ == "context.append_loop_event":
        _kc_loop_event(st, line_num, ts, obj)
    elif typ == "usage.record":
        _kc_usage_record(st, line_num, ts, obj)
    elif typ == "llm.error":
        _kc_llm_error(st, line_num, ts, obj)
    elif typ == "config.update":
        # the default profile, `agent`, is normalised by parse_lanes.to_claudit
        _note_agent_role(st, obj.get("profileName"))


def parse_kimi_code(file_key: str, blob: bytes, *, collection: CollectionPolicy = ALL_COLLECTIONS_ON) -> dict:
    from backend.lane_state import _KimiCodeState  # pylint: disable=import-outside-toplevel
    st = _KimiCodeState(file_key, collection=collection)
    for line_num, raw in enumerate(blob.splitlines(), 1):
        if not raw:
            continue
        try:
            obj = kimi_code_loads(raw)
        except JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue

        typ = obj.get("type")
        if typ == "metadata":
            _kc_event_ts(st, obj.get("created_at"))
            continue

        ts_dt = _kc_event_ts(st, obj.get("time"))
        _kc_dispatch(st, typ, line_num, ts_dt, obj)

    _attribute_tool_models(st)
    return _finish_parse(st, len(blob.splitlines()), st.prompt_ts)
