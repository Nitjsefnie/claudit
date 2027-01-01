"""GET /api/cache: per-model and per-session prompt-cache totals."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, NamedTuple

from fastapi import APIRouter, Query, Request

from backend import db, r2
from backend.api_common import (Phases, fold_per_model, model_filter_sql,
                                fold_per_model_provider, rate_epoch_sql)
from backend.cache import cache_response
from backend.rate_boundaries import rate_boundaries
from backend.window import parse_window

router = APIRouter()


class _RatePairInputs(NamedTuple):
    models: list[str]
    providers: list[str]
    boundary_lists: list[str]
    pair_bounds: dict[tuple[str, str], list[datetime]]


class _CacheQueryResults(NamedTuple):
    per_model_rows: list
    top_output: list
    top_create: list
    top_read: list
    pair_bounds: dict[tuple[str, str], list[datetime]]


def _cache_filter(project: str | None, model: str | None) -> str:
    """The WHERE fragment over records shared by the cache queries.

    Dedup is resolved at ingest into records.is_canonical, so each query
    filters a boolean instead of repeating an expensive DISTINCT ON."""
    where = "(r.ts >= %(since)s AND r.ts < %(until)s OR r.ts IS NULL) AND r.is_canonical"
    if project:
        where += " AND r.file_id IN (SELECT file_id FROM files WHERE project_id = %(project)s)"
    if model:
        where += f" AND r.model_id IN (SELECT id FROM dim_model WHERE {model_filter_sql('value', '%(model)s')})"
    return where


def _rollup_filter(args: dict[str, Any]) -> str:
    where = ""
    if args["project"]:
        where += " AND u.proj_id = (SELECT proj_id FROM projects WHERE project_id = %(project)s)"
    if args["model"]:
        where += f" AND u.model_id IN (SELECT id FROM dim_model WHERE {model_filter_sql('value', '%(model)s')})"
    return where


def _top_source(measure: str, where: str, rollup_filter: str) -> str:
    """The records that can be among the ten largest of whole hours: those of the
    ten rollup rows with the largest maxima, and those without a time."""
    return f"""(
        SELECT r.* FROM (
          SELECT DISTINCT hour, model_id FROM (
            SELECT u.hour, u.model_id FROM usage_rollup u
             WHERE u.hour >= %(since)s AND u.hour < %(until)s {rollup_filter}
             ORDER BY u.max_{measure} DESC LIMIT 10) largest) u
         CROSS JOIN LATERAL (
          SELECT * FROM records r
           WHERE r.ts >= u.hour AND r.ts < u.hour + interval '1 hour' AND {where} OFFSET 0) r
         WHERE r.model_id = u.model_id  -- outside the fence, or each hour reads the model's whole index
         UNION ALL SELECT * FROM records r WHERE r.ts IS NULL AND {where})"""


def _top_sql(measure: str, columns: str, where: str, source: str = "records") -> str:
    """The ten largest requests, picked from records alone: with the joins
    below the LIMIT every record of the range is sorted."""
    return f"""
        SELECT r.ts, r.line_num, r.request_id, dm.value, {columns}, rp.cost_usd, f.file_key
          FROM (SELECT * FROM {source} r WHERE {where} ORDER BY {measure} DESC LIMIT 10) r
          JOIN records_price rp ON rp.file_id = r.file_id AND rp.line_num = r.line_num
          JOIN files f ON f.file_id = r.file_id
          JOIN dim_model dm ON dm.id = r.model_id
         ORDER BY r.{measure} DESC"""


def _rate_pair_inputs(c, ph: Phases) -> _RatePairInputs:
    pairs = ph.execute(
        "rate_pairs", c,
        """SELECT DISTINCT dm.value, dp.value
             FROM usage_rollup u
             JOIN dim_model dm ON dm.id = u.model_id
             JOIN dim_provider dp ON dp.id = u.provider_id""",
    ).fetchall()
    # NULL is not masked as `unknown`: ingest refuses a file
    # whose rows name no model, so a NULL here would mean that refusal
    # was bypassed; resolve() prices an empty id at the fallback rates.
    pairs = [(model, provider or "") for model, provider in pairs]
    pair_bounds = {
        pair: rate_boundaries(*pair) for pair in pairs
    }
    pair_models = [model for model, _ in pairs]
    pair_providers = [provider for _, provider in pairs]
    boundary_lists = [
        ",".join(boundary.isoformat() for boundary in pair_bounds[pair])
        for pair in pairs
    ]
    return _RatePairInputs(pair_models, pair_providers, boundary_lists,
                           pair_bounds)


# The hours of a model and provider that hold a rate change or an end of the
# range come from records, and so do the searches, which the rollup does not count.
_PER_MODEL_SQL = """
    WITH rate_bounds AS MATERIALIZED (
      SELECT dm.id AS model_id, COALESCE(dp.id, 0) AS provider_id, s.model AS pair_model,
             ('{{' || s.boundary_list || '}}')::timestamptz[] AS boundaries
        FROM unnest(%(models)s::text[], %(providers)s::text[], %(bounds)s::text[])
             AS s(model, provider, boundary_list)
        JOIN dim_model dm ON dm.value = s.model
        LEFT JOIN dim_provider dp ON dp.value = s.provider
    ), rolled AS MATERIALIZED (
      SELECT u.hour, u.model_id, u.provider_id, u.first_ts, {first_epoch} AS rate_epoch,
             {first_epoch} <> {last_epoch} OR u.first_ts < %(since)s OR u.last_ts >= %(until)s AS split,
             u.long_context, NULLIF(u.long_context_input_mult, 0) AS long_context_input_mult,
             NULLIF(u.long_context_output_mult, 0) AS long_context_output_mult,
             NULLIF(u.long_context_create_5m_mult, 0) AS long_context_create_5m_mult,
             NULLIF(u.long_context_create_1h_mult, 0) AS long_context_create_1h_mult,
             NULLIF(u.long_context_read_mult, 0) AS long_context_read_mult,
             u.requests AS turns, u.fresh_tokens, u.cache_creation_tokens, u.cache_read_tokens,
             u.output_tokens, u.eph5_tokens, u.eph1h_tokens, 0 AS searches, u.cost_usd
        FROM usage_rollup u LEFT JOIN rate_bounds USING (model_id, provider_id)
       WHERE u.last_ts >= %(since)s AND u.first_ts < %(until)s {rollup_filter}
    ), split AS MATERIALIZED (
      SELECT DISTINCT hour, model_id, provider_id FROM rolled WHERE split
    ), single AS (
      -- OFFSET 0: the planner takes the few hours for the whole table and would read it.
      SELECT r.*, TRUE AS billed FROM split s CROSS JOIN LATERAL (
        SELECT * FROM records r
         WHERE r.ts >= GREATEST(s.hour, %(since)s) AND r.ts < LEAST(s.hour + interval '1 hour', %(until)s)
           AND r.model_id = s.model_id AND COALESCE(r.provider_id, 0) = s.provider_id OFFSET 0) r
       UNION ALL SELECT r.*, TRUE FROM records r WHERE r.ts IS NULL
       UNION ALL SELECT r.*, FALSE FROM records r
        WHERE r.web_search_requests > 0 AND (r.ts >= %(since)s AND r.ts < %(until)s OR r.ts IS NULL)
    ), part AS (
      SELECT model_id, provider_id, rate_epoch, long_context, {factors}, turns,
             fresh_tokens, cache_creation_tokens, cache_read_tokens, output_tokens,
             eph5_tokens, eph1h_tokens, searches, cost_usd
        FROM rolled WHERE (hour, model_id, provider_id) NOT IN (SELECT * FROM split)
       UNION ALL
      SELECT r.model_id, COALESCE(r.provider_id, 0), {record_epoch},
             COALESCE(rp.long_context, FALSE), {factors}, b.n,
             b.n * fresh_tokens, b.n * cache_creation_tokens, b.n * cache_read_tokens,
             b.n * output_tokens, b.n * eph5_tokens, b.n * eph1h_tokens,
             CASE WHEN billed THEN 0 ELSE web_search_requests END, b.n * rp.cost_usd
        FROM single r CROSS JOIN LATERAL (SELECT billed::int AS n) b
        JOIN records_price rp ON rp.file_id = r.file_id AND rp.line_num = r.line_num
        LEFT JOIN rate_bounds ON rate_bounds.model_id = r.model_id
              AND rate_bounds.provider_id = COALESCE(r.provider_id, 0)
       WHERE {where}
    ), summed AS (
      SELECT model_id, provider_id, rate_epoch, long_context, SUM(turns)::bigint AS turns,
             SUM(fresh_tokens)::bigint AS fresh, SUM(cache_creation_tokens)::bigint AS cache_create,
             SUM(cache_read_tokens)::bigint AS cache_read, SUM(output_tokens)::bigint AS output,
             SUM(eph5_tokens)::bigint AS eph5, SUM(eph1h_tokens)::bigint AS eph1h,
             SUM(searches)::bigint AS searches, SUM(cost_usd) AS cost_total, {factors}
        FROM part GROUP BY model_id, provider_id, rate_epoch, long_context, {factors}
    )
    SELECT dm.value, NULLIF(dp.value, ''), rate_epoch, long_context, turns, fresh, cache_create,
           cache_read, output, eph5, eph1h, searches, cost_total, {factors}
      FROM summed JOIN dim_model dm ON dm.id = summed.model_id
      LEFT JOIN dim_provider dp ON dp.id = summed.provider_id
     ORDER BY cost_total DESC, 1, 2
"""
_FACTORS = ", ".join(f"long_context_{name}_mult" for name in
                     ("input", "output", "create_5m", "create_1h", "read"))


def _per_model_rows(c, ph: Phases, pairs: _RatePairInputs, where: str, args: dict[str, Any]) -> list:
    epochs = {name: rate_epoch_sql(column)[0].replace("%s", "%(epochs)s") for name, column in (
        ("first_epoch", "u.first_ts"), ("last_epoch", "u.last_ts"), ("record_epoch", "r.ts"))}
    c.execute("SET LOCAL jit = off")  # compiling it takes longer than running it
    return ph.execute("per_model", c, _PER_MODEL_SQL.format(
        **epochs, factors=_FACTORS, rollup_filter=_rollup_filter(args), where=where), {
            **args, "models": pairs.models, "providers": pairs.providers,
            "bounds": pairs.boundary_lists, "epochs": rate_epoch_sql("")[1][0]}).fetchall()


def _top(c, ph: Phases, measure: str, columns: str, where: str, args: dict[str, Any], hours: bool) -> list:
    source = _top_source(measure, where, _rollup_filter(args)) if hours else "records"
    return ph.execute(f"top_{measure}", c, _top_sql(measure, columns, where, source), args).fetchall()


def _cache_queries(c, ph: Phases, where: str, args: dict[str, Any], hours: bool = False) -> _CacheQueryResults:
    pair_inputs = _rate_pair_inputs(c, ph)
    per_model_rows = _per_model_rows(c, ph, pair_inputs, where, args)
    top_output = _top(
        c, ph, "output_tokens", "output_tokens, cache_read_tokens, eph1h_tokens, eph5_tokens, fresh_tokens",
        where, args, hours)
    top_create = _top(
        c, ph, "cache_creation_tokens", "cache_creation_tokens, eph1h_tokens, eph5_tokens, cache_read_tokens, "
        "output_tokens, fresh_tokens", f"{where} AND cache_creation_tokens > 0", args, hours)
    top_read = _top(
        c, ph, "cache_read_tokens", "cache_read_tokens, eph1h_tokens, eph5_tokens, output_tokens, fresh_tokens",
        f"{where} AND cache_read_tokens > 0", args, hours)

    return _CacheQueryResults(
        per_model_rows, top_output, top_create, top_read,
        pair_inputs.pair_bounds)


def _session_total(per_model: list) -> dict:
    session_total = {
        "turns": sum(m["turns"] for m in per_model),
        "fresh": sum(m["fresh"] for m in per_model),
        "cache_create": sum(m["cache_create"] for m in per_model),
        "cache_read": sum(m["cache_read"] for m in per_model),
        "output": sum(m["output"] for m in per_model),
        "eph5": sum(m["eph5"] for m in per_model),
        "eph1h": sum(m["eph1h"] for m in per_model),
        "cost_total": round(sum(m["cost_total"] for m in per_model), 4),
        "cost_buckets": {
            k: round(sum(m["cost_buckets"][k] for m in per_model), 4)
            for k in ("fresh", "create_5m", "create_1h", "read", "output",
                      "web_search")
        },
        "estimated_rate": any(m["estimated_rate"] for m in per_model),
    }
    total_in = (
        session_total["fresh"]
        + session_total["cache_create"]
        + session_total["cache_read"]
    )
    session_total["hit_rate_pct"] = round(
        (session_total["cache_read"] / total_in * 100.0) if total_in else 0.0, 1
    )
    return session_total


def _top_rows(rows, columns):
    out = []
    for row in rows:
        d = {}
        for col, v in zip(columns, row):
            if hasattr(v, "isoformat"):
                d[col] = v.isoformat()
            elif col == "cost":
                d[col] = float(v) if v is not None else 0.0
            elif col == "file_key":
                # Public form: the bucket segment never leaves the server
                # (SV-FILES-RECORDS).
                d[col] = r2.public_key(v)
            elif col in ("ts", "request_id", "model"):
                d[col] = v
            else:
                d[col] = int(v or 0)
        out.append(d)
    return out


@cache_response
def cache_view(
    rng: str = Query("30d", alias="range"),
    project: str | None = Query(None),
    model: str | None = Query(None),
) -> dict:
    """Prompt-cache totals per model and per session, with the top requests.

    Returns:
      {
        range, project,
        per_model: [{model, turns, fresh, cache_create, cache_read, output,
                     eph5, eph1h, hit_rate_pct, cost_total}],
        per_model_provider: [{same shape, plus provider}] -- one entry per
                     (model, provider); provider is null for a record
                     that named no serving host,
        session_total: {same shape, plus cost_buckets, summed across
                     per_model} -- the only entry carrying cost_buckets;
                     per_model / per_model_provider omit it,
        top_output: [{ts, line, request_id, model, output, c_read,
                      c_create_1h, c_create_5m, fresh, cost, file_key}],
        top_cache_create: [...],
        top_cache_read:   [...]
      }

    Cross-file uuid dedup is resolved at ingest into records.is_canonical
    (ingest.recompute_canonical); each query just filters a boolean.
    Records with NULL uuid (legacy) are always canonical.
    """
    window = parse_window(rng)

    ph = Phases("cache_view")
    with db.viz_conn() as c:
        if not window.live:  # whole hours, as usage_source
            ends = [window.since]
            if window.until.year < 9999:
                ends.append(window.until + timedelta(hours=1, microseconds=-1))
            hours = c.execute("SELECT date_trunc('hour', at) FROM unnest(%s::timestamptz[]) AS at", (ends,)).fetchall()
            window = window._replace(**{name: at for name, (at,) in zip(("since", "until"), hours)})
        query_results = _cache_queries(c, ph, _cache_filter(project, model), {
            "since": window.since, "until": window.until, "project": project, "model": model}, not window.live)

    per_model = fold_per_model(
        query_results.per_model_rows, pair_bounds=query_results.pair_bounds)
    per_model_provider = fold_per_model_provider(
        query_results.per_model_rows, pair_bounds=query_results.pair_bounds)
    # session_total SUMS per_model[].cost_buckets, so build it first; then
    # strip the decomposition from the two arrays — no
    # frontend file reads it there (only session_total.cost_buckets is
    # rendered). The fold helpers keep building it for their own callers.
    session_total = _session_total(per_model)
    for entry in (*per_model, *per_model_provider):
        entry.pop("cost_buckets", None)
    ph.done(models=len(per_model))

    return {
        "range": rng,
        "project": project,
        "per_model": per_model,
        "per_model_provider": per_model_provider,
        "session_total": session_total,
        "top_output": _top_rows(query_results.top_output, [
            "ts", "line", "request_id", "model",
            "output", "c_read", "c_create_1h", "c_create_5m", "fresh",
            "cost", "file_key",
        ]),
        "top_cache_create": _top_rows(query_results.top_create, [
            "ts", "line", "request_id", "model",
            "c_create", "c_create_1h", "c_create_5m", "c_read",
            "output", "fresh", "cost", "file_key",
        ]),
        "top_cache_read": _top_rows(query_results.top_read, [
            "ts", "line", "request_id", "model",
            "c_read", "c_create_1h", "c_create_5m",
            "output", "fresh", "cost", "file_key",
        ]),
    }


@router.get("/cache")
def cache_view_route(
    request: Request,
    rng: str = Query("30d", alias="range"),
    project: str | None = Query(None),
    model: str | None = Query(None),
) -> dict:
    """Route wrapper around the cached cache payload.

    The cached body always carries file_key on every top-request row,
    shared by all callers. Guests get a copied payload with file_key
    removed from those rows; the dict comprehensions preserve the cached
    object intact for later non-guest hits."""
    payload = cache_view(rng=rng, project=project, model=model)
    if bool(getattr(request.state, "is_guest", False)):
        row_lists = ("top_output", "top_cache_create", "top_cache_read")
        payload = {
            **payload,
            **{
                name: [{k: v for k, v in row.items() if k != "file_key"}
                       for row in payload[name]]
                for name in row_lists
            },
        }
    return payload
