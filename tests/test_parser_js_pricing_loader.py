"""The pricing.json loader in src/parser.js refuses a fractional or
exponent HHMM spelling under a schedule window's start/end, in BOTH load
paths, and leaves every other start/end value alone.

Python reads 1400.0 as a float and pricing._hhmm refuses it; JSON.parse
reads 1400.0 as the integer 1400 and would silently price what Python
refuses to load. The loader therefore checks the RAW text before parsing,
scoped by structure (a start/end that is a member of an object that is a
direct element of a "schedule" array), not by key name alone — a future
openrouter.start or a rates object's start parses untouched.

Runs a copy of pricing-loader.js beside synthetic pricing.json in a tmp dir.
"""
import json
import shutil
from pathlib import Path

import pytest
from backend.pricing_document import serialize_pricing_doc
from backend.pricing_load import load_tables
from tests.refresh_fixture_builders import DEFAULT_ROW
from tests.node_run import run_node


ROOT = Path(__file__).resolve().parents[1]
LOADER_JS = ROOT / "src" / "pricing-loader.js"
VENDOR_TABLES_JS = ROOT / "src" / "vendor-tables.js"
HHMM_JS = ROOT / "src" / "hhmm-spelling.js"

MODEL_ID = "anthropic/synthetic-9"
ROW_KEY = "anthropic/synthetic-9"
HOST = "OpenInference"

DAY = {"fresh": 0.3, "create_5m": 0.3, "create_1h": 0.3, "read": 0.03,
       "output": 1.2}
NIGHT = {k: v / 2 for k, v in DAY.items()}

# A placeholder for a start/end whose spelling a test controls: rendered
# as this integer, then replaced in the JSON text by a raw token.
SENTINEL = 31337


def _doc(start1=0, end1=1400, start2=1400, end2=0, rates1=None,
         openrouter_start=None) -> dict:
    """A stand-alone, shape-valid pricing.json: one model row, one provider
    row with a two-window day/night schedule, in the layout
    json.dumps(indent=2, sort_keys=True) writes."""
    rates1 = rates1 if rates1 is not None else dict(DAY)
    doc = {
        "models": {
            "claude-opus-4-8": [dict(DEFAULT_ROW)],
            "claude-opus-4-7": [dict(DEFAULT_ROW)],
        },
        "long_context_meters": [],
        "providers": {
            ROW_KEY: {
                HOST: [{
                    "from": None,
                    **DAY,
                    "schedule": [
                        {"start": start1, "end": end1, "rates": rates1},
                        {"start": start2, "end": end2, "rates": NIGHT},
                    ],
                }],
            },
        },
        "openrouter": {
            "data_region": "global",
            "models": {ROW_KEY: {"id": MODEL_ID}},
            "vendor": {"prefixes": ["anthropic", "openai",
                                    "moonshotai", "z-ai"]},
        },
        "provider_rates_fetched": "2026-09-24T22:03:13Z",
    }
    if openrouter_start is not None:
        doc["openrouter"]["start"] = openrouter_start
    return doc


def _render(doc: dict, spelling: str | None = None) -> str:
    """The doc as its STORED spelling (compact — the shape the page's
    ingest check enforces), with the SENTINEL placeholder
    replaced by a raw number token (`spelling`) where a test controls
    the spelling."""
    text = serialize_pricing_doc(doc)
    if spelling is not None:
        assert str(SENTINEL) in text, "no placeholder to spell"
        text = text.replace(str(SENTINEL), spelling, 1)
    return text


def _run(tmp_path: Path, text: str, browser: bool = False) -> dict:
    """Require the real parser.js beside `text` as pricing.json in one
    `node -e` run, on the node path or the fake-browser (fetch) path.

    Returns {error, untouched, rates}: the require's error message, whether
    the doc the loader parsed equals a plain JSON.parse of the same text
    (the value survived as a number), and — when the load completed — the
    day/night schedule rates the loaded pair resolves, mapped back to the
    five backend field names.
    """
    where = tmp_path / ("browser" if browser else "node")
    where.mkdir(exist_ok=True)
    fixture = where / "pricing.json"
    fixture.write_text(text, encoding="utf-8")
    shutil.copy(LOADER_JS, where / "pricing-loader.js")
    shutil.copy(VENDOR_TABLES_JS, where / "vendor-tables.js")
    shutil.copy(HHMM_JS, where / "hhmm-spelling.js")
    shutil.copy(HHMM_JS.with_name("pricing-rows.js"), where / "pricing-rows.js")
    shutil.copy(ROOT / "src" / "pricing-fetch.js", where / "pricing-fetch.js")
    shutil.copy(ROOT / "src" / "rates.js", where / "rates.js")
    shutil.copy(ROOT / "src" / "parser-usage.js", where / "parser-usage.js")
    shutil.copy(ROOT / "src" / "parser.js", where / "parser.js")
    # The loader's own JSON.parse call is captured and compared against a
    # plain parse: a reviver that rewrote values shows up as untouched=false
    # even when nothing else observes the doc.
    browser_setup = ""
    if browser:
        # A real browser's currentScript.src is always an absolute URL; build
        # one with pathToFileURL so the base `new URL` resolves against is
        # valid on Windows too (a raw 'file://C:\...' path string is not).
        browser_setup = (
            "global.document = {\n"
            "  currentScript: { dataset: { pricing: 'pricing.json' },\n"
            "                   src: require('url').pathToFileURL("
            f"{json.dumps(str(where / 'pricing-loader.js'))}).href }},\n"
            "};\n"
            "global.fetch = async (url) => ({ status: 200, url: String(url),\n"
            "                                 text: async () => text });"
        )
    script = f"""
      global.window = {{}};
      const fs = require('fs');
      const text = fs.readFileSync({json.dumps(str(fixture))}, 'utf8');
      {browser_setup}
      let captured = null;
      let error = null;
      const realParse = JSON.parse;
      JSON.parse = function (t, reviver) {{
        const got = realParse(t, reviver);
        if (captured === null) captured = {{doc: got, text: t}};
        return got;
      }};
      (async () => {{
      try {{
        if ({json.dumps(browser)}) require({json.dumps(str(where / "pricing-fetch.js"))});
        require({json.dumps(str(where / "pricing-loader.js"))});
        await window.pricingReady;
      }} catch (e) {{ error = String(e.message); }}
      if (error === null) {{
        try {{ require({json.dumps(str(where / "rates.js"))}); }}
        catch (e) {{ error = String(e.message); }}
        try {{ require({json.dumps(str(where / "parser.js"))}); }}
        catch (e) {{ error = String(e.message); }}
      }}
      JSON.parse = realParse;
      let untouched = null;
      if (captured !== null) {{
        untouched = JSON.stringify(captured.doc)
                    === JSON.stringify(realParse(captured.text));
      }}
      let rates = null;
      if (window.rateForModel) {{
        const K = {{fresh: 'fresh', c5: 'create_5m', c1h: 'create_1h',
                   read: 'read', out: 'output'}};
        const map = (r) => {{
          const mapped = Object.fromEntries(
            Object.entries(K).map(([a, b]) => [b, r[a]]));
          if (r.search) mapped.web_search = r.search;
          return mapped;
        }};
      rates = {{
        day: map(window.rateForModel(
            {json.dumps(MODEL_ID)}, '2026-09-21T10:00:00Z', {json.dumps(HOST)})),
        night: map(window.rateForModel(
            {json.dumps(MODEL_ID)}, '2026-09-21T20:00:00Z', {json.dumps(HOST)})),
      }};
      }}
      const vendorSearch = window.rateForModel
        ? (window.rateForModel({json.dumps(ROW_KEY.split('/', 1)[1])},
                               null, null).search ?? 0)
        : null;
      console.log(JSON.stringify({{error, untouched, rates, vendorSearch}}));
      }})();
    """
    proc = run_node(["node", "-e", script], capture_output=True,
                    text=True, timeout=60, check=False)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
@pytest.mark.parametrize("keyword,spelling", [
    pytest.param("start1", "14e2", id="exponent-start"),
    pytest.param("end1", "30.0", id="fractional-end"),
])
def test_an_exponent_spelled_schedule_start_throws_naming_pricing_json(
        tmp_path, keyword, spelling):
    out = _run(tmp_path, _render(_doc(**{keyword: SENTINEL}), spelling=spelling))
    assert out["error"], "the loader must refuse a non-integer spelling"
    assert "pricing.json" in out["error"]
    assert spelling in out["error"], out["error"]
    assert "offset" in out["error"], out["error"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_plain_integer_schedule_times_load_and_price_the_windows(tmp_path):
    out = _run(tmp_path, _render(_doc()))
    assert out["error"] is None, out["error"]
    assert out["rates"] == {"day": DAY, "night": NIGHT}


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_provider_and_vendor_search_rates_load_in_python_and_both_js_paths(
        tmp_path):
    doc = _doc()
    doc["providers"][ROW_KEY][HOST][0]["web_search"] = 0.0137
    doc["openrouter"]["models"][ROW_KEY]["vendor_host"] = HOST
    tables = load_tables(doc)
    assert tables["PROVIDER_RATES"][(ROW_KEY, HOST)]["web_search"] == 0.0137
    assert tables["VENDOR_BARE"][ROW_KEY.split("/", 1)[1]] == ROW_KEY

    for browser in (False, True):
        out = _run(tmp_path, _render(doc), browser=browser)
        assert out["error"] is None, out["error"]
        assert out["rates"]["day"]["web_search"] == 0.0137
        assert out["vendorSearch"] == 0.0137


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_a_fractional_start_outside_a_schedule_loads_as_a_number(tmp_path):
    out = _run(tmp_path, _render(
        _doc(openrouter_start=SENTINEL), spelling="30.0"))
    assert out["error"] is None, out["error"]
    assert out["untouched"] is True, "the value must survive as a number"
    assert out["rates"]["day"] == DAY


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_the_browser_load_path_checks_the_spelling_and_prices_a_valid_file(
        tmp_path):
    bad = _run(tmp_path, _render(_doc(end1=SENTINEL), spelling="30.0"),
               browser=True)
    assert bad["error"], "the fetch path must refuse a fractional spelling too"
    assert "pricing.json" in bad["error"]
    assert "30.0" in bad["error"], bad["error"]
    assert "offset" in bad["error"], bad["error"]
    good = _run(tmp_path, _render(_doc()), browser=True)
    assert good["error"] is None, good["error"]
    assert good["rates"] == {"day": DAY, "night": NIGHT}


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_a_start_inside_a_window_rates_object_is_not_an_offense(tmp_path):
    rates = {**DAY, "start": SENTINEL}
    out = _run(tmp_path, _render(_doc(rates1=rates), spelling="30.0"))
    # The extra rates key is refused on SHAPE, never on spelling: the error
    # is the five-fields error, with no offset named.
    assert out["error"], out
    assert "rates" in out["error"]
    assert "offset" not in out["error"], out["error"]
    # And the value itself survived as the number 30: what the loader
    # parsed equals a plain parse of the same text.
    assert out["untouched"] is True, "the value must survive as a number"


def _grouped_doc(groups):
    doc = _doc()
    doc["long_context_meters"] = groups
    return doc


def _loaded_long_context(tmp_path, doc):
    out = _run(tmp_path, _render(doc))
    assert out["error"] is None, out
    script = (
        "global.window = {};\n"
        f"require({str(tmp_path / 'node' / 'pricing-loader.js')!r});\n"
        "console.log(JSON.stringify({models: window.longContextModels, "
        "meters: window.longContextMeters}));\n")
    proc = run_node(["node", "-e", script], capture_output=True,
                    text=True, timeout=60, check=False)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_the_browser_load_folds_grouped_meters_to_ascending_bands(tmp_path):
    doc = _grouped_doc([
        {"threshold": 200_000, "models": ["claude-opus-4-8"]},
        {"threshold": 100_000, "models": [
            {"claude-opus-4-7": {"input_mult": 5.0, "output_mult": 5.0}},
            {"claude-opus-4-8": {"output_mult": 3.0, "read_mult": 4.0}}]},
    ])
    got = _loaded_long_context(tmp_path, doc)
    assert got == {
        "models": ["claude-opus-4-8", "claude-opus-4-7"],
        "meters": {
            "claude-opus-4-8": [{"threshold": 100_000, "output_mult": 3.0, "read_mult": 4.0},
                                {"threshold": 200_000}],
            "claude-opus-4-7": [{
                "threshold": 100_000,
                "input_mult": 5.0,
                "output_mult": 5.0,
            }],
        },
    }


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
@pytest.mark.parametrize(("key", "tracked_entry", "accepted"), [
    pytest.param(ROW_KEY, None, True, id="tracked-without-vendor-host"),
    pytest.param("anthropic/other-9",
                 {"id": "anthropic/other.9", "vendor_host": HOST}, True,
                 id="prefixed-tracked-key-with-vendor-host"),
    pytest.param("ghost/other-9", None, False, id="unknown-key-refused"),
])
def test_backend_and_browser_agree_on_grouped_meter_keys(
        tmp_path, key, tracked_entry, accepted):
    doc = _grouped_doc([{"threshold": 100_000, "models": [key]}])
    if tracked_entry is not None:
        doc["openrouter"]["models"][key] = tracked_entry
    rendered = _render(doc)

    backend_error = None
    try:
        load_tables(json.loads(rendered))
    except ValueError as exc:
        backend_error = str(exc)
    browser_error = _run(tmp_path, rendered)["error"]

    assert (backend_error is None) == (browser_error is None)
    assert (backend_error is None) is accepted


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_backend_and_browser_refuse_array_shaped_tracked_models(tmp_path):
    doc = _grouped_doc([{"threshold": 100_000, "models": ["0"]}])
    doc["openrouter"]["models"] = [{"id": "acme/other.9"}]
    rendered = _render(doc)

    backend_error = None
    try:
        load_tables(json.loads(rendered))
    except ValueError as exc:
        backend_error = str(exc)
    browser_error = _run(tmp_path, rendered)["error"]

    assert (backend_error is None) == (browser_error is None)
    assert backend_error and "openrouter.models" in backend_error
    assert browser_error and "openrouter.models" in browser_error


def _refused_documents():
    negative = _doc()
    negative["providers"][ROW_KEY][HOST][0]["web_search"] = -0.1
    empty_key = _doc()
    empty_key["models"][""] = [dict(DEFAULT_ROW)]
    removed = _grouped_doc([])
    removed["long_context_models"] = []
    nonfinite = _render(_grouped_doc([{"threshold": 200_000, "models": [
        {"claude-opus-4-8": {"input_mult": 5.0}}]}])).replace(
            '"input_mult": 5.0', '"input_mult": 1e309')
    nonfinite_read = nonfinite.replace('"input_mult": 1e309', '"read_mult": 1e309')
    cases = [
        pytest.param(_render(negative), ["web_search not a finite non-negative number"], id="negative-search"),
        pytest.param(_render(empty_key), ["pricing.json", 'models key ""'], id="empty-model-key"),
        pytest.param(_render(removed), ["long_context_models"], id="removed-membership"),
        pytest.param(nonfinite, ["long_context_meters"], id="nonfinite-factor"),
        pytest.param(nonfinite_read, ["long_context_meters", "invalid read_mult"], id="nonfinite-read-factor"),
    ]
    groups = [
        ([{'threshold': 200000, 'models': ['claude-opus-4-8']},
          {'threshold': 200000, 'models': ['claude-opus-4-7']}],
         'duplicate threshold'),
        ([{'threshold': 200000, 'models': []}], 'models is empty'),
        ([{'threshold': 200000, 'models': [
            'claude-opus-4-8', {'claude-opus-4-8': {'input_mult': 3.0}}]}],
         'more than once'),
        ([{'threshold': 200000, 'models': [{'claude-opus-4-8': {'input_mult': 0}}]}],
         'invalid input_mult'),
        ([{'threshold': 200000, 'models': [{'claude-opus-4-8': {'output_mult': -1}}]}],
         'invalid output_mult'),
        ([{'threshold': 200000, 'models': [{'claude-opus-4-8': {'input_mult': True}}]}],
         'invalid input_mult'),
        ([{'threshold': 200000, 'models': [{'claude-opus-4-8': {'input_mult': '5'}}]}],
         'invalid input_mult'),
        ([{'threshold': 200000, 'models': [{'claude-opus-4-8': {'create_5m_mult': 0}}]}], 'invalid create_5m_mult'),
        ([{'threshold': 200000, 'models': [{'claude-opus-4-8': {'create_1h_mult': -1}}]}], 'invalid create_1h_mult'),
        ([{'threshold': 200000, 'models': [42]}], 'each model is a key or a one-key'),
        ([{'threshold': 200000, 'models': [[]]}], 'each model is a key or a one-key'),
        ([{'threshold': 200000, 'models': [{}]}], 'each model is a key or a one-key'),
        ([{'threshold': 200000, 'models': [{'claude-opus-4-8': {}, 'claude-opus-4-7': {}}]}],
         'each model is a key or a one-key'),
        ([{'threshold': 200000, 'models': [{'claude-opus-4-8': 5.0}]}],
         'multipliers are not an object'),
        ([{'threshold': 200000, 'models': [{'claude-opus-4-8': []}]}], 'multipliers are not an object'),
        ([{'threshold': 200000, 'models': [{'claude-opus-4-8': {'cache_write_mult': 2.0}}]}], 'unknown field cache_write_mult'),
        ([{'threshold': 200000, 'models': ['claude-opus-4-8'], 'extra': True}], 'unknown field'),
        ([{'models': ['claude-opus-4-8']}], 'positive integer threshold'),
        ({'claude-opus-4-8': {'threshold': 200000}}, 'list of groups'),
    ]
    ids = ["duplicate-threshold", "empty-models", "duplicate-model", "zero-input-factor",
           "negative-output-factor", "boolean-factor", "string-factor", "zero-5m-write-factor",
           "negative-1h-write-factor", "numeric-model",
           "array-model", "empty-object-model", "multi-key-model", "numeric-factors",
           "array-factors", "unknown-factor", "unknown-group-field", "missing-threshold",
           "object-instead-of-groups"]
    for (group, reason), case_id in zip(groups, ids, strict=True):
        cases.append(pytest.param(_render(_grouped_doc(group)), [reason], id=case_id))
    return cases


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
@pytest.mark.parametrize("text, needles", _refused_documents())
def test_browser_loader_refuses_invalid_documents(tmp_path, text, needles):
    out = _run(tmp_path, text)
    assert out["error"], out
    for needle in needles:
        assert needle in out["error"], out


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_the_loader_tables_match_the_file():
    """The grouped file folds to the loader's membership and meter map."""
    raw = json.loads((ROOT / "src" / "pricing.json").read_text(encoding="utf-8"))
    script = (
        "global.window = {};\n"
        f"require({str(LOADER_JS)!r});\n"
        "console.log(JSON.stringify({ models: window.longContextModels,\n"
        "    meters: window.longContextMeters }));\n")
    proc = run_node(["node", "-e", script], capture_output=True,
                    text=True, timeout=60, check=False)
    assert proc.returncode == 0, proc.stderr
    got = json.loads(proc.stdout)
    expected = {}
    for group in raw["long_context_meters"]:
        for model in group["models"]:
            if isinstance(model, str):
                key, factors = model, {}
            else:
                key, factors = next(iter(model.items()))
            expected.setdefault(key, []).append({"threshold": group["threshold"], **factors})
    for bands in expected.values():
        bands.sort(key=lambda band: band["threshold"])
    assert "long_context_models" not in raw
    assert got["models"] == list(expected)
    assert got["meters"] == expected


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_the_browser_installs_the_tables_across_short_tasks(tmp_path):
    """The parse, the models and each run of provider rows holding about
    1000 history entries take their own task; the fetch callback itself
    parses nothing."""
    doc = _doc()
    history = [{"from": None, **DAY}] + [
        {**DAY, "from": f"2026-01-{1 + k // 24:02d}T{k % 24:02d}:00:00Z",
         "fresh": DAY["fresh"] + k / 1000} for k in range(1, 50)]
    doc["providers"][ROW_KEY].update({f"Host{i:02d}": history for i in range(40)})
    fixture = tmp_path / "pricing.json"
    fixture.write_text(_render(doc), encoding="utf-8")
    for name in ("pricing-loader.js", "vendor-tables.js", "hhmm-spelling.js",
                 "pricing-rows.js", "pricing-fetch.js"):
        shutil.copy(ROOT / "src" / name, tmp_path / name)
    script = f"""
      global.window = {{}};
      const text = require('fs').readFileSync({json.dumps(str(fixture))}, 'utf8');
      global.document = {{currentScript: {{dataset: {{}},
        src: require('url').pathToFileURL({json.dumps(str(tmp_path / 'pricing-loader.js'))}).href}}}};
      global.fetch = async (url) => ({{status: 200, url: String(url), text: async () => text}});
      const tasks = [];
      global.MessageChannel = class {{
        constructor() {{
          this.port1 = {{close() {{}}}};
          this.port2 = {{postMessage: () => tasks.push(() => this.port1.onmessage({{}}))}};
        }}
      }};
      let parsed = false;
      const realParse = JSON.parse;
      JSON.parse = (t, reviver) => {{ parsed ||= t === text; return realParse(t, reviver); }};
      const state = () => ({{parsed, models: 'modelRates' in window,
        rows: Object.values(window.providerRates || {{}})
          .reduce((n, hosts) => n + Object.keys(hosts).length, 0),
        meters: 'longContextMeters' in window}});
      (async () => {{
        require({json.dumps(str(tmp_path / 'pricing-fetch.js'))});
        require({json.dumps(str(tmp_path / 'pricing-loader.js'))});
        for (let i = 0; i < 10; i++) await Promise.resolve();
        const states = [state()];
        while (tasks.length) {{ tasks.shift()(); states.push(state()); }}
        await window.pricingReady;
        console.log(JSON.stringify(states));
      }})();
    """
    proc = run_node(["node", "-e", script], capture_output=True, text=True,
                    timeout=60, check=False)
    assert proc.returncode == 0, proc.stderr
    states = json.loads(proc.stdout)
    assert not states[0]["parsed"] and not states[0]["models"]
    assert states[-1] == {"parsed": True, "models": True, "rows": 41, "meters": True}
    models_at = next(i for i, s in enumerate(states) if s["models"])
    assert states[models_at]["rows"] == 0 and states[models_at - 1]["parsed"]
    assert sum(1 for s in states if s["parsed"] and not s["models"]) == 2
    steps = [b["rows"] - a["rows"] for a, b in zip(states, states[1:])]
    assert max(steps) <= 21
