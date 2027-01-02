"""Parse Codex rollout JSONL into the shared per-file records/turns shape (SV-PARSER-SPEC).

Flat events and item_completed envelopes are both read. A CommandExecution item
repeats a response_item tool call and must not count twice.

Token snapshots are cumulative: each is differenced from the one before. The
first baseline is total - last, which leaves out a fork's inherited usage; a
counter that starts again is differenced from zero. Cached input and cache
writes are subsets of input. A token event names no model: it takes the last
declared one, and the first one where it precedes every declaration.
"""
from __future__ import annotations

from datetime import datetime
from operator import sub
from typing import TYPE_CHECKING

from backend.line_decoders import JSONDecodeError, codex_loads

from backend import pricing
from backend.codex_fork import (
    RolloutReader, begin_own_history, first_usage, head_scan, mark_replay, note_task, note_thread, own_turns)
from backend.parse_common import (_append_usage_record, _close_turn,
                                  _end_turn, _finish_parse,
                                  _mark_assistant_event, _nonempty_str,
                                  _note_agent_role,
                                  _to_dt,
                                  _turn_boundary)
from backend.json_shape import as_dict, as_list
from backend.flags import ALL_COLLECTIONS_ON, CollectionPolicy
from backend.codex_tool_rows import (  # pylint: disable=unused-import
    _codex_model, _codex_output_text, _diff_churn, _change_churn,
    _codex_command, _codex_dispatch_args, _codex_tool_call, _codex_tool_result, _codex_patch, end_calls)

if TYPE_CHECKING:
    from backend.lane_state import _CodexState


# The cumulative counter's fields, total_tokens last: Codex can raise that one
# alone, so a snapshot counts a request only if one of the others advances.
_CODEX_USAGE_KEYS = (
    "input_tokens", "cached_input_tokens", "cache_write_input_tokens",
    "output_tokens", "reasoning_output_tokens", "total_tokens",
)
_CODEX_ZERO_USAGE = dict.fromkeys(_CODEX_USAGE_KEYS, 0)


# Every top-level record type the format emits; the format's fingerprint.
RECORD_TYPES = frozenset({
    "session_meta", "turn_context", "event_msg", "response_item",
    "world_state", "compacted", "inter_agent_communication_metadata",
    "token_usage_record",
})


def _codex_record_uuid(st: _CodexState, request: object, line_num: int) -> str:
    """A request's identity, one in every file that repeats it: the thread that
    made it, and its cumulative total or, for a compaction, its response id.

    A session's threads share the session id, and their counters can meet. A
    fragment without session_meta knows no thread: its key is its own."""
    if not st.session_id:
        return f"{st.file_key}:{line_num}"
    return f"{st.owner or st.session_id}:{request}"


def _codex_usage(raw: dict) -> dict:
    return {k: int(raw.get(k) or 0) for k in _CODEX_USAGE_KEYS}


def _codex_counter_restarted(st: _CodexState, before: dict, total: dict, last: dict) -> bool:
    """Did the counter start again from zero at this snapshot's request?

    Its total is then that request's usage. A response that ended incomplete
    leaves no last usage: only a counter that fell or its usage record tells."""
    if not total["input_tokens"] or total == before:
        return False
    last = _codex_usage(last)
    if any(last.values()):
        return last == total
    if any(total[k] < before[k] for k in _CODEX_USAGE_KEYS):
        return True
    return (st.usage_record is not None
            and _codex_usage(as_dict(st.usage_record[2].get("usage"))) == total)


def _codex_less_cut(st: _CodexState, delta: dict, last: dict) -> dict:
    """The snapshot's own usage: a Codex that was not killed counts the cut requests too."""
    own = _codex_usage(last if st.usage_record is None else as_dict(st.usage_record[2].get("usage")))
    rest = delta
    for usage in reversed(st.cut):
        rest = {k: rest[k] - usage[k] for k in _CODEX_USAGE_KEYS}
        if rest == own or (st.usage_record is None and not any(rest.values())):
            return rest
    return delta


def _codex_token_count(st: _CodexState, line_num: int, ts: datetime | None,
                       payload: dict) -> None:
    """Book one billing record per real request."""
    info = as_dict(payload.get("info"))
    total = as_dict(info.get("total_token_usage"))
    if not total:
        return
    cumulative = _codex_usage(total)
    last = as_dict(info.get("last_token_usage"))
    if st.prev_usage is None:
        # The first snapshot minus its own request is what the file inherited.
        if st.base is not None or not any(last.values()):
            last = first_usage(st, line_num, cumulative, last)
        st.prev_usage = (_CODEX_ZERO_USAGE if total == last else
                         {k: cumulative[k] - int(last.get(k) or 0)
                          for k in _CODEX_USAGE_KEYS})
    elif (last.get("input_tokens") or 0) in (0, cumulative["input_tokens"]) and (
            _codex_counter_restarted(st, st.prev_usage, cumulative, last)):
        st.prev_usage = _CODEX_ZERO_USAGE
    delta = dict(zip(_CODEX_USAGE_KEYS,
                     map(sub, cumulative.values(), st.prev_usage.values())))
    st.prev_usage = cumulative
    if st.cut:
        delta = _codex_less_cut(st, delta, as_dict(info.get("last_token_usage")))
    # a duplicate or a snapshot that does not advance
    repeated = delta["input_tokens"] <= 0 and max(list(delta.values())[:-1]) <= 0
    searches = st.searches
    if repeated and not searches:
        return
    uuid = _codex_record_uuid(st, cumulative["total_tokens"], line_num)
    if repeated:
        _codex_bill_searches(st, line_num, ts, uuid, delta)
    else:
        st.usage_record = None
        st.cut.clear()
        _codex_book(st, line_num, ts, uuid, delta, len(searches) if searches else None,
                    st.lane_generation.bind() if st.lane_generation is not None else None)
    if searches:
        searches.clear()


def _codex_settle_inherited_searches(st: _CodexState) -> None:
    """Leave the searches pending where a fork's next thread begins to the thread before.

    Its file counts them: the last replayed request, which loses to the
    original, takes them, and without one no record does."""
    if st.searches and st.records:
        _codex_fold_searches(st.records[-1], len(st.searches))
    st.searches.clear()


def _codex_bill_searches(st: _CodexState, line_num: int, ts: datetime | None,
                         uuid: str, usage: dict) -> None:
    """Bill the searches pending at a snapshot that no request produced.

    Each books its own record; one without an id joins the record before it. A
    replay repeats either uuid, so its copies lose."""
    for line, search_id in st.searches:
        if search_id:
            _codex_book_aside(st, line, ts, f"{uuid}:{search_id}", usage, 1)
            if st.current_turn is not None:
                st.current_turn["status_lines"].pop()  # no context either
        elif st.records:
            _codex_fold_searches(st.records[-1], 1)
        else:
            _codex_book(st, line_num, ts, uuid, usage, 1)


def _codex_search(st: _CodexState, line_num: int, search_id: object, action: object) -> None:
    if as_dict(action).get("type") not in (None, "search"):
        return  # opening a page and finding in one cost no search fee
    if not search_id and 0 < st.fork_line < line_num:
        search_id = f"{st.thread_id or ''}:{line_num}"
    st.searches.append((line_num, str(search_id or "")))


def _codex_fold_searches(rec: dict, count: int) -> None:
    rec["web_search_requests"] = searches = (rec["web_search_requests"] or 0) + count
    rec["cost_usd"] = round(pricing.compute_cost(  # as _append_usage_record does
        rec["model"], fresh=rec["fresh_tokens"], output=rec["output_tokens"], eph5=0, eph1h=0,
        unsplit_create=rec["cache_creation_tokens"], read=rec["cache_read_tokens"],
        res=pricing.resolve(rec["model"], rec["ts"], rec["provider"]),
        adjustments=pricing.CostAdjustments(long_context=rec["long_context"],
                                            web_search_requests=searches)), 6)


def _codex_book(st: _CodexState, line_num: int, ts: datetime | None, uuid: str,
                usage: dict, web_search_requests: int | None = None,
                generation_s: float | None = None) -> None:
    # Cached and cache-write input are subsets of input_tokens, each billed at its own rate.
    total_in = max(0, usage["input_tokens"])
    read = max(0, usage["cached_input_tokens"])
    create = max(0, usage["cache_write_input_tokens"])
    fresh = max(0, total_in - read - create)
    # a subset of output, never added to the cost
    reasoning = max(0, usage["reasoning_output_tokens"])

    # The long-context meter belongs to the model's rate card: a subscription's
    # rollout is billed as an API call too.
    _append_usage_record(
        st, line_num, ts,
        uuid,
        _codex_model(st.model),
        (fresh, create, read, max(0, usage["output_tokens"])),
        reasoning=reasoning,
        long_context=(total_in > pricing.long_context_threshold(st.model)),
        web_search_requests=web_search_requests, generation_s=generation_s,
    )


def _codex_book_aside(st: _CodexState, line_num: int, ts: datetime | None, uuid: str,
                      usage: dict, web_search_requests: int | None = None) -> None:
    """Book a record that is no reply: the turn keeps its anchor and text."""
    kept = st.pending_turn_begin_ts, st.first_assistant_event_ts, st.reply_chars
    _codex_book(st, line_num, ts, uuid, usage, web_search_requests)
    st.pending_turn_begin_ts, st.first_assistant_event_ts, st.reply_chars = kept
    st.records[-1] |= {"reply_latency_s": None, "text_chars": 0}


def _codex_rate_limit(st: _CodexState, line_num: int, ts: datetime | None,
                      payload: dict) -> None:
    """Book each reported rate-limit condition once; its values are no fixed vocabulary, so they are kept as text."""
    rl = as_dict(payload.get("rate_limits"))
    kind = rl.get("rate_limit_reached_type")
    if not kind and not rl.get("spend_control_reached"):
        st.last_rl_kind = None
        return
    key = str(kind) if kind else "spend_control_reached"
    if key == st.last_rl_kind:
        return
    st.last_rl_kind = key
    primary = as_dict(rl.get("primary"))
    st.rate_limit_hits.append({
        "line": line_num,
        "ts": ts.isoformat() if ts is not None else "",
        "content": (
            f"{key} (plan={rl.get('plan_type')}, "
            f"primary {primary.get('used_percent')}% of "
            f"{primary.get('window_minutes')}m window)"
        )[:500],
    })


def _codex_session_role(payload: dict) -> str | None:
    """A subagent's role: `agent_role`, or `source.subagent.thread_spawn`'s; a main rollout has neither."""
    role = _nonempty_str(payload.get("agent_role"))
    if role:
        return role
    source = payload.get("source")
    subagent = source.get("subagent") if isinstance(source, dict) else None
    spawn = (subagent.get("thread_spawn")
             if isinstance(subagent, dict) else None)
    return (_nonempty_str(spawn.get("agent_role"))
            if isinstance(spawn, dict) else None)


def _codex_item_completed(st: _CodexState, line_num: int,
                          ts: datetime | None, payload: dict) -> None:
    """Route item_completed by item.type.

    A file uses either the flat or the enveloped spelling, so reading both counts
    nothing twice. CommandExecution adds only a failure to its tool call. UserMessage,
    SubAgentActivity, ContextCompaction, Extension, ImageView and
    CollabAgentToolCall count nothing in either spelling.
    """
    item = as_dict(payload.get("item"))
    itype = item.get("type")
    clock = st.lane_generation
    if clock is not None and itype in ("AgentMessage", "Reasoning"):
        clock.response_line(ts)
    if itype == "FileChange":
        _codex_patch(st, line_num, ts, item.get("status") == "completed",
                     item.get("changes"), payload.get("turn_id"), item.get("id"))
    elif itype == "AgentMessage":
        st.reply_chars += len(_codex_item_text(item))
        _mark_assistant_event(st, ts)
    elif itype == "CommandExecution":
        _codex_command(st, item, payload.get("started_at_ms"))
    elif itype == "Reasoning":
        _mark_assistant_event(st, ts)


def _codex_item_text(item: dict) -> str:
    """An item's content chunks are typed "Text", a response_item's "text": the field is read, not the type."""
    parts = []
    content = as_list(item.get("content") or [])
    for chunk in content:
        if isinstance(chunk, dict) and chunk.get("text"):
            parts.append(str(chunk["text"]))
    return "\n".join(parts)


def _codex_event_msg(st: _CodexState, ptype: str, line_num: int,
                     ts: datetime | None, payload: dict) -> None:
    if ptype == "token_count":
        _codex_rate_limit(st, line_num, ts, payload)
        _codex_token_count(st, line_num, ts, payload)
    elif ptype == "task_started":
        _codex_book_cut(st)  # before the owner and the turn change
        end_calls(st, ts, *st.open_calls)
        if st.lineage and note_task(st, line_num, payload.get("started_at")):
            _codex_settle_inherited_searches(st)
        _turn_boundary(st, line_num, ts)
    elif ptype in ("task_complete", "turn_aborted"):
        _codex_book_cut(st)
        _end_turn(st, line_num, ts)
    elif ptype == "agent_message":
        if st.lane_generation is not None:
            st.lane_generation.response_line(ts)
        # repeats response_item/message's assistant text, which is not counted
        st.reply_chars += len(str(payload.get("message") or ""))
        _mark_assistant_event(st, ts)
    elif ptype == "agent_reasoning":
        if st.lane_generation is not None:
            st.lane_generation.response_line(ts)
        # older rollouts' spelling of reasoning
        _mark_assistant_event(st, ts)
    elif ptype == "patch_apply_end":
        _codex_patch(st, line_num, ts, bool(payload.get("success")),
                     payload.get("changes"), payload.get("turn_id"), payload.get("call_id"))
    elif ptype == "item_completed":
        _codex_item_completed(st, line_num, ts, payload)
    else:
        _codex_rare_event(st, ptype, line_num, payload)


def _codex_declared_model(st: _CodexState, line_num: int, model: object) -> None:
    if model:
        st.model = str(model)
        if st.undated and st.lineage and begin_own_history(st, line_num):
            _codex_settle_inherited_searches(st)


def _codex_rare_event(st: _CodexState, ptype: str, line_num: int, payload: dict) -> None:
    if ptype == "thread_settings_applied":
        settings = as_dict(payload.get("thread_settings"))
        tier = _nonempty_str(settings.get("service_tier"))
        st.service_tier = None if tier == "default" else tier
        _codex_declared_model(st, line_num, settings.get("model"))
    elif ptype == "web_search_end":
        # A standalone web.run search: its end event is the only record. A
        # hosted web_search_call writes none, so any other id adds nothing.
        call_id = str(payload.get("call_id") or "")
        if call_id.startswith("exec-") or call_id in st.web_run_calls:
            _codex_search(st, line_num, call_id, payload.get("action"))


def _codex_compaction(st: _CodexState, rtype: str, line_num: int,
                      ts: datetime | None, payload: dict) -> None:
    """No token_count reports a compaction: book its token_usage_record."""
    if rtype == "token_usage_record":
        _codex_book_cut(st)
        st.usage_record = (line_num, ts, payload, (st.model, st.service_tier))
    elif st.usage_record is not None and st.usage_record[0] == line_num - 1:
        _codex_book_usage_record(st)


def _codex_book_usage_record(st: _CodexState, searches: int | None = None) -> None:
    """Book the pending token_usage_record by itself, at the model and tier of its line."""
    if st.usage_record is None:
        return
    rec_line, rec_ts, rec, rates = st.usage_record
    st.usage_record = None
    usage = _codex_usage(as_dict(rec.get("usage")))
    if not any(usage.values()):
        return
    response_id = rec.get("response_id")
    current = st.model, st.service_tier
    st.model, st.service_tier = rates
    _codex_book_aside(st, rec_line, rec_ts,
                      _codex_record_uuid(st, response_id, rec_line) if response_id
                      else f"{st.file_key}:{rec_line}", usage, searches)
    st.model, st.service_tier = current


def _codex_book_cut(st: _CodexState) -> None:
    """Book a request without a token_count: later totals leave it out if Codex was killed."""
    if st.usage_record is not None:
        st.cut.append(_codex_usage(as_dict(st.usage_record[2].get("usage"))))
        _codex_book_usage_record(st, len(st.searches) or None)
        st.searches.clear()


def _codex_response_item(st: _CodexState, ptype: str, line_num: int,
                         ts: datetime | None, payload: dict) -> None:
    clock = st.lane_generation
    if ptype in ("custom_tool_call", "function_call"):
        if clock is not None:
            clock.response_line(ts)
        _codex_tool_call(st, line_num, ts, payload)
        _mark_assistant_event(st, ts)
    elif ptype == "web_search_call":
        if clock is not None:
            clock.response_line(ts)
        _codex_search(st, line_num, payload.get("id"), payload.get("action"))
        _mark_assistant_event(st, ts)
    elif ptype in ("reasoning", "local_shell_call"):
        if clock is not None:
            clock.response_line(ts)
        # no tool row, but the reply can begin here
        _mark_assistant_event(st, ts)
    elif ptype in ("custom_tool_call_output", "function_call_output"):
        if clock is not None:
            clock.anchor_line(ts)
        _codex_tool_result(st, ts, payload)
    elif ptype == "message" and clock is not None:
        role = payload.get("role")
        if role == "user":
            clock.anchor_line(ts)
        elif role == "assistant":
            clock.response_line(ts)
    elif ptype == "agent_message" and clock is not None:
        clock.response_line(ts)


def _codex_dispatch(st: _CodexState, rtype: str, line_num: int,
                    ts: datetime | None, payload: dict) -> None:
    if rtype == "event_msg":
        _codex_event_msg(st, str(payload.get("type") or ""),
                         line_num, ts, payload)
    elif rtype == "response_item":
        _codex_response_item(st, str(payload.get("type") or ""),
                             line_num, ts, payload)
    elif rtype == "turn_context":
        _codex_declared_model(st, line_num, payload.get("model"))
    elif rtype == "session_meta":
        # First one wins: a later one belongs to a replayed ancestor.
        if st.session_id is None and payload.get("session_id"):
            st.session_id = str(payload["session_id"])
        note_thread(st, payload)
        # An ancestor's role must not become the fork's.
        if _nonempty_str(payload.get("id")) == st.thread_id:
            _note_agent_role(st, _codex_session_role(payload))
    elif rtype in ("token_usage_record", "compacted"):
        _codex_compaction(st, rtype, line_num, ts, payload)
    # world_state and inter_agent_communication_metadata have no consequence.
    # mcp_tool_call_end is the server side of a tool call already counted, under another call_id.


def parse(file_key: str, blob: bytes, *, collection: CollectionPolicy = ALL_COLLECTIONS_ON,
          read_rollout: RolloutReader | None = None) -> dict:
    from backend.lane_state import _CodexState  # pylint: disable=import-outside-toplevel
    lines = blob.splitlines()
    st = _CodexState(file_key, collection=collection, lines=lines, read_rollout=read_rollout)
    st.model = head_scan(blob)
    st.undated = b'"started_at"' not in blob

    for line_num, raw in enumerate(lines, 1):
        if not raw:
            continue
        try:
            obj = codex_loads(raw)
        except JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        payload = as_dict(obj.get("payload"))

        ts_dt = _to_dt(obj.get("timestamp"))
        if ts_dt is not None and st.first_event_ts is None:
            st.first_event_ts = ts_dt

        _codex_dispatch(st, str(obj.get("type") or ""), line_num, ts_dt, payload)

    _codex_book_cut(st)
    if st.fork_line:
        _close_turn(st, len(lines), None)
        st.turns = own_turns(st.turns, st.fork_line)
    out = _finish_parse(st, len(lines))
    mark_replay(out, st.fork_line)
    return out
