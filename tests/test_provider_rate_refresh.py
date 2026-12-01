"""SV-RATE-REFRESH: scripts/ci/refresh_provider_rates.py, driven by fixture
endpoint payloads — never the network.

Runs start from fixed synthetic provider histories. Payloads reproduce
that document, so "nothing moved" is exact; each test moves one thing.
"""
from __future__ import annotations

import copy
import importlib.util
import io
import json
import re
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from backend import pricing
from backend.pricing_document import expand_pricing_doc, serialize_pricing_doc
from tests.refresh_fixture_builders import (_discount, _endpoint, _overrides, _per_token, RATES_A, seed_doc, provider_refresh_doc)
from tests.node_run import run_node
from tests.test_pricing_vendor import _install

ROOT = Path(__file__).resolve().parents[1]
PRICING_JSON = ROOT / "src" / "pricing.json"  # catalog structure checks only; refresh histories are synthetic
CONSTANTS_PY = ROOT / "backend" / "constants.py"
LOADER_JS = ROOT / "src" / "pricing-loader.js"
VENDOR_TABLES_JS = ROOT / "src" / "vendor-tables.js"
HHMM_JS = ROOT / "src" / "hhmm-spelling.js"
PARSER_USAGE_JS = ROOT / "src" / "parser-usage.js"
PARSER_JS = ROOT / "src" / "parser.js"
RATES_JS = ROOT / "src" / "rates.js"
RATE_FIELDS = ("fresh", "create_5m", "create_1h", "read", "output")
UTC = timezone.utc
NOW = datetime(2031, 1, 1, tzinfo=UTC)
STAMP = "2031-01-01T00:00:00Z"
GLM = "glm-5-3-flash"
NEWCOMER = {"fresh": 0.2, "create_5m": 0.2, "create_1h": 0.2, "read": 0.05, "output": 0.9}

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node not available")


def _openrouter_template() -> dict:
    """Read the committed catalog configuration for synthetic endpoint shapes."""
    return json.loads(pricing.PRICING_JSON.read_text(encoding="utf-8"))["openrouter"]


V41 = "deepseek-v4-1-flash"


def _load():
    path = ROOT / "scripts" / "ci" / "refresh_provider_rates.py"
    spec = importlib.util.spec_from_file_location("refresh_provider_rates", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["refresh_provider_rates"] = module
    spec.loader.exec_module(module)
    return module


refresh = _load()


# Reuse the refresh's import so all test readers share its exception classes.
refresh_prices = importlib.import_module("refresh_prices")


def _payloads(doc: dict) -> dict:
    """Reproduce synthetic histories as listings, including tag pins and
    BaseTen's same-tag twins with their one-token completion-limit artifact."""
    out = {}
    for key, hosts in doc["providers"].items():
        pinned = {host: pin["tag"] for host, pin in doc["openrouter"]["models"][key].get("resolve", {}).items() if pin.get("tag")}
        endpoints = [_endpoint(host, history[-1], _discount(history[-1])) for host, history in hosts.items()]
        for endpoint, history in zip(endpoints, hosts.values()):
            if history[-1].get("schedule"):
                endpoint["pricing"]["overrides"] = _overrides(history[-1]["schedule"])
            if endpoint["provider_name"] in pinned:
                endpoint["tag"] = pinned[endpoint["provider_name"]]
        if key == V41:
            for endpoint in endpoints:
                if endpoint["provider_name"] == "BaseTen":
                    endpoint["tag"] = "baseten/fp8"
                    endpoint["max_completion_tokens"] = 32767
            us_region = {**hosts["BaseTen"][-1], "read": 0.03}
            us_twin = _endpoint("BaseTen", us_region, tag="baseten/fp8")
            us_twin["max_completion_tokens"] = 32768
            endpoints.append(us_twin)
        model_id = doc["openrouter"]["models"][key]["id"]
        out[model_id] = {"data": {"id": model_id, "name": model_id, "endpoints": endpoints}}
    return out


class Run:
    """One refresh run against a private copy of the two tracked files."""

    def __init__(self, tmp_path: Path, pricing_version: str | None = None):
        self.pricing = tmp_path / "pricing.json"
        self.constants = tmp_path / "constants.py"
        self.pricing.write_text(json.dumps(provider_refresh_doc(), indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
        text = CONSTANTS_PY.read_text(encoding="utf-8")
        if pricing_version is not None:
            text = re.sub(r'(?m)^PRICING_VERSION = "\d+"$', f'PRICING_VERSION = "{pricing_version}"', text)
        self.constants.write_text(text, encoding="utf-8", newline="\n")
        self.payloads = _payloads(self.doc())
        self.commit_msg = tmp_path / "commit-msg.txt"

    def doc(self) -> dict:
        return expand_pricing_doc(json.loads(self.pricing.read_text(encoding="utf-8")))

    def endpoints(self, key: str) -> list[dict]:
        return self.payloads[self.doc()["openrouter"]["models"][key]["id"]]["data"]["endpoints"]

    def edit(self, change) -> None:
        """Change the run's pricing.json in place, keeping its layout."""
        doc = self.doc()
        change(doc)
        self.pricing.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")

    def empty(self, key: str, echo: object = True) -> str:
        """Empty `key`'s endpoints answer; its id is the model's (True), `echo` or absent (None)."""
        model_id = self.doc()["openrouter"]["models"][key]["id"]
        data = self.payloads[model_id]["data"]
        data.update(endpoints=[], id=model_id if echo is True else echo)
        if echo is None:
            del data["id"]
        return model_id

    def endpoint(self, key: str, host: str) -> dict:
        return next(e for e in self.endpoints(key) if e["provider_name"] == host)

    def snapshot(self) -> tuple[bytes, bytes]:
        return self.pricing.read_bytes(), self.constants.read_bytes()

    def pricing_version(self) -> int:
        m = re.search(r'(?m)^PRICING_VERSION = "(\d+)"$', self.constants.read_text(encoding="utf-8"))
        assert m
        return int(m.group(1))

    def __call__(self, capsys, *args: str, now: datetime = NOW, catalog: dict | None = None, vendor=None, **fetchers):
        rc = refresh.main(["--commit-msg", str(self.commit_msg), *args], **{
            "fetch": lambda model_id: copy.deepcopy(self.payloads[model_id]),
            "fetch_models": lambda: (catalog if catalog is not None else {"data": [
                {"id": source["id"], "canonical_slug": source["id"]}
                for source in self.doc()["openrouter"]["models"].values()]}),
            "fetch_log": lambda _slug: {"data": {"series": []}}, **fetchers},
                          now=now, pricing_path=self.pricing, constants_path=self.constants,
                          vendor=vendor)
        out, err = capsys.readouterr()
        return rc, out, err


def test_every_provider_table_model_names_its_openrouter_id():
    """One convention per key shape: an OpenRouter-tracking key normalises
    to its full id (deepseek/...); a tracked VENDOR key is bare and
    normalises to the id's slug (including GLM's catalog id) — the same
    bare first-party id resolve() prices through it. Every
    provider-table key is tracked; a tracked key may sit ahead of its
    provider row for one run — the auto-add's pickup delay (SV-VENDOR-RATES)."""
    doc = json.loads(PRICING_JSON.read_text(encoding="utf-8"))
    assert doc["openrouter"]["data_region"] == "global"
    assert set(doc["providers"]) <= set(doc["openrouter"]["models"])
    # The five delisted claude-3-* keys stay dashed snapshot handles.
    snapshot_keys = {"claude-3-5-haiku-", "claude-3-5-sonnet-", "claude-3-7-sonnet-", "claude-3-haiku-", "claude-3-opus-"}
    for key, entry in doc["openrouter"]["models"].items():
        namespace = entry["id"].partition("/")[0]
        if (entry.get("vendor_host") or "/" not in key and namespace in doc["openrouter"]["vendor"]["prefixes"]):
            slug = entry["id"].partition("/")[2]
            normalised = pricing._normalise(slug)  # pylint: disable=protected-access
            assert normalised == key or (key in snapshot_keys and normalised == key[:-1]), key
        else:
            assert pricing._normalise(entry["id"]) == key  # pylint: disable=protected-access


def test_a_run_with_no_moves_leaves_every_file_byte_identical(tmp_path, capsys):
    run = Run(tmp_path)
    before = run.snapshot()
    rc, out, _ = run(capsys)
    assert rc == 0
    assert run.snapshot() == before
    assert not run.commit_msg.exists()
    assert "no rate moved" in out


def _move_openinference(run: Run, discount: float = 0) -> dict:
    moved = {**(seeded := run.doc()["providers"][GLM]["OpenInference"][-1]),
             **{f: seeded[f] * k or 0.01 for f, k in zip(RATE_FIELDS, (.7, .7, .7, 1.3, .8))}}
    endpoint = run.endpoint(GLM, "OpenInference")
    endpoint.update(_endpoint("OpenInference", moved, discount))
    endpoint["pricing"]["input_cache_write"] = _per_token(moved["create_5m"])
    return {f: moved[f] for f in RATE_FIELDS}


def test_a_moved_price_appends_an_entry_from_the_detection_time(tmp_path, capsys):
    run = Run(tmp_path)
    before = run.doc()
    moved = _move_openinference(run)
    rc, out, _ = run(capsys)
    assert rc == 0
    after = run.doc()
    history = after["providers"][GLM]["OpenInference"]
    assert history[:-1] == before["providers"][GLM]["OpenInference"]
    assert history[-1] == {"from": STAMP, "context_length": 131072, **moved}
    # Nothing else in the file moved but the fetch stamp.
    after["providers"][GLM]["OpenInference"] = history[:-1]
    assert after == {**before, "provider_rates_fetched": STAMP}
    text = run.pricing.read_text(encoding="utf-8")
    assert text == serialize_pricing_doc(json.loads(text))
    assert "OpenInference" in out and f"{history[-2]['fresh']!r} → {history[-1]['fresh']!r}" in out


def test_a_run_that_appends_bumps_pricing_version_relative_to_the_file(tmp_path, capsys):
    """Current + 1, whatever the file holds when the run starts, so a manual
    bump landing first is never collided with. Only the version line moves:
    the bump writes no comment line, the history being the commit that
    carries the bump."""
    run = Run(tmp_path, pricing_version="73")
    _move_openinference(run)
    assert run(capsys)[0] == 0
    assert run.pricing_version() == 74
    text = run.constants.read_text(encoding="utf-8")
    assert len(re.findall(r'(?m)^PRICING_VERSION = "\d+"$', text)) == 1
    assert not re.search(r"(?m)^# 74\b", text)


@pytest.fixture(name="moved_run")
def _moved_run_fixture(tmp_path, capsys):
    run = Run(tmp_path)
    moved = _move_openinference(run)
    old = {f: run.doc()["providers"][GLM]["OpenInference"][-1][f] for f in RATE_FIELDS}
    assert run(capsys)[0] == 0
    return run, old, moved


def test_a_moved_price_prices_by_time_in_the_backend(moved_run, monkeypatch):
    run, old, moved = moved_run
    _install(monkeypatch, run.doc())
    cut = datetime.fromisoformat(STAMP)
    model = "z-ai/glm-5.3-flash"
    assert pricing.rate_for(model, cut - timedelta(seconds=1), "OpenInference") == old
    assert pricing.rate_for(model, cut, "OpenInference") == moved


@needs_node
def test_a_moved_price_prices_by_time_in_the_browser(moved_run, tmp_path):
    run, old, moved = moved_run
    got = _node_rates(run, tmp_path / "js", "OpenInference")
    assert got == [old, moved]


def test_a_new_provider_gets_a_row_that_begins_at_the_detection_time(tmp_path, capsys, monkeypatch):
    run = Run(tmp_path)
    run.endpoints(GLM).append(_endpoint("Newcomer", NEWCOMER))
    rc, out, _ = run(capsys)
    assert rc == 0
    assert run.doc()["providers"][GLM]["Newcomer"] == [{"from": STAMP, "context_length": 131072, **NEWCOMER}]
    assert "Newcomer" in out
    cut = datetime.fromisoformat(STAMP)
    model = "z-ai/glm-5.3-flash"
    # The pre-STAMP expectation comes from the tables the run wrote (the
    # same algorithm over the same values at the same instant, SV-TEST-DATA)
    # — never from the module's own tables, whose rows the perturbed tree
    # appended history to.
    _install(monkeypatch, run.doc())
    fallback = pricing.resolve(model, cut - timedelta(seconds=1))
    assert pricing.resolve(model, cut - timedelta(seconds=1), "Newcomer") == fallback
    # At STAMP the Newcomer row begins: the pair prices its own vector.
    assert pricing.rate_for(model, cut, "Newcomer") == NEWCOMER


@needs_node
def test_a_new_provider_prices_from_the_detection_time_in_the_browser(tmp_path, capsys, monkeypatch):
    run = Run(tmp_path)
    run.endpoints(GLM).append(_endpoint("Newcomer", NEWCOMER))
    assert run(capsys)[0] == 0
    model = "z-ai/glm-5.3-flash"
    # The fallback the browser must price is the run doc's own (SV-TEST-DATA:
    # same tables, same instant), not the module's perturbed rows.
    _install(monkeypatch, run.doc())
    fallback = pricing.rate_for(model, datetime.fromisoformat(STAMP) - timedelta(seconds=1))
    assert _node_rates(run, tmp_path / "js", "Newcomer") == [fallback, NEWCOMER]


def _browser_pricing_script(run: Run, where: Path, body: str) -> str:
    """Prepare the run's real browser pricing modules and one readout."""
    where.mkdir(exist_ok=True)
    shutil.copy(run.pricing, where / "pricing.json")
    for source in (LOADER_JS, VENDOR_TABLES_JS, HHMM_JS, HHMM_JS.with_name("pricing-rows.js"), RATES_JS, PARSER_USAGE_JS, PARSER_JS):
        shutil.copy(source, where / source.name)
    return f"""
      global.window = {{}};
      require({str(where / "pricing-loader.js")!r});
      require({str(where / "rates.js")!r});
      require({str(where / "parser.js")!r});
    """ + body


def _browser_pricing(run: Run, where: Path, body: str):
    """Load the run's real browser pricing modules and evaluate one readout."""
    script = _browser_pricing_script(run, where, body)
    proc = run_node(["node", "-e", script], capture_output=True, text=True, timeout=60, check=False)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def _node_rates(run: Run, where: Path, host: str) -> list[dict]:
    """Browser rates immediately before and at the detection instant."""
    before = (datetime.fromisoformat(STAMP) - timedelta(seconds=1)).isoformat()
    script = f"""
      const K = {{fresh: 'fresh', c5: 'create_5m', c1h: 'create_1h',
                  read: 'read', out: 'output'}};
      console.log(JSON.stringify([{json.dumps(before)}, {json.dumps(STAMP)}]
        .map(ts => window.rateForModel('z-ai/glm-5.3-flash', ts, {json.dumps(host)}))
        .map(r => Object.fromEntries(Object.entries(K).map(([a, b]) => [b, r[a]])))));
    """
    return _browser_pricing(run, where, script)


def test_a_vanished_provider_keeps_its_row_and_is_reported(tmp_path, capsys):
    run = Run(tmp_path)
    run.endpoints(GLM)[:] = [e for e in run.endpoints(GLM) if e["provider_name"] != "Cloudflare"]
    before = run.snapshot()
    rc, out, _ = run(capsys)
    assert rc == 0
    assert run.snapshot() == before, "a vanished host alone moves nothing"
    assert re.search(r"vanished\b.*Cloudflare", out)


@pytest.mark.parametrize("discount,note", [(0.5, "50% off"), (-0.2, "20% over base"), (-0.125, "12.5% over base"), (0, None)])
def test_a_discount_is_recorded_with_the_rate_and_round_trips(tmp_path, capsys, discount, note):
    run = Run(tmp_path)
    moved = _move_openinference(run, discount=discount)
    rc, out, _ = run(capsys)
    assert rc == 0
    assert (f"({note})" in out) if note else "% off" not in out and "% over base" not in out
    assert run.doc()["providers"][GLM]["OpenInference"][-1] == {
        "from": STAMP, "context_length": 131072, **moved, **({"note": note} if note else {})}
    after_first = run.snapshot()
    assert run(capsys, now=NOW + timedelta(hours=1))[0] == 0
    assert run.snapshot() == after_first, "the same payload again moves nothing"


@pytest.mark.parametrize(("price_update", "twin_tag"), [
    ({"discount": 0.5}, None),
    ({"discount": -0.2}, None),
    ({"input_cache_write": "0"}, None),
    ({}, "novita/fp4"),
], ids=["discount-label", "surcharge-label", "zero-cache-write", "same-price-twin"])
def test_equivalent_listing_changes_move_nothing(tmp_path, capsys, price_update, twin_tag):
    run = Run(tmp_path)
    endpoint = run.endpoint(GLM, "Novita")
    endpoint["pricing"].update(price_update)
    if twin_tag is not None:
        twin = copy.deepcopy(endpoint)
        twin["tag"] = twin_tag
        run.endpoints(GLM).append(twin)
    before = run.snapshot()
    assert run(capsys)[0] == 0
    assert run.snapshot() == before


def test_a_listed_cache_write_price_fills_both_create_buckets(tmp_path, capsys):
    run = Run(tmp_path)
    run.endpoint(GLM, "Novita")["pricing"]["input_cache_write"] = "0.0000002"
    assert run(capsys)[0] == 0
    entry = run.doc()["providers"][GLM]["Novita"][-1]
    assert (entry["create_5m"], entry["create_1h"]) == (0.2, 0.2)
    assert entry["fresh"] != 0.2


def test_an_absent_cache_read_price_is_the_input_rate(tmp_path, capsys):
    run = Run(tmp_path)
    del run.endpoint(GLM, "Novita")["pricing"]["input_cache_read"]
    assert run(capsys)[0] == 0
    entry = run.doc()["providers"][GLM]["Novita"][-1]
    assert entry["read"] == entry["fresh"]


def _refused(run: Run, capsys, *names: str) -> None:
    before = run.snapshot()
    rc, _, err = run(capsys)
    assert rc != 0
    for name in names:
        assert name in err, err
    assert run.snapshot() == before, "a refused run writes nothing"
    assert not run.commit_msg.exists()


def test_a_host_at_two_global_prices_is_refused_naming_the_tags(tmp_path, capsys):
    """Two endpoints outside any region — quantization variants, say — at
    different prices, neither stored: nothing says which the account gets."""
    run = Run(tmp_path)
    _two_global_novitas(run)
    _refused(run, capsys, GLM, "Novita", "novita/fp8", "novita/fp4")


def test_an_unanchored_entry_leaves_an_unresolvable_host_untouched(tmp_path, capsys):
    run = Run(tmp_path)
    _two_global_novitas(run)
    run.edit(lambda doc: doc["openrouter"]["models"][GLM].pop("vendor_host"))
    before = run.snapshot()
    rc, out, err = run(capsys)
    assert rc == 0 and GLM not in err and run.snapshot() == before
    assert re.search(rf"(?m)^  {GLM} via Novita: .*novita/fp4.*; the host was left untouched$", out)


def test_every_refusal_in_a_run_is_named(tmp_path, capsys):
    """A red run names every refused model, not only the first fetched."""
    run = Run(tmp_path)
    _two_global_novitas(run)
    run.empty(V41, None)
    _refused(run, capsys, f"{GLM} via Novita", V41)


def test_a_refused_host_blocks_only_itself(tmp_path, capsys):
    """Every other move is committed, with the PRICING_VERSION bump; the
    refused host's row is untouched; the run still exits nonzero, and both
    its report and the commit message name the refusal."""
    run = Run(tmp_path, pricing_version="73")
    before = run.doc()
    moved = _move_openinference(run)
    _two_global_novitas(run)
    rc, out, err = run(capsys)
    assert rc != 0
    after = run.doc()
    assert after["providers"][GLM]["OpenInference"][-1] == {"from": STAMP, "context_length": 131072, **moved}
    assert after["providers"][GLM]["Novita"] == before["providers"][GLM]["Novita"]
    assert run.pricing_version() == 74
    assert "OpenInference" in out and f"{GLM} via Novita" in out
    assert not re.search(r"vanished\s+Novita", out), "refused is not vanished"
    assert f"{GLM} via Novita" in err
    message = run.commit_msg.read_text(encoding="utf-8")
    assert message.startswith("chore(data): Refresh OpenRouter provider rates: 1 changed")
    assert f"{GLM} via Novita" in message


def _broken_source(*_args):
    raise refresh.RefreshError("the source file would not load")


@pytest.mark.parametrize("ending", ["clean", "refused", "broken"])
def test_a_run_that_fetched_ends_with_one_budget_summary(tmp_path, capsys, monkeypatch, ending):
    guard = refresh.refresh_pricelog.refresh_fetch_deadline
    assert guard.fetch_json("https://example.invalid/armed", lambda _url: io.BytesIO(b"{}"),
                            lambda _seconds: None, lambda _exc: False, 1, 0.0) == {}
    run = Run(tmp_path)
    if ending == "refused":
        _two_global_novitas(run)
    if ending == "broken":
        monkeypatch.setattr(refresh, "refresh", _broken_source)
    rc, _, err = run(capsys)
    assert rc == (ending != "clean") and [line for line in err.splitlines() if "fetch budget" in line] == [err.splitlines()[-1]]
    assert err.splitlines()[-1].startswith("refresh_provider_rates: fetch budget: requests 1, attempts 1, ")


def _clocked(run: Run, monkeypatch, read_s: dict, default_s: float, attempt_s: float) -> dict:
    """main's three fetchers, each through the real fetch deadline (4 s) on a fake clock: an
    endpoints read takes read_s.get(id, default_s), a catalog or log read no time."""
    guard, now = refresh.refresh_pricelog.refresh_fetch_deadline, [10000.0]
    for name, value in (("_now", lambda: now[0]), ("FETCH_DEADLINE_S", 4.0), ("FETCH_ATTEMPT_S", attempt_s)):
        monkeypatch.setattr(guard, name, value)
    for name, value in (("FETCH_WORKERS", 1), ("rotated", lambda keys, _stamp: keys)):  # sequential, tracked order
        monkeypatch.setattr(refresh.refresh_pricelog.refresh_prefetch, name, value)
    catalog = {"data": [{"id": s["id"], "canonical_slug": s["id"], "architecture": {"output_modalities": ["text"]}}
                        for s in run.doc()["openrouter"]["models"].values()]}

    def read(key: str, payload: object, seconds: float = 0.0) -> object:
        def open_url(_url):
            now[0] += seconds
            return io.BytesIO(json.dumps(payload).encode())
        return guard.fetch_json(f"https://example.invalid/{key}", open_url, lambda _s: None, lambda _e: False, 1, 0.0)
    return {"fetch": lambda model_id: read(model_id, run.payloads[model_id], read_s.get(model_id, default_s)),
            "fetch_models": lambda: read("models", catalog),
            "fetch_log": lambda slug: read(f"log/{slug}", {"data": {"series": []}})}


def _blocks(text: str) -> dict[str, str]:
    """Each serialized providers-table model block, by model (only those sit at indent 4)."""
    return {chunk.split('"', 1)[0]: chunk for chunk in text.split('\n    "')[1:]}


GLM_ID = "z-ai/glm-5.3-flash"
DEADLINE_CASES = {  # endpoints read s by id, the others' s, attempt limit, rc, deferred models
    "tail": ({GLM_ID: 0.9}, 1.0, 60.0, 0, slice(4, None)),
    "tail and a refusal": ({GLM_ID: 0.9}, 1.0, 60.0, 1, slice(4, None)),
    "hung hosts": ({GLM_ID: 0.9}, 1.0, 0.5, 1, slice(4, None)),
    "every model": ({}, 5.0, 60.0, 1, slice(None)),
    "unserved read first": ({"anthropic/claude-opus-5.5": 0.1}, 5.0, 60.0, 0, slice(1, None)),
}


@pytest.mark.parametrize("case", DEADLINE_CASES)
def test_a_model_the_fetch_deadline_cuts_is_deferred_to_the_next_run(tmp_path, capsys, monkeypatch, case):
    """GLM's read ends 0.1 s inside the deadline and moves; the reads after it, and the vendor pass's
    catalog walk, are deferred: rows byte-identical, one stderr line each, no notice. Red with a
    refusal (a host timing out on its attempt included) or when no endpoints read finished."""
    run = Run(tmp_path)
    moved = _move_openinference(run)
    if case == "tail and a refusal":
        _two_global_novitas(run)
    if case == "unserved read first":
        run.empty("claude-opus-5-5")
    run.pricing.write_text(serialize_pricing_doc(run.doc()), encoding="utf-8", newline="\n")
    spec, snapshot = DEADLINE_CASES[case], run.snapshot()
    cut = [*list(run.doc()["openrouter"]["models"])[spec[4]], "vendor catalog walk"]
    rc, _, err = run(capsys, vendor=refresh.refresh_vendor_rates.vendor_pass, **_clocked(run, monkeypatch, *spec[:3]))
    assert (rc, [line.split(": ")[1] for line in err.splitlines() if line.endswith("; deferred to the next run")]) == (
        spec[3], cut) and err.splitlines()[-1].endswith(f", deferred {len(cut)}")
    assert {m: _blocks(run.pricing.read_text(encoding="utf-8"))[m] for m in cut[:-1]} == {
        m: _blocks(snapshot[0].decode())[m] for m in cut[:-1]}
    if case.startswith("tail"):
        assert run.doc()["providers"][GLM]["OpenInference"][-1] == {"from": STAMP, "context_length": 131072, **moved}
        texts = [path.read_text(encoding="utf-8") for path in (run.commit_msg, run.pricing.with_name("pricing_notices.json"))]
        assert not [(text, needle) for text in texts for needle in ("deferred", "fetch deadline", "space-bunny") if needle in text]
    else:
        assert run.snapshot() == snapshot and not run.commit_msg.exists()


def _catalog_without(run: Run, *ids: str) -> dict:
    """A readable /api/v1/models catalog missing the named tracked ids."""
    return {"data": [{"id": source["id"], "canonical_slug": source["id"]}
                     for source in run.doc()["openrouter"]["models"].values()
                     if source["id"] not in ids]}


def test_a_delisted_model_is_skipped_with_a_notice_and_blocks_nothing(tmp_path, capsys):
    """A tracked model absent from OpenRouter's /api/v1/models catalog is
    delisted, not refused: the run skips it with a notice, its provider
    row keeps pricing stored records byte-identical, other models' moves
    still land, neither its endpoints nor its log is requested, and the run completes green."""
    run = Run(tmp_path, pricing_version="73")
    moved = _move_openinference(run)
    run.endpoints("stealth/space-bunny-alpha").clear()
    catalog = _catalog_without(run, "stealth/space-bunny-alpha")
    before, asked = run.doc(), []
    rc, out, _ = run(capsys, catalog=catalog, fetch=lambda mid: asked.append(mid) or copy.deepcopy(run.payloads[mid]),
                     fetch_log=lambda slug: asked.append(slug) or {"data": {"series": []}})
    assert rc == 0, "a delisted model is not a refusal"
    assert len(asked) == 8 and "stealth/space-bunny-alpha" not in asked and None not in asked, asked
    after = run.doc()
    assert after["providers"][GLM]["OpenInference"] == [
        *before["providers"][GLM]["OpenInference"], {"from": STAMP, "context_length": 131072, **moved}]
    assert (after["providers"]["stealth/space-bunny-alpha"] == before["providers"]["stealth/space-bunny-alpha"]), "row kept"
    assert run.pricing_version() == 74
    assert "stealth/space-bunny-alpha" in out and "delisted" in out


@pytest.mark.parametrize("echo", [True, "deepseek/successor", None], ids=["echoed-id", "alias-id", "no-id"])
@pytest.mark.parametrize("catalog_payload", [
    pytest.param({"unexpected": "shape"}, id="unrecognised-shape"),
    pytest.param({"data": []}, id="empty-listing"),
])
def test_an_unreadable_catalog_leaves_an_empty_answer_to_its_named_id(tmp_path, capsys, catalog_payload, echo):
    """An unreadable or empty catalog delists nothing unrecorded; a named id, alias or not, alone decides."""
    run = Run(tmp_path)
    model_id, before = run.empty(V41, echo), run.snapshot()
    rc, out, err = run(capsys, catalog=catalog_payload)
    assert run.snapshot() == before and "vanished" not in out
    assert (rc, f"{V41}: no endpoints listed" in err) == ((0, False) if echo else (1, True))
    assert (f"no endpoint serves it; rows kept, not refreshed: {V41} ({model_id})" in out) is bool(echo)


# --- the data region -----------------------------------------------------------
# The account's keys reach only the global data region, so an endpoint
# whose tag names a different region is not one it can be billed by.


@pytest.mark.parametrize("tag, region", [
    ("h/us/fp8", "us"),
    ("h/fp8/eu", "eu"),
    ("h/US", "us"),
    ("h/Us-East-1", "us-east-1"),
    ("h/us2", None),
    ("h/ai", None),
    ("h/xl", None),
    ("h/us-fp8", None),
    ("sail-research/us", "us"),
    ("baseten/us", "us"),
    ("provider/eu", "eu"),
    ("provider/us-east-1", "us-east-1"),
    ("provider/eu-west", "eu-west"),
    ("baseten/fp8", None),
    ("sail-research/fp4", None),
    ("modal/nvfp4", None),
    ("provider/bf16", None),
    ("provider/int4", None),
    ("relace", None),
    ("io", None),
    ("", None),
])
def test_the_region_a_tag_names(tag, region):
    assert refresh_prices.tag_region(tag) == region


def _two_global_novitas(run: Run) -> None:
    """Different quantizations with no structural fit or stored-price match."""
    stored = run.doc()["providers"][GLM]["Novita"][-1]
    run.endpoint(GLM, "Novita")["pricing"]["prompt"] = _per_token(stored["fresh"] * 2 or 0.01)
    run.endpoint(GLM, "Novita")["tag"] = "novita/fp8"
    twin = copy.deepcopy(run.endpoint(GLM, "Novita"))
    twin["tag"] = "novita/fp4"
    twin["pricing"]["input_cache_read"] = "0.00000005"
    run.endpoints(GLM).append(twin)


@pytest.mark.parametrize("correction", ["grouped-start", "discount-note", "twin-read"])
def test_run_histories_are_independent_of_source_corrections(tmp_path, monkeypatch, correction):
    source = seed_doc(
        tracked={GLM: {"id": "z-ai/glm-5.3-flash"},
                 V41: {"id": "deepseek/deepseek-v4.1-flash"}},
        providers={GLM: {"OpenInference": [{"from": None, **RATES_A}]},
                   V41: {"BaseTen": [{"from": None, **RATES_A, "read": 0.007}]}})
    source_path = tmp_path / "source.json"
    source_path.write_text(serialize_pricing_doc(source), encoding="utf-8", newline="\n")
    monkeypatch.setattr(sys.modules[__name__], "PRICING_JSON", source_path)
    monkeypatch.setattr(pricing, "PRICING_JSON", source_path)
    before_path, after_path = tmp_path / "before", tmp_path / "after"
    before_path.mkdir()
    after_path.mkdir()
    before = Run(before_path).doc()
    entry = source["providers"][GLM]["OpenInference"][0]
    if correction == "grouped-start":
        entry["from"] = ["2026-09-01T00:00:00Z", "2026-09-03T00:00:00Z"]
    elif correction == "discount-note":
        entry["note"] = "50% off"
    else:
        source["providers"][V41]["BaseTen"][0]["read"] = 0.04
    pricing.load_tables(source)
    source_path.write_text(serialize_pricing_doc(source), encoding="utf-8", newline="\n")

    assert Run(after_path).doc() == before
