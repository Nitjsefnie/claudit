"""Parse one JSONL into records and context turns.

Lines of one request are max-merged within the file; ingest settles uuids across files.
A change of parser semantics needs PARSER_VERSION, one of rates PRICING_VERSION.
"""
from __future__ import annotations

from bisect import bisect
from collections import Counter

from backend.line_decoders import JSONDecodeError, claude_loads

from backend import parse_collection, parse_lanes, parse_tool_rows
from backend.codex_fork import RolloutReader, mark_replay
from backend.flags import ALL_COLLECTIONS_ON, CollectionPolicy
from backend.parse_tool_rows import (  # pylint: disable=unused-import
    _content_metrics, _tool_use_row, _tool_churn, _tool_access,
    _dispatch_args, _dispatch_name, _resolve_tool_errors, _line_count,
    READ_TOOLS, WRITE_TOOLS, DISPATCH_TOOLS)
from backend.agent_types import canonical_agent_type
from backend.constants import (DEFAULT_AGENT_TYPE, INTERRUPT_MARKER)
from backend.tool_errors import (ERROR_KIND_FAILED,  # pylint: disable=unused-import
                                 ERROR_KIND_REJECTED,  # pylint: disable=unused-import
                                 ERROR_KIND_TOOL_ERROR, ERROR_TEXT_MAX,
                                 _classify_error, _flatten_result_text,
                                 _pg_text, _result_size)
from backend.turn_flags import TurnWindow
from backend.ctx_turns import _build_ctx_turns
from backend.prompt_gate import _is_prompt_text
from backend.parse_common import _to_dt, iter_lines, resolve_cache_writes
from backend.parse_lanes import LANE_PARSERS, sniff_format, to_claudit
from backend.rereads import resolve_rereads
from backend.instruction_files import InstructionFiles, context_fields
from backend.json_shape import as_dict
from backend.parse_projection import project_records
from backend.usage_calls import add_searches, note_others, other_events, own_usage
from backend.reply_timing import GenerationTiming, ReplyTiming, failed_attempt
from backend.error_records import assistant_text, error_row, is_account_cap


def _merge_usage_max(existing, incoming):
    if existing is None:
        return incoming
    if incoming is None:
        return existing
    if isinstance(existing, (int, float)) and isinstance(incoming, (int, float)):
        return max(existing, incoming)
    if isinstance(existing, dict) and isinstance(incoming, dict):
        out = dict(existing)
        for k, v in incoming.items():
            out[k] = _merge_usage_max(out.get(k), v) if k in out else v
        return out
    return existing


def _merge_key(obj: dict, msg: dict) -> str:
    """The merge key of an assistant line; '' leaves it unmerged.

    Claude Code writes a line per content block, and the lines of one message share its
    requestId. Other endpoints (Z.ai) write none, so their shared message.id serves,
    prefixed so that it cannot equal a requestId.
    """
    req_id = obj.get("requestId", "") or ""
    if req_id:
        return req_id
    msg_id = msg.get("id")
    return f"msg:{msg_id}" if isinstance(msg_id, str) and msg_id else ""


class _LineWalk:

    def __init__(self, file_key: str, collection: CollectionPolicy = ALL_COLLECTIONS_ON) -> None:
        self.collect = parse_collection.parse_collection(collection)
        self.window = TurnWindow() if self.collect.turn_context else None
        self.file_key = file_key
        self.seen_request: dict[str, dict] = {}
        self.records_in_order: list[dict] = []
        # Merge key or line -> usage_calls.note_others' entry.
        self.others: dict[object, tuple[dict, list[dict], list]] = {}
        self.user_text_lines: list[int] = []
        # Per-prompt timestamps, index-aligned with user_text_lines.
        self.user_text_ts: list[str | None] = []
        # isMeta text is harness-written: a prompt only as a typed command's expansion.
        self.counts_prompt = True
        self.after_command = False
        self.rate_limit_hits: list[dict] = []
        self.api_errors: list[dict] = []
        self.tool_uses: list[dict] = []
        self.seen_tool_ids: set[str] = set()
        # The next three are by tool call id and settle the calls after the line walk.
        self.tool_result_is_error: dict[str, bool] = {}
        self.tool_result_text: dict[str, str] = {}
        # Failures included: their text also fills context.
        self.tool_result_chars: dict[str, int] = {}
        self.tool_result_patch: dict[str, list] = {}
        # WebSearch call id -> the request that made it, and the searches its result names.
        self.search_calls: dict[str, dict] = {}
        self.search_counts: dict[str, object] = {}
        # Non-interrupt user text anchors latency; interrupts, failed attempts and replies clear it.
        self.reply_timing = ReplyTiming()
        self.generation_timing = GenerationTiming() if collection.enabled("generation_speed") else None
        # A UUID on an earlier, different line is a replay; neither clock moves.
        self.seen_user_uuids: dict[str, int] = {}
        # Per-file attribution; resolve_agent_type defines precedence.
        self.attribution_agents: Counter[str] = Counter()
        self.agent_setting: str | None = None

    def observe_metadata(self, obj: dict, kind: str) -> None:
        if self.window is not None:
            self.window.observe(obj)
        if kind == "agent-setting":
            name = obj.get("agentSetting")
            if isinstance(name, str) and name:
                self.agent_setting = name
        else:
            attribution = obj.get("attributionAgent")
            if isinstance(attribution, str) and attribution:
                self.attribution_agents[attribution] += 1

    def handle_user_text(
        self, text: str, line_num: int, ts_str: str, mutate_anchor: bool = True
    ) -> None:
        """A replay (``mutate_anchor=False``) counts as a prompt but never moves the anchor."""
        if not text.strip():
            return
        stripped = text.lstrip()
        if stripped.startswith(INTERRUPT_MARKER):
            if mutate_anchor:
                self.reply_timing.clear()
            return
        if not _is_prompt_text(text):
            if mutate_anchor:
                self.reply_timing.anchor(_to_dt(ts_str))
            return
        self._count_prompt(line_num, ts_str, mutate_anchor)

    def _count_prompt(self, line_num: int, ts_str: str,
                      mutate_anchor: bool) -> None:
        """Injected text, for which ``counts_prompt`` is false, moves the anchor but is no prompt."""
        ts_dt = _to_dt(ts_str)
        if self.counts_prompt:
            self.user_text_lines.append(line_num)
            self.user_text_ts.append(ts_dt.isoformat() if ts_dt is not None else None)
        if mutate_anchor:
            self.reply_timing.anchor(ts_dt)

    def leave_copies(self, records: list[dict], copied_to: int) -> list[dict]:
        """The fork's own records. A copied prompt counts for the session it was typed in."""
        copied = bisect(self.user_text_lines, copied_to)
        del self.user_text_lines[:copied], self.user_text_ts[:copied]
        return [rec for rec in records if rec["line_num"] > copied_to]

    def handle_rate_limit(self, obj: dict, line_num: int) -> bool:
        """Book an API error, and a rate-limit hit when it is an account cap.

        True when the record is done with: a rate-limit error carries no usage. Any other error
        is read on as a message line. error="rate_limit" IS the signal of a hit; is_account_cap
        reads the text only to drop the 429 per minute, which is retried.
        """
        if obj.get("isApiErrorMessage") is not True or obj.get("type", "") != "assistant":
            return False
        if self.collect.api_errors:
            self.api_errors.append(error_row(obj, line_num))
        if obj.get("error") != "rate_limit":
            return False
        message = as_dict(obj.get("message"))
        joined = assistant_text(obj)
        if is_account_cap(joined):
            ts = _to_dt(obj.get("timestamp"))
            self.rate_limit_hits.append({
                "line": line_num,
                "ts": ts.isoformat().replace("+00:00", "Z") if ts is not None else "",
                "content": joined[:500],
            })
        # An error is an answer too: it ends an open latency window.
        self.reply_timing.consume(obj)
        if self.generation_timing:
            self.generation_timing.observe(obj, message)
        return True

    def handle_message_line(self, obj: dict, msg: dict, line_num: int) -> None:
        role = msg.get("role")
        if role == "user":
            self.handle_user_line(obj, msg, line_num)
        elif role == "assistant":
            self.handle_assistant_line(obj, msg, line_num)

    def handle_user_line(self, obj: dict, msg: dict, line_num: int) -> None:
        uuid = obj.get("uuid") or ""
        is_replay = False
        if uuid:
            first_line = self.seen_user_uuids.get(uuid)
            if first_line is None:
                self.seen_user_uuids[uuid] = line_num
            elif first_line != line_num:
                is_replay = True
        mutate_anchor = not is_replay

        content = msg.get("content")
        ts_str = obj.get("timestamp", "") or ""
        summary = obj.get("isCompactSummary") is True
        is_meta = summary or obj.get("isMeta") is True
        self.counts_prompt = not summary and (self.after_command or not is_meta)
        # Claude Code writes a typed command's record as string content.
        self.after_command = not is_meta and isinstance(content, str) and "<command-name>" in content
        if isinstance(content, str) and content.strip():
            self.handle_user_text(
                content, line_num, ts_str, mutate_anchor=mutate_anchor
            )
        elif isinstance(content, list):
            self._handle_user_blocks(content, line_num, ts_str, mutate_anchor, obj.get("toolUseResult"))

    def _handle_user_blocks(self, blocks, line_num: int, ts_str: str,
                            mutate_anchor: bool, result: object) -> None:
        """A record is ONE prompt at most, by a text block that passes the gate or an image
        block; an image inside a tool_result never counts. An interrupt marker clears the
        latency anchor.
        """
        saw_human = False
        saw_text = False
        for blk in map(as_dict, blocks):
            btype = blk.get("type")
            if btype == "tool_result":
                self._note_tool_result(blk, result)
            elif btype == "text":
                text = blk.get("text", "") or ""
                if isinstance(text, str) and text.strip():
                    if text.lstrip().startswith(INTERRUPT_MARKER):
                        if mutate_anchor:
                            self.reply_timing.clear()
                    else:
                        saw_text = True
                        saw_human = saw_human or _is_prompt_text(text)
            elif btype == "image":
                saw_human = True
        if saw_human:
            self._count_prompt(line_num, ts_str, mutate_anchor)
        elif saw_text and mutate_anchor:
            self.reply_timing.anchor(_to_dt(ts_str))

    def _note_tool_result(self, blk, result: object) -> None:
        parse_tool_rows.note_tool_result(
            blk, self.tool_result_is_error, self.tool_result_text,
            self.tool_result_chars, self.collect.context_intake,
            result, self.tool_result_patch)
        if isinstance(result, dict) and "searchCount" in result:
            self.search_counts[str(blk.get("tool_use_id"))] = result["searchCount"]

    def handle_assistant_line(self, obj: dict, msg: dict,
                              line_num: int) -> None:
        usage = msg.get("usage")
        # Before any early return: each block of the assistant ends the latency window, also in
        # a record that gets no row.
        reply_latency_s = self.reply_timing.consume(obj)
        generation = self.generation_timing.observe(obj, msg) if self.generation_timing else None
        if not isinstance(usage, dict) or not usage:
            return
        usage, others = own_usage(usage, msg.get("model"))
        # Claude Code writes these stubs after `/exit` and for interrupted answers, with zero
        # usage and no requestId. At the end of a file one would become the last usage of the
        # ctx_turns walk, whose input>0 filter then leaves ctx_turns empty.
        if (msg.get("model") or "") == "<synthetic>":
            return

        text_chars, msg_tool_uses = _content_metrics(
            msg, str(obj.get("cwd", "") or ""), self.collect
        )
        req_id = obj.get("requestId", "") or ""
        merge_key = req_id or _merge_key(obj, msg)
        ts_str = obj.get("timestamp", "") or ""
        existing = self.seen_request.get(merge_key) if merge_key else None
        ev = {
            "line_num": line_num,
            "uuid": obj.get("uuid") or None,
            "request_id": req_id,
            "ts": ts_str,
            "model": msg.get("model") or None,  # no placeholder: parse_file refuses a None model
            "usage": dict(usage),
            "text_chars": text_chars,
            "reply_latency_s": reply_latency_s,
            "generation": generation,
            # Only a reply's CLOSING line carries stop_reason; NULL = never closed.
            "stop_reason": None,
            "effort": None,
            # The serving host (OpenRouter), or the fast tier.
            "provider": _provider(msg),
        }
        if self.collect.request_metadata:
            ev["stop_reason"] = msg.get("stop_reason") or None
            ev["effort"] = obj.get("effort") or None
        if self.window is not None and existing is None:
            ev["turn_flags"], ev["turn_tool_results"], ev["cli_version"] = self.window.take(obj)  # live list: a later prompt_snapshot amends it in place (turn_flags.TurnWindow)
        if existing is not None:
            existing["usage"] = _merge_usage_max(existing["usage"], usage)
            if ev["stop_reason"] is not None:
                existing["stop_reason"] = ev["stop_reason"]
            if existing["provider"] is None:
                existing["provider"] = ev["provider"]
            # A streamed response is logged as it grows: the largest sample is its size.
            if text_chars > existing.get("text_chars", 0):
                existing["text_chars"] = text_chars
        else:
            if merge_key:
                self.seen_request[merge_key] = ev
            self.records_in_order.append(ev)

        if others:
            note_others(self.others, merge_key or line_num, ev, others, msg.get("content"))
        # With the line's own model, not the merged record's.
        self._record_tool_uses(
            msg_tool_uses, existing or ev, line_num, ts_str,
            ev["model"],
        )

    def _record_tool_uses(self, msg_tool_uses: list, request: dict,
                          line_num: int, ts_str: str, model: str) -> None:
        # Deduped on the block's id, without one on (req, line, idx).
        for tu in msg_tool_uses:
            tu_key = tu["tool_use_id"] or f"{request['request_id']}:{line_num}:{tu['idx']}"
            if tu_key in self.seen_tool_ids:
                continue
            self.seen_tool_ids.add(tu_key)
            if tu["tool_name"] == "WebSearch":
                self.search_calls[tu_key] = request
            # In small batches: CPython builds a dict of more than 15 fields one MAP_ADD
            # at a time.
            self.tool_uses.append({
                "file_key": self.file_key,
                "line_num": line_num,
                "idx": tu["idx"],
                "ts": _to_dt(ts_str),
                "tool_name": tu["tool_name"],
                "model": model,
                "tool_use_id": tu["tool_use_id"],
                "command": tu["command"],  # popped after the line walk
                "is_error": None,  # filled after the line walk
                "error_kind": None,  # filled after the line walk
                "error_text": None,  # filled after the line walk
                "lines_added": tu["lines_added"],
                "lines_deleted": tu["lines_deleted"],
                "agent_type": tu["agent_type"],
            } | {
                "agent_model": tu["agent_model"],
                "dispatch_prompt_chars": tu["dispatch_prompt_chars"],
                "dispatch_brief_ref": tu["dispatch_brief_ref"],
                "dispatch_name": tu["dispatch_name"],
                "read_kind": tu["read_kind"],
                "read_targets": tu["read_targets"],
                "write_targets": tu["write_targets"],
                "result_chars": None, "is_reread": None,  # filled after the line walk
                "is_noop": tu["is_noop"],
            })


def _provider(msg: dict) -> str | None:
    """The host an OpenRouter request names, else "fast" for one Claude ran in fast mode."""
    value = msg.get("provider")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return "fast" if as_dict(msg.get("usage")).get("speed") == "fast" else None


def is_copied(obj: dict) -> bool:
    """Is the line one that /branch or --fork-session copied from the session it continues?

    An answer names the session that made it from about version 2.1.335 on; before, /branch
    marked its copies alone. All lines up to the last one so marked are copies."""
    maker = obj.get("requestSessionId")
    return bool(obj.get("forkedFrom")) or bool(maker) and maker != obj.get("sessionId")


def _copied_to(blob: bytes) -> int:
    """The last copied line's number, or 0. Apart from the line walk, whose cost every file pays."""
    for line_num, raw in reversed(list(enumerate(iter_lines(blob), 1))):
        if b'"requestSessionId"' in raw or b'"forkedFrom"' in raw:
            try:
                obj = claude_loads(raw)
            except JSONDecodeError:
                continue
            if isinstance(obj, dict) and is_copied(obj):
                return line_num
    return 0


def resolve_agent_type(walk: _LineWalk) -> str:
    """The file's agent role, never None.

    The most frequent attributionAgent, else the profile selected with --agent, else
    DEFAULT_AGENT_TYPE, which therefore holds leads and unattributed subagents alike. Per
    file, since leads and subagents have separate files.
    """
    if walk.attribution_agents:
        return canonical_agent_type(walk.attribution_agents.most_common(1)[0][0])
    return canonical_agent_type(walk.agent_setting) if walk.agent_setting else DEFAULT_AGENT_TYPE


def _mark_copies(parsed: dict, copied_to: int) -> dict:
    """Flag the rows of a fork's copied lines, its first `copied_to`."""
    mark_replay(parsed, copied_to + 1)
    # Another model's call can stand on a later line than the request it belongs to.
    copies = {rec["uuid"] for rec in parsed["records"] if rec["is_replay"]}
    for rec in parsed["advisors"]:
        rec["is_replay"] = (rec["uuid"] or "").rpartition(":")[0] in copies
    return parsed


def _parse_claude(file_key: str, blob: bytes, collection: CollectionPolicy = ALL_COLLECTIONS_ON) -> dict:
    walk = _LineWalk(file_key, collection)
    files = InstructionFiles() if walk.collect.context_intake else None
    copied_to = _copied_to(blob) if b'"requestSessionId"' in blob or b'"forkedFrom"' in blob else 0
    for line_num, raw in enumerate(iter_lines(blob), 1):
        if not raw:
            continue
        try:
            obj = claude_loads(raw)
        except JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue

        kind = obj.get("type", "")
        walk.observe_metadata(obj, kind)
        if kind == "system" and obj.get("subtype") == "api_error":
            failed_attempt(walk.reply_timing, walk.generation_timing)
            if walk.collect.api_errors:
                walk.api_errors.append(error_row(obj, line_num))
        if kind not in ("user", "assistant"):
            if kind == "attachment" and files:
                files.observe(obj, line_num)
            continue
        if walk.handle_rate_limit(obj, line_num):
            continue

        if kind == "user" and walk.generation_timing:
            walk.generation_timing.observe_user(obj, line_num)
        walk.handle_message_line(obj, as_dict(obj.get("message")), line_num)

    _resolve_tool_errors(walk.tool_uses, walk.tool_result_is_error,
                         walk.tool_result_text, walk.tool_result_chars,
                         error_text=walk.collect.error_text, patches=walk.tool_result_patch)
    if walk.collect.context_intake:
        resolve_rereads(walk.tool_uses)
    add_searches(walk.search_calls, walk.search_counts)
    records = project_records(file_key, walk.records_in_order)
    ctx_turns = _build_ctx_turns(walk.leave_copies(records, copied_to) if copied_to else records, walk.user_text_lines)
    others = project_records(file_key, other_events(
        walk.others, {rec["line_num"] for rec in records})) if walk.others else []

    parsed = {
        "records": records,
        "advisors": others,
        "ctx_turns": ctx_turns,
        "turn_count": len(ctx_turns) if walk.collect.file_extras else None,
        # Without injected text and interrupt markers, answered or not.
        "prompt_count": len(walk.user_text_lines) if walk.collect.file_extras else None,
        # Has no counterpart in the browser parser, which knows no ranges.
        "prompt_ts": walk.user_text_ts,
        # With suppressed models, which ingest purges later: the only trace that a session
        # changed lanes.
        "models": parse_collection.collected_models(records + others) if walk.collect.file_extras else None,
        "rate_limit_hits": walk.rate_limit_hits,
        "api_errors": walk.api_errors,
        "tool_uses": walk.tool_uses,
        "agent_type": resolve_agent_type(walk),
        "agent_type_in_band": bool(walk.attribution_agents
                                   or walk.agent_setting),
    } | context_fields(blob, files)
    return _mark_copies(parsed, copied_to) if copied_to else parsed


def parse_file(file_key: str, blob: bytes, *, collection: CollectionPolicy = ALL_COLLECTIONS_ON,
               read_rollout: RolloutReader | None = None) -> dict:
    """Parse a transcript of any supported format into the shared per-file result.

    The Codex and Kimi lanes get there through parse_lanes.to_claudit. agent_type_in_band is
    for agent_sidecar, read_rollout for codex_fork.
    """
    fmt = sniff_format(blob)
    codex = {"read_rollout": read_rollout} if read_rollout and fmt == "codex" else {}
    parsed = (_parse_claude(file_key, blob, collection) if fmt == "claude" else
              to_claudit(LANE_PARSERS[fmt](file_key, blob, collection=collection, **codex),
                         fmt, collection=collection))
    if "cache_write_tokens" not in collection.disabled:
        resolve_cache_writes(parsed["records"])
    # Only now: another model's context is no step between two of the session's.
    for rec in parsed.pop("advisors", ()):
        resolve_cache_writes([rec])
        parsed["records"].append(rec)
    parse_lanes.refuse_unattributed(parsed, fmt, file_key)
    parsed["transcript_format"] = fmt
    return parse_collection.mask_collected_fields(parsed, collection)
