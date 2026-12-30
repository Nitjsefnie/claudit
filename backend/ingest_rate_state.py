"""Shared stored-row pricing (SV-REPRICE)."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import NamedTuple

from backend import constants, dims, pricing, rate_fingerprint


SELECT_RATE_STATE = """
    SELECT r.file_id, r.line_num, dm.value, r.fresh_tokens,
           r.cache_creation_tokens, r.cache_read_tokens, r.output_tokens,
           r.eph5_tokens, r.eph1h_tokens, r.ts, rp.long_context,
           dp.value, rp.cost_usd, pv.value, df.value, rp.request_fee_usd,
           rp.long_context_input_mult, rp.long_context_output_mult,
           r.web_search_requests, rp.long_context_create_5m_mult,
           rp.long_context_create_1h_mult, rp.long_context_read_mult, r.ctx_input
      FROM records r JOIN records_price rp ON rp.file_id = r.file_id AND rp.line_num = r.line_num
      JOIN dim_model dm ON dm.id = r.model_id
      LEFT JOIN dim_provider dp ON dp.id = r.provider_id
      LEFT JOIN dim_pricing_version pv ON pv.id = rp.pricing_version_id
      LEFT JOIN dim_rate_fingerprint df ON df.id = rp.rate_fingerprint_id
"""

SELECT_ADOPTED_RATE_STATE = SELECT_RATE_STATE.replace(
    "FROM records r JOIN records_price rp", "FROM upd r LEFT JOIN records_price rp")

SQL_REPRICE = """
    UPDATE records_price rp
       SET cost_usd = d.cost, long_context = d.flag,
           request_fee_usd = NULL,
           long_context_input_mult = d.input_mult,
           long_context_output_mult = d.output_mult,
           long_context_create_5m_mult = d.create_5m_mult,
           long_context_create_1h_mult = d.create_1h_mult,
           long_context_read_mult = d.read_mult,
           pricing_version_id = %s, rate_fingerprint_id = d.f
      FROM unnest(%s::bigint[], %s::bigint[], %s::float8[], %s::boolean[],
                  %s::float8[], %s::float8[], %s::float8[], %s::float8[],
                  %s::float8[], %s::bigint[])
           AS d(k, n, cost, flag, input_mult, output_mult, create_5m_mult,
                create_1h_mult, read_mult, f)
     WHERE rp.file_id = d.k AND rp.line_num = d.n
"""


class RateRow(NamedTuple):
    """Stored inputs and rate state."""

    file_id: int
    line_num: int
    model: str
    fresh_tokens: int
    cache_creation_tokens: int
    cache_read_tokens: int
    output_tokens: int
    eph5_tokens: int
    eph1h_tokens: int
    ts: datetime | None
    long_context: bool | None
    provider: str | None
    cost_usd: Decimal
    pricing_version: str | None
    rate_fingerprint: str | None
    request_fee_usd: Decimal | None
    long_context_input_mult: float | None = None
    long_context_output_mult: float | None = None
    web_search_requests: int | None = None
    long_context_create_5m_mult: float | None = None
    long_context_create_1h_mult: float | None = None
    long_context_read_mult: float | None = None
    ctx_input: int | None = None


# The meter factors a record stores beside its cost, in SQL_REPRICE order.
METER_COLUMNS = ("long_context_input_mult", "long_context_output_mult",
                 "long_context_create_5m_mult", "long_context_create_1h_mult",
                 "long_context_read_mult")


def stored_meter(model: str, window: int, long_context: bool | None) -> dict:
    """The band's pair and raw cache factors; all None for a flat record."""
    if not long_context:
        return dict.fromkeys(METER_COLUMNS)
    factors = pricing.long_context_factors(model, window)
    return dict(zip(METER_COLUMNS, (factors.fresh, factors.output,
                                    *pricing.long_context_components(model, window))))


def stored_pricing_version_is_newer(stored: str | None,
                                    current: str) -> bool:
    """Protect newer integer versions; unparseable versions are not newer."""
    if stored is None:
        return False
    try:
        return int(stored) > int(current)
    except (TypeError, ValueError):
        return False


def newer_pricing_versions(conn) -> dict[int, str]:
    """Stored versions newer than this binary's, by dim id; their rows defer model adoption."""
    return {key: value for key, value in conn.execute(
        "SELECT id, value FROM dim_pricing_version").fetchall()
        if stored_pricing_version_is_newer(value, constants.PRICING_VERSION)}


def record_updates(row: RateRow) -> dict:
    """Derive cost and meter provenance from the row's own stored inputs."""
    unsplit_create = max(
        0, row.cache_creation_tokens - row.eph5_tokens - row.eph1h_tokens)
    window = (row.fresh_tokens + row.cache_creation_tokens + row.cache_read_tokens
              if row.ctx_input is None else row.ctx_input)
    if pricing.is_long_context_model(row.model):
        long_context = window > pricing.long_context_threshold(row.model)
    elif row.long_context:
        # Recheck Codex/lapsed-member TRUEs to unbill rows below threshold.
        long_context = window > pricing.long_context_threshold(row.model)
    else:
        long_context = row.long_context
    res = pricing.resolve(row.model, row.ts, row.provider)
    cost = pricing.compute_cost(
        row.model,
        fresh=row.fresh_tokens,
        output=row.output_tokens,
        eph5=row.eph5_tokens,
        eph1h=row.eph1h_tokens,
        unsplit_create=unsplit_create,
        read=row.cache_read_tokens,
        adjustments=pricing.CostAdjustments(
            long_context=bool(long_context),
            web_search_requests=row.web_search_requests,
            meter_window=window,
        ),
        res=res,
    )
    return {
        "cost_usd": round(cost, 6),
        "long_context": long_context,
        **stored_meter(row.model, window, long_context),
        # Search fees are priced into cost_usd from search counts; no note-derived request fee is kept.
        "request_fee_usd": None,
        "pricing_version": constants.PRICING_VERSION,
    }


def rate_update(row: RateRow, fingerprint_id: int,
                updates: dict | None = None) -> tuple:
    """One sidecar UPDATE tuple, from `updates` when already derived."""
    updates = record_updates(row) if updates is None else updates
    return (row.file_id, row.line_num, updates["cost_usd"], updates["long_context"],
            *(updates[column] for column in METER_COLUMNS), fingerprint_id)


def write_rate_updates(conn, version_id: int, updates: list[tuple]) -> int:
    """Write within the caller's transaction."""
    if not updates:
        return 0
    return conn.execute(SQL_REPRICE, (version_id, *map(list, zip(*updates)))).rowcount


def reprice_adopted(conn, rows: list[RateRow]) -> int:
    """Reprice sidecars from the adoption UPDATE's returned state."""
    if not rows:
        return 0
    fingerprints = [rate_fingerprint.pair_fingerprint(row.model, row.provider)
                    for row in rows]
    fp_ids = dims.dim_ids(conn, "dim_rate_fingerprint", fingerprints)
    version_id = dims.dim_id(conn, "dim_pricing_version", constants.PRICING_VERSION)
    return write_rate_updates(conn, version_id, [
        rate_update(row, fp_ids[fp]) for row, fp in zip(rows, fingerprints)])
