"""Per-model long-context meter thresholds and factors.

long_context_meters groups model keys by threshold; optional per-model
input/output factors override the global defaults. Every member therefore
has an explicit threshold. A Claude-format record above its model's threshold bills
the band and carries the flag; every other Claude-format row keeps the
NULL marker (the reprice-equals-reparse law forces the decision
into the parse path). The Codex lane and the reprice re-derivation read the
same threshold.
"""
from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest

from backend import parse, pricing, rate_fingerprint
from backend.ingest_rate_state import record_updates, RateRow
from backend.ingest_reprice import _row_is_unchanged
from backend.parse_common import _to_dt

FIXTURE = (Path(__file__).resolve().parents[1] / "fixtures" / "parser"
           / "claude_meter_band.jsonl")

# A synthetic member at a 200k threshold, priced from controlled rows
# (SV-TEST-DATA): the live table's sonnet row is never pinned.
MEMBER = "claude-sonnet-4-5"
THRESHOLD = 200_000
RATES = {"fresh": 3.0, "create_5m": 3.75, "create_1h": 6.0, "read": 0.3,
         "output": 15.0}

MEMBERS = frozenset({"gpt-5-6-sol", MEMBER})
# The LOADED table keeps the complete per-model meter entry. The rates
# and factors are synthetic so no assertion can be mistaken for a live
# pricing fact (SV-TEST-DATA).
METERS = {MEMBER: [
    {"threshold": THRESHOLD, "input_mult": 5.0, "output_mult": 5.0},
    {"threshold": 400_000, "output_mult": 3.0},
    {"threshold": 800_000, "input_mult": 7.0}]}


def _install_tables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pricing, "LONG_CONTEXT_MODELS", MEMBERS)
    monkeypatch.setattr(pricing, "LONG_CONTEXT_METERS", METERS)
    monkeypatch.setattr(pricing, "MODEL_RATES",
                        {**pricing.MODEL_RATES, MEMBER: RATES})
    monkeypatch.setattr(pricing, "DATED_RATES", {})
    rate_fingerprint.clear_fingerprint_cache()


def test_long_context_threshold_reads_the_model_meter(monkeypatch):
    _install_tables(monkeypatch)
    assert pricing.long_context_threshold(MEMBER) == THRESHOLD
    assert pricing.long_context_threshold("anthropic/claude-sonnet-4.5") == THRESHOLD
    # A member without a meter entry keeps the global default.
    assert pricing.long_context_threshold("gpt-5.6-sol") == (
        pricing.LONG_CONTEXT_THRESHOLD)
    assert pricing.long_context_threshold(None) == pricing.LONG_CONTEXT_THRESHOLD


def test_meter_flag_decides_per_model(monkeypatch):
    _install_tables(monkeypatch)
    assert pricing.meter_flag(MEMBER, THRESHOLD + 1) is True
    assert pricing.meter_flag(MEMBER, THRESHOLD) is False, "the band is open"
    # A member below its own threshold stays flat.
    assert pricing.meter_flag(MEMBER, 1_000) is False
    # A non-member keeps the NULL marker whatever its tally.
    assert pricing.meter_flag("claude-opus-4-7", 10_000_000) is None


def _claude_line(model: str, in_tokens: int, eph5: int = 0, create: int = 0,
                 read: int = 0, eph1h: int = 0) -> bytes:
    return b"".join(json.dumps(line).encode() + b"\n" for line in [
        {"type": "user", "timestamp": "2026-06-01T12:00:00Z", "uuid": "u1",
         "message": {"role": "user", "content": "hi"}},
        {"type": "assistant", "timestamp": "2026-06-01T12:00:01Z",
         "uuid": "a1", "requestId": "req-1", "sessionId": "sess-1",
         "message": {"role": "assistant", "model": model,
                     "content": [{"type": "text", "text": "hello"}],
                     "usage": {"input_tokens": in_tokens,
                               "cache_creation_input_tokens": create,
                               "cache_read_input_tokens": read,
                               "cache_creation": {"ephemeral_5m_input_tokens": eph5, "ephemeral_1h_input_tokens": eph1h},
                               "output_tokens": 500}}},
    ])


def test_the_claude_path_bills_a_member_above_its_band(monkeypatch):
    _install_tables(monkeypatch)
    out = parse.parse_file("k/sess-1/sess-1.jsonl", FIXTURE.read_bytes())
    rec = out["records"][0]
    assert rec["long_context"] is True
    assert rec["fresh_tokens"] + rec["cache_read_tokens"] == 260_000
    metered = pricing.compute_cost(
        MEMBER, fresh=250_000, output=500, eph5=0, eph1h=0, unsplit_create=0, read=10_000,
        adjustments=pricing.CostAdjustments(long_context=True), ts=_to_dt("2026-06-01T12:00:01Z"))
    assert float(rec["cost_usd"]) == pytest.approx(round(metered, 6))


@pytest.mark.parametrize("model,tokens,expected", [
    ("claude-opus-4-7", 10_000_000, None),
    (MEMBER, 1_000, False),
], ids=["non-member-null", "below-band-false"])
def test_the_claude_path_stores_the_unbilled_marker(monkeypatch, model, tokens, expected):
    _install_tables(monkeypatch)
    out = parse.parse_file("k/sess-2/sess-2.jsonl", _claude_line(model, tokens))
    assert out["records"][0]["long_context"] is expected


def _codex_blob(model: str, last_input: int) -> bytes:
    usage = {"input_tokens": last_input, "cached_input_tokens": 0,
             "cache_write_input_tokens": 0, "output_tokens": 1_000,
             "reasoning_output_tokens": 0, "total_tokens": last_input + 1_000}
    lines = [
        {"timestamp": "2026-07-01T00:00:00.000Z", "type": "turn_context",
         "payload": {"model": model}},
        {"timestamp": "2026-07-01T00:00:01.000Z", "type": "event_msg",
         "payload": {"type": "token_count", "info": {
             "total_token_usage": usage, "last_token_usage": usage,
             "model_context_window": 400000}}},
    ]
    return b"".join(json.dumps(line).encode() + b"\n" for line in lines)


def test_the_codex_lane_decides_on_the_model_threshold(monkeypatch):
    blob = _codex_blob("gpt-5.6-sol", 250_000)
    # The global default leaves the record flat.
    out = parse.parse_file("codex/t1.jsonl", blob)
    assert out["records"][0]["long_context"] is False
    # The model's own meter pulls the band down to 200k.
    monkeypatch.setattr(pricing, "LONG_CONTEXT_METERS",
                        {**METERS, "gpt-5-6-sol": [{"threshold": 200_000}]})
    out = parse.parse_file("codex/t2.jsonl", blob)
    assert out["records"][0]["long_context"] is True


def _stale_row(model: str, window: int, flag: bool | None) -> RateRow:
    return RateRow(
        file_id=1, line_num=1, model=model, fresh_tokens=window, cache_creation_tokens=0, cache_read_tokens=0, output_tokens=100,
        eph5_tokens=0, eph1h_tokens=0, ts=None, long_context=flag, provider=None, cost_usd=Decimal(0), pricing_version="0",
        rate_fingerprint=None, request_fee_usd=None)


def test_reprice_derives_the_flag_from_the_model_threshold(monkeypatch):
    _install_tables(monkeypatch)
    # THE LEARNING TRANSITION: a pre-fold NULL row of a newly learned member
    # reprices to the band decision — what a reparse would store — not kept flat.
    learned = record_updates(_stale_row(MEMBER, THRESHOLD + 5_000, None))
    assert learned["long_context"] is True
    assert learned["cost_usd"] == pytest.approx(
        (205_000 * RATES["fresh"] * 5.0
         + 100 * RATES["output"] * 5.0) / 1_000_000)
    above = record_updates(_stale_row(MEMBER, THRESHOLD + 5_000, False))
    assert above["long_context"] is True
    below = record_updates(_stale_row(MEMBER, 5_000, False))
    assert below["long_context"] is False
    # The decision ignores the provider, because the parse's does: a
    # provider-tagged member row re-derives the same.
    prov_row = record_updates(
        RateRow(**{**_stale_row(MEMBER, THRESHOLD + 5_000, None)._asdict(),
                   "provider": "Acme"}))
    assert prov_row["long_context"] is True
    # A NON-MEMBER row keeps its stored flag: the parse stores NULL for a
    # Claude-format non-member and the threshold test's result for a
    # Codex-format one, and a kept flag matches one of the two paths.
    non_member = record_updates(_stale_row("claude-opus-4-7", 10_000_000, None))
    assert non_member["long_context"] is None
    kept_false = record_updates(_stale_row("claude-opus-4-7", 10_000_000, False))
    assert kept_false["long_context"] is False


def test_reprice_unbills_a_lapsed_members_stored_true(monkeypatch):
    """the membership lapsed but the stored flag is the
    member era's TRUE — below the global threshold the one non-member
    shape no parse path stores. The reprice re-derives the Codex path's
    threshold test for a non-member's stored TRUE: the row unbills; a
    TRUE above the global threshold is the Codex path's own shape and
    stands; FALSE and NULL non-member rows keep (every path's shape)."""
    _install_tables(monkeypatch)
    lapsed = record_updates(_stale_row("claude-opus-4-7", 250_000, True))
    assert lapsed["long_context"] is False
    codex_shaped = record_updates(_stale_row("claude-opus-4-7", 300_000, True))
    assert codex_shaped["long_context"] is True
    kept_false = record_updates(_stale_row("claude-opus-4-7", 250_000, False))
    assert kept_false["long_context"] is False
    kept_null = record_updates(_stale_row("claude-opus-4-7", 250_000, None))
    assert kept_null["long_context"] is None


def _band_cost(output: int, factors: tuple | None, fresh: int, eph5: int = 0, read: int = 0):
    in_mult, out_mult = factors or (1.0, 1.0)
    return pytest.approx(((fresh * RATES["fresh"] + eph5 * RATES["create_5m"]
                           + read * RATES["read"]) * in_mult
                          + output * RATES["output"] * out_mult) / 1e6, abs=1e-6)


@pytest.mark.parametrize("window,factors", [
    (1_000, None), (THRESHOLD, None), (THRESHOLD + 1, (5.0, 5.0)),
    (400_000, (5.0, 5.0)), (400_001, (pricing.LONG_CONTEXT_INPUT_MULT, 3.0)),
    (800_000, (pricing.LONG_CONTEXT_INPUT_MULT, 3.0)),
    (800_001, (7.0, pricing.LONG_CONTEXT_OUTPUT_MULT)),
    (9_000_000, (7.0, pricing.LONG_CONTEXT_OUTPUT_MULT))])
def test_a_record_prices_at_the_band_its_window_falls_in(monkeypatch, window, factors):
    _install_tables(monkeypatch)
    billed = factors is not None
    assert pricing.meter_flag(MEMBER, window) is billed
    read, create = window // 2, window // 4
    fresh = window - read - create
    stored = record_updates(RateRow(**{
        **_stale_row(MEMBER, window, None)._asdict(), "fresh_tokens": fresh,
        "cache_creation_tokens": create, "cache_read_tokens": read, "eph5_tokens": create + 1}))
    assert (stored["long_context"], stored["long_context_input_mult"],
            stored["long_context_output_mult"], stored["cost_usd"]) == (
                billed, *(factors or (None, None)),
                _band_cost(100, factors, fresh, create + 1, read))
    claude = parse.parse_file("k/s/s.jsonl", _claude_line(MEMBER, fresh, create + 1, create, read))
    codex = parse.parse_file("codex/t.jsonl", _codex_blob(MEMBER, window))
    assert [(out["records"][0]["long_context"], out["records"][0]["cost_usd"])
            for out in (claude, codex)] == [
                (billed, _band_cost(500, factors, fresh, create + 1, read)),
                (billed, _band_cost(1_000, factors, window))]


# One band without components, one with every component distinct, one
# with a single component and no input factor of its own.
COMPONENT_METERS = {MEMBER: [
    {"threshold": THRESHOLD, "input_mult": 5.0, "output_mult": 5.0},
    {"threshold": 400_000, "input_mult": 2.5, "output_mult": 6.5,
     "create_5m_mult": 3.5, "create_1h_mult": 4.5, "read_mult": 5.5},
    {"threshold": 800_000, "create_1h_mult": 9.0}]}
IN, OUT = pricing.LONG_CONTEXT_INPUT_MULT, pricing.LONG_CONTEXT_OUTPUT_MULT
STORED_METER = tuple(f"long_context_{name}_mult" for name in ("input", "output", "create_5m", "create_1h", "read"))


@pytest.mark.parametrize("window,factors,components", [
    (THRESHOLD + 1, (5.0,) * 5, (None,) * 3),
    (400_001, (2.5, 3.5, 4.5, 5.5, 6.5), (3.5, 4.5, 5.5)),
    (800_001, (IN, IN, 9.0, IN, OUT), (None, 9.0, None)),
], ids=["no-components", "every-component", "one-component"])
def test_each_cost_component_prices_at_its_band_factor(monkeypatch, window, factors, components):
    """An absent component is the band's input factor, so a band without
    components prices each term exactly as one input factor did."""
    _install_tables(monkeypatch)
    monkeypatch.setattr(pricing, "LONG_CONTEXT_METERS", COMPONENT_METERS)
    adjustments = pricing.CostAdjustments(long_context=True, meter_window=window)
    for tokens, rate, factor in (
            ("fresh", "fresh", factors[0]), ("eph5", "create_5m", factors[1]),
            ("eph1h", "create_1h", factors[2]), ("unsplit_create", "create_1h", factors[2]),
            ("read", "read", factors[3]), ("output", "output", factors[4])):
        n = {name: 1_000_003 if name == tokens else 0 for name in ("fresh", "output", "eph5", "eph1h", "unsplit_create", "read")}
        assert pricing.compute_cost(MEMBER, fresh=n["fresh"], output=n["output"], eph5=n["eph5"], eph1h=n["eph1h"],
                                    unsplit_create=n["unsplit_create"], read=n["read"], adjustments=adjustments) == (
            1_000_003 * RATES[rate] * factor / 1_000_000), tokens
    assert (pricing.long_context_factors(MEMBER, window),
            pricing.long_context_components(MEMBER, window)) == (factors, components)
    stored = record_updates(_stale_row(MEMBER, window, None))
    assert tuple(stored[column] for column in STORED_METER) == (factors[0], factors[4], *components)


def test_a_stored_factor_move_alone_is_written_not_restamped(monkeypatch):
    _install_tables(monkeypatch)
    monkeypatch.setattr(pricing, "LONG_CONTEXT_METERS", COMPONENT_METERS)
    updates = record_updates(_stale_row(MEMBER, 400_001, True))
    row = _stale_row(MEMBER, 400_001, True)._replace(
        cost_usd=Decimal(str(updates["cost_usd"])), **{column: updates[column] for column in STORED_METER})
    assert _row_is_unchanged(row, updates)
    for column in STORED_METER:
        assert not _row_is_unchanged(row._replace(**{column: 0.5}), updates), column
