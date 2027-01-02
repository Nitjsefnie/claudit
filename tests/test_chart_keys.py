"""The slider beside each chart steps through the marks a pointer can rest on and reads their tooltips out."""
from __future__ import annotations

import re
import shutil

import pytest

from tests.test_context_impact_panel import ROOT, _run

_SRC = ROOT / "src"
# A chart of five marks: two share the tooltip "b", and the first is a single outlier. The tooltip lights after React's own delay, and every delay runs in the order it was asked for.
_CHART = """
globalThis.MouseEvent = class { constructor(type, at) { Object.assign(this, { type, ...at }); } };
const due = []; globalThis.setTimeout = globalThis.requestAnimationFrame = f => { due.push(f); };
const sent = []; let tip = null;
const row = s => ({ children: s.split(' ').map(textContent => ({ textContent })), textContent: s });
const mark = (says, top, height, kind = '') => ({ dataset: { hoverTarget: kind }, getBoundingClientRect: () => ({ left: 10, width: 4, top, height }),
  dispatchEvent(e) { sent.push([says, e.type, e.clientX, e.clientY]); if (e.type !== 'mouseover') setTimeout(() => { tip = e.type === 'mousemove' ? says : null; }); } });
const marks = [mark('outlier', 50, 2, 'outlier'), mark('a', 20, 80), mark('b', 20, 40), mark('b', 60, 40), mark('zero', 100, 0)];
const host = { querySelectorAll: q => q === '[data-hover-target]' ? marks : tip ? [{ children: [], textContent: 'day ' + tip }, row('period ' + tip)] : [],
  querySelector: () => ({ getBoundingClientRect: () => ({ left: 0, right: 90, top: 0, bottom: 100 }) }) };
const input = { value: '0', parentElement: host, setAttribute(_, text) { said.push(text); } }, said = [];
const draw = mount(window.ChartKeys), props = () => draw({ title: 'Cost' }).props;
props().ref.current = input; const wait = () => { while (due.length) due.shift()(); }, to = v => { input.value = String(v); props().onInput(); wait(); };
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_the_slider_reads_each_tooltip_once_and_hides_it_when_it_loses_the_focus():
    out = _run({}, """const shut = props().className; props().onFocus(); wait(); const open = props().className;
      to(1); to(2); const at = String(input.value); to(4); to(3); const back = String(input.value); props().onBlur(); wait();
      return { shut, open, at, back, said, tip, max: input.max, zero: sent.find(e => e[0] === 'zero'), last: sent.at(-1)[1], label: props()['aria-label'] };""",
               loaded=[str(_SRC / "chart-keys.jsx")], ready=_CHART)
    assert out["said"] == [f"day {v}, period {v}" for v in ("a", "b", "zero", "outlier", "zero")], out
    assert (out["at"], out["back"], out["max"]) == ("3", "3", 4), out
    assert out["zero"] == ["zero", "mouseover", 12, 99], "a bar of height zero answers just inside the plot"
    assert (out["shut"], out.get("open"), out["tip"], out["last"], out["label"]) == ("sr-only", None, None, "mouseout", "Cost, values")


def test_every_chart_that_answers_a_pointer_has_the_slider():
    for path in _SRC.glob("*.jsx"):
        text = re.sub(r"^ *//.*", "", path.read_text(encoding="utf-8"), flags=re.M)
        if "data-hover-target=" in text:
            assert text.count("<window.ChartKeys title={a11y.title} />") == text.count("aria-label={a11y.label}") > 0, path.name
