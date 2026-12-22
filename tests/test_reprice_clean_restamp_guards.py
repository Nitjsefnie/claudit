"""Guards of the clean restamp; each test fails when its guard is deleted.

- the provider match in ``_SQL_CLEAN_RESTAMP``: two provider shapes of one
  model whose stored fingerprints coincide must not cross-match, or a row
  whose pair's rates moved is restamped at its old cost, not repriced;
- its two long-context guards: a row whose ``long_context`` flag disagrees
  with a stored multiplier is recomputed, not restamped;
- ``sorted(days)`` in ``rate_fingerprint._schedule``: a window's weekday
  order must not reach the digest.

All rate data is synthetic (SV-TEST-DATA): no live key or family pattern
matches, rates are unlike any real price, versions come from constants.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

# The fixtures register on import; pylint only sees names nobody calls.
from test_ingest import (  # pylint: disable=unused-import
    _fresh_db_fixture,
)

from backend import constants, db, ingest_reprice, parser_version, pricing, rate_fingerprint, timing
from tests import dims_seed

UTC = timezone.utc

# No live model key or tier pattern folds onto this pair; no live provider row.
_GUARD_MODEL = "zz-guard-model"
_GUARD_HOST = "xh"
_GUARD_PAIR = (_GUARD_MODEL, _GUARD_HOST)

# Unlike any real price; the provider card is 4x the model card, so a
# repriced cost differs from the seeded one by construction.
_MODEL_RATES = {"fresh": 1.5, "create_5m": 1.875, "create_1h": 3.0,
                "read": 0.15, "output": 7.5}
_PROVIDER_RATES = {"fresh": 6.0, "create_5m": 7.5, "create_1h": 12.0,
                   "read": 0.6, "output": 30.0}

# fresh, cache_creation, cache_read, output, eph5, eph1h: unsplit 1250.
_SEED_TS = datetime(2026, 5, 7, 10, 0, tzinfo=UTC)
_TOKENS = (1_000, 2_000, 3_000, 100, 250, 500)
_FILE_KEY = "claude/reprice-guard-test/sess-g/sess-g.jsonl"
_SEED_VERSION = "0"


def _hand_cost(rates: dict) -> float:
    """The tally's cost (SV-COST-SPLIT: unsplit at 1h), rounded as stored."""
    fresh, create, read, output, eph5, eph1h = _TOKENS
    unsplit = create - eph5 - eph1h
    input_cost = (fresh * rates["fresh"] + eph5 * rates["create_5m"]
                  + (eph1h + unsplit) * rates["create_1h"]
                  + read * rates["read"]) / 1_000_000
    return round(input_cost + output * rates["output"] / 1_000_000, 6)


def _seed_guard_row(c, line_num: int, *, provider: str | None,
                    fingerprint: str, cost: float) -> None:
    """One stale row of the guard pair, version '0' (test_reprice's shape)."""
    c.execute(
        "INSERT INTO projects (project_id, display_name, first_seen_at, last_seen_at) "
        "VALUES (%s, %s, %s, %s) ON CONFLICT (project_id) DO NOTHING",
        ("reprice-guard-test", "reprice-guard-test", _SEED_TS, _SEED_TS))
    c.execute(
        "INSERT INTO files (file_key, project_id, session_id, is_main, "
        "r2_etag, r2_size_bytes, r2_last_modified, parsed_at, "
        "parser_version) VALUES (%s, %s, %s, TRUE, %s, %s, %s, %s, %s) "
        "ON CONFLICT (file_key) DO NOTHING",
        (_FILE_KEY, "reprice-guard-test", "sess-guard", "seed-etag", 12,
         _SEED_TS, _SEED_TS, parser_version.PARSER_VERSION))
    fresh, create, read, output, eph5, eph1h = _TOKENS
    c.execute(
        "INSERT INTO records (file_id, line_num, ts, model_id, "
        "fresh_tokens, cache_creation_tokens, cache_read_tokens, "
        "output_tokens, eph5_tokens, eph1h_tokens, provider_id) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (dims_seed.file_id(c, _FILE_KEY), line_num, _SEED_TS,
         dims_seed.dim_id(c, "dim_model", _GUARD_MODEL),
         fresh, create, read, output, eph5, eph1h,
         None if provider is None
         else dims_seed.dim_id(c, "dim_provider", provider)))
    c.execute(
        "INSERT INTO records_price (file_id, line_num, cost_usd, pricing_version_id, "
        "rate_fingerprint_id) VALUES (%s, %s, %s, %s, %s)",
        (dims_seed.file_id(c, _FILE_KEY), line_num, cost,
         dims_seed.dim_id(c, "dim_pricing_version", _SEED_VERSION),
         dims_seed.dim_id(c, "dim_rate_fingerprint", fingerprint)))


def _guard_rows(c) -> dict[int, tuple]:
    """The two seeded rows as {line_num: (provider, cost, version, fp)}."""
    rows = c.execute(
        "SELECT r.line_num, dp.value, rp.cost_usd, pv.value, df.value "
        "FROM records r JOIN records_price rp ON rp.file_id = r.file_id AND rp.line_num = r.line_num JOIN files f ON f.file_id = r.file_id "
        "LEFT JOIN dim_provider dp ON dp.id = r.provider_id "
        "LEFT JOIN dim_pricing_version pv ON pv.id = rp.pricing_version_id "
        "LEFT JOIN dim_rate_fingerprint df ON df.id = rp.rate_fingerprint_id "
        "WHERE f.file_key = %s ORDER BY r.line_num",
        (_FILE_KEY,)).fetchall()
    assert len(rows) == 2, "both seeded rows must survive the pass"
    return {row[0]: row[1:] for row in rows}


def test_clean_restamp_keeps_the_provider_shapes_apart(fresh_db, monkeypatch, caplog):
    """The provider match in _SQL_CLEAN_RESTAMP (T1).

    Rows X (provider 'xh') and Y (NULL) share one stored fingerprint, the
    cross-shape collision free ids really produce (constructed here, since
    the test pins the predicate). A provider row for (M, 'xh') alone moves
    X's current fingerprint: X must be repriced at the provider card, Y
    restamped at its old cost. Without the provider match X cross-matches
    Y's triple and is restamped at the OLD cost: the X assertion fails.
    """
    monkeypatch.setattr(timing, "TIMING_ON", True)
    monkeypatch.setattr(
        pricing, "MODEL_RATES",
        {**pricing.MODEL_RATES, _GUARD_MODEL: dict(_MODEL_RATES)})
    seed_fp = rate_fingerprint.pair_fingerprint(_GUARD_MODEL, None)
    seed_cost = _hand_cost(_MODEL_RATES)
    assert seed_cost != _hand_cost(_PROVIDER_RATES), (
        "the provider card must price the tally differently, or the "
        "repriced-vs-restamped distinction below proves nothing")
    with db.viz_conn() as c:
        _seed_guard_row(c, 1, provider=_GUARD_HOST, fingerprint=seed_fp,
                        cost=seed_cost)
        _seed_guard_row(c, 2, provider=None, fingerprint=seed_fp,
                        cost=seed_cost)
        c.commit()

    # The move: a provider row for the 'xh' shape ONLY, dict-additive
    # with whole-row replacement (no other key's content is touched, so
    # the perturbed-data leg's appended entries stay in place).
    monkeypatch.setattr(
        pricing, "PROVIDER_RATES",
        {**pricing.PROVIDER_RATES, _GUARD_PAIR: dict(_PROVIDER_RATES)})
    rate_fingerprint.clear_fingerprint_cache()
    monkeypatch.setattr(
        constants, "PRICING_VERSION",
        str(int(constants.PRICING_VERSION) + 1))

    with caplog.at_level("INFO", logger="claudit.ingest"):
        changed = ingest_reprice.reprice_stale()
    assert " clean_rows=1 " in caplog.text, "row Y restamps set-wise although X shares its fingerprint"

    with db.viz_conn() as c:
        (x_provider, x_cost, x_version, x_fp), (y_provider, y_cost, y_version, y_fp) = _guard_rows(c).values()
    assert x_provider == _GUARD_HOST, "row X is the provider-shape row"
    assert float(x_cost) == _hand_cost(_PROVIDER_RATES), (
        "row X must be REPRICED at the provider card, not restamped at "
        "its old cost")
    assert x_fp == rate_fingerprint.pair_fingerprint(
        _GUARD_MODEL, _GUARD_HOST), "row X carries its pair's current fp"
    assert y_provider is None
    assert float(y_cost) == seed_cost, (
        "row Y's pair's inputs did not move: restamped only, cost kept")
    assert y_fp == seed_fp, "row Y's fingerprint is unchanged"
    assert x_version == constants.PRICING_VERSION
    assert y_version == constants.PRICING_VERSION
    assert changed == 1, "only row X's rate-derived data changed"


@pytest.mark.parametrize("meter", [(True, None, 1.5), (True, 2.0, None)],
                         ids=["input-mult-disagrees", "output-mult-disagrees"])
def test_clean_restamp_skips_a_row_whose_meter_flag_disagrees(
        fresh_db, monkeypatch, meter):
    """The two long-context guards of _SQL_CLEAN_RESTAMP, one case each: only
    the guard under test keeps this row out of the restamp, so the keyset path
    clears its flag (6,000 tokens is below any threshold) and counts it."""
    monkeypatch.setattr(
        pricing, "MODEL_RATES",
        {**pricing.MODEL_RATES, _GUARD_MODEL: dict(_MODEL_RATES)})
    rate_fingerprint.clear_fingerprint_cache()
    with db.viz_conn() as c:
        _seed_guard_row(c, 1, provider=None, cost=_hand_cost(_MODEL_RATES),
                        fingerprint=rate_fingerprint.pair_fingerprint(_GUARD_MODEL, None))
        c.execute("UPDATE records_price SET long_context = %s, "
                  "long_context_input_mult = %s, long_context_output_mult = %s", meter)
        c.commit()
    monkeypatch.setattr(
        constants, "PRICING_VERSION", str(int(constants.PRICING_VERSION) + 1))
    changed = ingest_reprice.reprice_stale()
    with db.viz_conn() as c:
        row = c.execute(
            "SELECT long_context, long_context_input_mult, long_context_output_mult, "
            "(SELECT value FROM dim_pricing_version WHERE id = pricing_version_id) "
            "FROM records_price").fetchone()
    assert row == (False, None, None, constants.PRICING_VERSION), row
    assert changed == 1, "the recomputed row's provenance changed"


def test_schedule_weekday_order_is_normalised(monkeypatch):
    """sorted(days) in rate_fingerprint._schedule (T3).

    A window's days are a SET: both orders of one day set fingerprint
    alike, a different set differently. The window rides the TAIL index
    (0: the pair has no dated window). Drop sorted() and the two orders
    serialize differently: the equality assertion fails.
    """
    monkeypatch.setattr(
        pricing, "PROVIDER_RATES",
        {**pricing.PROVIDER_RATES, _GUARD_PAIR: dict(_PROVIDER_RATES)})

    def set_schedule(days: list[str]) -> None:
        monkeypatch.setattr(
            pricing, "PROVIDER_SCHEDULES",
            {**pricing.PROVIDER_SCHEDULES,
             _GUARD_PAIR: {0: [(days, 1320, 120, dict(_PROVIDER_RATES))]}})
        rate_fingerprint.clear_fingerprint_cache()

    set_schedule(["monday", "tuesday"])
    fp_ordered = rate_fingerprint.pair_fingerprint(_GUARD_MODEL, _GUARD_HOST)
    set_schedule(["tuesday", "monday"])
    fp_swapped = rate_fingerprint.pair_fingerprint(_GUARD_MODEL, _GUARD_HOST)
    assert fp_swapped == fp_ordered, (
        "the same window's weekday order must not reach the digest")
    set_schedule(["monday"])
    fp_single = rate_fingerprint.pair_fingerprint(_GUARD_MODEL, _GUARD_HOST)
    assert fp_single != fp_ordered, (
        "a different day set must still move the fingerprint")
    rate_fingerprint.clear_fingerprint_cache()
