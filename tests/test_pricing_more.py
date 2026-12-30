"""Model-resolution tests moved out of test_pricing.py (synthetic rows,
plus live-table exact-key checks in the style the live table allows)."""
from __future__ import annotations

import pytest

from backend import pricing
from tests.refresh_fixture_builders import LIVE_RATE_KEY_SETS


def test_a_service_tier_scales_the_token_rates_of_the_models_it_lists(monkeypatch: pytest.MonkeyPatch) -> None:
    rates = dict(zip(pricing.RATE_FIELDS, (1, 2, 3, 4, 5)), web_search=0.5)
    monkeypatch.setattr(pricing, "MODEL_RATES", {"acme-1": rates, "acme-2": rates})
    monkeypatch.setattr(pricing, "SERVICE_TIERS", {"fast": {"acme-1": 3}})
    fast, unlisted = (pricing.resolve(model, None, "fast") for model in ("acme-1", "acme-2"))
    assert (fast.kind, fast.rates) == (
        "exact", dict(zip(pricing.RATE_FIELDS, (3, 6, 9, 12, 15)), web_search=0.5))
    assert (unlisted.estimated, unlisted.rates) == (True, rates)
    assert pricing.resolve("local/acme-1", None, "fast").kind == "exact"


def test_opus_5_5_suffix_and_provider_aliases_keep_their_synthetic_row(
        monkeypatch: pytest.MonkeyPatch) -> None:
    older_key = "claude-acme-opus-5"
    newer_key = "claude-acme-opus-5-5"
    rows = {
        older_key: dict(zip(pricing.RATE_FIELDS, (1, 2, 3, 4, 5))),
        newer_key: dict(zip(pricing.RATE_FIELDS, (6, 7, 8, 9, 10))),
    }
    monkeypatch.setattr(pricing, "MODEL_RATES", rows)
    monkeypatch.setattr(pricing, "DATED_RATES", {})

    for variant in (newer_key, f"{newer_key}[1m]", f"anthropic.{newer_key}"):
        result = pricing.resolve(variant)
        assert result.kind == "exact"
        assert result.key == newer_key
        assert result.rates is rows[newer_key]
    older = pricing.resolve(older_key)
    assert older.rates is rows[older_key]
    assert older.rates is not rows[newer_key]


def test_match_key_memoizes_per_normalised_id() -> None:
    """the reprice pass matches keys for over a million rows
    naming few distinct models, so the longest-key scan is memoized per
    norm — the second call is a dict hit with the same answer. A norm
    matching nothing caches that too; the conftest autouse fixture keeps
    every test's entries out of every other's."""
    norm = "synthetic-norm-issue-350"
    first = pricing._match_key(norm)  # pylint: disable=protected-access
    assert first is None, "no table key prefixes a synthetic norm"
    assert norm in pricing._MATCH_KEY_CACHE  # pylint: disable=protected-access
    assert pricing._match_key(norm) is first  # pylint: disable=protected-access


def test_gpt_6_1_sol_resolves_exact_distinct_from_gpt_6_sol():
    """Dotted and dashed GPT-6.1 Sol ids resolve their own exact row.
    The shorter gpt-6-sol key cannot absorb them: literal-prefix matching diverges
    at the version digit. Test exact-key resolution independently of live prices."""
    sol = pricing.resolve("gpt-6.1-sol")
    dashed = pricing.resolve("gpt-6-1-sol")
    shorter = pricing.resolve("gpt-6-sol")
    assert sol.kind == dashed.kind == "exact"
    assert sol.key == dashed.key == "gpt-6-1-sol"
    assert shorter.key == "gpt-6-sol"
    assert set(sol.rates) in LIVE_RATE_KEY_SETS
    assert sol.rates is not shorter.rates


def test_the_live_rate_key_sets_keep_their_negative_space():
    """Allow the optional web_search rate while keeping the row shape closed.
    Any key set outside the two admitted shapes must be refused."""
    assert {*pricing.RATE_FIELDS, "bogus"} not in LIVE_RATE_KEY_SETS
    assert frozenset() not in LIVE_RATE_KEY_SETS
    assert frozenset({"web_search"}) not in LIVE_RATE_KEY_SETS
