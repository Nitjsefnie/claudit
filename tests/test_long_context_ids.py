"""A request bills on its model's long-context meter under every spelling its price is found by."""
from __future__ import annotations

import json
import shutil

import pytest

from backend import pricing
from tests.node_run import BOUNDED_PRICING, run_node
from tests.test_parser_js_lanes import CTX_INPUT_JS
from tests.test_parser_js_mirror import LANES_JS, LOADER_JS, PARSER_JS, RATES_JS
from tests.test_pricing_vendor import BARE, KEY, PREFIXED_BARE, _bare_id_doc, _install

_THRESHOLD = 200_000
# As recorded: OpenRouter's namespace, the dated id Claude Code writes, the 1M suffix.
_SPELLINGS = {KEY: KEY, f"{KEY}-20261001": KEY, f"{KEY}[1m]": KEY, BARE: BARE, PREFIXED_BARE: BARE}


def _metered_doc() -> dict:
    return _bare_id_doc() | {"long_context_meters": [{"threshold": _THRESHOLD, "models": [KEY, BARE]}]}


@pytest.mark.parametrize("model", _SPELLINGS)
def test_every_spelling_that_resolves_to_a_metered_model_is_metered(monkeypatch, model):
    _install(monkeypatch, _metered_doc())
    assert pricing.resolve(model).key == _SPELLINGS[model]
    assert (pricing.meter_flag(model, _THRESHOLD), pricing.meter_flag(model, _THRESHOLD + 1)) == (False, True)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_the_browser_meters_the_same_spellings():
    script = BOUNDED_PRICING + f"""
      global.window = {{}};
      for (const f of {json.dumps([str(p) for p in (LANES_JS, LOADER_JS, CTX_INPUT_JS, RATES_JS, PARSER_JS)])}) require(f);
      window.longContextMeters = {{ {KEY!r}: [{{ threshold: {_THRESHOLD} }}], {BARE!r}: [{{ threshold: {_THRESHOLD} }}] }};
      window.longContextModels = Object.keys(window.longContextMeters);
      window.vendorBare = {{ {KEY!r}: {KEY!r}, {BARE!r}: {BARE!r} }};
      window.vendorPrefixes = ['acme'];
      console.log(JSON.stringify({json.dumps(list(_SPELLINGS))}.map(m =>
        window.longContextFlagFor(m, {{ input_tokens: {_THRESHOLD + 1} }}))));
    """
    done = run_node(["node", "-e", script], capture_output=True, text=True, check=True)
    assert json.loads(done.stdout) == [True] * len(_SPELLINGS)
