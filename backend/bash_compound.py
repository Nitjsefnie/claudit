"""Compound commands, wrappers, substitutions and `bash -c` in the Bash scan:
the commands inside run for real, so they scan as bash_reads segments."""
from __future__ import annotations

import posixpath
import re
from typing import TYPE_CHECKING, cast

from backend.bash_argv import _INLINE_FLAGS, _SHELL_PROGS
from backend.bash_literals import ShellWord, shell_tokens
from backend.bash_loops import for_words
from backend.bash_segments import _ASSIGN, MAX_NESTED_GROUP_DEPTH, _matching_paren, _segments

if TYPE_CHECKING:
    from backend.bash_reads import _Scan

# Text without any of these takes the plain segment loop.
NEEDS_WALK = re.compile(r"\$\(|(?<![^\s;&|({])!\s|(?<![\w.-])(?:if|while|until|for|select|case|sudo|env"
                        r"|time|nohup|nice|timeout|(?:ba|z|da|k|a)?sh)(?![\w.-])")

_OPENERS = frozenset({"if", "while", "until"})
_PASS = frozenset({"then", "do", "!", "{", "time"})
_CLOSERS = frozenset({"fi", "done", "esac"})
_LOOPS = frozenset({"for", "select"})
_KEYWORDS = _OPENERS | _PASS | _CLOSERS | _LOOPS | {"elif", "else", "case"}
MAX_LOOP_ITERATIONS = 16  # product over every enclosing unrolled loop
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_ORDINARY = ShellWord("")


def _reserved(seg: list[ShellWord], k: int) -> ShellWord:
    """seg[k], or an ordinary word when quoted."""
    return seg[k] if k < len(seg) and not seg[k].quoted else _ORDINARY


# Wrapper: (its flags, its options taking a value); the wrapped command follows.
_WRAPPERS = {
    "sudo": ("AbEHknPS", "CghprTtUu"), "env": ("0iv", "u"), "time": ("p", ""),
    "nohup": ("", ""), "nice": ("0123456789", "n"), "timeout": ("v", "ks"),
}


def _wrapped_start(segment: list[str], name: str, flags: str, valued: str) -> int | None:
    idx = 1
    while idx < len(segment) and len(word := segment[idx]) > 1 and word.startswith("-"):
        idx += 1
        if word == "--":
            break
        for pos, char in enumerate(word[1:], 2):
            if char in valued:
                idx += pos == len(word)
                break
            if char not in flags:
                return None
    idx += name == "timeout"
    while name in ("sudo", "env", "time") and idx < len(segment) and _ASSIGN.match(segment[idx]):
        idx += 1
    return idx


def wrapped_command(state: _Scan, segment: list[str]) -> list[str]:
    """Past each wrapper with known options; a `bash -c` body scans nested."""
    while segment and (spec := _WRAPPERS.get(name := posixpath.basename(segment[0]))):
        start = _wrapped_start(segment, name, *spec)
        if start is None or start >= len(segment) or getattr(segment[start], "operator", False):
            break
        segment = segment[start:]
    if (len(segment) > 2 and posixpath.basename(segment[0]) in _SHELL_PROGS
            and segment[1] in _INLINE_FLAGS and getattr(segment[2], "literal", False)
            and state.depth < MAX_NESTED_GROUP_DEPTH):
        nested = state.nested()
        nested.env = {}  # the child sees only exported names, which are not tracked
        nested.run(shell_tokens(segment[2], recover_braces=True))
        state.absorb(nested)
    return segment


def substitutions(segment: list[str]) -> tuple[list[str], list[list[ShellWord]]] | None:
    """The segment with each `$( … )` cut to its `$` word (a word glued to the
    close joins it), and their commands; None when one is unclosed."""
    outer: list[str] = []
    inners: list[list[ShellWord]] = []
    glued = False
    idx = 0
    while idx < len(segment):
        tok = segment[idx]
        nxt = segment[idx + 1] if idx + 1 < len(segment) else ""
        if (not getattr(tok, "operator", False) and getattr(tok, "expansion", tok).endswith("$")
                and getattr(nxt, "operator", False) and nxt == "(" and not getattr(nxt, "double_paren", False)):
            close = _matching_paren(segment, idx + 1)
            if close is None:
                return None
            inners.append(cast("list[ShellWord]", segment[idx + 2:close]))
            if not glued:
                outer.append(tok)
            glued = getattr(segment[close], "glued", False)
            idx = close + 1
            continue
        if not glued:
            outer.append(tok)
        glued = False
        idx += 1
    return outer, inners


def _arm_starts(tokens: list[ShellWord]) -> set[int]:
    """ids of the first token after each `;;`, `;&` or `;;&`."""
    starts: set[int] = set()
    pending = False
    for prev, tok in zip([None, *tokens], tokens):
        if tok.operator and tok in (";", "&"):
            pending |= (prev is not None and prev.operator and prev == ";" and not prev.newline
                        and not tok.newline)
        elif pending:
            starts.add(id(tok))
            pending = False
    return starts


def _subshell_edges(tokens: list[ShellWord]) -> set[int]:
    """ids of the tokens a `|` or a background `&` puts in a subshell."""
    edges: set[int] = set()
    listed: list[int] = []
    last = None
    piped = joined = False
    for tok in tokens:
        if joined and tok.newline:
            continue
        if piped:
            edges.add(id(tok))
        piped = joined = False
        if tok.operator:
            if tok in ("|", "|&"):
                edges.add(id(last))
                piped = joined = True
            elif tok in ("&&", "||"):
                listed.append(id(last))
                joined = True
            elif tok in (";", "&"):
                if tok == "&":
                    edges.update((id(last), *listed))
                listed.clear()
        last = tok
    return edges


def _cut_group(seg: list[ShellWord]) -> bool:
    """A `PATTERN)` ended the segment's group before its case closed."""
    return "case" in seg and "esac" not in seg and "(" in seg and any(
        word == "case" and not word.quoted and prev.operator for prev, word in zip(seg, seg[1:]))


class _Walk:
    """Frames hold each open compound's opening cwd."""

    def __init__(self, state: _Scan, segments: list[list[ShellWord]], arms: set[int], edges: set[int]) -> None:
        self.state = state
        self.segments = segments
        self.arms = arms
        self.edges = edges
        self.pattern = 0  # an arm pattern is due (1) or goes on after a `|` (2)
        self.header = False  # a `case WORD` whose `in` is on the next line
        self.group: tuple[str | None] | None = None  # the cwd before a cut group
        self.frames: list[tuple[str, str | None, bool]] = []

    def run(self) -> None:
        i = 0
        while i < len(self.segments):
            i = self.segment(i)

    def segment(self, i: int) -> int:
        seg = self.segments[i]
        k = 0
        if self.frames and self.frames[-1][0] == "case":
            if self.header and _reserved(seg, 0) == "in":
                k = self.arm(seg, 1)
            elif self.pattern == 2 or _reserved(seg, 0) != "esac" and (self.pattern or id(seg[0]) in self.arms):
                k = self.arm(seg, 0)
        self.header = False
        while (word := _reserved(seg, k)) in _KEYWORDS and word.operator == (word == "{"):
            if word in _CLOSERS and (k == 0 or word == "esac"):
                self.close(seg[k:])
                return i + 1
            if word in _LOOPS:
                return self.loop(i, k)
            if word in _OPENERS or word == "case":
                self.frames.append((word, self.state.base, False))
            elif word in ("elif", "else"):
                self.branch()
            if word == "case":
                k = self.case(seg, k + 2)
            else:
                k += 1
                while word == "time" and seg[k:k + 1] in (["-p"], ["--"]):
                    k += 1
        if k < len(seg):
            self.command(seg, k)
        return i + 1

    def command(self, seg: list[ShellWord], k: int) -> None:
        before = self.state.base
        self.scan(seg[k:])
        if self.group is None and _cut_group(seg):
            # Only a bare subshell or capture leaves the cwd where it was.
            bare = seg[0] == "(" or seg[1:2] == ["("] and bool(_ASSIGN.fullmatch(seg[0][:-1])) and seg[0][-1] == "$"
            self.group, self.state.base = (before if bare else None,), None

    def scan(self, seg: list[ShellWord]) -> None:
        self.state.segment(cast("list[str]", seg))

    def case(self, seg: list[ShellWord], k: int) -> int:
        """Index past the first arm's pattern; the case word can hold a `$(`."""
        depth = 0
        while k < len(seg) and (depth or _reserved(seg, k) != "in"):
            depth += seg[k].operator and (seg[k] == "(") - (seg[k] == ")")
            k += 1
        self.header = k == len(seg)
        return self.arm(seg, k + 1) if k < len(seg) else len(seg)

    def arm(self, seg: list[ShellWord], k: int) -> int:
        """Index past the arm's `PATTERN)`; an `esac` there ends the case."""
        self.branch()
        piped, self.pattern = self.pattern == 2, 0
        if not piped and _reserved(seg, k) == "esac":
            return k
        depth = 0
        for idx in range(k, len(seg)):
            tok = seg[idx]
            if tok.operator and not (idx == k and tok == "("):
                if tok == "(":
                    depth += 1
                elif depth:
                    depth -= tok == ")"
                elif tok != "|":
                    return idx + 1 if tok == ")" else k
        self.pattern = 1 + (k < len(seg))
        return len(seg)

    def branch(self) -> None:
        if self.frames and self.state.base != self.frames[-1][1]:
            self.state.base = None

    def close(self, seg: list[ShellWord]) -> None:
        """The closer's redirects open at the compound's opening cwd."""
        if not self.frames:
            self.scan(seg)
            self.state.base = self.group[0] if self.group and seg[1:] == [")"] else None
            self.group = None
            return
        _, opened, certain = self.frames.pop()
        self.pattern = 0
        certain &= id(seg[-1]) not in self.edges
        after = self.state.base if certain or self.state.base == opened else None
        self.state.base = opened
        self.scan(seg)
        self.state.base = after

    def done(self, i: int) -> int | None:
        """Index of the `done` closing the loop whose header is segment i."""
        depth = 0
        for j in range(i + 1, len(self.segments)):
            for k in range(len(self.segments[j])):
                word = _reserved(self.segments[j], k)
                if word == "case":
                    return None
                if word not in _KEYWORDS:
                    break
                if word == "done" and k == 0:
                    if depth == 0:
                        return j
                    depth -= 1
                if word in _LOOPS or word in ("while", "until"):
                    depth += 1
                    if depth > MAX_NESTED_GROUP_DEPTH:
                        return None
                    if word in _LOOPS:
                        break
        return None

    def loop(self, i: int, k: int) -> int:
        """A literal `for` unrolls with its name bound; any other loop leaves it unknown."""
        seg = self.segments[i]
        name = str(seg[k + 1]) if k + 1 < len(seg) and seg[k + 1].isidentifier() else ""
        words = for_words(seg, k)[0] if seg[k] == "for" and name else None
        if words and any(w.tilde or getattr(w, "brace_raw", None) is not None for w in words):
            words = None  # the count holds, but the values expand at runtime
        end = self.done(i) if words is not None else None
        outer = self.state.repeats
        opened = self.state.base
        if end is None or outer * max(len(words or ()), 2) > MAX_LOOP_ITERATIONS or any(
                "break" in s or "continue" in s for s in self.segments[i + 1:end]):
            # `for ((…))` assigns the names its header mentions.
            self.state.env.update(dict.fromkeys([name] if name else _NAME.findall(" ".join(seg[k + 1:]))))
            self.frames.append((seg[k], opened, False))
            return i + 1
        self.state.repeats = outer * max(len(words or ()), 2)
        for word in words or ():
            self.state.env[name] = str(word)
            _Walk(self.state, self.segments[i + 1:end], self.arms, self.edges).run()
        self.state.repeats = outer
        self.frames.append((seg[k], opened, id(seg[0]) not in self.edges))
        return end


def walk(state: _Scan, tokens: list[ShellWord]) -> None:
    arms = _arm_starts(tokens) if "case" in tokens else set()
    edges = _subshell_edges(tokens) if "for" in tokens else set()
    _Walk(state, cast("list[list[ShellWord]]", _segments(tokens)), arms, edges).run()
