"""Vendor refresh tests with synthetic catalog and endpoint data only."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from backend import long_context, pricing, pricing_load
from backend.pricing_document import serialize_pricing_doc
from tests.vendor_rate_refresh_helpers import (
    GLM_ID, GLM_KEY, GPT_ID, GPT_KEY, NOW, RATE_FIELDS, RATES, ROOT, TRACKED, _band, _catalog, _doc,
    _endpoint, _load, _meter_for, _meter_map, _move_meter, _payload, _per_token, _price, _run, vendor,
)
_LISTED = ("GPT", "0.00000175", "0.000014")  # tokenizer, prompt and completion of a priced model


def test_a_new_model_joins_the_tracked_set():
    doc, out = _run(_doc(), _catalog(GPT_ID), {GPT_ID: _payload(
        _endpoint("openai", _price(1.0, 5.0, read=0.1, write=1.25, write_1h=2.0)))})
    assert not out.refusals and not out.notices
    assert doc["openrouter"]["models"][GPT_KEY] == TRACKED
    assert GPT_KEY not in doc["models"], "the vendor pass writes no rates"
    assert doc["providers"] == {}
    assert out.moves == [vendor.VendorMove(GPT_ID, GPT_KEY, added=True)]


@pytest.mark.parametrize("model_id,key,resolve,endpoints,expected", [
    pytest.param(GPT_ID, GPT_KEY, None, [
        _endpoint("openai", _price(1.0, 5.0), host="OpenAI"),
        _endpoint("openai/fast", _price(2.5, 12.5), host="OpenAI Fast"),
        _endpoint("openai/flex", _price(0.5, 2.5), host="OpenAI Flex"),
        _endpoint("openai/fp8", _price(0.3, 1.2, image_output="0.00004"))],
        {**TRACKED, "vendor_host": "OpenAI"}, id="bare-tag"),
    pytest.param(GLM_ID, GLM_KEY, None, [
        _endpoint("z-ai/fp8", _price(0.2, 1.0, read=0.02)),
        _endpoint("z-ai/fp4", _price(0.2, 1.0, read=0.02))],
        {**TRACKED, "id": GLM_ID}, id="equal-suffixed-prices"),
    pytest.param(
        GPT_ID, GPT_KEY,
        {GPT_KEY: {"tag": "openai/int4", "why": "the int4 tier is the list price"}}, [
            _endpoint("openai/mxfp4", _price(1.0, 5.0), host="OpenAI Mxfp4"),
            _endpoint("openai/int4", _price(2.0, 9.0), host="OpenAI")],
        {**TRACKED, "vendor_host": "OpenAI"}, id="resolve-pin"),
    pytest.param(GLM_ID, GLM_KEY, None, [
        _endpoint("z-ai", _price(0.2, 1.0, overrides=[{
            "utc_days": ["monday"], "utc_start": 0, "utc_end": 100,
            "prompt": _per_token(0.1), "completion": _per_token(0.5)}]))],
        {**TRACKED, "id": GLM_ID}, id="weekly-schedule"),
])
def test_vendor_endpoint_selection(model_id, key, resolve, endpoints, expected):
    doc, out = _run(_doc(resolve=resolve), _catalog(model_id), {model_id: _payload(*endpoints)})
    assert not out.refusals and not out.notices
    assert doc["openrouter"]["models"][key] == expected


@pytest.mark.parametrize("tracked,models,added", [
    ({}, None, True), ({GPT_KEY: {"id": "openai/retained-id"}}, None, False), ({"gpt-alias": {"id": GPT_ID}}, None, False),
    ({}, {GPT_KEY: [{"from": None, **RATES}]}, False), ({"alias-model": {"id": "meta-llama/gpt-test-9.9"}}, None, True),
], ids=["untracked", "derived-key", "id-under-another-key", "models-table-key", "id-under-another-namespace"])
def test_third_party_hosts_alone_track_the_model_once(tracked, models, added):
    before = _doc(tracked=tracked, models=models)
    doc, out = _run(before, _catalog(GPT_ID), {GPT_ID: _payload(_endpoint("azure", _price(1.0, 5.0), host="Azure"))})
    before["openrouter"]["models"].update({GPT_KEY: {"id": GPT_ID}} if added else {})  # _run ran on a copy
    assert doc == before and not out.refusals and not out.notices
    assert out.moves == ([vendor.VendorMove(GPT_ID, GPT_KEY, added=True)] if added else [])


def test_ambiguous_vendor_prices_refuse():
    doc, out = _run(_doc(), _catalog(GPT_ID), {GPT_ID: _payload(
        _endpoint("openai/mxfp4", _price(1.0, 5.0)),
        _endpoint("openai/int4", _price(2.0, 9.0)))})
    assert not out.moves and len(out.refusals) == 1
    assert "openrouter.vendor.resolve" in out.refusals[0]
    assert GPT_KEY not in doc["openrouter"]["models"]


@pytest.mark.parametrize("same_price_tier", [False, True], ids=["two-prices", "same-price-tier"])
def test_vendor_unique_quantization_selection(same_price_tier: bool) -> None:
    endpoints = [
        _endpoint("openai/highspeed", _price(2.0, 9.0), host="Vendor Highspeed"),
        _endpoint("openai/fp8", _price(1.0, 5.0), host="Vendor FP8")]
    if same_price_tier:
        endpoints.insert(0, _endpoint("openai/zdr", _price(1.0, 5.0), host="Vendor ZDR"))
    doc, out = _run(_doc(), _catalog(GPT_ID), {GPT_ID: _payload(*endpoints)})
    assert not out.refusals
    assert doc["openrouter"]["models"][GPT_KEY] == {**TRACKED, "vendor_host": "Vendor FP8"}
    assert len(out.notices) == 1
    assert "rule-resolved (unique quantization)" in out.notices[0]
    assert "took the fp8 endpoint 'openai/fp8' over service tiers" in out.notices[0]
    if same_price_tier:
        assert "equal-price tags 'openai/fp8', 'openai/zdr'" in out.notices[0]


def test_vendor_unique_quantization_refuses_unknown_offering() -> None:
    endpoints = [_endpoint("openai/fp8", _price(1.0, 5.0)), _endpoint("openai/highspeed", _price(2.0, 9.0))]
    # Prove the rule can select before adding the offering that disqualifies it.
    _, control = _run(_doc(), _catalog(GPT_ID), {GPT_ID: _payload(*endpoints)})
    assert not control.refusals
    endpoints.append(_endpoint("openai/special", _price(3.0, 12.0)))
    doc, out = _run(_doc(), _catalog(GPT_ID), {GPT_ID: _payload(*endpoints)})
    assert not out.moves and not out.notices
    assert out.refusals == [
        f"{GPT_ID}: the vendor lists 3 endpoints "
        "(openai/fp8, openai/highspeed, openai/special) at 3 prices; "
        f"record a pin in openrouter.vendor.resolve.{GPT_KEY}"]
    assert GPT_KEY not in doc["openrouter"]["models"]


def test_unadaptable_single_vendor_endpoint_keeps_original_selection() -> None:
    doc, out = _run(_doc(), _catalog(GLM_ID), {GLM_ID: _payload(
        _endpoint("z-ai/fp8", _price(
            1.0, 5.0, overrides=[{"utc_days": ["notaday"]}])))})
    assert not out.refusals and not out.notices
    assert doc["openrouter"]["models"][GLM_KEY] == {**TRACKED, "id": GLM_ID}
    assert out.moves == [vendor.VendorMove(GLM_ID, GLM_KEY, added=True)]


def test_unadaptable_vendor_pair_keeps_original_ambiguity_refusal() -> None:
    before = _doc()
    doc, out = _run(before, _catalog(GLM_ID), {GLM_ID: _payload(
        _endpoint("z-ai/fp8", _price(
            1.0, 5.0, overrides=[{"utc_days": ["notaday"]}])),
        _endpoint("z-ai/int4", _price(2.0, 9.0)))})
    assert out.refusals == [
        f"{GLM_ID}: the vendor lists 2 endpoints (z-ai/fp8, z-ai/int4) "
        f"at 2 prices; record a pin in openrouter.vendor.resolve.{GLM_KEY}"]
    assert not out.moves and not out.notices
    assert doc == before


@pytest.mark.parametrize("resolve,payload,needle", [
    pytest.param({GPT_KEY: {"select": "cheapest"}},
                 _payload(_endpoint("openai", _price(1.0, 5.0))), "pin", id="malformed-pin"),
    pytest.param(
        None, _payload({
            key: value for key, value in _endpoint("openai", _price(1.0, 5.0)).items()
            if key != "provider_name"}), "no provider", id="no-provider-name"),
    pytest.param(None, {"data": {}}, "unrecognised", id="broken-payload"),
])
def test_invalid_vendor_selection_refuses(resolve, payload, needle):
    _, out = _run(_doc(resolve=resolve), _catalog(GPT_ID), {GPT_ID: payload})
    assert len(out.refusals) == 1 and needle in out.refusals[0]


def test_stale_vendor_pin_with_one_price_is_a_notice():
    doc, out = _run(_doc(resolve={GPT_KEY: {"tag": "openai/gone", "why": "once was"}}),
                    _catalog(GPT_ID), {GPT_ID: _payload(_endpoint("openai", _price(1.0, 5.0)))})
    assert out.refusals == []
    assert doc["openrouter"]["models"][GPT_KEY] == TRACKED
    notice, = out.notices
    assert "openai/gone" in notice and "listed tags: 'openai'" in notice
    assert "one price remained; no rule was needed" in notice


def test_a_variant_id_is_never_added():
    batch_id = GPT_ID + ":batch"
    doc, out = _run(_doc(), _catalog(GPT_ID, batch_id), {GPT_ID: _payload(_endpoint("openai", _price(1.0, 5.0)))})
    assert not out.refusals
    assert doc["openrouter"]["models"] == {GPT_KEY: TRACKED}
    assert [m.id for m in out.moves] == [GPT_ID]


def test_only_exact_text_output_models_reach_vendor_selection() -> None:
    image_id = "openai/gpt-image-test"
    audio_id = "openai/gpt-audio-test"
    missing_architecture_id = "openai/gpt-missing-architecture-test"
    missing_output_id = "openai/gpt-missing-output-test"
    text_id = "openai/gpt-text-test"
    image_key, text_key = "gpt-image-test", "gpt-text-test"
    existing = {"id": image_id, "vendor_host": "Existing OpenAI"}
    doc = _doc(tracked={image_key: existing}, members=[image_key], meters={image_key: {"threshold": 200_000}})
    catalog = _catalog(image_id, audio_id, missing_architecture_id, missing_output_id, text_id)
    catalog["data"][0]["architecture"]["output_modalities"] = ["image", "text"]
    catalog["data"][1]["architecture"]["output_modalities"] = ["text", "audio"]
    del catalog["data"][2]["architecture"]
    catalog["data"][3]["architecture"] = {"input_modalities": ["text"]}
    selected: list[str] = []

    def fetch_endpoints(model_id: str) -> dict:
        selected.append(model_id)
        return _payload(_endpoint("openai", _price(1.0, 5.0)))

    out = vendor.vendor_pass(doc, lambda: catalog, fetch_endpoints)

    assert selected == [text_id]
    assert not out.notices and not out.refusals
    assert out.moves == [vendor.VendorMove(text_id, text_key, added=True)]
    assert doc["openrouter"]["models"] == {
        image_key: existing,
        text_key: {"id": text_id, "vendor_host": "Vendor", "context_length": 131072},
    }
    assert doc["long_context_meters"] == [{"threshold": 200_000, "models": [image_key]}]


@pytest.mark.parametrize("tokenizer,prompt,completion,echo,outcome", [
    ("Router", "-1", "-1", None, "router"), ("Router", "0.1", "0.2", None, "refused"),
    ("Other", "-1", "-1", None, "refused"), ("Router", "-1", "0.2", None, "refused"),
    ("Router", "0.1", "-1", None, "refused"), ("Router", -1, -1, None, "refused"),
    (*_LISTED, "openai/gpt-5.2-chat", "unserved"),  # the live shape: priced, listed, unserved
    (*_LISTED, "openai/gpt-5.2", "unserved"), (*_LISTED, ["openai/gpt-5.2-chat"], "refused"), (*_LISTED, "", "refused")])
def test_an_empty_endpoints_answer_is_a_notice_only_for_a_router_or_an_unserved_model(tokenizer, prompt, completion, echo, outcome):
    model_id = "openai/gpt-5.2-chat"
    catalog = _catalog(model_id)
    catalog["data"][0]["architecture"]["tokenizer"] = tokenizer
    catalog["data"][0]["pricing"] = {"prompt": prompt, "completion": completion}
    payload = {"data": {"name": "OpenAI: GPT-5.2 Chat", "architecture": {}, "endpoints": [], **({} if echo is None else {"id": echo})}}
    catalogs, calls, doc, before = [catalog], [], _doc(prefixes=["openai"]), _doc(prefixes=["openai"])
    out = vendor.vendor_pass(doc, catalogs.pop, lambda mid: calls.append(mid) or payload)
    assert not catalogs and not out.moves and doc == before and calls == ([] if outcome == "router" else [model_id])
    assert out.notices == {"router": [f"{model_id}: a router with no price of its own; skipped"], "unserved": [
        f"{model_id}: OpenRouter lists it, but no endpoint serves it; skipped"]}.get(outcome, [])
    assert (f"serves it; skipped: {model_id}" in vendor.vendor_report("", out)) is (outcome == "unserved")
    assert out.refusals == ([f"{model_id}: no endpoints listed; read as a broken fetch, "
                             "never as every host vanishing"] if outcome == "refused" else [])


def test_the_prefix_list_is_config():
    """Catalog ids outside configured prefixes are ignored."""
    doc, out = _run(_doc(prefixes=["openai"]), _catalog(GLM_ID), {GLM_ID: _payload(_endpoint("z-ai", _price(0.2, 1.0)))})
    assert out.moves == [] and not out.refusals and not out.notices
    assert doc["openrouter"]["models"] == {}


def test_a_tracked_entry_is_never_re_added():
    doc, out = _run(_doc(tracked={GPT_KEY: dict(TRACKED)}),
                    _catalog(GPT_ID),
                    {GPT_ID: _payload(_endpoint(
                        "openai", _price(1.0, 5.0, read=0.1, write=1.25,
                                         write_1h=2.0)))})
    assert not out.refusals and out.moves == []
    assert doc["openrouter"]["models"][GPT_KEY] == TRACKED


def test_a_delisted_tracked_id_is_untouched():
    """A delisted tracked key and its membership remain unchanged."""
    doc, out = _run(_doc(tracked={GPT_KEY: dict(TRACKED)}, members=[GPT_KEY]),
                    _catalog(GLM_ID),
                    {GLM_ID: _payload(_endpoint("z-ai", _price(0.2, 1.0)))})
    assert doc["openrouter"]["models"][GPT_KEY] == TRACKED
    assert GPT_KEY in _meter_map(doc)
    assert [m.id for m in out.moves] == [GLM_ID]


def test_entries_with_no_vendor_source_stand_byte_identical():
    """Non-vendor rows stand byte-identical while another vendor is added."""
    bonsai = [{"from": None, **dict(zip(RATE_FIELDS, (1.0, 1.25, 2.0, 0.1, 5.0)))}]
    deepseek = {"id": "deepseek/deepseek-v9-9", "resolve": {}}
    doc, _out = _run(
        _doc(models={"bonsai-2-27b": bonsai},
             tracked={"deepseek/deepseek-v9-9": deepseek}),
        _catalog(GPT_ID),
        {GPT_ID: _payload(_endpoint(
            "openai", _price(1.0, 5.0, read=0.1, write=1.25, write_1h=2.0)))})
    assert doc["openrouter"]["models"][GPT_KEY] == TRACKED
    assert doc["models"]["bonsai-2-27b"] == bonsai, "the models row was touched"
    assert (doc["openrouter"]["models"]["deepseek/deepseek-v9-9"] == deepseek), "the non-vendor tracked entry was touched"


@pytest.mark.parametrize("threshold,factors,cache", [
    pytest.param(long_context.LONG_CONTEXT_THRESHOLD, {}, {"read": 0.1},
                 id="default-meter"),
    pytest.param(100_000, {"input_mult": 5.0, "output_mult": 5.0},
                 {"read": 0.1, "write": 1.25, "write_1h": 2.0}, id="custom-meter"),
])
def test_banded_model_joins_the_meter_with_its_entry(threshold, factors, cache):
    listing = _price(1.0, 5.0, **cache, overrides=[_band(1.0, 5.0, **cache, threshold=threshold, **factors)])
    doc, out = _run(_doc(), _catalog(GPT_ID), {GPT_ID: _payload(_endpoint("openai", listing))})
    assert not out.refusals and not out.notices
    assert GPT_KEY in _meter_map(doc)
    assert doc["openrouter"]["models"][GPT_KEY] == TRACKED
    assert doc["long_context_meters"] == [{"threshold": threshold, "models": [{GPT_KEY: factors} if factors else GPT_KEY]}]
    assert out.moves == [vendor.VendorMove(GPT_ID, GPT_KEY, added=True, membership="+", meter=_move_meter(threshold, **factors))]


@pytest.mark.parametrize("threshold", [long_context.LONG_CONTEXT_THRESHOLD, 200_000])
def test_banded_tracked_entry_folds_membership_and_meter(threshold):
    doc, out = _run(
        _doc(tracked={GPT_KEY: dict(TRACKED)}), _catalog(GPT_ID),
        {GPT_ID: _payload(_endpoint("openai", _price(
            1.0, 5.0, read=0.1, write=1.25, write_1h=2.0,
            overrides=[_band(1.0, 5.0, read=0.1, write=1.25,
                             write_1h=2.0, threshold=threshold)])))})
    assert not out.refusals and out.notices == []
    assert out.moves == [vendor.VendorMove(GPT_ID, GPT_KEY, membership="+", meter=_move_meter(threshold))]
    assert doc["long_context_meters"] == [{"threshold": threshold, "models": [GPT_KEY]}]


def test_band_removal_leaves_the_meter():
    doc, out = _run(
        _doc(tracked={GPT_KEY: dict(TRACKED)}, members=[GPT_KEY],
             meters={GPT_KEY: {"threshold": 200_000}}),
        _catalog(GPT_ID),
        {GPT_ID: _payload(_endpoint("openai", _price(1.0, 5.0, read=0.1)))})
    assert out.moves == [vendor.VendorMove(GPT_ID, GPT_KEY, membership="-")]
    meters = _meter_map(doc)
    assert isinstance(meters, dict) and not meters
    assert doc["long_context_meters"] == []


@pytest.mark.parametrize("stored,threshold,factors,cache", [
    pytest.param({"threshold": 200_000}, 300_000, {},
                 {"read": 0.1, "write": 1.25, "write_1h": 2.0}, id="threshold-move"),
    pytest.param({"threshold": 100_000, "input_mult": 3.0, "output_mult": 1.25},
                 100_000, {"input_mult": 5.0, "output_mult": 5.0},
                 {"read": 0.1}, id="factor-move"),
])
def test_the_stored_meter_moves_with_the_band(stored, threshold, factors, cache):
    doc, out = _run(
        _doc(tracked={GPT_KEY: dict(TRACKED)}, members=[GPT_KEY],
             meters={GPT_KEY: stored}), _catalog(GPT_ID),
        {GPT_ID: _payload(_endpoint("openai", _price(
            1.0, 5.0, **cache,
            overrides=[_band(1.0, 5.0, **cache, threshold=threshold, **factors)])))})
    assert not out.refusals and out.notices == []
    assert doc["long_context_meters"] == [{"threshold": threshold, "models": [{GPT_KEY: factors} if factors else GPT_KEY]}]
    assert out.moves == [vendor.VendorMove(GPT_ID, GPT_KEY, meter=_move_meter(threshold, **factors))]


def test_a_quiet_band_writes_nothing():
    _, out = _run(
        _doc(tracked={GPT_KEY: dict(TRACKED)}, members=[GPT_KEY],
             meters={GPT_KEY: {"threshold": 272_000}}),
        _catalog(GPT_ID),
        {GPT_ID: _payload(_endpoint(
            "openai", _price(1.0, 5.0, read=0.1, write=1.25, write_1h=2.0,
                             overrides=[_band(1.0, 5.0, read=0.1, write=1.25,
                                              write_1h=2.0)])))})
    assert out.moves == [] and not out.refusals and out.notices == []


def test_non_vendor_member_stands():
    doc, _out = _run(
        _doc(members=["bonsai-test-1"],
             models={"bonsai-test-1": [{"from": None, **RATES}]}),
        _catalog(GLM_ID),
        {GLM_ID: _payload(_endpoint("z-ai", _price(0.2, 1.0)))})
    assert "bonsai-test-1" in _meter_map(doc)


@pytest.mark.parametrize("kw", [{"input_mult": 3.0}, {"output_mult": 1.25}])
def test_departing_global_multiplier_is_learned_per_model(kw):
    """A coherent band with non-global factors becomes a per-model meter."""
    doc, out = _run(_doc(), _catalog(GPT_ID), {GPT_ID: _payload(_endpoint(
        "openai", _price(1.0, 5.0, overrides=[_band(1.0, 5.0, **kw)])))})
    assert not out.refusals and not out.notices
    expected_factors = {
        field: value for field, value in kw.items()
        if value != (long_context.LONG_CONTEXT_INPUT_MULT
                     if field == "input_mult"
                     else long_context.LONG_CONTEXT_OUTPUT_MULT)}
    expected_model = {GPT_KEY: expected_factors} if expected_factors else GPT_KEY
    assert doc["long_context_meters"] == [{"threshold": long_context.LONG_CONTEXT_THRESHOLD, "models": [expected_model]}]
    assert GPT_KEY in doc["openrouter"]["models"]
    entry = _meter_for(doc, GPT_KEY)
    assert entry is not None
    assert entry["threshold"] == long_context.LONG_CONTEXT_THRESHOLD
    if "input_mult" in kw:
        assert entry == {"threshold": long_context.LONG_CONTEXT_THRESHOLD, "input_mult": kw["input_mult"]}
        assert out.moves[0].meter == _move_meter(long_context.LONG_CONTEXT_THRESHOLD, input_mult=kw["input_mult"])
    else:
        assert entry == {"threshold": long_context.LONG_CONTEXT_THRESHOLD, "output_mult": kw["output_mult"]}
        assert out.moves[0].meter == _move_meter(long_context.LONG_CONTEXT_THRESHOLD, output_mult=kw["output_mult"])


def test_a_bad_band_threshold_refuses():
    """An invalid threshold is human-actionable and turns the refresh red."""
    for bad in (0, -1, 2.0, True, "200000"):
        doc, out = _run(_doc(), _catalog(GPT_ID), {GPT_ID: _payload(_endpoint(
            "openai", _price(1.0, 5.0, read=0.1,
                             overrides=[_band(1.0, 5.0, threshold=bad)])))})
        assert GPT_KEY not in doc["openrouter"]["models"]
        meters = _meter_map(doc)
        assert isinstance(meters, dict) and not meters
        assert doc["long_context_meters"] == []
        assert len(out.refusals) == 1 and not out.notices
        assert "positive integer" in out.refusals[0]


@pytest.mark.parametrize("bands,needle", [
    pytest.param([{key: value for key, value in _band(1.0, 5.0).items()
                   if key != "completion"}], "does not restate input and output",
                 id="missing-output"),
    pytest.param([_band(1.0, 5.0), _band(1.0, 5.0)], "2 long-context bands", id="two-bands"),
    pytest.param([{**_band(1.0, 5.0), "utc_days": ["monday"]}],
                 "not modelled", id="utc-fields"),
])
def test_invalid_band_refuses(bands, needle):
    _, out = _run(_doc(), _catalog(GPT_ID), {GPT_ID: _payload(_endpoint("openai", _price(1.0, 5.0, overrides=bands)))})
    assert len(out.refusals) == 1 and not out.notices
    assert needle in out.refusals[0]


@pytest.mark.parametrize("extra,needle", [
    pytest.param({"overrides": [{"latency_ms": 100, "prompt": _per_token(1.0)}]},
                 "override kind not modelled", id="unknown-override"),
    pytest.param({"web_search": "free"}, "web_search", id="bad-search-rate"),
    pytest.param({"internal_reasoning": _per_token(6.0)}, "internal_reasoning", id="reasoning-price-differs"),
])
def test_unmodelled_vendor_price_refuses(extra, needle):
    doc, out = _run(_doc(), _catalog(GPT_ID), {GPT_ID: _payload(_endpoint("openai", _price(1.0, 5.0, **extra)))})
    assert len(out.refusals) == 1 and not out.notices
    assert needle in out.refusals[0]
    assert GPT_KEY not in doc["openrouter"]["models"]


def test_unmodelled_pricing_key_refuses_and_zero_passes():
    doc, out = _run(_doc(), _catalog(GPT_ID), {GPT_ID: _payload(_endpoint("openai", _price(1.0, 5.0, image_output="0.00004")))})
    assert len(out.refusals) == 1 and not out.notices
    assert "image_output" in out.refusals[0]
    assert GPT_KEY not in doc["openrouter"]["models"]
    doc, out = _run(_doc(), _catalog(GPT_ID), {GPT_ID: _payload(_endpoint("openai", _price(1.0, 5.0, image_output="0")))})
    assert not out.refusals


def test_search_price_is_parsed_but_stored_on_the_provider_row():
    """The vendor pass recognizes the listing rate while the provider
    refresh owns its dated history; the tracked catalog row stays metadata."""
    endpoint = _endpoint("openai", _price(1.0, 5.0, web_search="0.0137"))
    # pylint: disable=protected-access
    rates, meter, host = vendor._listing(GPT_ID, endpoint)
    assert rates["web_search"] == 0.0137
    assert meter is None and host == "Vendor"

    doc, out = _run(_doc(), _catalog(GPT_ID), {GPT_ID: _payload(_endpoint("openai", _price(1.0, 5.0, web_search="0.045")))})
    assert not out.refusals and not out.notices
    assert doc["openrouter"]["models"][GPT_KEY] == TRACKED


@pytest.mark.parametrize("discount", [0.25, -0.2])
def test_a_discounted_listing_still_auto_adds(discount):
    endpoint = _endpoint("z-ai", _price(1.0, 5.0, read=0.1, write=1.25, write_1h=2.0, discount=discount))
    assert vendor._listing(GLM_ID, endpoint)[0] == RATES  # pylint: disable=protected-access
    doc, out = _run(_doc(), _catalog(GLM_ID), {GLM_ID: _payload(endpoint)})
    assert not out.refusals and not out.notices
    assert doc["openrouter"]["models"][GLM_KEY] == {"id": GLM_ID, "vendor_host": "Vendor", "context_length": 131072}


@pytest.mark.parametrize("discount", ["half", None, True, False, float("nan"), float("inf"), float("-inf"), 1, 1.5, 10**400, -(10**400)])
@pytest.mark.parametrize("reader", [0, 1])
def test_both_listing_validators_validate_discounts(discount, reader):
    endpoint = _endpoint("z-ai", _price(1.0, 5.0, discount=discount))
    selection = _load("refresh_selection")
    read = (lambda: vendor._listing(GLM_ID, endpoint),  # pylint: disable=protected-access
            lambda: selection._listing(endpoint, GLM_ID, NOW, None))[reader]  # pylint: disable=protected-access
    if discount == -(10**400):
        assert read()
    else:
        with pytest.raises(vendor.RefreshError) as exc:
            read()
        assert str(exc.value).endswith(f"discount {discount!r} is not a fraction")


def _timed_out():
    raise TimeoutError("timed out")


@pytest.mark.parametrize("catalog", [lambda: {"data": {}}, _timed_out], ids=["shape", "timeout-below-the-deadline"])
def test_unreadable_catalog_skips_the_pass(catalog):
    out = vendor.vendor_pass(_doc(), catalog, lambda mid: {})
    assert out.moves == [] and not out.refusals and not out.deferred
    assert "catalog is unreadable" in out.notices[0]


def test_the_would_be_file_is_loader_checked():
    doc = _doc()
    doc["providers"] = {"openai/gpt-test-9.9": {"Host": [{"from": None, **RATES}]}}
    doc["providers"]["openai/gpt-test-9.9"]["Host"][0]["fresh"] = -1
    with pytest.raises(vendor.RefreshError, match="would not load"):
        vendor.vendor_pass(doc, _catalog, lambda mid: {})


def test_every_vendor_resolve_pin_names_a_row_and_a_why():
    """Every vendor pin names a reachable row and a reason."""
    doc = json.loads((ROOT / "src" / "pricing.json").read_text(encoding="utf-8"))
    pins = doc["openrouter"].get("vendor", {}).get("resolve", {})
    for key, pin in pins.items():
        assert key in doc["models"] or key in doc["openrouter"]["models"], key
        assert isinstance(pin.get("tag"), str), key
        assert isinstance(pin.get("why"), str) and pin["why"], key


def test_derived_key_matches_resolver_normalisation():
    """The derived catalog key matches transcript normalization."""
    for vendor_prefix, slug in (("openai", "gpt-test-9.9"),
                                ("z-ai", "GLM-Test-1.5"),
                                ("moonshotai", "kimi-test-2"),
                                ("anthropic", "Claude-Test-4.5")):
        assert vendor.derive_key(f"{vendor_prefix}/{slug}") == (
            pricing._normalise(slug))  # pylint: disable=protected-access


def _main_doc(models: dict, members: list) -> dict:
    return _doc(models=models if models else None, members=members)


class MainRun:
    def __init__(self, tmp_path: Path, doc: dict, catalog: dict, endpoints: dict):
        self.provider_rates = _load("refresh_provider_rates")
        self.pricing_path = tmp_path / "pricing.json"
        self.constants_path = tmp_path / "constants.py"
        self.commit_msg = tmp_path / "commit-msg.txt"
        self.pricing_path.write_text(serialize_pricing_doc(doc), encoding="utf-8", newline="\n")
        self.constants_path.write_text('PRICING_VERSION = "100"\n', encoding="utf-8", newline="\n")
        self.catalog = catalog
        self.endpoints = endpoints

    def __call__(self, capsys, *, run_vendor=True, dry_run=False):
        argv = ["--commit-msg", str(self.commit_msg)]
        if dry_run:
            argv.append("--dry-run")
        rc = self.provider_rates.main(
            argv,
            fetch=lambda mid: copy.deepcopy(self.endpoints[mid]),
            fetch_models=lambda: copy.deepcopy(self.catalog),
            fetch_log=lambda _slug: {"data": {"series": []}},
            now=NOW, pricing_path=self.pricing_path,
            constants_path=self.constants_path,
            vendor=vendor.vendor_pass if run_vendor else None)
        out, err = capsys.readouterr()
        return rc, out, err


def test_main_runs_the_vendor_pass(tmp_path, capsys):
    run = MainRun(tmp_path, _main_doc({}, []), _catalog(GPT_ID),
                  {GPT_ID: _payload(_endpoint(
                      "openai", _price(1.0, 5.0, read=0.1, write=1.25,
                                       write_1h=2.0)))})
    rc, out, err = run(capsys)
    assert rc == 0, err
    doc = json.loads(run.pricing_path.read_text(encoding="utf-8"))
    assert doc["openrouter"]["models"][GPT_KEY] == TRACKED
    assert GPT_KEY not in doc["models"], "the vendor pass writes no rates"
    assert run.constants_path.read_text() == 'PRICING_VERSION = "101"\n'
    assert "Vendor tracked table" in out
    message = run.commit_msg.read_text(encoding="utf-8")
    assert "vendor table: 1 added" in message and f"  added     {GPT_KEY}" in message.partition("Vendor tracked table, detected")[2]


def test_main_an_added_move_that_also_joins_the_meter_counts_once(tmp_path, capsys):
    """An auto-add and meter fold count once in the subject."""
    listing = _price(1.0, 5.0, read=0.1, overrides=[_band(1.0, 5.0, read=0.1)])
    run = MainRun(tmp_path, _main_doc({}, []), _catalog(GPT_ID), {GPT_ID: _payload(_endpoint("openai", listing))})
    rc, _out, err = run(capsys)
    assert rc == 0, err
    subject = run.commit_msg.read_text(encoding="utf-8").partition("\n\n")[0]
    assert subject.endswith("vendor table: 1 added")
    assert "metered" not in subject


def test_main_vendor_report_carries_custom_meter_factors(tmp_path, capsys):
    listing = _price(
        1.0, 5.0, read=0.1, write=1.25, write_1h=2.0,
        overrides=[_band(1.0, 5.0, read=0.1, write=1.25, write_1h=2.0,
                         threshold=100_000, input_mult=5.0,
                         output_mult=5.0)])
    run = MainRun(tmp_path, _main_doc({}, []), _catalog(GPT_ID), {GPT_ID: _payload(_endpoint("openai", listing))})
    rc, out, err = run(capsys)
    assert rc == 0, err
    assert "[threshold 100000, input x5, output x5]" in out
    doc = json.loads(run.pricing_path.read_text(encoding="utf-8"))
    assert doc["long_context_meters"] == [{"threshold": 100_000, "models": [{GPT_KEY: {"input_mult": 5.0, "output_mult": 5.0}}]}]


@pytest.mark.parametrize("endpoints,needle", [
    pytest.param([_endpoint("openai/mxfp4", _price(1.0, 5.0)),
                  _endpoint("openai/int4", _price(2.0, 9.0))], "2 prices", id="ambiguous"),
    pytest.param([_endpoint("openai", _price(1.0, 5.0, image_output="0.00004"))],
                 "image_output", id="untracked-price-shape"),
])
def test_main_vendor_refusal_turns_run_red(tmp_path, capsys, endpoints, needle):
    run = MainRun(tmp_path, _main_doc({}, []), _catalog(GPT_ID, "openai/gpt-test-8.8"),
                  {GPT_ID: _payload(*endpoints), "openai/gpt-test-8.8": _payload(_endpoint("openai", _price(1.0, 5.0)))})
    rc, out, err = run(capsys)
    assert rc == 1
    assert needle in err and all(needle in text.partition("Vendor tracked table, detected")[2]
                                 for text in (out, run.commit_msg.read_text(encoding="utf-8")))
    doc = json.loads(run.pricing_path.read_text(encoding="utf-8"))
    assert GPT_KEY not in doc["openrouter"]["models"]


def test_main_shows_a_vendor_notice_line_that_lost_a_subject(tmp_path, capsys):
    unserved, catalog = "OpenRouter lists it, but no endpoint serves it; skipped: ", _catalog(GPT_ID)
    catalog["data"][0].update(architecture={"output_modalities": ["text"], "tokenizer": _LISTED[0]}, pricing={"prompt": _LISTED[1], "completion": _LISTED[2]})
    run = MainRun(tmp_path, _main_doc({}, []), catalog, {GPT_ID: {"data": {"name": GPT_ID, "architecture": {}, "endpoints": [], "id": GPT_ID}}})
    (tmp_path / "pricing_notices.json").write_text(json.dumps({"notices": [f"{unserved}openai/gpt-gone, {GPT_ID}"]}), encoding="utf-8", newline="\n")
    rc, out, err = run(capsys)
    assert rc == 0 and f"\n  {unserved}{GPT_ID}\n" in out.partition("Vendor tracked table, detected")[2], err + out


def test_main_quiet_vendor_run_writes_nothing(tmp_path, capsys):
    """A quiet listing leaves the pricing document and version unchanged."""
    doc = _doc(tracked={GPT_KEY: dict(TRACKED)})
    doc["providers"][GPT_KEY] = {"Vendor": [
        {"from": None, "fresh": 1.0, "create_5m": 1.25, "create_1h": 2.0,
         "read": 0.1, "output": 5.0, "context_length": 131072}]}
    run = MainRun(tmp_path, doc, _catalog(GPT_ID),
                  {GPT_ID: _payload(_endpoint(
                      "openai", _price(1.0, 5.0, read=0.1, write=1.25,
                                       write_1h=2.0)))})
    before = run.pricing_path.read_bytes()
    rc, _out, err = run(capsys)
    assert rc == 0, err
    assert run.pricing_path.read_bytes() == before
    assert run.constants_path.read_text() == 'PRICING_VERSION = "100"\n'
    assert not run.commit_msg.exists()


def test_main_vendor_disabled_keeps_the_provider_surface(tmp_path, capsys):
    run = MainRun(tmp_path, _main_doc({}, []), _catalog(GPT_ID), {GPT_ID: _payload(_endpoint("openai", _price(1.0, 5.0)))})
    rc, out, err = run(capsys, run_vendor=False)
    assert rc == 0, err
    assert "Vendor tracked table" not in out
    doc = json.loads(run.pricing_path.read_text(encoding="utf-8"))
    assert GPT_KEY not in doc["openrouter"]["models"]
    assert run.constants_path.read_text() == 'PRICING_VERSION = "100"\n'


@pytest.mark.parametrize("error", [KeyError(GPT_ID), TimeoutError(f"{GPT_ID}: fetch attempt timed out"),
                                   vendor.refresh_pricelog.refresh_fetch_deadline.FetchDeadlineError("deadline")])
def test_a_broken_endpoints_fetch_refuses_only_its_model(error):
    """One endpoint fetch failure refuses only its model; one the fetch deadline cut is deferred."""
    def fetch(mid):
        if mid == GPT_ID:
            raise error
        return _payload(_endpoint("z-ai", _price(0.2, 1.0)))

    doc = _doc()
    outcome = vendor.vendor_pass(doc, lambda: _catalog(GPT_ID, GLM_ID), fetch)
    found, other = ((outcome.deferred, outcome.refusals) if str(error) == "deadline" else (outcome.refusals, outcome.deferred))
    assert len(found) == 1 and GPT_ID in found[0] and not other and outcome.unread == [GPT_ID]
    assert "fetching its endpoints failed" in found[0]
    assert doc["openrouter"]["models"][GLM_KEY] == {"id": GLM_ID, "vendor_host": "Vendor", "context_length": 131072}


@pytest.mark.parametrize("cut", [[GPT_ID], [GPT_ID, GLM_ID]], ids=["one-model", "every-model"])
def test_the_dry_run_prints_each_deadline_cut_model_and_reds_only_with_no_read(tmp_path, capsys, monkeypatch, cut):
    def fetch(mid):
        if mid in cut:
            raise vendor.refresh_pricelog.refresh_fetch_deadline.FetchDeadlineError(f"{mid}: fetch deadline expired")
        return _payload(_endpoint("z-ai", _price(0.2, 1.0)))

    monkeypatch.setattr(vendor, "PRICING_JSON", tmp_path / "pricing.json")
    vendor.PRICING_JSON.write_text(serialize_pricing_doc(_doc()), encoding="utf-8", newline="\n")
    monkeypatch.setattr(vendor.refresh_pricelog, "fetch_models", lambda: _catalog(GPT_ID, GLM_ID))
    monkeypatch.setattr(vendor.refresh_pricelog, "fetch_endpoints", fetch)
    assert (vendor.main([]), capsys.readouterr().err.splitlines()) == (len(cut) - 1, [
        f"refresh_vendor_rates: {mid}: fetching its endpoints failed: {mid}: fetch deadline expired; "
        "deferred to the next run" for mid in cut])


def test_a_pass_added_document_loads():
    """Auto-add and meter output pass both loaders before the provider row."""
    doc, _out = _run(_doc(), _catalog(GPT_ID), {GPT_ID: _payload(_endpoint(
        "openai", _price(1.0, 5.0, read=0.1,
                         overrides=[_band(1.0, 5.0, read=0.1)])))})
    tables = pricing_load.load_tables(doc)
    assert tables["VENDOR_HOSTS"][GPT_KEY] == "Vendor"
    assert GPT_KEY in tables["LONG_CONTEXT_MODELS"]


def test_a_membership_only_pass_loads():
    doc, _out = _run(_doc(tracked={GPT_KEY: dict(TRACKED)}),
                     _catalog(GPT_ID), {GPT_ID: _payload(_endpoint(
                         "openai", _price(1.0, 5.0, read=0.1,
                                          overrides=[_band(1.0, 5.0,
                                                           read=0.1)])))})
    assert pricing_load.load_tables(doc)["LONG_CONTEXT_MODELS"] == frozenset({GPT_KEY})
