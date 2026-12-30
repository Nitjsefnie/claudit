"""Split a Claude request's usage from its advisor's."""
from __future__ import annotations

from backend.json_shape import as_dict, dict_list


def own_usage(usage: dict, model: object) -> tuple[dict, list[dict]]:
    """The request's own calls summed, since the top level is partial, and the advisor's."""
    iters = dict_list(usage.get("iterations"))
    if not iters:
        return usage, []
    own, advisors = [], []
    for call in iters:
        advised = (call.get("type") == "advisor_message"
                   and isinstance(call.get("model"), str) and call["model"] not in ("", model))
        (advisors if advised else own).append(call)
    out = {**usage, "iterations": own}
    if not own:
        return out, advisors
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
    return out, advisors


def advisor_events(advised: dict[object, tuple[dict, list[dict]]], taken: set[int]) -> list[dict]:
    """One event per call, on the first line from its own that holds no record."""
    events = []
    for asked, calls in advised.values():
        line = asked["line_num"]
        for n, call in enumerate(calls, 1):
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
