"""The paths an inline Python script writes."""
from __future__ import annotations

import re

from backend.bash_churn import BashCommand, _python_scan
from backend.bash_literals import ShellWord
from backend.bash_loops import heredoc_marker

_PYTHON = re.compile(r"python(?:3(?:\.\d+)?)?")
_STDIN = re.compile(r"0*<\D*")


def heredoc_bodies(command: BashCommand, tokens: list[ShellWord]) -> dict[int, ShellWord | list[ShellWord]]:
    """Heredoc bodies by marker id."""
    if not command.parts[0]:
        return {}
    markers = [id(tok) for i, tok in enumerate(tokens) if heredoc_marker(tokens, i)]
    # A literal `<&` or a quoted `<<` can shift the pairing.
    if not len(markers) == len(command.parts[0]) == command.parts[1].count("<&"):
        return {}
    return {marker: body for marker, (_, body) in zip(markers, command.parts[0])}


def _paths(script: ShellWord) -> list[ShellWord]:
    if script.literal:
        return [ShellWord(path) for path in _python_scan(script)[2]]
    quoted = "$" if "\x00" in script.expansion else "\\$"  # a word's decoding drops the backslash
    return [ShellWord(path, False) for path in _python_scan(script)[2] if quoted not in path]


def script_writes(words: list[ShellWord], operands: list[ShellWord],
                  heredocs: dict[int, ShellWord | list[ShellWord]]) -> list[ShellWord]:
    if operands[:1] == ["-c"] and len(operands) > 1:
        return _paths(operands[1])
    if operands[:1] != ["-"]:
        return []
    stdin = [id(word) for word in words if word.operator and _STDIN.fullmatch(word)]
    script = heredocs.get(stdin[-1], []) if stdin else []
    if isinstance(script, ShellWord):
        heredocs[stdin[-1]] = script = _paths(script)
    return script
