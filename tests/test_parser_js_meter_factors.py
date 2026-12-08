"""A per-model meter's bands price alike in the backend and every browser site."""
from __future__ import annotations

import json
import shutil

import pytest

from backend import parse, pricing
from tests.test_parser_js_lanes import (
    APP_JSX, CODEX_JS, CTX_INPUT_JS, LANES_JS, LOADER_JS, PARSER_JS, RATES_JS,
    TOKEN_BREAKDOWN_JS, _long_context_blob,
)
from tests.node_run import run_node
from tests.test_breakdown_exact_rate import _node

# Synthetic rates and bands (SV-TEST-DATA). The blob's 300k prompt is
# 5k fresh, a 5k cache write and 290k read, with 2k output.
RATES = {"fresh": 7.0, "create_5m": 8.75, "create_1h": 14.0,
         "read": 0.7, "output": 35.0}
BAND_FACTORS = ({"input_mult": 6.0, "output_mult": 3.0},
                {"output_mult": 4.0}, {"input_mult": 8.0})


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
@pytest.mark.parametrize("thresholds,factors", [
    ((300_000, 400_000, 500_000), None),
    ((299_999, 300_000, 400_000), (6.0, 3.0)),
    ((200_000, 299_999, 300_000), (pricing.LONG_CONTEXT_INPUT_MULT, 4.0)),
    ((100_000, 200_000, 299_999), (8.0, pricing.LONG_CONTEXT_OUTPUT_MULT)),
], ids=["at-lowest", "at-second", "at-third", "above-all"])
def test_meter_bands_match_backend_and_every_browser_site(  # live document: the backend side prices on the live tables
        monkeypatch, thresholds, factors):
    model_key = "gpt-5-6-sol"
    meter = [{"threshold": threshold, **band}
             for threshold, band in zip(thresholds, BAND_FACTORS)]
    monkeypatch.setattr(pricing, "MODEL_RATES",
                        {**pricing.MODEL_RATES, model_key: RATES})
    monkeypatch.setattr(
        pricing, "DATED_RATES",
        {key: value for key, value in pricing.DATED_RATES.items()
         if key != model_key})
    monkeypatch.setattr(
        pricing, "LONG_CONTEXT_MODELS",
        frozenset({*pricing.LONG_CONTEXT_MODELS, model_key}))
    monkeypatch.setattr(pricing, "LONG_CONTEXT_METERS",
                        {**pricing.LONG_CONTEXT_METERS, model_key: meter})
    backend = parse.parse_file(
        "codex/per_model_meter.jsonl", _long_context_blob(None, 5_000))["records"][0]
    in_mult, out_mult = factors or (1.0, 1.0)
    assert (backend["long_context"], backend["cost_usd"]) == (
        factors is not None, pytest.approx((
            5_000 * (7.0 + 14.0) * in_mult + 290_000 * 0.7 * in_mult
            + 2_000 * 35.0 * out_mult) / 1e6, abs=1e-6))

    script = f"""
      global.window = {{shortModelName: m => m, dashboardCol: {{inputTokens: '#1',
        outputTokens: '#2', cacheCreateTokens: '#3', cacheReadTokens: '#4'}}}};
      require({str(LANES_JS)!r});
      require({str(CODEX_JS)!r});
      require({str(LOADER_JS)!r});
      window.modelRates[{json.dumps(model_key)}] = {{
        fresh: 7.0, c5: 8.75, c1h: 14.0, read: 0.7, out: 35.0 }};
      delete window.datedRates[{json.dumps(model_key)}];
      window.longContextModels = [{json.dumps(model_key)}];
      window.longContextMeters = {{{json.dumps(model_key)}: {json.dumps(meter)}}};
      require({str(RATES_JS)!r});
      require({str(PARSER_JS)!r});
      require({str(TOKEN_BREAKDOWN_JS)!r});
      require({str(CTX_INPUT_JS)!r});
      const text = {json.dumps(_long_context_blob(None, 5_000).decode())};
      const tx = window.parseTranscript(text);
      const {{ events, meta }} = tx;
      const record = meta.find(m => m.type === 'assistant_usage');
      const usage = record.usage;
      const row = {{
        model_id: record.model, model: record.model, provider: null,
        ts: Date.parse(record.ts), input_tokens: usage.input_tokens,
        output_tokens: usage.output_tokens,
        cache_create: usage.cache_creation_input_tokens,
        cache_read: usage.cache_read_input_tokens,
        ephemeral_5m: 0, ephemeral_1h: 0,
        long_context: record.long_context,
      }};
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
        inspector: window.computeTokenBreakdown([row]).costTotal,
        appInspector: dashboard.events.reduce((sum, event) => sum + event.cost_usd, 0),
      }}));
    """
    proc = run_node(["node", "-e", script], capture_output=True,
                    text=True, timeout=60, check=False)
    assert proc.returncode == 0, proc.stderr
    got = json.loads(proc.stdout)
    assert got["factors"] == (list(factors) if factors else None)
    for site in ("session", "inspector", "appInspector"):
        assert got[site] == pytest.approx(backend["cost_usd"], abs=1e-9), site


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_hourly_rows_price_at_their_stored_pair():
    """An hourly row sums records, so it prices at its stored pair (none: the
    global defaults), never at a band its summed prompt would pick."""
    rows = [(250_000, 2.0, 1.0), (900_000, 5.0, 2.0), (300_000, None, None)]
    hourly = [{"hour": "2026-06-14T12:00:00+00:00", "model": "gpt-5-6-sol", "long_context": True,
               "input_tokens": fresh, "output_tokens": 1_000, "long_context_input_mult": in_mult,
               "long_context_output_mult": out_mult} for fresh, in_mult, out_mult in rows]
    got = _node(f"""
      window.modelRates['gpt-5-6-sol'] = {{fresh: 7, c5: 8.75, c1h: 14, read: 0.7, out: 35}}; delete window.datedRates['gpt-5-6-sol'];
      window.longContextMeters = {{'gpt-5-6-sol': [{{threshold: 100000, input_mult: 9}}]}};
      const shaped = backendDashToShape({json.dumps({"bucket_s": 3600, "hourly": hourly})});
      console.log(JSON.stringify(window.computeTokenBreakdown(shaped.events).costTotal));
    """)
    assert got == pytest.approx(sum(
        fresh * 7.0 * (in_mult or pricing.LONG_CONTEXT_INPUT_MULT)
        + 1_000 * 35.0 * (out_mult or pricing.LONG_CONTEXT_OUTPUT_MULT)
        for fresh, in_mult, out_mult in rows) / 1e6)
