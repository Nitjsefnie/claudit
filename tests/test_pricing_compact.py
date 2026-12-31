"""Sparse pricing.json cache tiers fold to the same effective document."""
from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from backend import pricing, rate_fingerprint
from backend.pricing_document import omit_default_rates, serialize_pricing_doc
from backend.pricing_load import load_tables
from backend.pricing_rows import encode_pricing_doc, decode_pricing_doc
from tests.test_parser_js_pricing_loader import DAY, HOST, ROW_KEY, _doc
from tests.test_pricing_vendor import _install
from tests.test_provider_rate_refresh import Run, _move_openinference
from tests.node_run import run_node

ROOT = Path(__file__).resolve().parents[1]
CONVERTER = ROOT / "scripts" / "ci" / "convert_pricing_doc.py"


def _synthetic_doc() -> dict:
    """An old-spelling document with rates, a fee, schedule, and meter."""
    doc = _doc()
    row = doc["providers"][ROW_KEY][HOST][0]
    rates = {"fresh": 2.0, "create_5m": 2.0, "create_1h": 2.0, "read": 0.2, "output": 6.0}
    row.update({"from": None, **rates, "web_search": 0.015})
    row["schedule"] = [
        {"days": ["monday"], "rates": dict(rates)},
        {"days": ["tuesday"], "rates": {
            **rates, "create_5m": 2.5, "create_1h": 3.0}},
    ]
    doc["providers"][ROW_KEY][HOST].append({
        "from": "2027-01-01T00:00:00Z", "fresh": 3.0,
        "create_5m": 3.5, "create_1h": 3.0, "read": 0.3,
        "output": 7.0, "web_search": 0.015,
    })
    doc["long_context_meters"] = [{"threshold": 100_000, "models": [{"claude-opus-4-8": {"input_mult": 3.5}}]}]
    # The appended cutover must not postdate the fetch stamp.
    doc["provider_rates_fetched"] = "2027-01-01T00:00:00Z"
    return doc


def _sparse_doc(old: dict) -> dict:
    """Spell the conversion independently of production code."""
    doc = copy.deepcopy(old)
    for history in [*doc["models"].values(),
                    *(history for hosts in doc["providers"].values()
                      for history in hosts.values())]:
        for index, entry in enumerate(history):
            if index == 0 and entry.get("from") is None:
                entry.pop("from", None)
            _omit_equal_tiers(entry)
            for window in entry.get("schedule", []):
                _omit_equal_tiers(window["rates"])
    return doc


def _omit_equal_tiers(rates: dict) -> None:
    for field in ("create_5m", "create_1h"):
        if rates.get(field) == rates.get("fresh"):
            rates.pop(field, None)


def test_omitting_cache_defaults_without_fresh_returns_an_independent_copy():
    rates = {"create_5m": 2.0, "create_1h": 2.0, "read": 0.2, "output": 6.0}
    expected = dict(rates)

    copied = omit_default_rates(rates)

    assert copied == expected
    assert copied is not rates
    assert rates == expected
    copied["create_5m"] = 9.0
    assert rates == expected


def _js_tables(tmp_path: Path, doc: dict, before: str = "") -> dict:
    where = tmp_path / "node"
    where.mkdir(parents=True)
    (where / "pricing.json").write_text(
        json.dumps(encode_pricing_doc(doc), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    for name in ("pricing-loader.js", "vendor-tables.js", "hhmm-spelling.js", "pricing-rows.js"):
        shutil.copy(ROOT / "src" / name, where / name)
    script = f"""
      global.window = {{}};{before}
      require({str(where / 'pricing-loader.js')!r});
      console.log(JSON.stringify(window));
    """
    proc = run_node(["node", "-e", script], capture_output=True, text=True, timeout=60, check=False)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_python_loader_folds_sparse_rates_and_leading_from():
    old, sparse = _synthetic_doc(), _sparse_doc(_synthetic_doc())

    old_tables = load_tables(old)
    sparse_tables = load_tables(sparse)

    assert sparse_tables == old_tables
    assert sparse_tables["PROVIDER_RATES"][ROW_KEY, HOST]["create_5m"] == 3.5
    end, window_rates = sparse_tables["PROVIDER_DATED_RATES"][ROW_KEY, HOST][0]
    assert end.isoformat() == "2027-01-01T00:00:00+00:00"
    assert window_rates["create_1h"] == 2.0
    schedule = sparse_tables["PROVIDER_SCHEDULES"][ROW_KEY, HOST][0]
    assert schedule[1][3]["create_5m"] == 2.5
    assert sparse_tables["LONG_CONTEXT_METERS"] == {"claude-opus-4-8": [{"threshold": 100_000, "input_mult": 3.5}]}


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_browser_loader_folds_sparse_rates_and_leading_from(tmp_path):
    old, sparse = _synthetic_doc(), _sparse_doc(_synthetic_doc())

    old_tables = _js_tables(tmp_path / "old", old)
    sparse_tables = _js_tables(tmp_path / "sparse", sparse)

    assert sparse_tables == old_tables
    assert sparse_tables["providerRates"][ROW_KEY][HOST]["c5"] == 3.5
    assert sparse_tables["providerStarts"] == {}
    dated_rates = sparse_tables["providerDatedRates"][ROW_KEY][HOST][0]["rates"]
    assert dated_rates["c1h"] == 2.0
    schedules = sparse_tables["providerSchedules"][ROW_KEY][HOST]["0"]
    assert schedules[1]["rates"]["c5"] == 2.5
    assert sparse_tables["longContextMeters"] == {"claude-opus-4-8": [{"threshold": 100_000, "input_mult": 3.5}]}


# Counts the stamps the loader parses and the objects whose fields it lists.
_COUNT_READS = """
      window.stamps = window.listed = 0;
      const exec = RegExp.prototype.exec, keys = Object.keys;
      RegExp.prototype.exec = function (text) { window.stamps += this.source.includes('T([0-9]'); return exec.call(this, text); };
      Object.keys = (value) => { window.listed++; return keys(value); };"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_browser_loader_checks_a_row_once_for_all_its_times(tmp_path):
    """The page draws nothing before the whole price history is read, so a
    price that comes back costs its time stamp and not another check."""
    def tables(flips: int) -> dict:
        doc = _synthetic_doc()
        times = [f"2026-01-{day:02d}T{hour:02d}:00:00Z" for day in range(1, 29) for hour in range(24)][:2 * flips]
        low, high = ({**DAY, "from": times[at::2], "read": read} for at, read in ((0, 0.01), (1, 0.02)))
        doc["providers"][ROW_KEY][HOST] = [low, high]
        return _js_tables(tmp_path / str(flips), doc, _COUNT_READS)

    few, many = tables(2), tables(200)
    assert many["listed"] == few["listed"]
    assert many["stamps"] - few["stamps"] == 2 * 198
    windows = many["providerDatedRates"][ROW_KEY][HOST]
    assert [window["rates"]["read"] for window in windows] == [0.01, 0.02] * 199 + [0.01]
    assert many["providerRates"][ROW_KEY][HOST]["read"] == 0.02


def test_rate_fingerprints_are_equal_for_old_and_sparse_spellings(monkeypatch):
    old, sparse = _synthetic_doc(), _sparse_doc(_synthetic_doc())
    pairs = [("claude-opus-4-7", None), ("claude-opus-4-8", None), (ROW_KEY, HOST), (ROW_KEY, None)]
    fingerprints = []

    for doc in (old, sparse):
        _install(monkeypatch, doc)
        rate_fingerprint.clear_fingerprint_cache()
        fingerprints.append({pair: rate_fingerprint.pair_fingerprint(*pair) for pair in pairs})

    assert fingerprints[0] == fingerprints[1]


def test_context_metadata_and_context_only_appends_leave_fingerprints_unchanged(monkeypatch):
    from backend.rate_boundaries import rate_boundaries  # pylint: disable=import-outside-toplevel
    doc = _synthetic_doc()
    history = doc['providers'][ROW_KEY][HOST]
    history.append({**history[-1], 'from': '2027-01-01T12:00:00Z', 'note': 'annotation'})
    doc['provider_rates_fetched'] = '2027-01-01T12:00:00Z'
    fingerprints, boundaries = [], []
    for context in (None, 'row-only', 786432, 1048576, 'append'):
        if context == 'append':
            history = doc['providers'][ROW_KEY][HOST]
            history.append({**history[-1], 'from': '2027-01-02T00:00:00Z', 'context_length': 2097152})
            doc['provider_rates_fetched'] = '2027-01-02T00:00:00Z'
        elif context == 'row-only':
            doc['providers'][ROW_KEY][HOST][-1]['context_length'] = 786432
        elif context is not None:
            for entry in doc['providers'][ROW_KEY][HOST]:
                entry['context_length'] = context
            doc['openrouter']['models'][ROW_KEY]['context_length'] = context
        _install(monkeypatch, doc)
        rate_fingerprint.clear_fingerprint_cache()
        fingerprints.append(rate_fingerprint.pair_fingerprint(ROW_KEY, HOST))
        boundaries.append(rate_boundaries(ROW_KEY, HOST))
        assert 'context_length' not in pricing.resolve(ROW_KEY, None, HOST).rates
    assert len(set(fingerprints)) == 1
    assert all(value == boundaries[0] for value in boundaries)


def _checkout(tmp_path: Path, text: str, scripts: str = "*") -> Path:
    """A tree holding the backend, the named pricing scripts and `text` as its document."""
    repo = tmp_path / "checkout"
    shutil.copytree(ROOT / "backend", repo / "backend", ignore=shutil.ignore_patterns("__pycache__"))
    (repo / "scripts" / "ci").mkdir(parents=True)
    for script in (ROOT / "scripts" / "ci").glob(f"{scripts}.py"):
        shutil.copy(script, repo / "scripts" / "ci")
    (repo / "src").mkdir()
    (repo / "src" / "pricing.json").write_text(text, encoding="utf-8", newline="\n")
    return repo


def _tool(repo: Path, name: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(repo / "scripts" / "ci" / f"{name}.py"), *args], cwd=repo,
                          env={**os.environ, "https_proxy": "http://127.0.0.1:9", "no_proxy": "", "PYTHONDONTWRITEBYTECODE": "1"},
                          capture_output=True, text=True, timeout=60, check=False)


def _convert(path: Path) -> subprocess.CompletedProcess:
    return _tool(ROOT, "convert_pricing_doc", "--pricing", str(path))


def test_conversion_is_idempotent_and_keeps_canonical_layout(tmp_path):
    path = tmp_path / "pricing.json"
    path.write_text(json.dumps(_synthetic_doc(), indent=2, sort_keys=True) + "\n", encoding="utf-8")

    first = _convert(path)
    assert first.returncode == 0, first.stderr
    converted = path.read_bytes()
    second = _convert(path)

    assert second.returncode == 0, second.stderr
    assert path.read_bytes() == converted
    text = converted.decode("utf-8")
    doc = json.loads(text)
    assert text == serialize_pricing_doc(doc)
    expected = _sparse_doc(_synthetic_doc())
    expected["providers"][ROW_KEY][HOST][0]["from"] = None
    assert decode_pricing_doc(doc) == expected


def test_conversion_refuses_malformed_document_without_overwriting_it(tmp_path):
    doc = _synthetic_doc()
    del doc["providers"][ROW_KEY][HOST][0]["fresh"]
    path = tmp_path / "pricing.json"
    original = (json.dumps(doc, indent=2, sort_keys=True) + "\n").encode("utf-8")
    path.write_bytes(original)

    result = _convert(path)

    assert result.returncode != 0
    assert f"{ROW_KEY} via {HOST}[0]" in result.stderr
    assert path.read_bytes() == original


def test_a_quiet_run_over_a_converted_document_keeps_its_bytes(tmp_path, capsys):
    run = Run(tmp_path)
    converted = _convert(run.pricing)
    assert converted.returncode == 0, converted.stderr
    before = run.pricing.read_bytes()

    rc, out, err = run(capsys)

    assert rc == 0, err
    assert "no rate moved" in out
    assert run.pricing.read_bytes() == before


def test_a_written_move_omits_cache_rates_equal_to_fresh(tmp_path, capsys):
    run = Run(tmp_path)
    _move_openinference(run)

    rc, _out, err = run(capsys)

    assert rc == 0, err
    entry = decode_pricing_doc(json.loads(run.pricing.read_text(encoding="utf-8")))[
        "providers"]["glm-5-3-flash"]["OpenInference"][-1]
    assert "create_5m" not in entry
    assert "create_1h" not in entry


@pytest.mark.parametrize("alternate", [False, True])
def test_converter_bootstraps_with_a_legacy_canonical_file(tmp_path, alternate):
    legacy = json.dumps(_synthetic_doc()) + "\n"
    repo = _checkout(tmp_path, legacy, "convert_pricing_doc")
    canonical = repo / "src" / "pricing.json"
    target = tmp_path / "alternate.json" if alternate else canonical
    target.write_text(legacy, encoding="utf-8", newline="\n")
    args = ["--pricing", str(target)] if alternate else []
    first = _tool(repo, "convert_pricing_doc", *args)
    assert first.returncode == 0, first.stderr
    converted = target.read_bytes()
    stored = json.loads(converted)
    assert stored["providers"][ROW_KEY][HOST][0][:4] == [None, 2.0, 6.0, 0.2]
    assert load_tables(stored) == load_tables(_synthetic_doc())
    second = _tool(repo, "convert_pricing_doc", *args)
    assert second.returncode == 0, second.stderr
    assert target.read_bytes() == converted
    if alternate:
        assert canonical.read_text(encoding="utf-8") == legacy


@pytest.mark.parametrize("tool, args", [
    ("refresh_provider_rates", ()), ("refresh_vendor_rates", ()), ("track_vendor", ("--namespace=acme",)),
    ("backfill_provider_rates", ("--as-of=2026-01-01T00:00:00Z",)),
    ("perturb_test_data", ("--seed=1",)), ("fuzz_test_data", ("--iterations=1",)),
])
def test_a_tool_that_rewrites_the_document_refuses_a_broken_one_at_start(tmp_path, tool, args):
    repo = _checkout(tmp_path, json.dumps(_synthetic_doc()))  # decoded rows: no stored format
    before = {path: path.read_bytes() for path in repo.rglob("*.*") if path.is_file()}
    done = _tool(repo, tool, *args)
    assert done.returncode != 0 and "pricing.json: _format must be" in done.stderr, done.stdout + done.stderr
    assert (done.stdout, done.stderr[:9]) == ("", "Traceback"), "refused only after main() ran"
    assert {path: path.read_bytes() for path in repo.rglob("*.*") if path.is_file()} == before
