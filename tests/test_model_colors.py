"""modelColors answers for every model: a hand-picked colour, or one derived from its name."""
import itertools
import json
import math
import re
import shutil
from pathlib import Path

import pytest
from tests.node_run import run_node

CHARTS_JSX = Path(__file__).resolve().parent.parent / "src" / "dashboard-charts.jsx"


def _node_probe(keys, table="modelColors"):
    script = f"""
      global.window = {{}};
      require({str(CHARTS_JSX.parent / "model-colors.js")!r});
      const c = window.{table};
      const out = {{ __symbol: c[Symbol.iterator] === undefined, __hardcoded: Object.keys(c) }};
      for (const k of {json.dumps(keys)}) out[k] = c[k];
      console.log(JSON.stringify(out));
    """
    res = run_node(["node", "-e", script], capture_output=True, text=True, check=True)
    return json.loads(res.stdout)


OKLCH = re.compile(r"^oklch\(0\.\d+ 0\.\d+ \d+(\.\d+)?\)$")


def _seen_without_green(colour: str) -> list[float]:
    """CIELAB of a colour as deuteranopia shows it (Machado 2009, severity 1)."""
    if colour.startswith("#"):
        part = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        rgb = [c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4 for c in part]
    else:
        light, chroma, hue = map(float, re.findall(r"[\d.]+", colour))
        a, b = chroma * math.cos(math.radians(hue)), chroma * math.sin(math.radians(hue))
        cone = [(light + x * a + y * b) ** 3 for x, y in ((.39634, .2158), (-.10556, -.06385), (-.08948, -1.29149))]
        rgb = [_dot(row, cone) for row in ((4.07674, -3.30771, .23097), (-1.26844, 2.60976, -.34132), (-.0042, -.70342, 1.70761))]
    rgb = [min(1, max(0, c)) for c in rgb]
    seen = [_dot(row, rgb) for row in ((.36732, .86065, -.22797), (.28009, .6725, .04741), (-.01182, .04294, .96888))]
    x, y, z = (max(0, _dot(row, seen)) ** (1 / 3) for row in ((.4339, .3763, .1899), (.2126, .7152, .0722), (.0177, .1095, .8728)))
    return [116 * y - 16, 500 * (x - y), 200 * (y - z)]


def _dot(row, column):
    return sum(a * b for a, b in zip(row, column))


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_red_green_blind_readers_can_tell_the_lines_apart():
    models = _node_probe(["claude-opus-5", "claude-haiku-4-5"])
    series = dict(re.findall(r"^  (\w+Tokens): +(?:cssVar\('--accent', )?'([^']+)'", CHARTS_JSX.read_text(encoding="utf-8"), re.M))
    drawn = re.findall(r"color: window\.dashboardCol\.(\w+), label", (CHARTS_JSX.parent / "burn-rate-panel.jsx").read_text(encoding="utf-8"))
    assert len(drawn) == 4
    for group in ([models["claude-opus-5"], models["claude-haiku-4-5"]], [series[name] for name in drawn]):
        for one, other in itertools.combinations(group, 2):
            assert math.dist(_seen_without_green(one), _seen_without_green(other)) > 19, (one, other)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_unknown_models_get_a_derived_colour_not_grey():
    out = _node_probe(["bonsai-2-27b", "gpt-5-6-sol", "glm-5-3-flash", "unknown"])
    for k in ("bonsai-2-27b", "gpt-5-6-sol", "glm-5-3-flash", "unknown"):
        assert OKLCH.match(out[k]), (k, out[k])
    assert len({out[k] for k in ("bonsai-2-27b", "gpt-5-6-sol", "glm-5-3-flash")}) == 3


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_models_in_use_and_models_to_come_can_be_told_apart():
    """The next release has no entry yet: its colour keeps clear of the listed ones and of every other derived one."""
    current = ["claude-opus-5-6", "claude-opus-5-5", "claude-sonnet-5-6", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-fable-5-2"]
    derived = [f"claude-{name}-6-{n}" for name in ("opus", "sonnet", "haiku", "fable") for n in (1, 2)] + ["bonsai-2-27b", "gpt-5-6-sol", "kimi-k2"]
    listed = _node_probe([])["__hardcoded"]
    assert set(current) <= set(listed) and not set(derived) & set(listed)
    seen = {name: _seen_without_green(colour) for name, colour in _node_probe(listed + derived).items() if not name.startswith("__")}
    near = [(one, other) for one, other in itertools.combinations(seen, 2)
            if (one in derived or other in derived or {one, other} <= set(current)) and math.dist(seen[one], seen[other]) < 10]
    assert not near


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_the_table_takes_any_lookup_and_keeps_the_vendor_prefix():
    """A Claude key without its prefix would leave that model on a derived colour."""
    out = _node_probe([])
    assert out["__symbol"] is True
    assert "claude-opus-5" in out["__hardcoded"]
    assert len([k for k in out["__hardcoded"] if k.startswith("claude-")]) >= 10, out["__hardcoded"]
    assert not [k for k in out["__hardcoded"] if k.split("-")[0] in ("opus", "sonnet", "haiku", "fable")]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
@pytest.mark.parametrize(("table", "names"), [
    ("toolColors", ["Bash", "Agent", "Grep", "Read", "WebSearch", "Edit", "Monitor", "TaskStop", "Write", "exec_command", "mcp__a__b", "NotebookEdit"]),
    ("agentColors", ["main session", "Explore", "general-purpose", "Plan", "implementer", "code-reviewer"])])
def test_tools_and_agent_types_can_be_told_apart(table, names):
    seen = {name: _seen_without_green(colour) for name, colour in _node_probe(names, table).items() if not name.startswith("__")}
    assert len(seen) == len(names)
    assert not [pair for pair in itertools.combinations(names, 2) if math.dist(seen[pair[0]], seen[pair[1]]) < 10]
