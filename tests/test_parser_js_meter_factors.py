"""A per-model meter's bands price alike in the backend and every browser site."""
from __future__ import annotations

import json
import shutil

import pytest

from backend import parse, pricing
from backend.ingest_rate_state import record_updates
from tests.pricing_data_loader_helpers import _node_load
from tests.refresh_fixture_builders import seed_doc
from tests.test_long_context_meters import _claude_line, _stale_row
from tests.test_parser_js_lanes import (
    APP_JSX, CODEX_JS, CTX_INPUT_JS, LANES_JS, PARSER_JS, RATES_JS,
    TOKEN_BREAKDOWN_JS, _long_context_blob,
)
from tests.node_run import run_node
from tests.test_breakdown_exact_rate import _node

# Synthetic rates and bands (SV-TEST-DATA); the second band's components
# each differ from its input factor.
MODEL_KEY = "gpt-5-6-sol"
RATES = {"fresh": 7.0, "create_5m": 8.75, "create_1h": 14.0, "read": 0.7, "output": 35.0}
BAND_FACTORS = ({"input_mult": 6.0, "output_mult": 3.0},
                {"output_mult": 4.0, "create_5m_mult": 2.5, "create_1h_mult": 4.5, "read_mult": 5.5}, {"input_mult": 8.0})
IN, OUT = pricing.LONG_CONTEXT_INPUT_MULT, pricing.LONG_CONTEXT_OUTPUT_MULT


def _of_two_calls(blob: bytes) -> bytes:
    """The request with a second, smaller call: only their sum exceeds 300k."""
    prompt, reply = blob.splitlines()
    obj = json.loads(reply)
    usage = obj["message"]["usage"]
    usage["iterations"] = [dict(usage), {"input_tokens": 1_000, "output_tokens": 100, "cache_read_input_tokens": 149_000}]
    return b"\n".join([prompt, json.dumps(obj).encode(), b""])


CLAUDE_BLOB = _claude_line("gpt-5.6-sol", 5_000, 4_000, 15_000, 280_000, 6_000)
# Each 300k record as (path, blob, (fresh, 5m write, 1h and unsplit write, read, output)).
RECORDS = {"codex": ("codex/per_model_meter.jsonl", _long_context_blob(None, 5_000), (5_000, 0, 5_000, 290_000, 2_000)),
           "claude": ("k/sess-1/sess-1.jsonl", CLAUDE_BLOB, (5_000, 4_000, 11_000, 280_000, 500)),
           "claude-calls": ("k/sess-1/sess-1.jsonl", _of_two_calls(CLAUDE_BLOB), (6_000, 4_000, 11_000, 429_000, 600))}


def _install_bands(monkeypatch, thresholds) -> dict:
    doc = seed_doc(models={MODEL_KEY: [{"from": None, **RATES}]})
    doc["long_context_meters"] = [{"threshold": threshold, "models": [{MODEL_KEY: band}]} for threshold, band in zip(thresholds, BAND_FACTORS)]
    for table in pricing.load_tables(doc).items():
        monkeypatch.setattr(pricing, *table)
    return doc


@pytest.mark.parametrize("record", sorted(RECORDS))
@pytest.mark.parametrize("lowest", [299_999, 300_000])
def test_a_reprice_meters_a_record_like_the_parser(monkeypatch, lowest, record):
    _install_bands(monkeypatch, (lowest, 400_000, 500_000))
    parsed = parse.parse_file(*RECORDS[record][:2])["records"][0]
    stored = _stale_row(MODEL_KEY, 0, None)
    repriced = record_updates(stored._replace(**{
        k: parsed[k] for k in stored._fields if k.endswith("_tokens") or k == "ctx_input"}))
    assert repriced["long_context"] is (lowest < 300_000)
    assert (repriced["long_context"], repriced["cost_usd"]) == (parsed["long_context"], parsed["cost_usd"])


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
@pytest.mark.parametrize("record", sorted(RECORDS))
@pytest.mark.parametrize("thresholds,factors", [
    ((300_000, 400_000, 500_000), None),
    ((299_999, 300_000, 400_000), (6.0, 6.0, 6.0, 6.0, 3.0)),
    ((200_000, 299_999, 300_000), (IN, 2.5, 4.5, 5.5, 4.0)),
    ((100_000, 200_000, 299_999), (8.0, 8.0, 8.0, 8.0, OUT)),
], ids=["at-lowest", "at-second", "at-third", "above-all"])
def test_meter_bands_match_backend_and_every_browser_site(monkeypatch, tmp_path, thresholds, factors, record):
    doc = _install_bands(monkeypatch, thresholds)
    assert _node_load(tmp_path, doc) is None
    path, blob, tokens = RECORDS[record]
    backend = parse.parse_file(path, blob)["records"][0]
    assert (backend["long_context"], backend["cost_usd"]) == (factors is not None, pytest.approx(sum(
        count * rate * factor for count, rate, factor in zip(tokens, RATES.values(), factors or (1.0,) * 5)) / 1e6, abs=1e-6))

    script = f"""
      global.window = {{shortModelName: m => m, dashboardCol: {{inputTokens: '#1',
        outputTokens: '#2', cacheCreateTokens: '#3', cacheReadTokens: '#4'}}}};
      require({str(LANES_JS)!r});
      require({str(CODEX_JS)!r});
      require({str(tmp_path / "pricing-loader.js")!r});
      require({str(RATES_JS)!r});
      require({str(PARSER_JS)!r});
      require({str(TOKEN_BREAKDOWN_JS)!r});
      require({str(CTX_INPUT_JS)!r});
      const text = {json.dumps(blob.decode())};
      const tx = window.parseTranscript(text);
      const {{ events, meta }} = tx;
      const record = meta.find(m => m.type === 'assistant_usage');
      const source = require('fs').readFileSync({str(APP_JSX)!r}, 'utf8');
      const start = source.indexOf('function txToDashData');
      const end = source.indexOf('\\nfunction backendAggregateRange', start);
      require('./src/feature-flags.js');
      eval(source.slice(start, end));
      const dashboard = txToDashData(tx);
      console.log(JSON.stringify({{
        factors: record.long_context
          ? window.longContextFactorsFor(record.model, 300000) : null,
        session: window.computeSessionStats(events, meta).cost,
        inspector: window.computeTokenBreakdown(dashboard.events).costTotal,
        appInspector: dashboard.events.reduce((sum, event) => sum + event.cost_usd, 0),
      }}));
    """
    proc = run_node(["node", "-e", script], capture_output=True, text=True, timeout=60, check=False)
    assert proc.returncode == 0, proc.stderr
    got = json.loads(proc.stdout)
    assert got["factors"] == (list(factors) if factors else None)
    for site in ("session", "inspector", "appInspector"):
        assert got[site] == pytest.approx(backend["cost_usd"], abs=1e-9), site


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_hourly_rows_price_at_their_stored_factors():
    """An hourly row sums records, so it prices at its stored factors (no
    pair: the global defaults), never at a band its summed prompt would pick;
    a cache write or read without its own stored factor takes the input one."""
    rows = [(250_000, 2.5, 1.0, (None,) * 3), (900_000, 5.0, 2.0, (6.0, 7.0, 8.0)),
            (300_000, None, None, (None,) * 3), (400_000, 3.0, 1.5, (None, 4.0, None))]
    hourly = [{"hour": "2026-06-14T12:00:00+00:00", "model": "gpt-5-6-sol", "long_context": True,
               "input_tokens": fresh, "output_tokens": 1_000, "long_context_input_mult": in_mult,
               "cache_5m_tokens": 3_000, "cache_1h_tokens": 4_000, "cache_unsplit_tokens": 5_000, "cache_read_tokens": 6_000,
               "long_context_output_mult": out_mult, **{f"long_context_{name}_mult": factor for name, factor in zip(
                   ("create_5m", "create_1h", "read"), components) if factor is not None}}
              for fresh, in_mult, out_mult, components in rows]
    got = _node(f"""
      window.modelRates['gpt-5-6-sol'] = {{fresh: 7, c5: 8.75, c1h: 14, read: 0.7, out: 35}}; delete window.datedRates['gpt-5-6-sol'];
      window.longContextMeters = {{'gpt-5-6-sol': [{{threshold: 100000, input_mult: 9}}]}};
      const shaped = backendDashToShape({json.dumps({"bucket_s": 3600, "hourly": hourly})});
      console.log(JSON.stringify(window.computeTokenBreakdown(shaped.events).costTotal));
    """)
    assert got == pytest.approx(sum(
        fresh * 7.0 * (in_mult or IN) + 3_000 * 8.75 * (c5 or in_mult or IN) + (4_000 + 5_000) * 14.0 * (c1h or in_mult or IN)
        + 6_000 * 0.7 * (read or in_mult or IN) + 1_000 * 35.0 * (out_mult or OUT)
        for fresh, in_mult, out_mult, (c5, c1h, read) in rows) / 1e6)
