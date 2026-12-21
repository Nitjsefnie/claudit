"""Heredoc markers and literal `for` word lists in a command's tokens."""
from __future__ import annotations

import re

from backend.bash_literals import ShellWord, _fold_fd

# A stdin-close token: an optional fd prefix before `<&`. The fd is read
# by VALUE (via `_fold_fd`), so `0<&` / `00<&` are fd 0 like the bare
# `<&` that `_split_heredocs` writes as its heredoc marker.
_STDIN_CLOSE = re.compile(r"([0-9]*)(<&)")


def heredoc_marker(tokens: list[ShellWord], i: int) -> bool:
    close = tokens[i].operator and _STDIN_CLOSE.fullmatch(tokens[i])
    return bool(close) and _fold_fd(close.group(1)) in ("", "0") \
        and i + 1 < len(tokens) and tokens[i + 1] == "-"


def for_words(tokens: list[ShellWord], i: int) -> tuple[list[ShellWord] | None, int]:
    """Words of the `for` header starting at tokens[i], and the index
    just past its word list.

    Known only for `for NAME in W1 W2 …` whose every word is literal: a
    runtime expansion (`$x`, `$(…)`, an unquoted glob, `"$@"`) makes the
    list a property of the run, and a bare `for NAME` iterates the
    positional parameters. None means unknown."""
    j = i + 2
    if j >= len(tokens) or tokens[j].operator or tokens[j] != "in":
        return None, j
    j += 1
    words: list[ShellWord] = []
    while j < len(tokens) and not tokens[j].operator:
        words.append(tokens[j])
        j += 1
    if not all(w.literal for w in words):
        return None, j
    return words, j
