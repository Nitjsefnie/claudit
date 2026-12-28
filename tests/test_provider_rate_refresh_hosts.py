"""SV-RATE-REFRESH, per host: weekly schedules (pricing.overrides), what is
not modelled, one host's failure staying its own, the price-order twin
notice, tag suffixes and the file edges.

Driven the same way as test_provider_rate_refresh.py, whose fixture
builders these share: fixture payloads over the seeded view, never the
network.
"""
from __future__ import annotations

import copy
import http.client
import json
import urllib.error
from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from backend import pricing
from tests.refresh_fixture_builders import _per_token
from tests.test_provider_rate_refresh import (
    GLM, NEWCOMER, NOW, RATE_FIELDS, STAMP, V41, Run, _endpoint, _overrides,
    _refused, refresh)
from tests.test_provider_rate_refresh_pins import _baseten_twins

# --- weekly schedules (pricing.overrides) ------------------------------------
# DeepSeek and Alibaba list time-of-day prices; the seeded rows carry them
# as each entry's schedule.


def _deepseek(run: Run) -> dict:
    return run.endpoint(V41, "DeepSeek")


def test_a_host_s_overrides_are_its_entry_schedule(tmp_path, capsys):
    """The payload reproduces the seeded schedule, so nothing moves."""
    run = Run(tmp_path)
    assert run.doc()["providers"][V41]["DeepSeek"][-1]["schedule"]
    before = run.snapshot()
    assert run(capsys)[0] == 0 and run.snapshot() == before


@pytest.mark.parametrize("hours", [pytest.param((None,), id="one-fetch"), pytest.param((0, 2, 15), id="across-windows")])
def test_a_changed_schedule_appends_one_entry_and_keeps_the_default(tmp_path, capsys, hours):
    run = Run(tmp_path)
    stored = run.doc()["providers"][V41]["DeepSeek"][-1]
    _deepseek(run)["pricing"]["overrides"][0].update({  # the ignored non-text prices beside the moved one
        "prompt": _per_token(stored["schedule"][0]["rates"]["fresh"] * 2), "image": "0.0004", "audio": "0.0003", "input_audio_cache": "0.0001"})
    for hour in hours:
        at = NOW if hour is None else NOW + timedelta(hours=hour)
        if hour is not None:
            _as_listed_at(run, at)
        rc, out, err = run(capsys, now=at)
        assert rc == 0 and (hour is not None or "DeepSeek: schedule of" in out), err
    history = run.doc()["providers"][V41]["DeepSeek"]
    assert [e["from"] for e in history] == [None, STAMP]
    entry = history[-1]
    assert {f: entry[f] for f in RATE_FIELDS} == {f: stored[f] for f in RATE_FIELDS}
    assert entry["schedule"][0]["rates"]["fresh"] == stored["schedule"][0]["rates"]["fresh"] * 2
    assert entry["schedule"][1:] == stored["schedule"][1:]


def test_dropped_overrides_append_an_entry_without_a_schedule(tmp_path, capsys):
    run = Run(tmp_path)
    del _deepseek(run)["pricing"]["overrides"]
    assert run(capsys)[0] == 0
    entry = run.doc()["providers"][V41]["DeepSeek"][-1]
    assert entry["from"] == STAMP and "schedule" not in entry


@pytest.mark.parametrize("window,hours", [pytest.param(0, (None,), id="first-window-one-fetch"),
                                          pytest.param(1, (2, 15, 24), id="second-window-across-windows")])
def test_an_override_inherits_the_kept_default(tmp_path, capsys, window, hours):
    run = Run(tmp_path)
    stored = run.doc()["providers"][V41]["DeepSeek"][-1]
    del _deepseek(run)["pricing"]["overrides"][window]["completion"]
    for hour in hours:
        at = NOW if hour is None else NOW + timedelta(hours=hour)
        if hour is not None:
            _as_listed_at(run, at)
        assert run(capsys, now=at)[0] == 0
    history = run.doc()["providers"][V41]["DeepSeek"]
    assert len(history) == 2
    assert history[-1]["schedule"][window]["rates"]["output"] == stored["output"]


def _move_glm(run: Run) -> None:
    """A move elsewhere, so a refused host's run still has one to commit."""
    run.endpoint(GLM, "OpenInference")["pricing"]["completion"] = _per_token(run.doc()["providers"][GLM]["OpenInference"][-1]["output"] * 2)


@pytest.mark.parametrize("damage, named", [
    pytest.param(lambda p: p["overrides"][0].update({"utc_days": ["funday"]}), "funday", id="unknown-day"),
    pytest.param(lambda p: p["overrides"][1].update({"utc_start": 2400}), "2400", id="hour-24"),
    pytest.param(lambda p: p["overrides"][0].update({"request": "0.001"}), "override kind not modelled: ['request']", id="window-fee"),
    pytest.param(lambda p: p.update({"overrides": {"utc_days": ["monday"]}}), "not a list of windows", id="not-a-list"),
    pytest.param(lambda p: p.update({"request": "0.001"}), "request", id="per-request-fee"),
    pytest.param(lambda p: p.update({"internal_reasoning": "0.5"}), "internal_reasoning", id="reasoning-price-differs"),
    pytest.param(lambda p: p.update({"prompt": "Infinity"}), "Infinity", id="infinite-price"),
    pytest.param(lambda p: p.update({"prompt": "-1"}), "'-1'", id="variable-price"),
    pytest.param(lambda p: p.update({"discount": 1}), "discount 1", id="discount-of-one"),
])
def test_what_is_not_modelled_refuses_only_its_host(tmp_path, capsys, damage, named):
    run = Run(tmp_path)
    before = run.doc()
    damage(_deepseek(run)["pricing"])
    _move_glm(run)
    run.endpoint(V41, "Novita")["pricing"]["completion"] = _per_token(before["providers"][V41]["Novita"][-1]["output"] * 2)
    rc, _, err = run(capsys)
    assert rc != 0 and f"{V41} via DeepSeek" in err and named in err
    after = run.doc()
    assert after["providers"][V41]["DeepSeek"] == before["providers"][V41]["DeepSeek"]
    assert after["providers"][V41]["Novita"][-1]["from"] == STAMP, "same model, other host"
    assert after["providers"][GLM]["OpenInference"][-1]["from"] == STAMP


# --- the long-context band: tolerated at the meter's shape, noticed when it departs


@pytest.mark.parametrize("threshold,input_mult,output_mult", [
    pytest.param(pricing.LONG_CONTEXT_THRESHOLD, pricing.LONG_CONTEXT_INPUT_MULT,
                 pricing.LONG_CONTEXT_OUTPUT_MULT, id="meter-shaped"),
    pytest.param(200_000, 3.0, 3.0, id="custom-factors"),
])
def test_a_coherent_band_never_enters_the_provider_row(tmp_path, capsys, threshold, input_mult, output_mult):
    run = Run(tmp_path)
    run.edit(lambda doc: doc["long_context_meters"].append({"threshold": 272_000, "models": [V41]}))
    before_doc = run.doc()
    for endpoint in run.endpoints(V41):  # only vendor ownership keeps the stored meter as it is
        _bands(endpoint, (threshold, input_mult, output_mult))
    before = run.snapshot()
    rc, out, err = run(capsys)
    assert rc == 0, err
    assert run.snapshot() == before, "the band entered the row"
    assert "min_prompt_tokens" not in json.dumps(run.doc())
    assert "departs from the meter" not in out
    assert run.doc()["providers"][V41]["DeepSeek"] == before_doc["providers"][V41]["DeepSeek"]


OPUS, AWS, DS, SAIL = "claude-opus-5-5", "Claude Platform on AWS", "deepseek-v4-flash-0731", "Sail Research"


def _bands(endpoint: dict, *bands) -> dict:
    price = endpoint["pricing"]
    price["overrides"] = [*price.get("overrides", []), *(
        {"min_prompt_tokens": t, "prompt": str(Decimal(price["prompt"]) * Decimal(i)),
         "completion": str(Decimal(price["completion"]) * Decimal(o))} for t, i, o in bands)]
    return endpoint


@pytest.mark.parametrize("bands", [((32_000, 2.0, 1.5), (256_000, 4.0, 3.0)),
                                   ((32_000, 2.0, 1.5), (128_000, 3.0, 2.5), (256_000, 4.0, 3.0))], ids=["two", "three"])
def test_a_key_without_vendor_host_takes_the_bands_its_hosts_list(tmp_path, capsys, bands):
    run = Run(tmp_path)
    version, endpoints = run.pricing_version(), [_bands(run.endpoint(OPUS, AWS), *bands), _bands(run.endpoint(DS, SAIL), *bands)]
    rc, out, err = run(capsys)
    assert rc == 0 and run.pricing_version() == version + 1 and "no rate moved" not in out, err
    assert "  metered   long-context meter [threshold 32000, input x2, output x1.5] [threshold" in out
    assert run.doc()["long_context_meters"] == [{"threshold": t, "models": [
        key if (i, o) == (2.0, 1.5) else {key: {"input_mult": i, "output_mult": o}} for key in (OPUS, DS)]} for t, i, o in bands]
    assert run.commit_msg.read_text(encoding="utf-8").startswith("chore(data): Refresh OpenRouter provider rates: 2 meters moved\n")
    for endpoint in endpoints:
        del endpoint["pricing"]["overrides"]
    rc, out, err = run(capsys)
    assert rc == 0 and run.doc()["long_context_meters"] == [] and "  unmetered long-context meter off" in out, err
    assert run.pricing_version() == version + 2


@pytest.mark.parametrize("second", [(32_000, 2.0, 1.5), (32_000, 2.0, 3.0), (64_000, 2.0, 1.5)], ids=["agree", "factor", "threshold"])
def test_a_key_without_vendor_host_meters_only_the_band_set_all_its_hosts_list(tmp_path, capsys, second):
    run = Run(tmp_path)
    run.edit(lambda doc: doc["long_context_meters"].append({"threshold": 50_000, "models": [OPUS]}))
    run.endpoint(OPUS, AWS)["pricing"]["completion"] = _per_token(30.0)
    _bands(run.endpoint(OPUS, AWS), (32_000, 2.0, 1.5))
    run.endpoints(OPUS).append(_bands(_endpoint("Second", NEWCOMER), second))
    before, agree = run.snapshot(), second == (32_000, 2.0, 1.5)
    rc, out, err = run(capsys)
    doc = run.doc()
    assert rc == 0 and (run.snapshot() == before) != agree, err
    assert doc["long_context_meters"] == [{"threshold": 32_000 if agree else 50_000, "models": [OPUS]}]
    assert (set(doc["providers"][OPUS]), doc["providers"][OPUS][AWS][-1]["from"] == STAMP) == (
        {AWS, "Second"} if agree else {AWS}, agree)
    assert (f"{OPUS} via Second: hosts list different long-context band sets ({AWS}: [threshold 32000, input x2, output x1.5]; "
            f"Second: [threshold {second[0]}, input x{second[1]:g}, output x{second[2]:g}]); the host was left untouched" in out) != agree


def test_a_key_without_vendor_host_takes_its_host_and_bands_that_price_cache_writes_off_the_input_factor(tmp_path, capsys):
    run = Run(tmp_path)
    run.edit(lambda doc: doc["providers"].pop(DS))
    keys = ("prompt", "completion", "input_cache_read", "input_cache_write")
    (_, base), *bands = [(t, dict(zip(keys, map(_per_token, rates)))) for t, *rates in (
        (0, 0.02, 0.1, 0.004, 0.025), (32_000, 0.06, 0.3, 0.012, 0.1), (256_000, 0.12, 0.6, 0.024, 0.2))]
    run.endpoint(DS, SAIL)["pricing"] = {**base, "discount": 0, "overrides": [{"min_prompt_tokens": t, **band} for t, band in bands]}
    rc, out, err = run(capsys)
    doc = run.doc()
    assert rc == 0 and f"{DS} via {SAIL}" not in out, err
    assert {field: doc["providers"][DS][SAIL][-1][field] for field in RATE_FIELDS} == {
        "fresh": 0.02, "create_5m": 0.025, "create_1h": 0.025, "read": 0.004, "output": 0.1}
    assert doc["long_context_meters"] == [{"threshold": t, "models": [{DS: {"input_mult": f, "output_mult": f, "create_5m_mult": w, "create_1h_mult": w}}]}
                                          for t, f, w in ((32_000, 3.0, 4.0), (256_000, 6.0, 8.0))]


def test_a_schedule_beside_a_band_leaves_the_host_and_the_stored_meter_untouched(tmp_path, capsys):
    run = Run(tmp_path)
    run.edit(lambda doc: doc["long_context_meters"].append({"threshold": 50_000, "models": [OPUS]}))
    half = {field: rate / 2 for field, rate in run.doc()["providers"][OPUS][AWS][-1].items() if field in RATE_FIELDS}
    run.endpoint(OPUS, AWS)["pricing"]["overrides"] = _overrides([{"days": ["wednesday"], "rates": half}])  # NOW is inside it
    _bands(run.endpoint(OPUS, AWS), (128_000, 2.0, 2.0))
    before = run.snapshot()
    for at in (NOW, NOW + timedelta(days=2)):  # inside the window, then outside it
        rc, out, err = run(capsys, now=at)
        assert rc == 0 and run.snapshot() == before, err
        assert f"{OPUS} via {AWS} (endpoint 0): a weekly schedule with a long-context band is not modelled; the host was left untouched" in out


@pytest.mark.parametrize("key,host", [(OPUS, AWS), (V41, "Novita")], ids=["without-vendor-host", "vendor-host"])
def test_endpoints_at_one_rate_differing_only_in_bands_collapse_for_a_vendor_host_key(tmp_path, capsys, key, host):
    run = Run(tmp_path)
    endpoint = run.endpoint(key, host)
    run.endpoints(key).insert(0, _bands({**endpoint, "tag": f"{endpoint['tag']}-banded", "pricing": dict(endpoint["pricing"])}, (32_000, 2.0, 1.5)))
    before = run.snapshot()
    rc, out, err = run(capsys)
    assert rc == 0 and run.snapshot() == before, err
    assert (f"  {key} via {host}: 2 endpoints ({endpoint['tag']}, {endpoint['tag']}-banded) at 2 different prices; resolve it in "
            "openrouter.models.<model>.resolve; the host was left untouched" in out) == (key == OPUS)


def test_a_zero_price_of_a_kind_not_modelled_is_ignored(tmp_path, capsys):
    run = Run(tmp_path)
    _deepseek(run)["pricing"].update({"request": "0", "image": 0, "web_search": "0.0"})
    before = run.snapshot()
    assert run(capsys)[0] == 0
    assert run.snapshot() == before


@pytest.mark.parametrize("band_key,listed", [("input_audio_cache", True), ("request", False)])
def test_non_text_modality_prices_never_cost_a_host_its_text_rows(tmp_path, capsys, band_key, listed):
    """Modality prices and an output-priced reasoning price, at top level and in the band,
    leave the moved text price landing; a band key outside the set leaves the host untouched."""
    run = Run(tmp_path)
    stored = run.doc()["providers"][GLM]["OpenInference"][-1]
    _move_glm(run)
    price = run.endpoint(GLM, "OpenInference")["pricing"]
    price.update({"image": "0.0004", "audio": "0.0003", "input_audio_cache": "0.0001",
                  "internal_reasoning": price["completion"] + "0", "overrides": [{
                      "min_prompt_tokens": pricing.LONG_CONTEXT_THRESHOLD, "audio": "0.0006", band_key: "0.0002",
                      "prompt": _per_token(stored["fresh"] * pricing.LONG_CONTEXT_INPUT_MULT),
                      "completion": _per_token(stored["output"] * 2 * pricing.LONG_CONTEXT_OUTPUT_MULT)}]})
    rc, out, err = run(capsys)
    assert rc == 0, err
    history = run.doc()["providers"][GLM]["OpenInference"]
    assert (history[-1]["from"] == STAMP and history[-1]["output"] == stored["output"] * 2) is listed
    assert ("band kind not modelled: ['request']" in out) is not listed
    assert "audio" not in json.dumps(run.doc())


# --- a scheduled host's top-level price follows the active window ------------
# OpenRouter lists such a host's top-level price as the window active at the
# fetch, not as a stable default, so it is the default only when the fetch
# falls outside every window.
# NOW is a Wednesday 00:00, inside DeepSeek's weekday 00:00-01:00 half-price
# window; 02:00 is peak for both hosts, 15:00 half price for both.


def _listed(rates: dict) -> dict:
    return {"prompt": _per_token(rates["fresh"]), "completion": _per_token(rates["output"]),
            "input_cache_read": _per_token(rates["read"])}


def _as_listed_at(run: Run, at: datetime) -> None:
    """Every scheduled host's top-level price as OpenRouter lists it at `at`."""
    for model, hosts in run.doc()["providers"].items():
        for host, history in hosts.items():
            if schedule := history[-1].get("schedule"):
                window = pricing._scheduled(  # pylint: disable=protected-access
                    pricing._schedule(schedule, host), at)  # pylint: disable=protected-access
                run.endpoint(model, host)["pricing"].update(_listed(window or history[-1]))


def test_a_top_level_price_that_follows_the_window_moves_nothing(tmp_path, capsys):
    run = Run(tmp_path)
    before, version = run.snapshot(), run.pricing_version()
    for hours in (0, 2, 15, 26, 72):
        at = NOW + timedelta(hours=hours)
        _as_listed_at(run, at)
        rc, out, _ = run(capsys, now=at)
        assert rc == 0 and "no rate moved" in out, (hours, out)
    assert run.snapshot() == before and run.pricing_version() == version


def _first_seen_scheduled(run: Run) -> None:
    """A new GLM host, listed inside its weekday 00:00-01:00 half-price
    window: OpenRouter lists the active window's price as the top level."""
    schedule = [{"days": ["monday", "tuesday", "wednesday", "thursday", "friday"], "start": 0, "end": 100,
                 "rates": {f: NEWCOMER[f] / 2 for f in RATE_FIELDS}}]
    endpoint = _endpoint("Newcomer", NEWCOMER)
    endpoint["pricing"]["overrides"] = _overrides(schedule)
    endpoint["pricing"].update(_listed(schedule[0]["rates"]))
    run.endpoints(GLM).append(endpoint)


def test_a_first_seen_scheduled_host_inside_a_window_is_refused(tmp_path, capsys):
    """A first fetch inside a window has no stored default to keep, and the
    listed top-level price is the window's: starting the row with it would
    bake a window price in as the stable default. The host is refused and
    nothing else stops."""
    run = Run(tmp_path)
    before = run.doc()
    _move_glm(run)
    _first_seen_scheduled(run)
    rc, _, err = run(capsys)
    assert rc != 0 and f"{GLM} via Newcomer" in err and "first seen inside one of its windows" in err
    after = run.doc()
    assert "Newcomer" not in after["providers"][GLM], "no row for the refused host"
    assert after["providers"][GLM]["OpenInference"][-1]["from"] == STAMP
    after["providers"][GLM]["OpenInference"] = before["providers"][GLM]["OpenInference"]
    assert after == {**before, "provider_rates_fetched": STAMP}, \
        "only the OpenInference move commits"


def _weekend_only(run: Run) -> dict:
    """OpenInference on GLM at half price at weekends and its default the
    rest of the week."""
    stored = run.doc()["providers"][GLM]["OpenInference"][-1]
    schedule = [{"days": ["saturday", "sunday"], "rates": {f: stored[f] / 2 for f in RATE_FIELDS}}]
    run.edit(lambda doc: doc["providers"][GLM]["OpenInference"][-1].update(schedule=schedule))
    endpoint = run.endpoint(GLM, "OpenInference")
    endpoint["pricing"]["overrides"] = _overrides(schedule)
    endpoint["pricing"]["completion"] = _per_token(stored["output"] * 2)
    return stored


def test_a_new_top_level_price_outside_every_window_moves_the_default(tmp_path, capsys):
    run = Run(tmp_path)
    stored = _weekend_only(run)
    assert run(capsys)[0] == 0
    history = run.doc()["providers"][GLM]["OpenInference"]
    assert (history[-1]["from"], history[-1]["output"]) == (STAMP, stored["output"] * 2)
    assert history[-1]["schedule"] == history[0]["schedule"]


def test_a_new_top_level_price_inside_a_window_moves_nothing(tmp_path, capsys):
    run = Run(tmp_path)
    _weekend_only(run)
    before = run.snapshot()
    rc, out, _ = run(capsys, now=datetime(2031, 1, 4, 12, tzinfo=NOW.tzinfo))
    assert rc == 0 and "no rate moved" in out and run.snapshot() == before


def _weekday_night_only(run: Run) -> dict:
    """OpenInference on GLM at half price on weekdays 00:00-01:00 and no
    other windows: later on a weekday the fetch is outside every window."""
    stored = run.doc()["providers"][GLM]["OpenInference"][-1]
    schedule = [{"days": ["monday", "tuesday", "wednesday", "thursday", "friday"], "start": 0, "end": 100,
                 "rates": {f: stored[f] / 2 for f in RATE_FIELDS}}]
    run.edit(lambda doc: doc["providers"][GLM]["OpenInference"][-1].update(schedule=schedule))
    run.endpoint(GLM, "OpenInference")["pricing"]["overrides"] = _overrides(schedule)
    return stored


def test_the_window_edge_is_end_exclusive_and_the_stamp_whole_seconds(tmp_path, capsys):
    """The detection time is whole seconds, and a window's end excludes it:
    00:59:59 (a mid-second clock truncates to it) is inside the window, so
    even a changed top-level price moves nothing; exactly 01:00:00 is the
    window's end, where the fetch is outside every window and the changed
    top-level price moves the default."""
    run = Run(tmp_path)
    stored = _weekday_night_only(run)
    run.endpoint(GLM, "OpenInference")["pricing"]["completion"] = _per_token(stored["output"] * 2)
    before = run.snapshot()
    rc, out, _ = run(capsys, now=NOW + timedelta(seconds=3599, microseconds=7e5))
    assert rc == 0 and "no rate moved" in out and run.snapshot() == before
    rc, _, _ = run(capsys, now=NOW + timedelta(hours=1))
    assert rc == 0
    history = run.doc()["providers"][GLM]["OpenInference"]
    edge = refresh.detection_stamp(NOW + timedelta(hours=1))
    assert (history[-1]["from"], history[-1]["output"]) == (edge, stored["output"] * 2)
    assert history[-1]["schedule"] == history[0]["schedule"]


@pytest.mark.parametrize("window,uniform", [pytest.param(0, False, id="first-uneven"), pytest.param(0, True, id="uniform"),
                                            pytest.param(1, False, id="second-uneven")])
def test_committed_schedule_reports_non_uniform_scaling(tmp_path, capsys, window, uniform):
    run = Run(tmp_path)
    stored = run.doc()["providers"][V41]["DeepSeek"][-1]
    override = _deepseek(run)["pricing"]["overrides"][window]
    if uniform:
        override.update(_listed({f: stored[f] * 2 for f in RATE_FIELDS}))
    else:
        override["prompt"] = _per_token(stored["schedule"][window]["rates"]["fresh"] * 2)
    rc, out, _ = run(capsys)
    assert rc == 0 and run.doc()["providers"][V41]["DeepSeek"][-1]["from"] == STAMP
    if uniform:
        assert "non-uniform" not in out
    else:
        assert f"non-uniform schedule: Token Breakdown split is approximate for {V41} via DeepSeek" in out


def test_a_paid_window_over_a_free_default_does_not_scale_alike():
    free = dict.fromkeys(RATE_FIELDS, 0.0)

    def listing(window: dict) -> object:
        return refresh.Listing("h", {}, free, [{"rates": window}], Decimal(0))
    # pylint: disable=protected-access
    assert refresh._scales_alike(listing(free))
    assert not refresh._scales_alike(listing({**free, "output": 1.0}))


@pytest.mark.parametrize("failure,kwargs", [pytest.param(urllib.error.URLError("connection reset"), {"vendor": None}, id="url-error"),
                                            pytest.param(http.client.IncompleteRead(b"partial", 100), {}, id="incomplete-read")])
def test_a_failing_fetch_refuses_only_its_model(tmp_path, capsys, failure, kwargs):
    run = Run(tmp_path)
    _move_glm(run)
    failing = run.doc()["openrouter"]["models"][V41]["id"]

    def fetch(model_id: str) -> object:
        if model_id == failing:
            raise failure
        return copy.deepcopy(run.payloads[model_id])

    rc = refresh.main(["--commit-msg", str(run.commit_msg)], fetch=fetch, now=NOW,
                      pricing_path=run.pricing, constants_path=run.constants, **kwargs)
    err = capsys.readouterr().err
    assert rc != 0 and f"{V41}: fetching {failing} failed" in err
    assert run.doc()["providers"][GLM]["OpenInference"][-1]["from"] == STAMP


@pytest.mark.parametrize("rises", [pytest.param(True, id="rise"), pytest.param(False, id="fall")])
def test_a_price_order_move_reports_only_a_rise(tmp_path, capsys, rises):
    run = Run(tmp_path)
    cheaper, dearer = _baseten_twins(run)
    reference = dearer if rises else cheaper
    factor = Decimal(2) if rises else Decimal("0.5")
    cheaper["pricing"]["input_cache_read"] = format(
        Decimal(reference["pricing"]["input_cache_read"]) * factor, "f")
    rc, out, _ = run(capsys)
    assert rc == 0
    if rises:
        assert "possible twin switch" in out and f"{V41} via BaseTen" in out
        assert run.doc()["providers"][V41]["BaseTen"][-1]["read"] == 0.03
    else:
        assert "possible twin switch" not in out
        assert run.doc()["providers"][V41]["BaseTen"][-1]["from"] == STAMP


def test_a_tag_suffix_neither_region_nor_quantization_is_logged(tmp_path, capsys):
    run = Run(tmp_path)
    run.endpoint(GLM, "Wafer")["tag"] = "wafer/fast"
    rc, out, _ = run(capsys)
    assert rc == 0 and "'wafer/fast' names neither a known region nor a quantization" in out


def test_a_file_with_two_pricing_versions_is_refused(tmp_path, capsys):
    run = Run(tmp_path)
    _move_glm(run)
    run.constants.write_text(run.constants.read_text(encoding="utf-8")
                             + '\nPRICING_VERSION = "1"\n', encoding="utf-8")
    _refused(run, capsys, "PRICING_VERSION")


def test_the_subject_drops_the_vanished_count(tmp_path, capsys):
    """The vanished set is standing state — the stdout report and the
    state file — never a subject count: the subject carries this run's
    moves and refusals only."""
    run = Run(tmp_path)
    _move_glm(run)
    run.endpoints(GLM)[:] = [e for e in run.endpoints(GLM) if e["provider_name"] != "Cloudflare"]
    assert run(capsys)[0] == 0
    subject = run.commit_msg.read_text(encoding="utf-8").partition("\n\n")[0]
    assert subject == "chore(data): Refresh OpenRouter provider rates: 1 changed"
