"""Shared read-endpoint helpers, kept here to avoid import cycles.

Owns the dated-rate fold, range and bucket pickers, and ISO serialisation.
"""
from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from typing import Any, LiteralString, NamedTuple, TYPE_CHECKING

from fastapi import HTTPException

from backend import pricing
from backend.timing import Phases, TIMING_ON  # noqa: F401  (re-export)  # pylint: disable=unused-import

if TYPE_CHECKING:
    from backend.window import Window

log = logging.getLogger("claudit.api")


# cost_total is SUM(cost_usd), each record priced at ingest at its
# timestamp. cost_buckets re-derive from summed tokens, so each record must
# group by its own (model, provider) rate row's boundaries; the global
# RATE_EPOCHS serves only a pair missing from the rollup boundary map.


def rate_epoch_sql(ts_column: str) -> tuple[str, list]:
    """A pair's rate epoch, from the ``rate_bounds`` its query joins, and the global fallback array.

    Epoch -1 is the LIST-price epoch: ``epoch_ts(-1)`` is None, so
    ``pricing.resolve(model, None, provider)`` uses the same rates persist
    and reprice used for a NULL-ts record.
    """
    return (
        f"(CASE WHEN {ts_column} IS NULL THEN -1 "
        f"WHEN rate_bounds.pair_model IS NOT NULL "
        f"THEN width_bucket({ts_column}, rate_bounds.boundaries) "
        f"ELSE width_bucket({ts_column}, %s::timestamptz[]) END)",
        [pricing.RATE_EPOCHS],
    )


def unsplit_cache_sql(alias: str) -> str:
    return (f"GREATEST({alias}.cache_creation_tokens - {alias}.eph5_tokens"
            f" - {alias}.eph1h_tokens, 0)")


def _short_model_sql(name: LiteralString) -> LiteralString:
    """The page's shortModelName."""
    return f"regexp_replace(regexp_replace(lower({name}), '\\[[^]]*\\]$', ''), '-[0-9]{{8}}$', '')"


def model_filter_sql(column: LiteralString, param: LiteralString = "%s") -> LiteralString:
    return f"{_short_model_sql(column)} = {_short_model_sql(f'{param}::text')}"


def main_file_sql(columns: LiteralString, sessions: LiteralString, files: LiteralString = "f.is_main") -> LiteralString:
    """One per session and copy: most canonical records, then fewest '/'
    (rollouts/ loses to its root), then lowest file_key."""
    return f"""
    SELECT DISTINCT ON (f.session_id, f.copy) {columns}
    FROM (SELECT f.*, count(*) OVER (PARTITION BY f.session_id, f.copy) AS copies
          FROM files f WHERE {files} AND f.session_id IN ({sessions})) f
    ORDER BY f.session_id, f.copy,
      CASE WHEN f.copies > 1 THEN (SELECT count(*) FROM records r
        WHERE r.file_id = f.file_id AND r.is_canonical) END DESC,
      length(f.file_key) - length(replace(f.file_key, '/', '')), f.file_key
    """


def _own_sql(column: LiteralString, repeated: LiteralString) -> LiteralString:
    return f"f.{column}[f.{repeated} + 1:]"


# Past the history of its session that a subagent's transcript repeats (SV-CANONICAL-FLAG).
OWN_PROMPTS = _own_sql("prompt_ts", "repeated_prompts")
OWN_TURNS = _own_sql("ctx_ts", "repeated_turns")
OWN_INPUTS = _own_sql("ctx_input", "repeated_turns")


class CountedFiles(NamedTuple):
    where: LiteralString
    args: list
    rollouts: list  # outside `where`: prompts, turns, traces


def _other_rollouts(files: list, first: set[int]) -> list:
    """A file of each in-range rollout of a reverted Codex thread but the
    `first` one's. They share no prompt or reply: thread/revert references
    the history it keeps and copies none."""
    mains = [row for row in files if not row[2]]
    whole = {(sid, rollout) for sid, fid, _copy, _in, rollout in mains if fid in first}
    others: dict[tuple, int] = {}
    for sid, fid, _copy, inside, rollout in sorted(mains):
        if inside and (sid, rollout) not in whole:
            others.setdefault((sid, rollout), fid)
    return list(others.values())


def _working_through(c: Any, window: Window, project: str | None) -> list[int]:
    """Files with a request in a closed range but no prompt or turn's end. The hourly
    rollup names the sessions at work in it: all its records are too many for a month."""
    return [fid for (fid,) in c.execute(f"""
        SELECT f.file_id FROM files f
        WHERE f.session_id IN (SELECT se.session_id FROM usage_rollup u JOIN sessions se USING (ses_id)
                               WHERE u.hour >= date_trunc('hour', %s::timestamptz) AND u.hour < %s)
          AND f.r2_last_modified >= %s {"AND f.project_id = %s" if project else ""}
          AND NOT EXISTS (SELECT FROM unnest({OWN_TURNS} || {OWN_PROMPTS}) AS t WHERE t >= %s AND t < %s)
          AND EXISTS (SELECT FROM records r WHERE r.file_id = f.file_id AND r.is_canonical AND r.ts >= %s AND r.ts < %s)
        """, [*window.ends, window.since, *([project] if project else []), *window.ends * 2]).fetchall()]


def counted_files(c: Any, window: Window, project: str | None = None) -> CountedFiles:
    """In-range files, but one per files.copy with a file in range:
    main_file_sql's, wherever it is, plus _other_rollouts. JIT is off for
    main_file_sql: it bills its subplan per row."""
    in_range: LiteralString = ("f.r2_last_modified >= %s" + (" AND f.project_id = %s" if project else "") + (
        f" AND (EXISTS (SELECT FROM unnest({OWN_TURNS} || {OWN_PROMPTS}) AS t WHERE t >= %s AND t < %s) OR f.file_id = ANY(%s::int[]))" if window.closed else ""))
    scope = [window.since, *([project] if project else []), *([*window.ends, _working_through(c, window, project)] if window.closed else [])]
    files = c.execute(f"""
        WITH reached AS MATERIALIZED (SELECT DISTINCT f.session_id FROM files f WHERE {in_range}),
        shared AS MATERIALIZED (  -- from files_copy_idx alone
          SELECT session_id, copy FROM files WHERE session_id IN (SELECT session_id FROM reached)
          GROUP BY 1, 2 HAVING count(*) > 1)
        SELECT session_id, f.file_id, copy, ({in_range}) AS inside,
               substring(f.file_key FROM '^[^/]*/sessions/[^/]*/[^/]*/(rollouts/[^/]*)/') AS rollout
        FROM shared JOIN files f USING (session_id, copy)""", scope * 2).fetchall()
    first: set[int] = set()
    if files:
        jit = c.execute("SELECT current_setting('jit'), set_config('jit', 'off', true)").fetchall()[0][0]
        shared = sorted({sid for sid, *_ in files})
        first = {fid for (fid,) in c.execute(main_file_sql("f.file_id", "SELECT unnest(%s::text[])", "TRUE"), (shared,)).fetchall()}
        c.execute("SELECT set_config('jit', %s, true)", (jit,))
    reached = {(sid, copy) for sid, _fid, copy, inside, _rollout in files if inside}
    return CountedFiles(
        f"({in_range} OR f.file_id = ANY(%s::int[])) AND f.file_id NOT IN (SELECT unnest(%s::int[]))",
        [*scope, [fid for sid, fid, copy, inside, _r in files if fid in first and not inside and (sid, copy) in reached],
         [fid for _sid, fid, *_ in files if fid not in first]], _other_rollouts(files, first))


def epoch_ts(index: int) -> datetime | None:
    """Return a global-fallback representative, or None for LIST price."""
    if index < 0:
        return None
    if not pricing.RATE_EPOCHS:
        return None
    if index <= 0:
        return pricing.RATE_EPOCHS[0] - timedelta(microseconds=1)
    return pricing.RATE_EPOCHS[min(index, len(pricing.RATE_EPOCHS)) - 1]


def _pair_epoch_ts(index: int, model: str, provider: str | None,
                   pair_bounds: Mapping[tuple[str, str], list[datetime]]) \
        -> datetime | None:
    if index < 0:
        return None
    key = (model, provider or "")
    if key not in pair_bounds:
        return epoch_ts(index)
    boundaries = pair_bounds[key]
    if not boundaries:
        return epoch_ts(index)
    if index == 0:
        return boundaries[0] - timedelta(microseconds=1)
    return boundaries[min(index, len(boundaries)) - 1]


def _empty_model_entry(model: str) -> dict:
    return {
        "model": model,
        "turns": 0,
        "fresh": 0,
        "cache_create": 0,
        "cache_read": 0,
        "output": 0,
        "eph5": 0,
        "eph1h": 0,
        "cost_total": 0.0,
        # OR of every folded row's resolution, so an entry is an estimate
        # when any of its rows priced at a guessed rate.
        "estimated_rate": False,
        "_buckets": {
            "fresh": 0.0, "create_5m": 0.0, "create_1h": 0.0,
            "read": 0.0, "output": 0.0, "web_search": 0.0,
        },
    }


def _stored_factors(in_mult: float | None = None, out_mult: float | None = None,
                    create_5m: float | None = None, create_1h: float | None = None,
                    read: float | None = None) -> pricing.LongContextFactors:
    """A NULL cache factor is the stored input one; a NULL pair the globals."""
    fresh = pricing.LONG_CONTEXT_INPUT_MULT if in_mult is None else float(in_mult)
    return pricing.LongContextFactors._make([
        fresh, *(fresh if f is None else float(f) for f in (create_5m, create_1h, read)),
        pricing.LONG_CONTEXT_OUTPUT_MULT if out_mult is None else float(out_mult)])


def _accumulate_buckets(entry: dict, rates: dict, tokens: dict,
                        long_context: bool = False,
                        factors: pricing.LongContextFactors | None = None) -> None:
    """Price one row's tokens into the entry's per-epoch cost buckets.

    `factors` are the ones recorded beside the row's stored cost. Legacy
    long-context rows with no pair used the global defaults, so their
    fallback remains independent of today's model meter.
    """
    b = entry["_buckets"]
    fresh = tokens["fresh"]
    cc = tokens["cache_create"]
    cr = tokens["cache_read"]
    output = tokens["output"]
    eph5 = tokens["eph5"]
    eph1h = tokens["eph1h"]
    unsplit = max(0, cc - eph5 - eph1h)
    f = (factors or _stored_factors()) if long_context else pricing.LongContextFactors(1.0, 1.0, 1.0, 1.0, 1.0)
    b["fresh"] += fresh * rates["fresh"] * f.fresh / 1_000_000
    b["create_5m"] += eph5 * rates["create_5m"] * f.create_5m / 1_000_000
    # An undeclared TTL is priced as 1h, exactly as pricing.compute_cost
    # stores it, so the buckets keep summing to the stored total.
    b["create_1h"] += ((eph1h + unsplit) * rates["create_1h"] * f.create_1h
                       / 1_000_000)
    b["read"] += cr * rates["read"] * f.read / 1_000_000
    b["output"] += output * rates["output"] * f.output / 1_000_000


# The token columns of a fold row, in SELECT order after `turns`.
_FOLD_TOKENS = ("fresh", "cache_create", "cache_read", "output", "eph5", "eph1h")


def _accumulate_model_row(
        acc: dict, row, by_provider: bool,
        pair_bounds: Mapping[tuple[str, str], list[datetime]]) -> None:
    """Fold one (model, provider, rate_epoch, long_context, turns, fresh,
    cache_create, cache_read, output, eph5, eph1h, web_search_requests,
    cost_total, input_mult, output_mult, create_5m_mult, create_1h_mult,
    read_mult) row.

    Each row is priced by its own provider whichever way the entries are
    keyed, so a per-model entry's buckets still reconcile with its stored
    cost when its rows came from several hosts.
    """
    priced = _model_row_pricing(row, pair_bounds)
    entry = _model_entry(acc, priced.model, priced.provider, by_provider)
    entry["estimated_rate"] = entry["estimated_rate"] or priced.res.estimated
    entry["turns"] += int(row[4] or 0)
    for field, value in priced.tokens.items():
        entry[field] += value
    search_requests, stored, long_context, factors = _row_bucket_details(row)
    entry["cost_total"] += stored
    _accumulate_row_buckets(
        entry, priced.res, priced.tokens, long_context, stored, search_requests,
        scaled=priced.res.scheduled, factors=factors)


def _model_entry(acc: dict, model: str, provider: str | None,
                 by_provider: bool) -> dict:
    key = (model, provider) if by_provider else model
    if key not in acc:
        acc[key] = _empty_model_entry(model)
        if by_provider:
            acc[key]["provider"] = provider
    return acc[key]


def _row_bucket_details(
        row) -> tuple[int, float, bool, pricing.LongContextFactors | None]:
    long_context = bool(row[3])
    return (int(row[11] or 0), float(row[12] or 0), long_context,
            _stored_factors(*row[13:18]) if long_context else None)


class _PricedRow(NamedTuple):
    model: str
    provider: str | None
    tokens: dict
    res: pricing.Resolution


def _model_row_pricing(
        row, pair_bounds: Mapping[tuple[str, str], list[datetime]]) \
        -> _PricedRow:
    # NULL is not masked: a stored model is never `unknown`, and a NULL
    # means ingest's refusal missed a file; passed through, it prices at
    # the fallback rates, flagged estimated, instead of renaming the hole.
    model = row[0]
    provider = row[1] or None
    tokens = dict(zip(_FOLD_TOKENS, (int(v or 0) for v in row[5:11])))
    representative = _pair_epoch_ts(int(row[2] or 0), model, provider,
                                    pair_bounds)
    res = pricing.resolve(model, representative, provider)
    return _PricedRow(model, provider, tokens, res)


def _accumulate_row_buckets(entry: dict, res: pricing.Resolution, tokens: dict,
                            long_context: bool, stored: float,
                            search_requests: int = 0,
                            scaled: bool = False,
                            factors: pricing.LongContextFactors | None = None) -> None:
    """Price one fold row's tokens into the entry's buckets.

    A scheduled row's token costs were priced by their own time of day,
    which one representative time cannot reproduce: token buckets use that
    schedule's rates and scale to the stored token total (SV-RATE-DATA).
    The web-search component uses its separately resolved rate and count.
    """
    search_cost = search_requests * res.rates.get("web_search", 0.0)
    target = {"_buckets": dict.fromkeys(entry["_buckets"], 0.0)} \
        if (res.scheduled or scaled or search_requests) else entry
    _accumulate_buckets(target, res.rates, tokens, long_context, factors)
    if target is not entry:
        derived = sum(value for key, value in target["_buckets"].items()
                      if key != "web_search")
        if (search_requests and derived == 0
                and res.rates.get("web_search", 0.0) > 0):
            # With no derivable token cost the stored total is wholly the
            # rounded search component, so retain the exact row total.
            search_cost = stored
        token_cost = stored - search_cost
        scale = token_cost / derived if derived else 1.0
        for field, value in target["_buckets"].items():
            if field != "web_search":
                entry["_buckets"][field] += value * scale
    entry["_buckets"]["web_search"] += search_cost


def _fold(rows, by_provider: bool,
          pair_bounds: Mapping[tuple[str, str], list[datetime]]) -> list[dict]:
    acc: dict = {}
    for row in rows:
        _accumulate_model_row(acc, row, by_provider, pair_bounds)

    out = []
    for entry in acc.values():
        buckets = entry.pop("_buckets")
        total_in = entry["fresh"] + entry["cache_create"] + entry["cache_read"]
        entry["hit_rate_pct"] = round(
            (entry["cache_read"] / total_in * 100.0) if total_in else 0.0, 1
        )
        entry["cost_total"] = round(entry["cost_total"], 4)
        entry["cost_buckets"] = {k: round(v, 4) for k, v in buckets.items()}
        out.append(entry)
    out.sort(key=lambda e: e["cost_total"], reverse=True)
    return out


def fold_per_model(
        rows, *, pair_bounds: Mapping[tuple[str, str], list[datetime]]) \
        -> list[dict]:
    """Fold (model, provider, rate_epoch, ...) rows into one entry per model.

    Token counts and cost_total sum across epochs and providers;
    cost_buckets use each pair's boundary array so they reconcile with
    cost_total.
    """
    return _fold(rows, by_provider=False, pair_bounds=pair_bounds)


def fold_per_model_provider(
        rows, *, pair_bounds: Mapping[tuple[str, str], list[datetime]]) \
        -> list[dict]:
    """The same fold, one entry per (model, provider). `provider` is None
    for a record that named no serving host (every non-OpenRouter lane)."""
    return _fold(rows, by_provider=True, pair_bounds=pair_bounds)


_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


_BUCKET_CANDIDATES_S = (60, 5*60, 15*60, 30*60, 3600, 6*3600, 12*3600, 86400)


def _bucket_seconds(delta: timedelta) -> int:
    """Pick the LARGEST bucket size in [60s, 86400s] that produces
    ≥100 bins across the range. Mirrors the frontend's
    dashboard binMs picker; applied to every server-side bucketed
    query so 24h ranges don't get hardcoded-hourly 24 buckets."""
    span_s = max(1, int(delta.total_seconds()))
    chosen = _BUCKET_CANDIDATES_S[0]
    for b in _BUCKET_CANDIDATES_S:
        if b > 86400:
            break
        if span_s / b < 100:
            break
        chosen = b
    return chosen


def _parse_range(s: str) -> timedelta:
    """`Nd` / `Nh` parse normally. `all` returns now-epoch so callers
    that compute `since = now - delta` end up at the unix epoch — every
    row, not an arbitrary 100-year window.

    A non-integer count (`1e5d`), an empty value (`?range=`), or a day
    count timedelta accepts but whose `now - delta` runs past datetime.min
    (`999999999d`) raises the unknown-suffix branch's 400, naming the bad
    value, so a malformed range cannot escape any endpoint as a 500.
    """
    if s == "all":
        return datetime.now(timezone.utc) - _EPOCH
    if not s:
        raise HTTPException(400, f"bad range: {s!r}")
    unit, count = s[-1], s[:-1]
    if unit in ("d", "h"):
        try:
            delta = (timedelta(days=int(count)) if unit == "d"
                     else timedelta(hours=int(count)))
            _ = datetime.now(timezone.utc) - delta
        except (ValueError, OverflowError):
            raise HTTPException(400, f"bad range: {s!r}") from None
        return delta
    raise HTTPException(400, f"bad range: {s!r}")


def _iso(v) -> str | None:
    if v is None:
        return None
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return str(v)
