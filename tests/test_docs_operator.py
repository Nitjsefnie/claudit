from __future__ import annotations

from pathlib import Path

from backend.session import OPERATOR_KEY


def test_the_operator_key_is_documented():
    """Without this key nobody sees the card."""
    assert OPERATOR_KEY in (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
