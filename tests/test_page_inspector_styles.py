"""The Inspector's Context growth tab is laid out by the stylesheet."""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_every_class_of_the_context_growth_tab_has_a_rule():
    jsx = (ROOT / "src/context-growth-view.jsx").read_text(encoding="utf-8")
    css = (ROOT / "public/app.css").read_text(encoding="utf-8")
    used = {name for value in re.findall(r'className="([^"]+)"', jsx) for name in value.split() if name.startswith("ctx-")}
    assert "ctx-table" in used
    assert {name for name in used if not re.search(rf"\.{name}(?![\w-])", css)} == set()
