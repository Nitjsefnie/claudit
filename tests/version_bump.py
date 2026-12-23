from __future__ import annotations

from backend import parser_version


def bump(monkeypatch, *formats: str) -> str:
    """All floors by default."""
    version = int(parser_version.PARSER_VERSION) + 1
    monkeypatch.setattr(parser_version, "PARSER_VERSION", str(version))
    for fmt in formats or parser_version.REPARSE_FLOORS:
        monkeypatch.setitem(parser_version.REPARSE_FLOORS, fmt, version)
    return str(version)
