"""The Codex long-context meter survives every re-derivation.

A Codex record above the 272k threshold is stored at 2x input side /
1.5x output, whatever plan served the rollout. Any endpoint
that rebuilds per-component cost from the stored tokens must apply the
same multipliers or its breakdown stops summing to the stored cost_usd
(SV-DATED-RATES). records.long_context persists the decision; these
tests pin the flag end to end: parse → ingest → /api/cache (the fold)
and → /api/dashboard (the hourly grain the browser breakdown prices
from).
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import api, constants, db, ingest, ingest_reprice, pricing
from backend import rate_fingerprint
from tests import scratch_db
from tests import dims_seed


# 300k prompt / 2k output, no rate_limits (the API shape): the record
# lands over the threshold with the meter armed — which is every plan's
# shape.
_USAGE = {
    "input_tokens": 300_000, "cached_input_tokens": 290_000,
    "cache_write_input_tokens": 0, "output_tokens": 2_000,
    "reasoning_output_tokens": 1_000, "total_tokens": 302_000,
}
# Resolve the rollout's rate at its request timestamp.
_BLOB_TS = datetime(2026, 6, 14, 12, 3, tzinfo=timezone.utc)
_BLOB = b"".join(
    json.dumps(line).encode() + b"\n"
    for line in [
        {"timestamp": "2026-06-14T12:00:01.000Z", "type": "session_meta",
         "payload": {"session_id": "00000000-0000-4000-8000-0000000000f9"}},
        {"timestamp": "2026-06-14T12:00:02.000Z", "type": "turn_context",
         "payload": {"model": "gpt-5.6-sol"}},
        {"timestamp": "2026-06-14T12:00:03.000Z", "type": "event_msg",
         "payload": {"type": "token_count",
                     "info": {"total_token_usage": _USAGE,
                              "last_token_usage": _USAGE}}},
    ]
)
_SEARCH_MODEL = "gpt-5.6-sol"
_SEARCH_HOST = "SearchHost"
_OLD_SEARCH_RATE = 0.0137
_NEW_SEARCH_RATE = 0.045
_ZERO_TOKEN_RATES = {"fresh": 0.0, "create_5m": 0.0, "create_1h": 0.0, "read": 0.0, "output": 0.0}
_FRESH_TOKEN_RATES = {"fresh": 2.0, "create_5m": 0.0, "create_1h": 0.0, "read": 0.0, "output": 0.0}


@dataclass(frozen=True)
class _SearchRecord:
    ts: datetime
    cost: float
    searches: int
    fresh_tokens: int = 0


_SEARCH_CUTOVER = datetime(2026, 7, 1, tzinfo=timezone.utc)


def _install_search_rate_tables(monkeypatch, token_rates: dict) -> None:
    before = {**token_rates, "web_search": _OLD_SEARCH_RATE}
    after = {**token_rates, "web_search": _NEW_SEARCH_RATE}
    monkeypatch.setattr(pricing, "PROVIDER_RATES", {("gpt-5-6-sol", _SEARCH_HOST): after})
    monkeypatch.setattr(pricing, "PROVIDER_DATED_RATES", {
        ("gpt-5-6-sol", _SEARCH_HOST): [(_SEARCH_CUTOVER, before)]})
    monkeypatch.setattr(pricing, "PROVIDER_STARTS", {})
    monkeypatch.setattr(pricing, "PROVIDER_SCHEDULES", {})
    monkeypatch.setattr(pricing, "RATE_EPOCHS", [_SEARCH_CUTOVER])


def _seed_search_records(records: tuple[_SearchRecord, ...]) -> None:
    with db.viz_conn() as c:
        row = c.execute(
            "SELECT f.file_key FROM records r "
            "JOIN files f ON f.file_id = r.file_id LIMIT 1").fetchone()
        assert row is not None
        file_key = row[0]
        c.execute(
            "DELETE FROM records r USING files f "
            "WHERE r.file_id = f.file_id AND f.file_key = %s", (file_key,))
        host_id = dims_seed.dim_id(c, "dim_provider", _SEARCH_HOST)
        model_id = dims_seed.dim_id(c, "dim_model", _SEARCH_MODEL)
        c.execute("UPDATE usage_rollup SET provider_id = %s WHERE model_id = %s", (host_id, model_id))
        for line_num, record in enumerate(records, start=1):
            fid = dims_seed.file_id(c, file_key)
            mid = dims_seed.dim_id(c, "dim_model", _SEARCH_MODEL)
            provid = dims_seed.dim_id(c, "dim_provider", _SEARCH_HOST)
            vid = dims_seed.dim_id(c, "dim_pricing_version", constants.PRICING_VERSION)
            c.execute(
                "INSERT INTO records (file_id, line_num, ts, model_id, "
                "fresh_tokens, cache_creation_tokens, cache_read_tokens, "
                "output_tokens, eph5_tokens, eph1h_tokens, "
                "web_search_requests, provider_id) "
                "VALUES (%s, %s, %s, %s, %s, 0, 0, 0, 0, 0, %s, %s)",
                (fid, line_num, record.ts, mid,
                 record.fresh_tokens, record.searches, provid),
            )
            c.execute(
                "INSERT INTO records_price (file_id, line_num, cost_usd, "
                "pricing_version_id) VALUES (%s, %s, %s, %s)",
                (fid, line_num, record.cost, vid),
            )
        c.commit()


def _cache_search_model_row(codex_app) -> tuple[dict, dict]:
    """The search model's per_model entry (for its cost_total) and the
    session total — the only entry carrying cost_buckets.
    _seed_search_records leaves this model the sole one, so the session
    total's buckets are this model's."""
    body = codex_app.get("/api/cache?range=3650d").json()
    model_row = next(row for row in body["per_model"] if row["model"] == _SEARCH_MODEL)
    assert "cost_buckets" not in model_row
    return model_row, body["session_total"]


@pytest.fixture(name="fresh_db")
def _fresh_db_fixture(monkeypatch):
    """Per-test schema reset on a separate DB (same shape as
    test_multi_bucket's fixture, kept local so this module stands alone)."""
    yield from scratch_db.scratch_viz_database(monkeypatch, "long_context")


@pytest.fixture(name="codex_app")
def _codex_app_fixture(fresh_db, tmp_path, monkeypatch):
    mirror = tmp_path / "codex" / "sessions" / "payg" / "s1"
    mirror.mkdir(parents=True)
    (mirror / "wire.jsonl").write_bytes(_BLOB)
    monkeypatch.setenv("CLAUDIT_R2_ENDPOINT", f"file://{tmp_path}/")
    monkeypatch.setenv("CLAUDIT_R2_BUCKET", "codex")

    result = ingest.run_ingest(trigger="manual")
    assert result["error"] is None, result["error"]
    assert result["inserted"] == 1

    a = FastAPI()
    a.include_router(api.router)
    return TestClient(a)


def test_ingest_persists_the_long_context_flag(codex_app):
    with db.viz_conn() as c:
        row = c.execute(
            "SELECT long_context, long_context_input_mult, "
            "long_context_output_mult FROM records_price").fetchone()
        rollup_row = c.execute("SELECT long_context FROM usage_rollup").fetchone()
    assert row is not None and rollup_row is not None
    assert row[0] is True
    factors = pricing.long_context_factors("gpt-5.6-sol", 300_000)
    assert (row[1], row[2]) == (factors.fresh, factors.output)
    assert rollup_row[0] is True, (
        "the rollup grain must carry the flag or the hourly breakdown "
        "cannot price it"
    )


def test_cache_cost_buckets_sum_to_the_stored_cost(codex_app):
    """/api/cache re-derives per-component cost from summed tokens; for a
    long-context record that needs the 2x/1.5x multipliers, or the buckets
    fall short of the stored cost_total they decompose. The record's
    300k input splits 10k fresh + 290k cache-read (Codex's cached_input
    is a subset), and the meter multiplies the WHOLE input side."""
    body = codex_app.get("/api/cache?range=3650d").json()
    m = body["per_model"][0]
    assert m["model"] == "gpt-5.6-sol"
    assert "cost_buckets" not in m
    # The session total is the only entry carrying the decomposition, and
    # the fixture holds one model, so its buckets are this model's.
    buckets = body["session_total"]["cost_buckets"]
    assert body["session_total"]["cost_total"] > 0
    # Three valued buckets + the total, each rounded to 4 decimals:
    # they can disagree by up to 6 * 5e-5 = 3e-4 whatever the rates are.
    assert m["cost_total"] == pytest.approx(sum(buckets.values()), abs=3e-4)
    # Read expected rates at the record's own timestamp, as the fold does.
    rates = pricing.rate_for("gpt-5.6-sol", _BLOB_TS)
    assert buckets["fresh"] == pytest.approx(
        10_000 * rates["fresh"] * pricing.LONG_CONTEXT_INPUT_MULT / 1_000_000,
        abs=1e-4,
    )
    assert buckets["read"] == pytest.approx(
        290_000 * rates["read"] * pricing.LONG_CONTEXT_INPUT_MULT / 1_000_000,
        abs=1e-4,
    )
    assert buckets["output"] == pytest.approx(
        2_000 * rates["output"] * pricing.LONG_CONTEXT_OUTPUT_MULT / 1_000_000,
        abs=1e-4,
    )


def test_cache_fold_uses_stored_total_for_zero_token_search_rows(
        codex_app, monkeypatch):
    _install_search_rate_tables(monkeypatch, _ZERO_TOKEN_RATES)
    _seed_search_records((
        _SearchRecord(_SEARCH_CUTOVER - timedelta(seconds=1), 0.0274, 2),
        _SearchRecord(_SEARCH_CUTOVER, 0.135, 3),
    ))

    model_row, session_total = _cache_search_model_row(codex_app)
    assert model_row["cost_total"] == pytest.approx(0.1624)
    assert session_total["cost_buckets"]["web_search"] == pytest.approx(0.1624)
    assert sum(session_total["cost_buckets"].values()) == pytest.approx(0.1624)


def test_cache_fold_places_token_and_search_cost_in_each_rate_epoch(
        codex_app, monkeypatch):
    """The real SQL epoch grouping must price both nonzero token and search
    components at their own dated rates."""
    # sv-test-data: synthetic fresh/search rates and independently calculated totals.
    _install_search_rate_tables(monkeypatch, _FRESH_TOKEN_RATES)
    _seed_search_records((
        _SearchRecord(_SEARCH_CUTOVER - timedelta(seconds=1), 2.0274, 2,
                      fresh_tokens=1_000_000),
        _SearchRecord(_SEARCH_CUTOVER, 4.135, 3, fresh_tokens=2_000_000),
    ))

    model_row, session_total = _cache_search_model_row(codex_app)
    expected_search = 2 * _OLD_SEARCH_RATE + 3 * _NEW_SEARCH_RATE
    assert model_row["cost_total"] == pytest.approx(6.1624)
    assert session_total["cost_buckets"]["web_search"] == pytest.approx(expected_search)
    assert session_total["cost_buckets"]["fresh"] == pytest.approx(6.0)
    assert sum(session_total["cost_buckets"].values()) == pytest.approx(6.1624)


def _seed_meter_pair(model: str, old_fingerprint: str) -> None:
    """Retarget the first stored record to the meter pair and plant a
    second row carrying the old factors (the dim-FK shape)."""
    with db.viz_conn() as c:
        file_key, line_num = c.execute(
            "SELECT f.file_key, r.line_num FROM records r "
            "JOIN files f ON f.file_id = r.file_id "
            "ORDER BY f.file_key, r.line_num"
        ).fetchone() or (None, None)
        assert file_key is not None and line_num is not None
        mid = dims_seed.dim_id(c, "dim_model", model)
        vid = dims_seed.dim_id(c, "dim_pricing_version", "0")
        fpid = dims_seed.dim_id(c, "dim_rate_fingerprint", old_fingerprint)
        fid = dims_seed.file_id(c, file_key)
        c.execute(
            "UPDATE records r SET model_id = %s, ts = %s, fresh_tokens = %s, "
            "cache_creation_tokens = 2000000, cache_read_tokens = 1000000, "
            "output_tokens = %s, eph5_tokens = 1000000, eph1h_tokens = 1000000, "
            "provider_id = NULL "
            "FROM files f "
            "WHERE r.file_id = f.file_id AND f.file_key = %s "
            "  AND r.line_num = %s",
            (mid, _BLOB_TS, 1_000_000, 1_000_000, file_key, line_num),
        )
        c.execute(
            "UPDATE records_price rp SET cost_usd = %s, long_context = TRUE, "
            "pricing_version_id = %s, rate_fingerprint_id = %s, "
            "long_context_input_mult = 5.0, long_context_output_mult = 5.0 "
            "FROM records r JOIN files f ON f.file_id = r.file_id "
            "WHERE rp.file_id = r.file_id AND rp.line_num = r.line_num "
            "  AND f.file_key = %s AND r.line_num = %s",
            (63.5, vid, fpid, file_key, line_num),
        )
        c.execute(
            "INSERT INTO records (file_id, line_num, ts, model_id, "
            "fresh_tokens, output_tokens, cache_creation_tokens, cache_read_tokens, eph5_tokens, eph1h_tokens) "
            "VALUES (%s, %s, %s, %s, 1000000, 1000000, 2000000, 1000000, 1000000, 1000000)",
            (fid, line_num + 1, _BLOB_TS, mid),
        )
        c.execute(
            "INSERT INTO records_price (file_id, line_num, cost_usd, "
            "long_context, pricing_version_id, rate_fingerprint_id, "
            "long_context_input_mult, long_context_output_mult) "
            "VALUES (%s, %s, 63.5, TRUE, %s, %s, 5.0, 5.0)",
            (fid, line_num + 1, vid, fpid),
        )
        c.commit()


def test_mixed_stored_factor_pairs_decompose_stored_total(
        codex_app, monkeypatch):
    """A committed partial reprice leaves old and new meter pairs together.

    The two synthetic records share model, provider, rate epoch, and flag.
    Repricing one row's band to (6, 5) plus cache factors, then aborting
    before the next batch, must leave per-record provenance for the
    /api/cache aggregation to split their total of 152.9 without drift.
    """
    model = "synthetic-meter-reprice-878"
    rates = {"fresh": 2.0, "create_5m": 2.5, "create_1h": 4.0, "read": 0.2, "output": 4.0}
    lower = {"threshold": 100_000, "input_mult": 5.0, "output_mult": 5.0}
    monkeypatch.setattr(pricing, "MODEL_RATES", {model: rates})
    monkeypatch.setattr(pricing, "DATED_RATES", {})
    monkeypatch.setattr(pricing, "LONG_CONTEXT_MODELS", frozenset({model}))
    monkeypatch.setattr(pricing, "LONG_CONTEXT_METERS", {model: [lower, {**lower, "threshold": 500_000}]})
    rate_fingerprint.clear_fingerprint_cache()
    old_fingerprint = rate_fingerprint.pair_fingerprint(model, None)

    _seed_meter_pair(model, old_fingerprint)

    monkeypatch.setattr(pricing, "LONG_CONTEXT_METERS", {model: [lower, {
        "threshold": 500_000, "input_mult": 6.0, "output_mult": 5.0,
        "create_5m_mult": 8.0, "create_1h_mult": 9.0, "read_mult": 7.0}]})
    rate_fingerprint.clear_fingerprint_cache()
    current_fingerprint = rate_fingerprint.pair_fingerprint(model, None)
    assert current_fingerprint != old_fingerprint, (
        "a meter-factor change must prevent the fingerprint clean-restamp")
    future_version = str(int(constants.PRICING_VERSION) + 100)
    monkeypatch.setattr(constants, "PRICING_VERSION", future_version)
    monkeypatch.setattr(ingest_reprice, "REPRICE_BATCH", 1)
    stop_checks = iter((False, True))
    with pytest.raises(ingest_reprice.IngestAborted):
        ingest_reprice.reprice_stale(should_stop=lambda: next(stop_checks))

    with db.viz_conn() as c:
        rows = c.execute(
            "SELECT rp.cost_usd, rp.long_context_input_mult, rp.long_context_output_mult, rp.long_context_create_5m_mult, "
            "rp.long_context_create_1h_mult, rp.long_context_read_mult, df.value, pv.value "
            "FROM records r JOIN records_price rp ON rp.file_id = r.file_id AND rp.line_num = r.line_num "
            "JOIN files f ON f.file_id = r.file_id "
            "LEFT JOIN dim_rate_fingerprint df "
            "  ON df.id = rp.rate_fingerprint_id "
            "LEFT JOIN dim_pricing_version pv "
            "  ON pv.id = rp.pricing_version_id "
            "ORDER BY f.file_key, r.line_num").fetchall()

    body = codex_app.get("/api/cache?range=3650d").json()
    model_row = next(row for row in body["per_model"] if row["model"] == model)
    assert model_row["cost_total"] == pytest.approx(152.9)
    assert "cost_buckets" not in model_row
    # The synthetic model is the sole one here, so the session total's
    # decomposition is its own.
    assert sum(body["session_total"]["cost_buckets"].values()) == \
        pytest.approx(152.9)
    assert [(float(cost), *factors) for cost, *factors, _fingerprint, _version in rows] == [
        (89.4, 6.0, 5.0, 8.0, 9.0, 7.0), (63.5, 5.0, 5.0, None, None, None)]
    assert rows[0][6:] == (current_fingerprint, constants.PRICING_VERSION)
    assert rows[1][6:] == (old_fingerprint, "0")
    ingest.rebuild_rollup()
    for span in ("3650d", "24h"):
        if span == "24h":
            with db.viz_conn() as c:
                c.execute("UPDATE records SET ts = now()")
                c.commit()
        hourly = codex_app.get(f"/api/dashboard?range={span}&fresh=1").json()["hourly"]
        assert sorted((*(h.get(f"long_context_{c}_mult") for c in ("input", "output", "create_5m", "create_1h", "read")),
                       h["cost_usd"]) for h in hourly) == [(5.0, 5.0, None, None, None, 63.5), (6.0, 5.0, 8.0, 9.0, 7.0, 89.4)]


def test_dashboard_hourly_rows_carry_the_flag(codex_app):
    """The hourly grain carries long_context and the stored pair, here a
    legacy row's none, so the browser breakdown can price each row."""
    with db.viz_conn() as c:
        c.execute("UPDATE records_price SET long_context_input_mult = NULL, "
                  "long_context_output_mult = NULL")
        c.commit()
    ingest.rebuild_rollup()
    body = codex_app.get("/api/dashboard?range=3650d&fresh=1").json()
    assert body["hourly"], "the range covers the record"
    assert all((e["long_context"], e["long_context_input_mult"], e["long_context_output_mult"])
               == (True, None, None) for e in body["hourly"])
    assert body["hourly"][0]["input_tokens"] == 10_000
    assert body["hourly"][0]["cache_read_tokens"] == 290_000
