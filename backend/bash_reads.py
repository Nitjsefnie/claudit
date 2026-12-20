"""Read targets and whole/slice intake recovered from Bash command text.

Bash reads must count alongside Read-tool calls. Target paths alone
cannot determine intake: grep and cat may name the same file while
only cat reads it whole. A whole classification survives only when no
pipeline stage narrows output; cat f | grep x is a slice.

Return only paths named literally or expanded from assignments in the
same command. Runtime paths, positional variables and globs yield
nothing rather than a guess. Resolve paths against textual cwd changes.
Interpreter writes come from bash_script_cwd."""
from __future__ import annotations

import posixpath
import re
from collections import ChainMap
from collections.abc import Iterable, MutableMapping
from functools import partial
from itertools import takewhile
from typing import cast

from backend.bash_churn import _NULL_SINKS, BashCommand, MAX_COMMAND_CHARS
from backend.bash_compound import NEEDS_WALK, WALK_FLOOR, called, confirms_walk, refused, substitutions, walk, wrapped_command
from backend.bash_functions import Functions
from backend.bash_lists import LIST_OPERATORS, run_list
from backend.bash_segments import (_ASSIGN, _DECLARATION_BUILTINS, CD_LIKE, MAX_NESTED_GROUP_DEPTH,
                                   REASSIGNING, _capture_split, _matching_paren,
                                   _segments, _split_redirects, cd_operands,
                                   _unmatched_close, arithmetic_assigned_names,
                                   expression_names, reassigned_names)
from backend.bash_literals import ShellWord, literal_path, shell_tokens, _brace_tokens
from backend.bash_operand import _looks_like_path, _operand_paths
from backend.bash_script_cwd import _PYTHON, heredoc_bodies, script_writes
from backend.bash_effects import destination_paths, sed_parts
from backend.bash_directories import directory_targets
from backend.bash_write_targets import WRITE_TARGET_COMMANDS, write_targets
from backend.target_paths import resolve_target as _resolve, windows_absolute

# Commands that put file CONTENT into the transcript, split by whether
# they emit the file entire.
#
# `wc`, `ls` and `stat` are deliberately absent from both: they return a
# MEASUREMENT of a file, not the file, so counting them as reads would
# attribute a 12-byte line count to a 4 MB target.
WHOLE_CMDS = frozenset({"cat", "bat", "less", "more"})
SLICE_CMDS = frozenset({
    "head", "tail", "sed", "grep", "egrep", "fgrep", "rg", "ag",
    "awk", "jq", "diff", "cut", "column",
})
READ_CMDS = WHOLE_CMDS | SLICE_CMDS

# `$NAME` / `${NAME}` — expanded when NAME is assigned in the same
# command text, dropped otherwise.
_VAR_REF = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")

# Variable values can grow exponentially across chained assignments. Bound
# each generated value and the sum generated while scanning one command.
MAX_MATERIALIZED_EXPANSION_CHARS = MAX_COMMAND_CHARS
MAX_SCAN_MATERIALIZED_EXPANSION_CHARS = 4 * MAX_COMMAND_CHARS

# Tools whose operands are files they write, not read.
_WRITE_CMDS = frozenset({"tee"})


def _strip_env_prefix(segment: list[str], env: MutableMapping[str, str | None],
                      state: _Scan) -> list[str] | None:
    """Drop leading `VAR=value` assignments before the command word,
    recording each so a later `$VAR` in the same command resolves.

    A declaration builtin leads only when an assignment argument follows
    it: the builtin's remaining words are identifier arguments bash
    rejects, never a command that runs, so `export cat f.py` refuses the
    whole segment (None) instead of reading `cat` as the command word.
    Its option flags (`local -r`, `declare -rx`, `--`) are skipped too, so a
    chained assignment behind them still carries into the capture's inner scan.
    """
    idx = 0
    builtin_lead = False
    while idx < len(segment):
        tok = segment[idx]
        if tok in _DECLARATION_BUILTINS and "=" not in tok:
            builtin_lead = True
            idx += 1
            continue
        if builtin_lead and tok.startswith("-"):
            idx += 1
            continue
        if tok.startswith("-") or "=" not in tok.split("/")[0]:
            break
        m = _ASSIGN.match(tok)
        if m:
            value = ShellWord(m.group(2), getattr(tok, "literal", True))
            value.expansion = getattr(tok, "expansion", tok)[m.start(2):]
            # Assignment values do not undergo field splitting. Retain unknown
            # bindings explicitly so an unknown IFS still disables inference.
            env[m.group(1)] = None if getattr(tok, "tilde", False) else _expand(value, env, state)
            state.assigned.append(m.group(1))
        idx += 1
    rest = segment[idx:]
    if builtin_lead and rest:
        # Inside a function a bare name is a new local one, with no value.
        env.update(dict.fromkeys(m[1] if m else word for word in rest if (m := _ASSIGN.match(word)) or state.calling))
        return None
    return rest


def _expansion_size(token: str, env: MutableMapping[str, str | None],
                    source: str) -> tuple[int | None, bool]:
    """Measure a valid expansion without materializing its substituted value."""
    expansion_length = 0
    cursor = 0
    has_reference = False
    valid = True
    for match in _VAR_REF.finditer(source):
        literal = source[cursor:match.start()]
        if any(char in literal for char in "$`*?["):
            valid = False
            break
        expansion_length += len(literal)
        value = env.get(match.group(1) or match.group(2) or "")
        if getattr(token, "unquoted_expansion", False) and (
                not value or "IFS" in env or any(c.isspace() for c in value)):
            valid = False
            break
        if value is None or any(char in value for char in "`*?["):
            valid = False
            break
        expansion_length += len(value)
        has_reference = True
        cursor = match.end()

    if valid:
        literal = source[cursor:]
        if any(char in literal for char in "$`*?["):
            valid = False
        else:
            expansion_length += len(literal)
    return (expansion_length if valid else None), has_reference


def _expand(token: str, env: MutableMapping[str, str | None],
            state: _Scan) -> str | None:
    """`token` with every `$VAR` replaced from `env`, or None when any
    `$` or unquoted leading `~` survives — `$1`, `$(cmd)`, a variable
    this command did not assign: a path built at runtime."""
    if getattr(token, "tilde", False):
        return None
    if isinstance(token, ShellWord) and token.literal:
        return str(token)
    if state.expansion_budget_exceeded:
        return None

    source = getattr(token, "expansion", token)
    expansion_length, has_reference = _expansion_size(token, env, source)
    if expansion_length is None:
        return None
    materialized = has_reference or "\x00" in source
    if materialized and (
            expansion_length > MAX_MATERIALIZED_EXPANSION_CHARS
            or not state.reserve_expansion(expansion_length)):
        return None

    if has_reference:
        def _sub(match: re.Match[str]) -> str:
            value = env.get(match.group(1) or match.group(2) or "")
            if value is None:
                return match[0]
            # Parameter expansion does not evaluate dollars from the value again.
            return value.replace("$", "\x00")

        out = _VAR_REF.sub(_sub, source)
    else:
        out = source
    return out.replace("\x00", "$")


def _copy_targets(name: str, operands: list[str], base: str | None) -> list[str]:
    paths = destination_paths(name, operands, base=base)
    if any(getattr(arg, "brace_unknown", False) for arg in operands):
        paths.extend(destination_paths(name, operands, literal_only=False, base=base))
    return paths


def _command_braces(segment: list[str]) -> list[str]:
    words: list[str] = []
    assignment_prefix = True
    for word in segment:
        assignment_prefix = assignment_prefix and bool(_ASSIGN.match(word))
        raw = getattr(word, "brace_raw", None)
        if raw is not None and not assignment_prefix:
            words.extend(_brace_tokens(raw))
        else:
            words.append(word)
    return words


_CD_OPTION = re.compile(r"-[LPe]+|--")


class _Scan:
    """One command's running state: the cwd as `cd` moves it, the
    variables the command itself assigned, and the three answers."""
    functions: Functions | None = None  # None until the command defines one
    calling: tuple[str, ...] = ()  # functions whose bodies enclose this point

    def __init__(self, cwd: str | None, text: list[str], depth: int = 0,
                 heredocs: dict[int, ShellWord | list[ShellWord]] | None = None) -> None:
        self.base = cwd
        self.text = text  # shared with nested scans
        self.depth = depth
        self.heredocs = heredocs or {}
        self.walks_compounds = False
        self.arithmetic = False
        self.repeats = 1  # unrolled loop iterations enclosing this scan
        self.env: MutableMapping[str, str | None] = {}
        self.assigned: list[str] = []  # names given a value, in order
        self.walk_budget = [0]  # tokens left to walk, shared with every nested scan
        self.expansion_chars = self.moves = 0  # moves: cd-like calls
        self.expansion_budget_exceeded = False
        self.kind: str | None = None
        self.reads: dict[str, None] = {}
        self.writes: dict[str, None] = {}

    def reserve_expansion(self, size: int) -> bool:
        """Reserve characters for one accepted materialized expansion."""
        if self.expansion_budget_exceeded:
            return False
        if self.expansion_chars + size > MAX_SCAN_MATERIALIZED_EXPANSION_CHARS:
            self.expansion_budget_exceeded = True
            return False
        self.expansion_chars += size
        return True

    def nested(self) -> _Scan:
        child = _Scan(self.base, self.text, self.depth + 1, self.heredocs)
        child.env = ChainMap({}, self.env)  # a copy per substitution is quadratic
        child.walks_compounds = self.walks_compounds
        child.arithmetic = self.arithmetic
        child.repeats = self.repeats
        child.walk_budget = self.walk_budget
        if self.functions is not None:
            child.functions, child.calling = Functions({}, self.functions), self.calling
        return child

    def run(self, tokens: list[ShellWord]) -> None:
        if self.walks_compounds:
            walk(self, tokens)
            return
        segments, ops = _segments(tokens)
        if not LIST_OPERATORS.isdisjoint(ops):
            run_list(self, segments, ops)
            return
        for sub in segments:
            self.segment(sub)

    def add(self, bucket: dict[str, None], path: str) -> None:
        expanded = _expand(path, self.env, self)
        if not expanded or expanded in _NULL_SINKS:
            return
        resolved = _resolve(expanded, self.base)
        if resolved is not None:
            bucket[resolved] = None

    def join(self, bucket: dict[str, None], paths: dict[str, None]) -> None:
        bucket.update(paths)

    def record_targets(self, targets: Iterable[str]) -> None:
        for path in targets:
            self.add(self.writes, path)

    def unbind_arithmetic(self, words: list[str]) -> None:
        if self.arithmetic:
            self.env.update(dict.fromkeys(arithmetic_assigned_names(words)))

    def segment(self, raw_segment: list[str]) -> None:
        """One command segment: a capture, a group, or a plain command.

        A segment whose first token is the group's `(` is a subshell
        (`_subshell`); a capture never starts with an operator, so the
        two do not collide.
        """
        body = raw_segment
        self.unbind_arithmetic(body)
        if body and getattr(body[0], "operator", False) and body[0] == "(":
            self._subshell(body)
            return
        if (capture := _capture_split(body)) is not None:
            self.captured(*capture)
            # The captured name holds runtime output.
            _strip_env_prefix(body[len(capture[0]):len(capture[0]) + 1], self.env, self)
            return
        if self.walks_compounds:
            if (split := substitutions(body)) is None:
                return
            body = split[0]
            for inner in split[1]:
                self.captured([], inner)
        segment = _strip_env_prefix(_command_braces(body), self.env, self)
        if self.walks_compounds and segment:
            if self.functions is not None:
                assigned = [m[1] for word in takewhile(lambda word: "=" in word, body) if (m := _ASSIGN.match(word))]
                segment = cast("list[str]", called(self, cast("list[ShellWord]", segment), assigned,
                                                   partial(_expand, env=self.env, state=self)))
            segment = wrapped_command(self, segment)
        if not segment:
            return
        name = posixpath.basename(segment[0])
        if name in REASSIGNING:
            self.env.update(dict.fromkeys(reassigned_names(name, segment[1:])))
        try:
            operands, redirected, inputs = _split_redirects(segment[1:])
        except ValueError:
            refused(self, name, segment[1:])
            return
        if _PYTHON.fullmatch(name):
            self.record_targets(script_writes(*cast("tuple[list[ShellWord], list[ShellWord]]", (segment, operands)), self.heredocs))
        if name == "gh" and operands[:2] == ["repo", "clone"] and "--" in operands:
            operands = operands[:operands.index("--")]
        self.command_effects(name, operands, redirected, inputs)

    def _subshell(self, raw_segment: list[str]) -> None:
        """Reads and writes of one `( … )` subshell group.

        The commands inside run for real with this scan's cwd, so, like a `{ …; }` group's,
        their reads, kind and writes join this call's. A `cd` (and every assignment) moves
        only a nested scan, so none of it leaks past the closing paren. The group's stdout is not
        captured, so its intake books. A redirect on the closing paren books its target;
        words after the close would not parse in bash at all, so they refuse the whole group.
        An adjacent `((` books nothing only when the construct's parens balance — close doubled,
        expression free of an unmatched `)`: that is the one spelling bash terminates as
        its arithmetic command, whose `>` compares rather than redirects. Its tail redirect
        still books its write: bash opens the file before the (failing) evaluation, though
        the compound itself stays unmodelled. An expression carrying an unmatched `)` — or an
        undoubled close — never balances, and bash re-lexes and RUNS the construct as nested
        subshells; the general body scan below models exactly that, bounded by the same depth
        guard as any other group.
        """
        if self.depth >= MAX_NESTED_GROUP_DEPTH:
            return
        close = _matching_paren(raw_segment, 0)
        if close is None:
            return
        body = raw_segment[1:close]
        balanced_arith = (getattr(raw_segment[0], "double_paren", False)
                          and getattr(raw_segment[close], "double_paren", False)
                          and not _unmatched_close(raw_segment[2:close - 1]))
        try:
            tail_operands, tail_writes, tail_inputs = _split_redirects(
                raw_segment[close + 1:])
        except ValueError:
            return
        if tail_operands:
            return
        if balanced_arith:
            self.env.update(dict.fromkeys(expression_names(raw_segment[2:close - 1])))
            self._group_tail(tail_writes, [], had_reads=False)
            return
        nested = self.nested()
        nested.run(cast("list[ShellWord]", body))
        self.absorb(nested)
        self._group_tail(tail_writes, tail_inputs, had_reads=bool(nested.reads))

    def absorb(self, nested: _Scan) -> None:
        """Join an uncaptured nested scan's reads, kind and writes."""
        self.join(self.reads, nested.reads)
        if nested.reads:
            self.kind = ("slice"
                         if "slice" in (self.kind, nested.kind)
                         else self.kind if self.kind is not None else nested.kind)
        self.join(self.writes, nested.writes)

    def _group_tail(self, tail_writes: list[str], tail_inputs: list[str],
                    had_reads: bool) -> None:
        """Booking for what follows a group's closing paren.

        A redirect books its target — a write always, an input as a read when the
        group itself read content. Words after the close refused their group earlier.
        """
        for path in tail_writes:
            if literal_path(path) or _looks_like_path(path):
                self.add(self.writes, path)
        if had_reads:
            for path in tail_inputs:
                if _looks_like_path(path, windows_absolute(self.base)):
                    self.add(self.reads, path)

    def captured(self, prefix: list[str], inner: list[ShellWord]) -> None:
        """Writes of one `$( … )` substitution's inner command.

        The commands inside run for real, so the paths they put on disk are
        recorded — a `mktemp` template, a `mkdir` operand, a redirect — but the
        substitution's stdout is captured, not emitted, so its reads and slice/whole
        kind are not this scan's intake. A `cd` inside stays inside.
        """
        if self.depth >= MAX_NESTED_GROUP_DEPTH:
            return
        nested = self.nested()
        prefix = _command_braces(prefix)
        _strip_env_prefix(prefix, nested.env, nested)
        _strip_env_prefix(prefix, self.env, self)
        nested.run(inner)
        self.join(self.writes, nested.writes)

    def change_directory(self, operands: list[str]) -> None:
        # Bare `cd` is HOME, `cd -` OLDPWD: unknown.
        ended = False
        while operands and not ended and _CD_OPTION.fullmatch(operands[0]):
            ended, operands = operands[0] == "--", operands[1:]
        target = (_expand(operands[0], self.env, self) if operands and operands[0] != "-"
                  and (ended or not operands[0].startswith("-")) else None)
        self.moves += 1
        self.base = _resolve(target, self.base) if target is not None else None

    def command_effects(self, name: str, operands: list[str],
                        redirected: list[str], inputs: list[str]) -> None:
        if positional := name in ("sed", "cp", "install", "mv", "mkdir", "mktemp", "git", "gh") or name in WRITE_TARGET_COMMANDS:
            # Preserve positions and unknown words; dropping an unresolved
            # option value would shift the following file into its place.
            operands = [ShellWord(value, operator=getattr(arg, "operator", False))
                        if (value := _expand(arg, self.env, self)) is not None else arg
                        for arg in operands]
        for path in redirected:
            if literal_path(path) or _looks_like_path(path):
                self.add(self.writes, path)
        if positional and any(
                getattr(arg, "unquoted_expansion", False)
                and not getattr(arg, "brace_unknown", False) for arg in operands):
            # One unresolved/splittable operand can shift every option position.
            return
        if name in CD_LIKE and (target := cd_operands(name, operands)) is not None:
            self.change_directory(target)
            return
        if name in ("cp", "install", "mv"):
            self.record_targets(_copy_targets(name, operands, self.base))
            return
        if targets := directory_targets(name, operands) or write_targets(name, operands):
            # A command that CREATES reports what it puts on disk: the
            # directories `mkdir` makes, the checkout `git worktree add`
            # materialises, an explicit clone directory, and a `mktemp`
            # template named outright.
            self.record_targets(targets)
            return
        if name in _WRITE_CMDS or (name == "sed" and sed_parts(operands)[2]):
            for path in _operand_paths(name, operands, windows_absolute(self.base)):
                self.add(self.writes, path)
            return
        if name not in READ_CMDS:
            return
        # Narrowing is a property of the PIPELINE, so it is recorded even
        # for a stage that names no file of its own — that is exactly the
        # `cat f | grep x` shape, where the narrowing stage is the one
        # without the path.
        stage = "whole" if name in WHOLE_CMDS else "slice"
        narrowed = self.kind == "slice" or stage == "slice"
        self.kind = "slice" if narrowed else "whole"
        windows = windows_absolute(self.base)
        paths = _operand_paths(name, operands, windows)
        paths.extend(path for path in inputs if _looks_like_path(path, windows))
        for path in paths:
            self.add(self.reads, path)


def scan(command: str, cwd: str = "") -> tuple[str | None, list[str],
                                               list[str]]:
    """(kind, read paths, written paths) for one Bash call.

    `kind` is "whole", "slice", or None when the command named no file
    this module is willing to claim as read. The written list exists so
    a caller can tell a re-read from a re-read of something that
    CHANGED — without it, "read, edit, read again" is indistinguishable
    from reading the same unchanged bytes twice, and the second is the
    only one that wasted anything.
    """
    return scan_command(BashCommand(command), cwd)


def scan_command(command: BashCommand, cwd: str = "") -> tuple[str | None, list[str], list[str]]:
    if not command.command or len(command.command) > MAX_COMMAND_CHARS:
        return None, [], []
    # Heredoc bodies are payload: a docstring naming INDEX.md did not read it.
    tokens = command.tokens
    if not tokens and "{" in command.parts[1]:
        tokens = shell_tokens(command.parts[1], recover_braces=True)
    state = _Scan(cwd, [command.command], heredocs=heredoc_bodies(command, tokens))
    if NEEDS_WALK.search(command.parts[1]) and confirms_walk(tokens):
        state.walks_compounds, state.arithmetic = True, "$((" in command.parts[1]
        state.walk_budget[0] = len(command.parts[1]) + WALK_FLOOR
    state.run(tokens)
    if not state.reads or not command.tokens:
        return None, [], list(state.writes)
    return state.kind, list(state.reads), list(state.writes)
