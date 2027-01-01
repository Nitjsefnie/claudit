"""What the perturbed document gains beside moved rates: newer Claude versions and new hosts."""
from __future__ import annotations

import json
from datetime import timedelta

import pytest

from backend import pricing
from backend.pricing_rows import encode_pricing_doc
from scripts.ci import perturb_test_data
from tests.pricing_row_helpers import decoded_pricing_doc
from tests.refresh_fixture_builders import RATES_A, RATES_B, seed_doc
from tests.test_pricing_vendor import _install

CUT = "2026-06-01T00:00:00Z"
CLOSED = pricing._instant(CUT, "cut") - timedelta(seconds=1)  # pylint: disable=protected-access
TRACKED = {
    "claude-3-opus-": "claude-3-opus", "claude-haiku-4-9": "claude-haiku-4.9", "claude-haiku-4-10": "claude-haiku-4.10",
    "claude-opus-5": "claude-opus-5", "claude-opus-5-5": "claude-opus-5.5", "claude-sonnet-4-6": "claude-sonnet-4.6",
    "claude-sonnet-5": "claude-sonnet-5"}
NEWER = {
    "claude-haiku-4-11": "claude-haiku-4.11", "claude-haiku-5": "claude-haiku-5", "claude-opus-5-6": "claude-opus-5.6",
    "claude-opus-6": "claude-opus-6", "claude-sonnet-5-1": "claude-sonnet-5.1", "claude-sonnet-6": "claude-sonnet-6"}


def _doc() -> dict:
    history = [{"from": None, **RATES_A}, {"from": CUT, **RATES_B}]
    return seed_doc(
        tracked={"router-9": {"id": "acme/router-9"}, "unpriced-9": {"id": "acme/unpriced-9"}, **{
            key: {"id": f"anthropic/{name}", "vendor_host": "Anthropic"} for key, name in TRACKED.items()}},
        providers={"router-9": {"HostCo": history, "OtherCo": history}, **{key: {"Anthropic": history} for key in TRACKED}},
        fetched=CUT)


def _perturbed(tmp_path, doc: dict, seed: int) -> tuple[dict, bytes]:
    path = tmp_path / "pricing.json"
    path.write_text(json.dumps(encode_pricing_doc(doc)), encoding="utf-8")
    perturb_test_data.perturb_pricing(path, seed=seed)
    return decoded_pricing_doc(json.loads(path.read_bytes())), path.read_bytes()


def _new_hosts(before: dict, after: dict) -> dict:
    return {model: sorted(set(after["providers"][model]) - set(hosts)) for model, hosts in before["providers"].items()}


def _vector(entry: dict) -> tuple:
    return tuple(entry.get(field, entry["fresh"]) for field in pricing.RATE_FIELDS)


def test_each_family_gains_a_minor_and_a_major_version_above_its_newest(tmp_path, monkeypatch):
    before = _doc()
    after, _ = _perturbed(tmp_path, before, 42)
    tracked = after["openrouter"]["models"]
    assert {key: tracked[key]["id"] for key in tracked.keys() - before["openrouter"]["models"].keys()} == {
        key: f"anthropic/{name}" for key, name in NEWER.items()}
    _install(monkeypatch, after)
    for key, name in NEWER.items():
        found = pricing.resolve(name)
        assert (found.kind, found.key) == ("exact", key)
    for family, newest in (("haiku", "claude-haiku-5"), ("opus", "claude-opus-6"), ("sonnet", "claude-sonnet-6")):
        assert pricing.resolve(f"claude-{family}-99").rates == pricing.resolve(newest).rates


def test_each_priced_model_gains_one_host_it_had_not(tmp_path, monkeypatch):
    before = _doc()
    drawn = set()
    for seed in range(8):
        after, _ = _perturbed(tmp_path, before, seed)
        new = _new_hosts(before, after)
        assert all(len(hosts) == 1 for hosts in new.values()) and "unpriced-9" not in after["providers"]
        assert new["router-9"] == ["Anthropic"], "a host other models use, never one of its own"
        drawn.add(new["claude-opus-5"][0])
    assert drawn == {"HostCo", "OtherCo"}, "the seed picks the host"
    _install(monkeypatch, after)
    for model, (host,) in new.items():
        assert pricing.resolve(model, provider=host).rates == pricing.PROVIDER_RATES[model, host]
    lone = {**before, "providers": {"claude-opus-5": before["providers"]["claude-opus-5"]}}
    (name,), = _new_hosts(lone, _perturbed(tmp_path, lone, 1)[0]).values()
    assert name != "Anthropic", "no other model's host is left, so the name is synthetic"


@pytest.mark.parametrize("seed", [1, 42])
def test_added_rates_are_new_and_begin_after_every_other_stamp(tmp_path, seed):
    before = _doc()
    after, stored = _perturbed(tmp_path, before, seed)
    assert _perturbed(tmp_path, before, seed)[1] == stored != _perturbed(tmp_path, before, seed + 1)[1]
    added = [history for model, hosts in after["providers"].items() for host, history in hosts.items()
             if host not in before["providers"].get(model, {})]
    others = [entry for hosts in (*after["providers"].values(), after["models"]) for history in hosts.values()
              if history not in added for entry in history]
    assert len(added) == len(before["providers"]) + len(NEWER) and all(len(history) == 1 for history in added)
    vectors = [_vector(entry) for (entry,) in added]
    assert len(set(vectors)) == len(vectors) and not set(vectors) & {_vector(entry) for entry in others}
    assert {entry["from"] for (entry,) in added} == {after["provider_rates_fetched"]}
    assert after["provider_rates_fetched"] > max(entry.get("from") or "" for entry in others)


def test_a_closed_window_answers_as_before_on_the_perturbed_document(tmp_path, monkeypatch):
    before = _doc()
    after, _ = _perturbed(tmp_path, before, 42)
    asked = [("router-9", "HostCo"), *((model, host) for model in TRACKED for host in before["providers"][model])]
    answers = []
    for doc in (before, after):
        _install(monkeypatch, doc)
        answers.append([pricing.resolve(model, CLOSED, host) for model, host in asked])
    assert answers[0] == answers[1]
    assert {(answer.kind, answer.rates["fresh"]) for answer in answers[0]} == {("exact", RATES_A["fresh"])}


def test_a_document_without_tracked_models_gains_no_row(tmp_path):
    before = seed_doc(fetched=CUT)
    after, _ = _perturbed(tmp_path, before, 42)
    assert (after["models"].keys(), after["openrouter"], after["providers"]) == (
        before["models"].keys(), before["openrouter"], {})
