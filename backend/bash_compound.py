"""Compound commands, wrappers, substitutions and `bash -c` in the Bash scan:
the commands inside run for real, so they scan as bash_reads segments."""
from __future__ import annotations

import posixpath
import re
from collections import ChainMap
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, cast

from backend.bash_argv import _INLINE_FLAGS, _SHELL_PROGS
from backend.bash_cases import mark_cases
from backend.bash_functions import Functions, command_first, defines, definition, header, subshell_body, unopened
from backend.bash_lists import ListState
from backend.bash_literals import ShellWord, shell_tokens
from backend.bash_loops import for_words
from backend.bash_segments import (_ASSIGN, _CLOSERS, _KEYWORDS, _LOOPS, _ORDINARY, _SIGNS, ARM, CASE,
                                   CD_LIKE, ESAC, FALL, LEADS, MAX_NESTED_GROUP_DEPTH, _behind_builtin,
                                   _matching_paren, _past_lead, _reserved, _segments, _split_redirects,
                                   cd_operands, reassigned_names)

if TYPE_CHECKING:
    from backend.bash_reads import _Scan

# Text without any of these takes the plain segment loop.
NEEDS_WALK = re.compile(r"\$\(|(?<![^\s;&|({])!\s|(?<![\w.-])(?:if|while|until|for|select|case|sudo|env"
                        r"|time|nohup|nice|timeout|(?:ba|z|da|k|a)?sh)(?![\w.-])"
                        r"|(?<![^\s;&|<>()])\{(?![^\s;&|<>()])|\(\s*\)|(?<![\w.-])function\s+[^\s()]+\s*\(")

_OPENERS = frozenset({"if", "while", "until"})
_LOOPED = frozenset({"while", "until"}) | _LOOPS
_OWNERS = dict.fromkeys(("then", "elif", "else", "fi"), frozenset({"if"})) | dict.fromkeys(("do", "done"), _LOOPED) | {"}": frozenset("{")} | dict.fromkeys((ARM, FALL, ESAC), frozenset({CASE}))
_AFTER = frozenset({"elif", "else", ARM, FALL})  # the part before may not have run
_SWITCHES = _AFTER | {"then", "do"}
_EXITS = frozenset({"break", "continue", "exit", "return", "function"})
MAX_LOOP_ITERATIONS = 16  # product over enclosing loops
WALK_FLOOR = 65_536  # tokens nested walks may add to the text's length
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


# Wrapper: (its flags, its options taking a value); the wrapped command follows.
_WRAPPERS = {
    "sudo": ("AbEHknPS", "CghprTtUu"), "env": ("0iv", "u"), "time": ("p", ""),
    "nohup": ("", ""), "nice": ("0123456789", "n"), "timeout": ("v", "ks"),
}


_TRIGGERS = _OPENERS | _LOOPS | _WRAPPERS.keys() | {"case", "!"}


def confirms_walk(tokens: list[ShellWord]) -> bool:
    """A NEEDS_WALK hit outside quotes, else the plain loop: `grep 'for x'` runs no compound."""
    for idx, tok in enumerate(tokens):
        if tok.operator:
            if tok == "{" or tok == "(" and subshell_body(tokens, idx):
                return True
        elif not tok.literal and ("$(" in tok.expansion or tok.expansion.endswith("$")):
            return True
        elif not tok.quoted and ((name := posixpath.basename(tok)) in _TRIGGERS or (
                name in _SHELL_PROGS and next(iter(tokens[idx + 1:idx + 2]), "") in _INLINE_FLAGS)):
            return True
    return False


def _wrapped_start(segment: list[str], at: int, name: str, flags: str, valued: str) -> int | None:
    idx = at + 1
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
    at = 0
    while at < len(segment) and (spec := _WRAPPERS.get(name := posixpath.basename(segment[at]))):
        start = _wrapped_start(segment, at, name, *spec)
        if start is None or start >= len(segment) or getattr(segment[start], "operator", False):
            break
        at = start
    segment = segment[at:]
    if at and cd_operands(posixpath.basename(segment[0]), segment[1:]) is not None:
        return [_ORDINARY, *segment[1:]]  # a child's cd; its redirects still open
    if (len(segment) > 2 and posixpath.basename(segment[0]) in _SHELL_PROGS
            and segment[1] in _INLINE_FLAGS and getattr(segment[2], "literal", False)):
        if state.depth >= MAX_NESTED_GROUP_DEPTH:
            return segment
        nested = state.nested()
        nested.env = {}  # the child sees only exported names, which are not tracked
        if state.functions is not None:
            nested.functions = Functions({}, _Unknown(state.functions))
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


def _command_end(seg: list[ShellWord], k: int) -> int | None:
    """Where a closer, `( … )` or `[[ … ]]` at seg[k] ends."""
    word = _reserved(seg, k)
    if word == "(":
        return _matching_paren(cast("list[str]", seg), k)
    if word == "[[":
        return next((j for j in range(k, len(seg)) if _reserved(seg, j) == "]]"), None)
    return k if word in _CLOSERS else None


def _parted(segments: list[list[ShellWord]], ops: list[str | None]) -> tuple[list[list[ShellWord]], list[str | None]]:
    """A reserved word right after a closer, `( … )` or `[[ … ]]` starts a segment, as after `;`."""
    parted: list[list[ShellWord]] = []
    before: list[str | None] = []
    for seg, op in zip(segments, ops):
        start = k = 0
        while k < len(seg):
            if _reserved(seg, k) in LEADS:
                k = _past_lead(seg, k)
                continue
            if (found := header(seg, k)) is not None:
                k = found[1]
                continue
            end = _command_end(seg, k)
            if end is None or _reserved(seg, end + 1) not in _KEYWORDS:
                break
            k = end + 1
            parted.append(seg[start:k])
            before.append(op)
            start, op = k, ";"
        parted.append(seg[start:])
        before.append(op)
    return parted, before


class _Unknown(dict[str, Any]):
    """A cut scan's names: each one set holds an unknown value."""

    def __init__(self, before: Mapping[str, object]) -> None:
        super().__init__()
        self.before = before

    def __contains__(self, key: object) -> bool:
        return dict.__contains__(self, key) or key in self.before

    def __missing__(self, key: str) -> None:
        if key not in self.before:
            raise KeyError(key)

    def __setitem__(self, key: str, value: str | None) -> None:
        super().__setitem__(key, None)

    def update(self, *args: Any, **kwargs: Any) -> None:
        super().update(dict.fromkeys(dict(*args, **kwargs)))


def _cut(state: _Scan) -> None:
    """The cwd and every name are unknown from here."""
    state.base = None
    if not isinstance(state.env, _Unknown):
        state.env = _Unknown(state.env)


def _completes(state: _Scan, body: list[list[ShellWord]]) -> bool:
    """Every pass of a loop runs the body whole, and the body defines no function."""
    return all(_EXITS.isdisjoint(seg) and not (")" in seg and defines(seg)) for seg in body) and not (
        state.functions is not None and state.functions.exits(body, state.walk_budget))


class _Walk:
    """Frames hold each open compound's opening cwd and the list it stands in."""

    def __init__(self, state: _Scan, segments: list[list[ShellWord]], ops: list[str | None],
                 frames: list[tuple[str, str | None, bool, int, bool, ListState, int]] | None = None) -> None:
        self.state = state
        self.segments = segments
        self.ops = ops
        self.frames = [] if frames is None else frames
        self.unmatched = False  # a header had no body here: no later one is looked for
        self.lists = self.fresh()

    def run(self) -> None:
        i = 0
        while i < len(self.segments):
            i = self.segment(i)

    def segment(self, i: int) -> int:
        seg = self.segments[i]
        self.step(self.ops[i])
        k = 0
        while (word := _reserved(seg, k)) in _KEYWORDS and word.operator == (word in _SIGNS):
            if word in _OWNERS and not (self.frames and self.frames[-1][0] in _OWNERS[word]):
                self.unopened()
                if word in _CLOSERS and k == 0:
                    break
            elif word in _CLOSERS and k == 0:
                self.close(seg)
                return i + 1
            elif word in _LOOPS:
                return self.loop(i, k)
            elif word == CASE:
                self.open(word, False)
                self.scan([_ORDINARY, *seg[k + 1:]])
                return i + 1
            elif word in _OPENERS or word == "{":
                self.open(word, word == "{")
            elif word in _SWITCHES:
                self.branch(word)
            k = _past_lead(seg, k)
        if unopened(seg, k):
            if (after := self.define(i, k)) is not None:
                return after
            self.unopened()
        if k < len(seg):
            self.scan(seg[k:])
        return i + 1

    def step(self, op: str | None) -> None:
        """After a cut no list restores anything."""
        if self.state.functions is not None:
            self.state.functions.settle(self.lists, op)
        if isinstance(self.state.env, _Unknown):
            self.state.base = None
            self.lists.piped = op in ("|", "|&")
        elif op is not None:
            self.lists.step(op)

    def open(self, word: str, certain: bool) -> None:
        self.frames.append((word, self.state.base, certain, len(self.state.assigned), False, self.lists, self.defined()))
        self.lists = self.fresh()

    def fresh(self) -> ListState:
        lists = ListState(self.state)
        if self.state.functions is not None:
            lists.defined = (known := self.defined()), known
        return lists

    def defined(self) -> int:
        return 0 if self.state.functions is None else len(self.state.functions.added)

    def define(self, i: int, k: int) -> int | None:
        """Past the definition whose header is at segment i's k; None without a header, or a body."""
        if (named := header(self.segments[i], k)) is None:
            return None
        functions = self.state.functions = Functions() if self.state.functions is None else self.state.functions
        found = None if self.unmatched else definition(self.segments, self.ops, i, k)
        if found is None:
            self.unmatched = True
            functions[str(named[0])] = None
            return None
        functions.define(found[0])
        return found[1] + 1

    def unopened(self) -> None:
        """Structure this walk did not open: no earlier frame places a closer."""
        self.frames.clear()
        _cut(self.state)

    def scan(self, seg: list[ShellWord]) -> None:
        self.state.segment(cast("list[str]", seg))

    def branch(self, word: str) -> None:
        kind, opened, certain, start, moved, outer, defined = self.frames[-1]
        moved = moved or self.state.base != opened
        self.frames[-1] = (kind, opened, certain, start, moved, outer, defined)
        if word in _AFTER:
            self.lists.forget(start)
            if word == ARM or moved:
                self.state.base = opened if word == ARM else None
        self.lists.open()

    def close(self, seg: list[ShellWord]) -> None:
        """The closer's redirects open, and expand, as the compound opened.
        A later pass of a loop that defined a function may run it from an earlier command."""
        kind, opened, certain, start, moved, self.lists, defined = self.frames.pop()
        if not certain or not all(word.literal for word in seg[1:]):
            self.lists.forget(start)
        after = self.state.base if certain or (self.state.base == opened and not moved) else None
        self.state.base = opened
        self.scan(seg)
        self.state.base = after
        if kind in _LOOPED and not certain and self.defined() > defined:
            _cut(self.state)

    def done(self, i: int) -> int | None:
        """Index of the `done` closing the loop whose header is segment i."""
        depth = 0
        for j in range(i + 1, len(self.segments)):
            for k in range(len(self.segments[j])):
                word = _reserved(self.segments[j], k)
                if word not in _KEYWORDS or word == CASE:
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
        close = _matching_paren(cast("list[str]", seg), k + 1) if _reserved(seg, k + 1) == "(" else None
        if (close is not None and _reserved(seg, close + 1) in ("{", "do")  # `for ((…)) {`
                or any(_reserved(body, 0) == "{" for body in self.segments[i + 1:i + 2])):
            self.unopened()
            return i + 1
        self.state.unbind_arithmetic(cast("list[str]", seg))
        name = str(seg[k + 1]) if k + 1 < len(seg) and seg[k + 1].isidentifier() else ""
        words = for_words(seg, k)[0] if seg[k] == "for" and name else None
        if words and any(w.tilde or getattr(w, "brace_raw", None) is not None for w in words):
            words = None  # the values expand at runtime
        end = self.done(i) if words is not None else None
        outer = self.state.repeats
        body = self.segments[i + 1:end] if end is not None else []
        cost = len(words or ()) * sum(map(len, body))
        if end is None or outer * max(len(words or ()), 2) > MAX_LOOP_ITERATIONS or (
                cost > self.state.walk_budget[0] or not _completes(self.state, body)):
            # `for ((…))` assigns names in its header.
            self.state.env.update(dict.fromkeys([name] if name else _NAME.findall(" ".join(seg[k + 1:]))))
            self.open(seg[k], False)
            return i + 1
        self.state.repeats = outer * max(len(words or ()), 2)
        self.state.walk_budget[0] -= cost
        self.open(seg[k], True)
        for word in words or ():
            self.state.env[name] = str(word)
            self.state.assigned.append(name)
            turn = _Walk(self.state, body, self.ops[i + 1:end], self.frames)
            turn.run()
            turn.step(self.ops[end])
        self.lists.open()  # the `done` steps the last pass's operator again
        self.state.repeats = outer
        return end


def called(state: _Scan, segment: list[ShellWord], assigned: list[str],
           expand: Callable[[str], str | None]) -> list[ShellWord]:
    """[] after the function the segment calls, or may call; else the segment, its command word first and expanded.

    Words expand before the assignments ahead of the command, whose values only a body sees."""
    functions = cast(Functions, state.functions)
    if segment[0].operator and segment[0] in _CLOSERS:
        return segment
    passed = {name: state.env.get(name) for name in assigned}
    state.env.update(dict.fromkeys(assigned))
    if (ordered := command_first(segment)) is None:
        _call(state, "", segment, passed)
        return []
    word, *args = segment = ordered
    text = expand(word) if word not in ("[", "[[") else str(word)  # no glob
    if text is not None and text in functions:
        _call(state, text, args, passed)
        return []
    lead, at = _behind_builtin(text or "", cast("list[str]", args))
    if at and lead:
        text = expand(word := segment[at])
        if "builtin" not in segment[:at]:
            segment, at = segment[at:], 0  # `command cp` runs the command the function hides
    if text == "unset":
        for name in map(expand, segment[at + 1:]):
            if name is None:
                functions.forget()
            elif name in functions:
                functions[name] = None
    if text is None and not word.tilde or text == "eval":
        _call(state, "", segment[1:], passed)
        return []
    return segment if text in (None, word) else [*segment[:at], ShellWord(text), *segment[at + 1:]]


def _call(state: _Scan, name: str, args: list[ShellWord], passed: dict[str, str | None]) -> None:
    """Walk the body at the caller's cwd and names, and the passed ones; one it moves or sets is unknown after it."""
    known = cast(Functions, state.functions).get(name)
    words = cast("list[str]", args)
    try:
        state.command_effects("", [], _split_redirects(words)[1], [])
    except ValueError:
        known = None
    if not known or not known.segments or name in state.calling or (
            state.depth >= MAX_NESTED_GROUP_DEPTH or known.cost > state.walk_budget[0]):
        _cut(state)
        return
    state.walk_budget[0] -= known.cost
    outer, before, calling, moves = state.env, state.assigned, state.calling, state.moves
    state.env, state.assigned, state.calling = names, _, _ = ChainMap(passed, outer), [], (*calling, name)
    state.depth += 1
    _Walk(state, known.segments, known.ops).run()
    state.depth -= 1
    ended = state.env
    state.env, state.assigned, state.calling = outer, before, calling
    if name in CD_LIKE:  # the definition may not have run, and the builtin would
        state.moves += 1
    if state.moves != moves:
        state.base = None
    state.env.update(dict.fromkeys([*names.maps[0], *reassigned_names(name, words)]))
    if isinstance(ended, _Unknown):
        _cut(state)


def refused(state: _Scan, name: str, words: list[str]) -> None:
    """A refused `cd` still runs."""
    if cd_operands(name, words) is not None:
        state.change_directory([])


def walk(state: _Scan, tokens: list[ShellWord]) -> None:
    if len(tokens) > state.walk_budget[0]:
        return  # shortcut: a scan past the budget books nothing; raise WALK_FLOOR if real commands reach it
    state.walk_budget[0] -= len(tokens)
    if "case" in tokens:
        tokens = mark_cases(tokens)
    _Walk(state, *_parted(*cast("tuple[list[list[ShellWord]], list[str | None]]", _segments(tokens)))).run()
