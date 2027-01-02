"""Dashboard row folds and shared-payload projection."""
from __future__ import annotations

from backend import flags, pricing
from backend.api_common import _accumulate_row_buckets, _iso, _stored_factors
from backend.feature_payloads import HOURLY_CACHE_FACTORS, project_dashboard


# The hourly SELECT's token columns, after its 9 grain columns. Named
# here so the unpack does not spend one local per column.
_HOURLY_TOKEN_KEYS = (
    "input_tokens",
    "output_tokens",
    "cache_5m_tokens",
    "cache_1h_tokens",
    "cache_unsplit_tokens",
    "cache_read_tokens",
    # A SUBSET of output_tokens (the API reports it under
    # usage.output_tokens_details), so it is declared as a token type for
    # its own panel but never summed into a total or priced.
    "thinking_tokens",
)


def _cost_split(entry: dict, hour, factors) -> list[float]:
    """The row's cost by kind of token as /api/cache folds it: fresh input, 5m and 1h cache
    writes (those of no stated TTL at 1h), cache reads, output. A search fee is in none."""
    eph5, eph1h = entry["cache_5m_tokens"], entry["cache_1h_tokens"]
    tokens = {"fresh": entry["input_tokens"], "eph5": eph5, "eph1h": eph1h,
              "cache_create": eph5 + eph1h + entry["cache_unsplit_tokens"],
              "cache_read": entry["cache_read_tokens"], "output": entry["output_tokens"]}
    split = dict.fromkeys(("fresh", "create_5m", "create_1h", "read", "output", "web_search"), 0.0)
    _accumulate_row_buckets(
        {"_buckets": split}, pricing.resolve(entry["model"], hour, entry["provider"]), tokens,
        entry["long_context"], entry["cost_usd"], factors=_stored_factors(*factors) if entry["long_context"] else None)
    return [round(cost, 6) for kind, cost in split.items() if kind != "web_search"]


def _hourly_entry(row, seen_hours: set) -> dict:
    """One hourly panel entry. `session_count` is attributed to the first
    row of each hour only — the rows are per (hour, model, long_context,
    provider, meter factors), so summing the column would double-count. A
    long-context row is part of the same hour's data (its flag and
    factors ride the entry), and so is a provider
    row: `provider` is None for a record that named no serving host."""
    hour, model, long_context, provider, in_mult, out_mult = row[:6]
    tokens = row[9:9 + len(_HOURLY_TOKEN_KEYS)]
    cost, reqs, sc = row[9 + len(_HOURLY_TOKEN_KEYS):]
    hour_iso = _iso(hour)
    is_first_for_hour = hour_iso not in seen_hours
    seen_hours.add(hour_iso)
    entry = {"hour": hour_iso, "model": model,
             "long_context": bool(long_context), "provider": provider or None}
    if long_context:
        entry.update(long_context_input_mult=in_mult, long_context_output_mult=out_mult)
        entry.update((k, v) for k, v in zip(HOURLY_CACHE_FACTORS, row[6:9]) if v is not None)
    entry.update(dict(zip(_HOURLY_TOKEN_KEYS, (int(v or 0) for v in tokens))))
    entry["cost_usd"] = float(cost or 0)
    if flags.CONFIG.features["token_breakdown"]:
        entry["cost_split"] = _cost_split(entry, hour, row[4:9])
    entry["requests"] = int(reqs or 0)
    entry["session_count"] = int(sc or 0) if is_first_for_hour else 0
    return entry


# Token-type fields the hourly panel can carry, in render order.
# `thinking_tokens` is the one entry that is NOT part of the billed
# partition: it is a subset of output_tokens, so it is declared here for
# zero-suppression and panel order and must never be summed with the
# rest. It follows output_tokens because it is a breakdown of it.
TOKEN_TYPE_FIELDS = (
    "input_tokens",
    "output_tokens",
    "thinking_tokens",
    "cache_5m_tokens",
    "cache_1h_tokens",
    "cache_unsplit_tokens",
    "cache_read_tokens",
)


def drop_zero_token_types(entries: list[dict]) -> list[dict]:
    """Hide only token types whose total is zero over the whole response.

    Retain stored columns, values and rates; suppression is presentation
    only. Per-entry suppression would make series flicker between buckets.
    A nonzero total restores the field automatically.

    src/app.jsx must treat TOKEN_TYPE_FIELDS as optional and render the
    keys present. Adding absent keys produces NaN, not zero."""
    totals = {
        f: sum(int(e.get(f) or 0) for e in entries)
        for f in TOKEN_TYPE_FIELDS
    }
    empty = [f for f, total in totals.items() if total == 0]
    if not empty:
        return entries
    for entry in entries:
        for field in empty:
            entry.pop(field, None)
    return entries


def surviving_token_types(entries: list[dict]) -> list[str]:
    """The token fields still present after suppression, in render order.

    Field NAMES only, deliberately: claudit's panel set is fixed and one
    of its panels (Cache Create) plots three of these summed, so a label or
    an is-additive flag would be sent and never read. The frontend needs
    one thing from this -- which panels to draw.
    """
    present = {k for entry in entries for k in entry}
    return [f for f in TOKEN_TYPE_FIELDS if f in present]


# The billed partition (SV-SUBSET-TOKENS: thinking_tokens is inside
# output_tokens and never added).
_BILLED_TOKEN_KEYS = ("input_tokens", "output_tokens", "cache_5m_tokens",
                      "cache_1h_tokens", "cache_unsplit_tokens", "cache_read_tokens")


def _fold_hourly(hourly_rows) -> tuple[list, list, list]:
    """The hourly panel, cost_by_model and cost_by_model_provider, folded
    from the same rows rather than costing their own passes over the
    records.

    cost_by_model_provider is cost AND tokens per (model, provider). It
    keeps zero-cost rows that carry tokens, because a free host (Stealth)
    still has tokens to show."""
    hourly = []
    seen_hours: set[str | None] = set()
    cost_by_model_acc: dict[str, float] = {}
    split_acc: dict[tuple, list] = {}
    for row in hourly_rows:
        entry = _hourly_entry(row, seen_hours)
        hourly.append(entry)
        model, cost = entry["model"], entry["cost_usd"]
        cost_by_model_acc[model] = cost_by_model_acc.get(model, 0.0) + cost
        acc = split_acc.setdefault((model, entry["provider"]), [0.0, 0])
        acc[0] += cost
        acc[1] += sum(entry[k] for k in _BILLED_TOKEN_KEYS)
    cost_by_model = sorted(
        ({"model": m, "cost_usd": v} for m, v in cost_by_model_acc.items() if v > 0),
        key=lambda r: r["cost_usd"],
        reverse=True,
    )
    cost_by_model_provider = sorted(
        ({"model": m, "provider": p, "cost_usd": c, "total_tokens": t}
         for (m, p), (c, t) in split_acc.items() if c > 0 or t > 0),
        key=lambda r: (r["cost_usd"], r["total_tokens"]),
        reverse=True,
    )
    return hourly, cost_by_model, cost_by_model_provider


def _attach_churn(hourly: list, churn_rows) -> None:
    """Fold per-bucket line churn onto the hourly entries.

    Churn is bucketed per hour, NOT per model, so — like session_count —
    it is attributed to the first model row of each hour only: the
    TimeSeriesPanel bins sum the key across every entry in the bin, and
    attaching it to each (hour, model) row would multiply it by the
    model count."""
    churn_by_hour = {
        _iso(hour): (int(added or 0), int(deleted or 0))
        for (hour, added, deleted) in churn_rows
    }
    seen_hours: set[str | None] = set()
    for entry in hourly:
        hour_iso = entry["hour"]
        added, deleted = 0, 0
        if hour_iso not in seen_hours:
            seen_hours.add(hour_iso)
            added, deleted = churn_by_hour.get(hour_iso, (0, 0))
        entry["lines_added"] = added
        entry["lines_deleted"] = deleted


def _mark_estimated(payload: dict, estimates: dict) -> dict:
    """Flag what rests on a guessed rate; a payload without a guess stays as it is."""
    if estimates["models"]:
        payload["estimated_models"] = estimates["models"]
        for session in payload["sessions"]:
            if session["session_id"] in estimates["sessions"]:
                session["estimated"] = True
    return payload


def _fold_cost_by_project(rows, estimated: set) -> list:
    """Zero-cost rows are noise (the project picker drops all-time-zero
    projects too), so they're excluded. Top 10 by range cost; the tail
    collapses into ONE "Other (N projects)" row — a bar per project is
    unreadable at ~70 projects."""
    positive = [
        {"project": p or "unknown", "cost_usd": float(cost or 0), **({"estimated": True} if p in estimated else {})}
        for (p, cost) in rows
        if float(cost or 0) > 0
    ]
    cost_by_project = positive[:10]
    if len(positive) > 10:
        rest = positive[10:]
        cost_by_project.append({
            "project": f"Other ({len(rest)} projects)",
            "cost_usd": sum(r["cost_usd"] for r in rest),
            **({"estimated": True} if any("estimated" in r for r in rest) else {}),
        })
    return cost_by_project


def _fold_tokens_by_project(rows) -> list:
    """Tokens by Project's fold — the same shape as _fold_cost_by_project:
    zero-token rows are noise, top 10 by range tokens, the tail as ONE
    "Other (N projects)" row. The measure is the billed partition
    (fresh + cache_creation + cache_read + output); thinking_tokens is a
    SUBSET of output and never enters the sum (SV-SUBSET-TOKENS)."""
    positive = [
        {"project": p or "unknown", "total_tokens": int(t or 0)}
        for (p, t) in rows
        if int(t or 0) > 0
    ]
    tokens_by_project = positive[:10]
    if len(positive) > 10:
        rest = positive[10:]
        tokens_by_project.append({
            "project": f"Other ({len(rest)} projects)",
            "total_tokens": sum(r["total_tokens"] for r in rest),
        })
    return tokens_by_project


_SESSION_SUMS = ("requests", "input_tokens", "output_tokens", "cache_create_tokens", "cache_read_tokens")


def _session_entry(row, ctx_end: dict) -> dict:
    (sid, st, et, *sums, cost, dom, models_used, project, _place, began) = row
    # null (not 0) when ctx_turns is empty so the UI can flag the dot
    # as "ctx unknown" instead of silently falling back to a synthetic
    # duration-based size encoding.
    ctx_at_end = ctx_end.get(sid)
    return {
        "session_id": sid,
        "start_ts": float(st or 0),
        **({"began_ts": began} if began else {}),
        "end_ts": float(et or 0),
        **{name: int(n or 0) for name, n in zip(_SESSION_SUMS, sums)},
        "cost_usd": float(cost or 0),
        "model": dom or "",
        "models_used": list(models_used or []),
        "ctx_at_end": ctx_at_end,
        "project_id": project,
    }


def _fold_sessions(sessions_rows, ctx_end: dict) -> list:
    return [
        _session_entry(row, ctx_end) for row in sessions_rows
    ]


def _fold_rate_limits(rl_rows) -> list:
    rate_limit_hits = []
    for sid, hit, _ in rl_rows:
        ts_str = (hit or {}).get("ts") or ""
        if not ts_str:
            continue
        rate_limit_hits.append({
            "session_id": sid,
            "ts": ts_str,
            "content": (hit or {}).get("content", ""),
        })
    return rate_limit_hits


def _dashboard_build(rows: dict, rng: str, project: str | None,
                     bucket_s: int) -> dict:
    hourly, cost_by_model, cost_by_model_provider = _fold_hourly(rows["hourly"])
    _attach_churn(hourly, rows["churn"])
    drop_zero_token_types(hourly)
    file_counts_row = rows["file_counts_row"] or (0, 0, 0, 0, 0, 0)
    total_sessions_row = rows["total_sessions_row"]
    return project_dashboard(_mark_estimated({
        "range": rng,
        "project": project,
        "bucket_s": bucket_s,
        "hourly": hourly,
        "token_types": surviving_token_types(hourly),
        "cost_by_model": cost_by_model,
        "cost_by_model_provider": cost_by_model_provider,
        "cost_by_project": _fold_cost_by_project(rows["cost_by_project"], rows["estimates"]["projects"]),
        "tokens_by_project": _fold_tokens_by_project(rows["tokens_by_project"]),
        "rate_limit_hits": (_fold_rate_limits(rows["rate_limits"])
                            if flags.CONFIG.features["rate_limits"] else []),
        "rate_limit_total": rows["rate_limits"][0][2] if rows["rate_limits"] else 0,
        "hide_rate_limits": not flags.CONFIG.features["rate_limits"],
        "sessions": _fold_sessions(rows["sessions"], rows["ctx_end"]),
        "total_sessions": int(total_sessions_row[0] or 0) if total_sessions_row else 0,
        "main_w_usage": int(file_counts_row[0] or 0),
        "main_empty": int(file_counts_row[1] or 0),
        "subagent_files": int(file_counts_row[2] or 0),
        "subagent_only_sessions": int(file_counts_row[3] or 0),
        "total_prompts": int(file_counts_row[4] or 0),
        "total_turns": int(file_counts_row[5] or 0),
        # turns is a positionally indexed flat array; timestamps add no
        # information. session_id/is_main are server-only fold inputs. Full
        # traces belong to /api/context-growth/traces, keeping the shared
        # payload small. This fold needs only each session's last turn and
        # reads api_ctx_growth.ctx_end_rows without running full trace SQL.
        "response_sizes": [
            {
                "ts": _iso(bucket),
                "model": m,
                "n": int(n or 0),
                "p50": float(p50 or 0),
                "p90": float(p90 or 0),
            }
            for (bucket, m, n, p50, p90) in rows["response_sizes"]
        ],
    }, rows["estimates"]), flags.CONFIG)
