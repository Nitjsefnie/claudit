"""The cwd each inline Python script of one Bash call ran in."""
from __future__ import annotations

import posixpath
import re

from backend.bash_churn import BashCommand, _python_scan
from backend.bash_literals import ShellWord
from backend.bash_loops import heredoc_marker

_PYTHON = re.compile(r"python(?:3(?:\.\d+)?)?")
_BACKTICK_CD = re.compile(r"`[^`]*\b(?:cd|pushd|popd)\b")


class ScriptCwds:
    """Nested scans note the cwd at each script."""

    def __init__(self, command: BashCommand, tokens: list[ShellWord]) -> None:
        markers = [tok for i, tok in enumerate(tokens) if heredoc_marker(tokens, i)]
        # A literal `<&` or a quoted `<<` can shift the pairing.
        paired = len(markers) == len(command.parts[0]) and "<&" not in command.command
        self.heredoc_index = {id(tok): k for k, tok in enumerate(markers)} if paired else {}
        self.heredoc_cwds: dict[int, str | None] = {}
        self.dash_c: list[tuple[str, str | None]] = []
        # A script inside a backtick span is untied.
        self.moved = any(not tok.literal and _BACKTICK_CD.search(tok) for tok in tokens)
        self.cut = False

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
        scripts = [(body, self.heredoc_cwds.get(k, fallback)) for k, body in command.python_heredocs
                   if k in self.heredoc_cwds or not self.cut]
        scripts.extend(self.dash_c)
        tied = {text for text, _ in self.dash_c}
        scripts.extend((src, fallback) for src in command.dash_c_sources if src not in tied and not self.cut)
        return [(path, cwd) for src, cwd in scripts for path in _python_scan(src)[2]]
