"""The cwd each inline Python script of one Bash call ran in."""
from __future__ import annotations

import posixpath
import re

from backend.bash_churn import BashCommand, _python_scan
from backend.bash_literals import ShellWord, _fold_fd
from backend.bash_loops import _STDIN_CLOSE

_PYTHON = re.compile(r"python(?:3(?:\.\d+)?)?")


def _heredoc_markers(tokens: list[ShellWord]) -> list[ShellWord]:
    markers = []
    for idx, tok in enumerate(tokens[:-1]):
        close = tok.operator and _STDIN_CLOSE.fullmatch(tok)
        if close and _fold_fd(close.group(1)) in ("", "0") and tokens[idx + 1] == "-":
            markers.append(tok)
    return markers


class ScriptCwds:
    """Shared by a call's nested scans, which note the cwd at each script."""

    def __init__(self, command: BashCommand, tokens: list[ShellWord]) -> None:
        markers = _heredoc_markers(tokens)
        # A `<&` of the command's own, or a quoted `<<`, can shift the pairing.
        paired = len(markers) == len(command.parts[0]) and "<&" not in command.command
        self.heredoc_index = {id(tok): k for k, tok in enumerate(markers)} if paired else {}
        self.heredoc_cwds: dict[int, str | None] = {}
        self.dash_c: list[tuple[str, str | None]] = []
        self.moved = False

    def note(self, segment: list[str], cwd: str | None) -> None:
        if not _PYTHON.fullmatch(posixpath.basename(segment[0])):
            return
        for tok in segment:
            k = self.heredoc_index.get(id(tok))
            if k is not None:
                self.heredoc_cwds[k] = cwd
        if len(segment) > 2 and segment[1] == "-c":
            self.dash_c.append((segment[2], cwd))

    def writes(self, command: BashCommand, start: str | None) -> list[tuple[str, str | None]]:
        # shortcut: an untied script's position is unknown, so any cd drops its relative paths.
        fallback = None if self.moved else start
        scripts = [(body, self.heredoc_cwds.get(k, fallback))
                   for k, ((_, body), is_python)
                   in enumerate(zip(command.parts[0], command.heredoc_python_stdin)) if is_python]
        scripts.extend(self.dash_c)
        tied = {text for text, _ in self.dash_c}
        scripts.extend((src, fallback) for src in command.dash_c_sources if src not in tied)
        return [(path, cwd) for src, cwd in scripts for path in _python_scan(src)[2]]
