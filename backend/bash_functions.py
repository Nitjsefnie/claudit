"""Shell function definitions in the Bash scan: the names a command defines, and where each body ends."""
from __future__ import annotations

import re
from typing import cast

from backend.bash_literals import ShellWord
from backend.bash_segments import (_CLOSERS, _DECLARATION_BUILTINS, _LOOPS, CASE, _keyword, _matching_paren, _past_lead,
                                   _reserved, _split_redirects)

_LATE = frozenset({"for", "select", "function"})  # open a compound no frame tracks
_Segments = list[list[ShellWord]]
_NAME = r"([^\s;&|<>()'\"`$=\\]+)"
_QUOTED_HEADER = re.compile(rf"(?<![^\s;&|(){{}}])(?:function[\s\\]+{_NAME}|{_NAME}[\s\\]*\([\s\\]*\))")


def header(seg: list[ShellWord], k: int) -> tuple[ShellWord, int] | None:
    """The name in the function header at seg[k], and where its body starts."""
    while k < len(seg) and not seg[k] and seg[k].quoted:  # a line continuation
        k += 1
    at = k + (_reserved(seg, k) == "function")
    parens = at + 2 < len(seg) and _empty_parens(seg, at + 1)
    if at >= len(seg) or seg[at].operator or at == k and (not parens or seg[at].expansion.endswith(("$", "="))):
        return None
    return seg[at], at + 1 + 2 * parens


def _empty_parens(words: list[ShellWord], k: int) -> bool:
    return words[k:k + 2] == ["(", ")"] and words[k].operator and words[k + 1].operator


def subshell_body(tokens: list[ShellWord], k: int) -> bool:
    """The `(` at k opens a function's subshell body, or the `( )` before one."""
    before = tokens[max(k - 2, 0):k]
    if not before or before[-1].operator:
        return False
    if not _empty_parens(tokens, k):
        return before[0] == "function" and len(before) == 2 and not before[0].quoted
    body = next((tokens[i] for i in range(k + 2, len(tokens)) if tokens[i] != ";" or not tokens[i].operator), None)
    return body is not None and body.operator and body == "(" and not body.double_paren


def command_first(segment: list[ShellWord]) -> list[ShellWord] | None:
    """The segment, its command word moved ahead of the redirects; None when that is hidden."""
    at = 0
    while at + 1 < len(segment) and not segment[at] and segment[at].quoted:
        at += 1
    start = at
    while at + 2 < len(segment) and _redirect(segment[at]) and not segment[at + 1].operator:
        at += 2
    if segment[at].operator and (at > start or _redirect(segment[at])):
        return None if at + 2 < len(segment) else segment
    return None if at and "=" in segment[at] else [segment[at], *segment[start:at], *segment[at + 1:]]


def _redirect(word: ShellWord) -> bool:
    return word.operator and ("<" in word or ">" in word)


def unopened(seg: list[ShellWord], k: int) -> bool:
    """A compound past seg's leading reserved words, outside `( … )`: no frame opens for it."""
    pair = seg[k + 1:k + 3]
    if (pair == ["(", ")"] and all(w.operator for w in pair)
            and not seg[k].operator and not seg[k].expansion.endswith(("$", "="))):
        return True  # `NAME ( )`, not `x=$()` or `a=()`
    depth = 0
    for word in seg[k:]:
        if word.operator:
            depth += (word == "(") - (word == ")" and depth > 0)
            if word in ("{", CASE) and not depth:
                return True
        elif not depth and not word.quoted and word in _LATE:
            return True
    return False


def defined_names(tokens: list[ShellWord]) -> frozenset[str]:
    """Every name a header in the command gives a function, one in a quoted string (`bash -c '…'`) included."""
    names: set[str] = set()
    for k, word in enumerate(tokens):
        if word.quoted and ("(" in word or "function" in word):
            names.update(a or b for a, b in _QUOTED_HEADER.findall(word))
        elif word == "function" or k and word == "(" and word.operator:
            if (found := header(tokens, k - (word == "("))) is not None:
                names.add(str(found[0]))
    return frozenset(names)


def _braced(segments: _Segments, start: int, k: int) -> int | None:
    """The segment where the group at segment start's k closes."""
    depth = 0
    for end in range(start, len(segments)):
        seg = segments[end]
        while k < len(seg):
            if not _keyword(seg, k):
                if (found := header(seg, k)) is None:
                    if unopened(seg, k):
                        return None
                    break
                k = found[1]
                continue
            word = seg[k]
            depth += (word == "{") - (word == "}")
            if not depth:
                return end
            if word in _LOOPS and any(w.operator and w == "{" for w in seg[k:]):
                return None
            if word in _CLOSERS or word in _LOOPS or word == CASE:
                break
            k = _past_lead(seg, k)
        k = 0
    return None


def definition(segments: _Segments, ops: list[str | None], i: int, k: int) -> int | None:
    """The segment where the body of the function headed at segment i's k ends."""
    found = header(segments[i], k)
    if found is None or found[0].quoted or not found[0].literal or (
            "=" in found[0] or found[0] in _DECLARATION_BUILTINS):
        return None
    start, k = i, found[1]
    if k == len(segments[i]) and ops[i + 1:i + 2] == [";"]:
        start, k = i + 1, 0
    body = segments[start][k:]
    if not body or not body[0].operator or body[0].double_paren:
        return None
    if body[0] == "(":
        close = _matching_paren(cast("list[str]", body), 0)
        try:
            fits = close is not None and not _split_redirects(cast("list[str]", body[close + 1:]))[0]
        except ValueError:
            fits = False
        return start if fits else None
    return _braced(segments, start, k) if body[0] == "{" else None
