"""Shell functions in the Bash scan: bash_compound walks a body at each call."""
from __future__ import annotations

from collections import ChainMap
from collections.abc import MutableMapping
from typing import TYPE_CHECKING, NamedTuple, cast

from backend.bash_literals import ShellWord
from backend.bash_segments import (_CLOSERS, _DECLARATION_BUILTINS, _LOOPS, CASE, _keyword, _matching_paren, _past_lead,
                                   _reserved, _split_redirects)

if TYPE_CHECKING:
    from backend.bash_lists import ListState

_LATE = frozenset({"for", "select", "function"})  # if/while/until cut at their then/do
_PIPES = ("|", "|&")
_Segments = list[list[ShellWord]]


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


def defines(seg: list[ShellWord]) -> bool:
    k = 0
    while _keyword(seg, k):
        k = _past_lead(seg, k)
    return header(seg, k) is not None


class Function(NamedTuple):
    """One only seen in another function's body has no segments."""
    name: ShellWord
    segments: _Segments
    ops: list[str | None]
    inner: list[ShellWord]  # names the body defines
    cost: int  # in tokens

    def same(self, other: Function) -> bool:
        """Equal text and quoting; a heredoc's body is in neither."""
        return bool(self.segments) and self.segments == other.segments and self.ops == other.ops and all(
            vars(a) == vars(b) and not a.endswith("<&") for mine, its in zip(self.segments, other.segments) for a, b in zip(mine, its))


class Functions(ChainMap[str, Function | None]):
    """The functions one shell knows; None is an opaque one."""

    def __init__(self, *maps: MutableMapping[str, Function | None]) -> None:
        super().__init__(*maps)
        self.added: list[str] = []
        self.forgot = False

    def __getitem__(self, key: str) -> Function | None:
        found = super().__getitem__(key)
        return found if not self.forgot or key in self.maps[0] else None

    def forget(self) -> None:
        """Every function known so far turns opaque; moved out of maps[0] once, so linear."""
        if not self.forgot:
            self.maps.insert(1, {})
            self.forgot = True
        self.maps[1].update(self.maps[0])
        self.maps[0].clear()

    def define(self, new: Function) -> None:
        name = str(new.name)
        known = self.get(name, new)
        if known is not None:
            if known.name is not new.name and not known.same(new):
                self[name] = None
            elif new.segments or name not in self:
                self[name] = new
        self.added.append(name)
        for inner in new.inner:
            self.define(Function(inner, [], [], [], 0))

    def settle(self, lists: ListState, op: str | None) -> None:
        """At `op`, what a pipeline or background job defined turns opaque."""
        if op in _PIPES or op == "&" or lists.piped:
            start = lists.defined[op != "&"]
            for name in self.added[start:]:
                self[name] = None
            del self.added[start:]
        if op not in _PIPES:
            lists.defined = lists.defined[0] if op in ("&&", "||") else len(self.added), len(self.added)

    def exits(self, segments: _Segments, budget: list[int]) -> bool:
        """These commands can reach an `exit`, or the budget ends first."""
        todo, seen = [segments], set[str]()
        while todo:
            for word in (word for seg in todo.pop() for word in seg if word not in seen):
                if (known := self.get(word)) is not None:
                    seen.add(word)
                    budget[0] -= known.cost
                    if budget[0] < 0 or any("exit" in seg for seg in known.segments):
                        return True
                    todo.append(known.segments)
        return False


def _braced(segments: _Segments, start: int, k: int) -> tuple[int, list[ShellWord]] | None:
    """Where the group at segment start's k closes, and the names defined in it."""
    depth = 0
    inner: list[ShellWord] = []
    for end in range(start, len(segments)):
        seg = segments[end]
        while k < len(seg):
            if not _keyword(seg, k):
                if (found := header(seg, k)) is None:
                    if unopened(seg, k):
                        return None
                    break
                inner.append(found[0])
                k = found[1]
                continue
            word = seg[k]
            depth += (word == "{") - (word == "}")
            if not depth:
                return end, inner
            if word in _LOOPS and any(w.operator and w == "{" for w in seg[k:]):
                return None
            if word in _CLOSERS or word in _LOOPS or word == CASE:
                break
            k = _past_lead(seg, k)
        k = 0
    return None


def definition(segments: _Segments, ops: list[str | None], i: int, k: int) -> tuple[Function, int] | None:
    """The function headed at segment i's k, and the segment its body ends in."""
    found = header(segments[i], k)
    if found is None or found[0].quoted or not found[0].literal or (
            "=" in found[0] or found[0] in _DECLARATION_BUILTINS):
        return None
    name, k = found
    start = i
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
        return (Function(name, [body], [None], [], len(body)), start) if fits else None
    if body[0] != "{" or (closed := _braced(segments, start, k)) is None:
        return None
    end, inner = closed
    group = [body, *segments[start + 1:end + 1]]
    return Function(name, group, [None, *ops[start + 1:end + 1]], inner, sum(map(len, group)) + len(group)), end
