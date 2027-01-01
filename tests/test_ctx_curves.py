"""The Context Growth curves of the backend: those the page drew from every turn, at the turns a chart can show."""
from __future__ import annotations

import json

import pytest

from backend import api_ctx_growth
from tests.node_run import run_node
from tests.test_context_impact_panel import ROOT
from tests.test_context_panels_selection import _app, needs_node

_LENGTHS = (1, 2, 2, 3, 40, 41, 300, 399, 400, 401, 1500, 3001)
_TRACES = [[(i * 7919 + n * 104729) % 200_000 for i in range(n)] for n in _LENGTHS]


def _curves(traces: list[list[int]], sessions: bool = False) -> dict:
    return api_ctx_growth.project_traces([(None, None, None, "Opus-X[1m]-20260101", trace) for trace in traces], sessions)


@needs_node
@pytest.mark.parametrize("longest", _LENGTHS)
def test_the_curves_are_the_page_s_own_at_every_drawn_turn(longest):
    traces = [trace for trace in _TRACES if len(trace) <= longest]
    script = """global.window = {}; require('./src/per-turn-stats.js');
      console.log(JSON.stringify(window.perTurnStats(JSON.parse(require('fs').readFileSync(0)).map(t => ({ seq: [0, ...t].map((ctx, t) => ({ t, ctx })) })))));"""
    proc = run_node(["node", "-e", script], input=json.dumps(traces), cwd=ROOT, capture_output=True, text=True, timeout=30, check=True)
    whole = json.loads(proc.stdout)
    [curve] = _curves(traces)["models"]
    turns = curve["turns"]
    assert turns == whole["turns"] if longest <= 400 else len(turns) <= 402 and (turns[0], turns[-1]) == (0, longest)
    for own, page in (("median", "median"), ("p25", "p25"), ("p75", "p75"), ("p90", "p90"), ("active", "count")):
        assert curve[own] == [whole[page][turn] for turn in turns], own
    assert (curve["count"], curve["peak"]) == (len(traces), max(map(max, traces)))


def test_the_answer_does_not_grow_with_the_conversations():
    """Ten times as many, and a size that only its digits change. Several names of one model are one curve."""
    few, many = (len(json.dumps(_curves(_TRACES * n))) for n in (1, 10))
    assert many < few * 1.1
    rows = [(None, None, None, name, [5, 6]) for name in ("m-1-20260101", "M-1", "m-1[1m]", "<synthetic>", "")]
    assert [(c["model"], c["count"]) for c in api_ctx_growth.project_traces(rows, False)["models"]] == [("m-1", 3), ("unknown", 1)]


@needs_node
def test_the_conversations_are_asked_for_when_they_are_drawn():
    """At the turns of their model's curve, of which a shorter one has fewer."""
    answer = json.dumps(_curves([[10, 20, 30], [5, 6]], sessions=True))
    lines, drawn, asked = _app(f"""const urls = [], answer = PAYLOAD; PAYLOAD = url => (url.includes('/traces') && urls.push(url), answer(url));
      ANS.dash = dash('hm-1'); ANS.traces = {answer}; await boot();
      const lines = () => all(TREE).filter(n => n.type === 'polyline' && n.props.strokeWidth === '0.7').map(n => n.props.points.split(' ').length);
      const before = lines(); all(TREE).find(n => n.type === 'button' && text(n).startsWith('sessions')).props.onClick(); await settle();
      return [before, lines(), urls];""")
    assert (lines, drawn) == ([], [4, 3])
    assert asked == ["/api/context-growth/traces?range=all", "/api/context-growth/traces?range=all&sessions=1"]
