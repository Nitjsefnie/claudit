"""The Tool Error Rate panel's legend keys match the dashes drawn: one map gives
every picker entry the dash of its picker position, and both the lines and the
legend read it. Nothing here renders the panel, so its source is read."""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PANEL = ROOT / "src" / "tool-error-panel.jsx"


def _src() -> str:
    """The panel source without `//` comments, so prose ABOUT the rule is
    not read as the rule."""
    src = PANEL.read_text(encoding="utf-8")
    return re.sub(r"(?<![:'\"\w])//.*$", "", src, flags=re.M)


def test_tool_dashes_is_indexed_in_exactly_one_place():
    assert len(re.findall(r"TOOL_DASHES\[", _src())) == 1, "a second index site is a second dash rule"


def test_both_dash_readers_go_through_the_shared_map():
    assert len(re.findall(r"strokeDasharray=\{toolDash\[", _src())) == 2


def test_the_map_is_keyed_from_the_picker_position():
    """Keyed by the checked tools' order, a dash would change with the selection."""
    m = re.search(r"toolDash\s*=\s*React\.useMemo(.*?)(?=\n  const )", _src(), re.S)
    assert m and "toolPickerEntries" in m.group(1)
    for banned in ("selTools", "pickedLabels", "indexOf", ".filter("):
        assert banned not in m.group(1), banned
