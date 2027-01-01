"""A request's own usage, that of an advisor or a model that declined, and its WebSearch fees."""
from __future__ import annotations

from backend.json_shape import as_dict, dict_list

# https://platform.claude.com/docs/en/build-with-claude/refusals-and-fallback/pricing
BILLED_DECLINES = {"bio", "frontier_llm", "reasoning_extraction"}


def own_usage(usage: dict, model: object) -> tuple[dict, list[dict]]:
    iters = dict_list(usage.get("iterations"))
    if not iters:
        return usage, []
    own, others = [], []
    for call in iters:
        other = isinstance(call.get("model"), str) and call["model"] not in ("", model)
        (others if other else own).append(call)
    out = {**usage, "iterations": own}
    if not own:
        return out, others
    for k in ("input_tokens", "cache_creation_input_tokens",
              "cache_read_input_tokens", "output_tokens"):
        out[k] = sum((i.get(k) or 0) for i in own)
    for k in ("cache_creation", "server_tool_use"):
        merged: dict[str, int] = {}
        for i in own:
            for nk, nv in as_dict(i.get(k)).items():
                if isinstance(nv, int):
                    merged[nk] = merged.get(nk, 0) + nv
        if merged:
            out[k] = merged
    return out, others


def _count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def add_searches(asked: dict[str, dict], counts: dict[str, object]) -> None:
    """WebSearch runs in a request no line records; only its result names the searches."""
    for call_id, count in counts.items():
        if call_id in asked and _count(count):
            usage = asked[call_id]["usage"]
            server = as_dict(usage.get("server_tool_use"))
            usage["server_tool_use"] = {**server, "web_search_requests": _count(count) + _count(server.get("web_search_requests"))}


def note_others(noted: dict[object, tuple[dict, list[dict], list]], key: object, asked: dict,
                calls: list[dict], content: object) -> None:
    """Keep the first line, the last calls and the models billed for a decline."""
    asked, _, billed = noted.get(key, (asked, calls, []))
    for block in dict_list(content):
        if block.get("type") == "fallback" and as_dict(block.get("trigger")).get("category") in BILLED_DECLINES:
            billed.append(as_dict(block.get("from")).get("model"))
    noted[key] = (asked, calls, billed)


def other_events(noted: dict[object, tuple[dict, list[dict], list]], taken: set[int]) -> list[dict]:
    """One event per billed call, each on a free line."""
    events = []
    for asked, calls, billed in noted.values():
        line = asked["line_num"]
        answered = [call["model"] for call in calls if call.get("output_tokens")]
        for n, call in enumerate(calls, 1):
            if call.get("type") != "advisor_message" and call["model"] not in answered + billed:
                continue
            while line in taken:
                line += 1
            taken.add(line)
            events.append({
                "line_num": line,
                "uuid": f"{asked['uuid']}:{n}" if asked["uuid"] else None,
                "request_id": asked["request_id"],
                "ts": asked["ts"],
                "model": call["model"],
                "provider": asked["provider"],
                "usage": call,
            })
    return events
