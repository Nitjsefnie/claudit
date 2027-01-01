"""modelColors must answer for every model with deterministic distinct colours.
Listed keys keep hand-picked colours; the proxy derives unknown colours from
the key so models stay distinguishable across panels and reloads.
Execute the extracted JSX block through node; rendering is separate."""
import itertools
import json
import math
import re
import shutil
from pathlib import Path

import pytest
from tests.node_run import run_node

CHARTS_JSX = Path(__file__).resolve().parent.parent / "src" / "dashboard-charts.jsx"


def _node_probe(keys):
    script = f"""
      global.window = {{}};
      const fs = require('fs');
      const src = fs.readFileSync({str(CHARTS_JSX)!r}, 'utf8');
      const start = src.indexOf('// --- Model colours');
      const end = src.indexOf('// --- End model colours');
      if (start < 0 || end < 0 || end <= start) {{
        throw new Error('model colour block extraction failed');
      }}
      eval(src.slice(start, end) + '\\nwindow.__colors = MODEL_COLORS;');
      const c = window.__colors;
      const out = {{}};
      for (const k of {json.dumps(keys)}) out[k] = c[k];
      out.__symbol = c[Symbol.iterator] === undefined;
      out.__hardcoded = Object.keys(c);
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
def test_derived_hue_stays_clear_of_the_hardcoded_hues():
    """Generated hues avoid a band around every hand-picked hue, so an
    unknown model cannot impersonate Opus or Sonnet at a glance."""
    out = _node_probe(["bonsai-2-27b", "gpt-5-6-sol", "kimi-k2", "mimo-v2-6-pro"])
    fixed = [350, 5, 25, 55, 90, 275, 245, 305, 175, 318, 330]
    for k, v in out.items():
        if k.startswith("__"):
            continue
        m = OKLCH.match(v)
        assert m is not None, (k, v)
        hue = float(m.group(0).split()[-1].rstrip(")"))
        gap = min(min(abs(hue - f), 360 - abs(hue - f)) for f in fixed)
        assert gap >= 8, (k, v, gap)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_non_string_lookups_do_not_throw():
    out = _node_probe([])
    assert out["__symbol"] is True
    assert "claude-opus-5" in out["__hardcoded"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_no_hand_picked_key_drops_a_vendor_prefix():
    """A re-key that missed one entry would leave that model on a derived
    colour forever, which no test of its colour value could see. Every
    hand-picked Claude key carries the prefix its canonical name has."""
    out = _node_probe([])
    claude = [k for k in out["__hardcoded"] if k.startswith("claude-")]
    assert len(claude) >= 10, out["__hardcoded"]
    bare = [k for k in out["__hardcoded"]
            if k.split("-")[0] in ("opus", "sonnet", "haiku", "fable")]
    assert bare == [], f"prefix-stripped keys left in the table: {bare}"
