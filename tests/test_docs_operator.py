"""README says who sees the operator-only Page Performance card."""
from __future__ import annotations

from pathlib import Path

from backend.session import OPERATOR_KEY


def test_the_operator_key_is_documented():
    """Default deny: without this key in users.config nobody sees the card CLAUDIT_FEATURE_PAGE_PERFORMANCE switches."""
    assert OPERATOR_KEY in (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
