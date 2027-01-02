import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from backend import constants, parse
from tests.node_run import BOUNDED_PRICING, run_node

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = ROOT / "fixtures" / "parser"
CODEX_DIR = ROOT / "fixtures" / "codex"
PARSER_LANES_JS = ROOT / "src" / "parser-lanes.js"
LOADER_JS = ROOT / "src" / "pricing-loader.js"
PARSER_JS = ROOT / "src" / "parser.js"
CTX_INPUT_JS = ROOT / "src" / "ctx-input.js"
RATES_JS = ROOT / "src" / "rates.js"
DASHBOARD = ROOT / "src" / "dashboard-charts-extra.jsx"
# A rename must not silently drop a Kimi turn shape.
KIMI_TURN_FIXTURES = tuple(f"kimi_{stem}.jsonl" for stem in (
    "code_background_steer", "code_steer_error", "code_user_steer_turn", "legacy_steer",
    "code_subagent_prompts", "code_generation", "cache_write", "ttl_split", "unsplit_cache"))


@pytest.mark.parametrize(("name", "expected"), [
    ("ctx_reply_before_prompt.jsonl", [(1, 100, 100), (3, 200, 100)]),
    ("ctx_out_of_order_ts.jsonl", [(2, 100, 100), (4, 200, 100)]),
    ("ctx_prompt_inside_merged_request.jsonl", [(2, 200, 200), (5, 300, 100)]),
    ("claude_fork.jsonl", [(6, 300, 300)]),
    ("prompt_is_meta_injected.jsonl", [(9, 2010, 2010)]),
    ("prompt_is_meta_scheduled_wake.jsonl", [(5, 1510, 1510)]),
    ("prompt_is_meta_typed_command.jsonl", [(3, 1010, 1010)]),
])
def test_backend_context_turns_use_file_order(name, expected):
    """Leading, out-of-order, and merged requests retain line-order turns."""
    result = parse.parse_file(name, (FIXTURE_DIR / name).read_bytes())
    assert [(turn["line"], turn["input"], turn["delta"]) for turn in result["ctx_turns"]] == expected
    assert result["turn_count"] == len(expected)


def _browser_context_stats(fixtures: list[Path]) -> dict[str, Any]:
    script = r"""
      const fs = require('fs');
      const path = require('path');
      global.window = {shortModelName: m => m, featureOn: () => false};
      for (const module of __MODULE_PATHS__) require(module);
      const source = fs.readFileSync(__CHART_PATH__, 'utf8');
      const buildSessionTurns = new Function('window', source.slice(source.indexOf('function buildSessionTurns'),
        source.indexOf('// Backend bucket projections')) + '\nreturn buildSessionTurns;')(window);
      const fallback = tx => Object.values(buildSessionTurns(window.txToDashData(tx)?.events || []))
        .flatMap(series => series.flatMap(s => s.seq.slice(1).map(p => [p.t, p.ctx])));
      const rows = __FIXTURE_PATHS__.map((filename) => {
        const text = fs.readFileSync(filename, 'utf8');
        const tx = window.parseTranscript(text);
        return {
          name: path.basename(filename), fallback: fallback(tx),
          turns: window.computeTurnStats(tx).map((turn) => ({
            line: turn.line, ctx: turn.ctx, delta: turn.delta,
          })),
        };
      });
      const claude = (contexts, sid) => window.parseTranscript(contexts.map((n, i) => JSON.stringify({
        type: n === null ? 'user' : 'assistant', sessionId: sid(i), timestamp: `2026-09-01T12:00:0${i}Z`, requestId: 'req' + i,
        message: n === null ? {role: 'user', content: sid(i) === 'a' ? [{type: 'text', text: 'prompt'}] : 'prompt'} : {role: 'assistant', model: 'synthetic',
          content: [{type: 'text', text: 'reply'}], usage: {input_tokens: n, output_tokens: 5}}})).join('\n'));
      console.log(JSON.stringify({maxPlausibleCtx: window.MAX_PLAUSIBLE_CTX, fixtures: rows,
        mixed: buildSessionTurns([0, 1, 2, 3].map(i => ({session_id: 'mixed', model: i === 3 ? 'b' : 'a', turn_index: i, ctx_turn_index: i === 3 ? 0 : null, ctx: 42}))),
        legacy: Object.values(buildSessionTurns([{session_id: 'old', model: 'synthetic', turn_index: 0, input_tokens: 42}]))[0][0].seq,
        claude: fallback(claude([null, 100, 150, 0, null, 200, 0, 250], () => 'synthetic')),
        multi: Object.values(buildSessionTurns(window.txToDashData(claude([null, 100, null, 200, 150, null, 300, null, 400, 0], i => 'aabbaaabbc'[i])).events)).flat().map(s => [s.id, s.seq.slice(1).map(p => [p.t, p.ctx])]),
      }));
    """
    script = script.replace(
        "__MODULE_PATHS__",
        json.dumps([str(PARSER_LANES_JS), str(ROOT / "src" / "parser-kimi.js"),
                    str(ROOT / "src" / "parser-codex.js"), str(LOADER_JS), str(RATES_JS),
                    str(PARSER_JS), str(CTX_INPUT_JS), str(ROOT / "src" / "dashboard-shape.js")]),
    ).replace("__CHART_PATH__", json.dumps(str(DASHBOARD))).replace(
        "__FIXTURE_PATHS__",
        json.dumps([str(path) for path in fixtures]),
    )
    proc = run_node(["node", "-"], input=BOUNDED_PRICING + script, capture_output=True,
                    text=True, encoding="utf-8", timeout=60, check=False)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def _parity_fixtures() -> list[tuple[Path, list[dict]]]:
    # The fork prefix names no model, so the backend refuses it.
    paths = [*sorted(FIXTURE_DIR.glob("*.jsonl")),
             *(p for p in sorted(CODEX_DIR.glob("*.jsonl")) if p.name != "rollout_fork_prefix.jsonl")]
    return [(path, parse.parse_file(path.name, path.read_bytes())["ctx_turns"]) for path in paths]


def test_browser_context_turns_match_backend_for_fixtures():
    """Inspector rows match every fixture trace, empty ones included."""
    if shutil.which("node") is None:
        pytest.skip("node not available")

    fixtures = _parity_fixtures()
    names = {path.name for path, _ in fixtures}
    assert {"ctx_reply_before_prompt.jsonl", "ctx_out_of_order_ts.jsonl", "ctx_prompt_inside_merged_request.jsonl", "rollout_prompts.jsonl", *KIMI_TURN_FIXTURES} <= names

    result = _browser_context_stats([path for path, _ in fixtures])
    browser_by_name = {fixture["name"]: fixture["turns"] for fixture in result["fixtures"]}
    fallback = {f["name"]: f["fallback"] for f in result["fixtures"]}
    assert fallback["rollout_model_switch.jsonl"] == [[1, 90000], [2, 92000], [3, 99000], [4, 100000]]
    assert result["claude"] == [[1, 250]] and fallback["request_fee.jsonl"] == [[1, 500]]
    assert result["multi"] == [["a", [[1, 150], [2, 300]]], ["b", [[1, 200], [2, 400]]]]  # c has no context
    assert result["mixed"] == {"a": [{"id": "mixed", "seq": result["legacy"]}]} and result["legacy"] == [{"t": 0, "ctx": 0}, {"t": 1, "ctx": 42}]
    disagreements = []
    for path, backend_turns in fixtures:
        expected = [(turn["line"], turn["input"]) for turn in backend_turns]
        actual = browser_by_name.get(path.name)
        if actual is None:
            disagreements.append(f"{path.name}: browser fixture result missing")
            continue
        actual_contexts = [(turn["line"], turn["ctx"]) for turn in actual]
        if actual_contexts != expected:
            disagreements.append(
                f"{path.name}: browser {actual_contexts!r}, backend {expected!r}"
            )
            continue
        backend_deltas = [turn["delta"] for turn in backend_turns]
        browser_deltas = [turn["delta"] for turn in actual]
        if browser_deltas and browser_deltas[0] is not None:
            disagreements.append(
                f"{path.name}: browser first-row delta {browser_deltas[0]!r}, "
                "expected null"
            )
        if browser_deltas[1:] != backend_deltas[1:]:
            disagreements.append(
                f"{path.name}: browser deltas {browser_deltas[1:]!r}, "
                f"backend deltas {backend_deltas[1:]!r} after first row"
            )
        context_deltas = [
            actual[index]["ctx"] - actual[index - 1]["ctx"]
            for index in range(1, len(actual))
        ]
        if context_deltas != backend_deltas[1:]:
            disagreements.append(
                f"{path.name}: browser ctx differences {context_deltas!r}, "
                f"backend deltas {backend_deltas[1:]!r} after first row"
            )
    assert not disagreements, "\n".join(disagreements)


def test_browser_context_plausibility_bound_matches_backend():
    if shutil.which("node") is None:
        pytest.skip("node not available")
    result = _browser_context_stats([])
    assert result.get("maxPlausibleCtx") == constants.MAX_PLAUSIBLE_CTX


@pytest.mark.parametrize("name,records,turns", [("ctx_implausible_context.jsonl", 1, []), (
    "kimi_code_implausible_context.jsonl", 3, [(1, 3, 1000, 1000), (2, 7, 3000, 2000)])])
def test_browser_drops_context_above_backend_plausibility_bound(name, records, turns):
    path = FIXTURE_DIR / name
    backend_result = parse.parse_file(path.name, path.read_bytes())
    assert len(backend_result["records"]) == records
    assert [(t["idx"], t["line"], t["input"], t["delta"]) for t in backend_result["ctx_turns"]] == turns

    if shutil.which("node") is None:
        pytest.skip("node not available")
    browser_result = _browser_context_stats([path])
    assert [(t["line"], t["ctx"]) for t in browser_result["fixtures"][0]["turns"]] == [turn[1:3] for turn in turns]
