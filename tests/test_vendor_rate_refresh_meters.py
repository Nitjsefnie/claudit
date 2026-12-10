from __future__ import annotations

import json

import pytest

from tests.test_vendor_rate_refresh import (
    GPT_ID, GPT_KEY, RATE_FIELDS, RATES, TRACKED, MainRun,
    _band, _catalog, _doc, _endpoint, _load, _main_doc, _meter_for,
    _move_meter, _per_token, _run, _payload, _price, vendor,
)
from tests.pricing_row_helpers import decoded_pricing_doc
from tests.vendor_rate_refresh_helpers import STAMP


@pytest.mark.parametrize(("base_rates", "band", "factors"), [
    pytest.param({}, {}, {}, id="representable"),
    pytest.param({"read": 0.07}, {"read": 0.35}, {}, id="representable-inexact"),
    pytest.param({"read": 0.07}, {"read": 0.35000000003}, {}, id="representable-at-ten-decimals"),
    pytest.param({"fresh": 3.0, "read": 3.0, "write": None, "write_1h": None}, {"fresh": 10.0, "read": 10.0, "write": None, "write_1h": None}, {"input_mult": 3.3333333333}, id="factor-equals-input"),
    pytest.param({}, {"read": 0.7}, {"read_mult": 7.0}, id="read"),
    pytest.param({}, {"write": 8.75}, {"create_5m_mult": 7.0}, id="5m-write"),
    pytest.param({}, {"write_1h": 16.0}, {"create_1h_mult": 8.0}, id="1h-write"),
    pytest.param({}, {"read": 0.7, "write": 7.5, "write_1h": 16.0}, {"read_mult": 7.0, "create_5m_mult": 6.0, "create_1h_mult": 8.0}, id="all-three"),
    pytest.param({}, {"write": 8.75, "write_1h": None}, {"create_5m_mult": 7.0, "create_1h_mult": 4.375}, id="5m-write-sets-1h"),
    pytest.param({"write": 3.0, "write_1h": None}, {"write": 10.0, "write_1h": None}, {"create_5m_mult": 3.3333333333, "create_1h_mult": 3.3333333333}, id="non-terminating-ratio"),
])
def test_each_listed_cache_price_off_the_input_factor_folds_as_its_own_factor(base_rates, band, factors):
    """Factors come from the effective rates: an unlisted 1h write is the band's 5m write."""
    listed = _price(**{"fresh": 5.0, "output": 25.0, "read": 0.5, "write": 6.25, "write_1h": 10.0, **band}, min_prompt_tokens=100_000)
    base = _price(**{"fresh": 1.0, "output": 5.0, "read": 0.1, "write": 1.25, "write_1h": 2.0, **base_rates}, overrides=[listed])
    doc, out = _run(_doc(), _catalog(GPT_ID), {GPT_ID: _payload(_endpoint("openai", base))})
    assert not out.refusals and not out.notices
    assert _meter_for(doc, GPT_KEY) == {"threshold": 100_000, "input_mult": 5.0, "output_mult": 5.0, **factors}


@pytest.mark.parametrize(("field", "base_rate", "band_rate", "reason"), [
    ("read", 0.0, 0.5, "cache read factor cannot be inferred from a zero base rate: base 0, band 0.5"),
    ("read", 0.1, 0.0, "cache read factor is not positive and finite: base 0.1, band 0"),
], ids=["zero-base", "zero-band"])
def test_a_cache_price_without_a_valid_factor_refuses_its_band(field, base_rate, band_rate, reason):
    price = _price(1.0, 5.0, **{field: base_rate}, overrides=[_price(5.0, 25.0, **{field: band_rate}, min_prompt_tokens=100_000)])
    doc, out = _run(_doc(), _catalog(GPT_ID), {GPT_ID: _payload(_endpoint("openai", price))})
    assert len(out.refusals) == 1 and not out.notices and reason in out.refusals[0]
    assert _meter_for(doc, GPT_KEY) is None


def test_main_folds_a_cache_band_off_the_input_factor(tmp_path, capsys):
    base = _price(1.0, 5.0, read=0.1, write=1.25, write_1h=2.0, overrides=[_price(5.0, 25.0, read=0.7, write=7.5, write_1h=16.0, min_prompt_tokens=100_000)])
    run = MainRun(tmp_path, _main_doc({}, []), _catalog(GPT_ID), {GPT_ID: _payload(_endpoint("openai", base))})
    rc, out, err = run(capsys)
    assert rc == 0 and "[threshold 100000, input x5, output x5, 5m write x6, 1h write x8, read x7]" in out, err
    assert decoded_pricing_doc(json.loads(run.pricing_path.read_text(encoding="utf-8")))["long_context_meters"] == [
        {"threshold": 100_000, "models": [{GPT_KEY: {"input_mult": 5.0, "output_mult": 5.0, "read_mult": 7.0, "create_5m_mult": 6.0, "create_1h_mult": 8.0}}]}]


def test_main_reprices_provider_row_when_its_band_factors_change(tmp_path, capsys):
    """Provider main accepts a changed coherent band while learning it."""
    old_meter = {"threshold": 100_000, "input_mult": 2.0, "output_mult": 1.5}
    doc = _doc(tracked={GPT_KEY: dict(TRACKED)}, members=[GPT_KEY], meters={GPT_KEY: old_meter})
    doc["providers"] = {GPT_KEY: {"Vendor": [{"from": None, **RATES}]}}
    base = _price(2.0, 10.0, read=0.2, write=2.5, write_1h=4.0)
    base["overrides"] = [_band(2.0, 10.0, read=0.2, write=2.5, write_1h=4.0, threshold=100_000, input_mult=6.0, output_mult=3.0)]
    run = MainRun(tmp_path, doc, _catalog(GPT_ID), {GPT_ID: _payload(_endpoint("openai", base))})

    rc, _out, err = run(capsys)

    assert rc == 0, err
    updated = decoded_pricing_doc(json.loads(run.pricing_path.read_text(encoding="utf-8")))
    history = updated["providers"][GPT_KEY]["Vendor"]
    assert len(history) == 2
    assert history[-1]["from"] == STAMP
    assert {field: history[-1][field] for field in RATE_FIELDS} == {"fresh": 2.0, "create_5m": 2.5, "create_1h": 4.0, "read": 0.2, "output": 10.0}
    assert updated["long_context_meters"] == [{"threshold": 100_000, "models": [{GPT_KEY: {"input_mult": 6.0, "output_mult": 3.0}}]}]


def test_existing_meter_rewrite_report_keeps_meter_on():
    move = vendor.VendorMove(GPT_ID, GPT_KEY, meter=_move_meter(100_000, input_mult=5.0, output_mult=5.0))
    report = _load("refresh_report").vendor_report("2031-01-01T00:00:00Z", vendor.VendorOutcome(moves=[move]))
    assert "[threshold 100000, input x5, output x5]" in report
    assert "long-context meter on" in report
    assert "long-context meter off" not in report


def test_threshold_move_preserves_source_and_destination_siblings():
    source_sibling = "gpt-sibling-9"
    destination_sibling = "gpt-destination-9"
    doc, out = _run(
        _doc(
            tracked={
                GPT_KEY: dict(TRACKED),
                source_sibling: {"id": "openai/sibling-9"},
                destination_sibling: {"id": "openai/destination-9"},
            },
            members=[GPT_KEY, source_sibling, destination_sibling],
            meters={
                GPT_KEY: {"threshold": 200_000},
                source_sibling: {"threshold": 200_000, "input_mult": 3.0},
                destination_sibling: {"threshold": 300_000, "output_mult": 2.5},
            }),
        _catalog(GPT_ID),
        {GPT_ID: _payload(_endpoint("openai", _price(1.0, 5.0, read=0.1, write=1.25, write_1h=2.0, overrides=[_band(
            1.0, 5.0, read=0.1, write=1.25, write_1h=2.0, threshold=300_000, input_mult=5.0, output_mult=3.0)])))})

    assert not out.refusals and not out.notices
    assert doc["long_context_meters"] == [
        {"threshold": 200_000, "models": [{source_sibling: {"input_mult": 3.0}}]},
        {"threshold": 300_000, "models": [
             {destination_sibling: {"output_mult": 2.5}},
             {GPT_KEY: {"input_mult": 5.0, "output_mult": 3.0}},
         ]},
    ]
    assert out.moves == [vendor.VendorMove(GPT_ID, GPT_KEY, meter=_move_meter(300_000, input_mult=5.0, output_mult=3.0))]


def test_non_text_modality_prices_never_refuse_a_first_party_listing():
    """Image/audio prices and an output-priced reasoning price, at top level
    and in the band, leave the text rows, the meter and the tracking intact."""
    band = {**_band(1.0, 5.0, read=0.1), "audio": "0.00006", "input_audio_cache": "0.00002", "image": "0.00001"}
    price = _price(1.0, 5.0, read=0.1, image="0.00004", audio="0.00003", input_audio_cache="0.00001",
                   internal_reasoning=_per_token(5.0) + "0", overrides=[band])
    doc, out = _run(_doc(), _catalog(GPT_ID), {GPT_ID: _payload(_endpoint("openai", price))})
    assert not out.refusals and not out.notices
    assert doc["openrouter"]["models"][GPT_KEY] == TRACKED
    assert out.moves == [vendor.VendorMove(GPT_ID, GPT_KEY, added=True, membership="+", meter=_move_meter(272_000))]


@pytest.mark.parametrize(("price", "key"), [
    pytest.param({"image": "0.1", "audio": 0.1, "input_audio_cache": "0.1"}, None, id="modalities"),
    pytest.param({"completion": "0.000002", "internal_reasoning": "2e-6"}, None, id="reasoning-is-output"),
    pytest.param({"completion": "0.000002", "internal_reasoning": "0.000003"}, "internal_reasoning", id="reasoning-differs"),
    pytest.param({"internal_reasoning": "0.000002"}, "internal_reasoning", id="reasoning-without-output"),
    pytest.param({"completion": "0.000002", "internal_reasoning": "free"}, "internal_reasoning", id="reasoning-unreadable"),
    pytest.param({"internal_reasoning": "0", "request": "0.001"}, "request", id="other-key"),
])
def test_the_first_unmodelled_pricing_key(price, key):
    assert vendor.unmodelled_price_key(price) == key


@pytest.mark.parametrize("thresholds", [(32_000, 256_000), (32_000, 128_000, 256_000)], ids=["two", "three"])
def test_every_listed_band_lands_in_its_own_threshold_group(thresholds):
    factors = [{"input_mult": 2.0 + n, "output_mult": 1.5} for n in range(len(thresholds))]
    bands = [_band(1.0, 5.0, threshold=t, **f) for t, f in zip(thresholds, factors)]
    doc, out = _run(_doc(), _catalog(GPT_ID), {GPT_ID: _payload(_endpoint("openai", _price(1.0, 5.0, overrides=bands[::-1])))})
    assert not out.refusals and not out.notices
    assert doc["long_context_meters"] == [{"threshold": t, "models": [{GPT_KEY: {"input_mult": f["input_mult"]}} if n else GPT_KEY]}
                                          for n, (t, f) in enumerate(zip(thresholds, factors))]
    assert out.moves == [vendor.VendorMove(GPT_ID, GPT_KEY, added=True, membership="+", meter=sum((_move_meter(t, **f) for t, f in zip(thresholds, factors)), []))]


def test_a_moved_band_set_drops_vacated_groups_and_creates_new_ones():
    doc = _doc(tracked={GPT_KEY: dict(TRACKED), "gpt-sibling-9": {"id": "openai/sibling-9"}})
    doc["long_context_meters"] = [{"threshold": 32_000, "models": [GPT_KEY]},
                                  {"threshold": 256_000, "models": ["gpt-sibling-9", {GPT_KEY: {"input_mult": 9.0}}]}]
    price = _price(1.0, 5.0, overrides=[_band(1.0, 5.0, threshold=t) for t in (128_000, 256_000)])
    doc, out = _run(doc, _catalog(GPT_ID), {GPT_ID: _payload(_endpoint("openai", price))})
    assert not out.refusals and doc["long_context_meters"] == [
        {"threshold": 128_000, "models": [GPT_KEY]}, {"threshold": 256_000, "models": ["gpt-sibling-9", GPT_KEY]}]
    assert out.moves == [vendor.VendorMove(GPT_ID, GPT_KEY, meter=_move_meter(128_000) + _move_meter(256_000))]


def test_the_vendor_pass_leaves_the_meter_of_a_key_without_vendor_host():
    doc = _doc(tracked={GPT_KEY: {"id": GPT_ID}}, meters={GPT_KEY: {"threshold": 50_000, "input_mult": 7.0}})
    price = _price(1.0, 5.0, overrides=[_band(1.0, 5.0, threshold=300_000)])
    after, out = _run(doc, _catalog(GPT_ID), {GPT_ID: _payload(_endpoint("openai", price))})
    assert after["long_context_meters"] == doc["long_context_meters"] and not out.refusals
    assert out.moves == [vendor.VendorMove(GPT_ID, GPT_KEY, context_length=131072)]
