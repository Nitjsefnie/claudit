"""The paths an inline Python script writes."""
from __future__ import annotations

import posixpath
import re
from typing import cast

from backend.bash_churn import BashCommand, _python_scan
from backend.bash_literals import ShellWord
from backend.bash_loops import heredoc_marker

_PYTHON = re.compile(r"python(?:3(?:\.\d+)?)?")
_STDIN = re.compile(r"0*<\D*")


def heredoc_scripts(command: BashCommand, tokens: list[ShellWord]) -> dict[int, ShellWord]:
    """Python heredoc bodies by marker id."""
    markers = [id(tok) for i, tok in enumerate(tokens) if heredoc_marker(tokens, i)]
    # A literal `<&` or a quoted `<<` can shift the pairing.
    if not len(markers) == len(command.parts[0]) == command.parts[1].count("<&"):
        return {}
    return {markers[k]: body for k, body in command.python_heredocs}


def _paths(script: ShellWord) -> list[ShellWord]:
    if script.literal:
        return [ShellWord(path) for path in _python_scan(script)[2]]
    quoted = "$" if "\x00" in script.expansion else "\\$"  # a word's decoding drops the backslash
    return [ShellWord(path, False) for path in _python_scan(script)[2] if quoted not in path]


def script_writes(segment: list[str], heredocs: dict[int, ShellWord]) -> list[ShellWord]:
    """Paths as the script spells them."""
    if not _PYTHON.fullmatch(posixpath.basename(segment[0])):
        return []
    if segment[1:2] == ["-c"] and len(segment) > 2:
        return _paths(cast("ShellWord", segment[2]))
    if segment[1:2] == ["-"]:
        stdin = [id(tok) for tok in segment if getattr(tok, "operator", False) and _STDIN.fullmatch(tok)]
        return _paths(heredocs.get(stdin[-1], ShellWord(""))) if stdin else []
    return []
