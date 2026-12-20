"""Bash command segments, NAME=$(...) captures and subshell groups.

Shared token-level helpers driven by bash_reads._Scan.
"""
from __future__ import annotations

import posixpath
import re

from typing import cast

from backend.bash_literals import ShellWord, _fold_fd, shell_tokens

_ASSIGN = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.S)
_NAME = re.compile(r"[A-Za-z_]\w*")
_EXPRESSION_NAME = re.compile(r"(?<!\w)[A-Za-z_]\w*")
_IMPLICIT_NAMES = {"read": ("REPLY",), "mapfile": ("MAPFILE",),
                   "readarray": ("MAPFILE",), "getopts": ("OPTARG", "OPTIND"),
                   "unset": ()}
_ARITHMETIC_ASSIGNMENT = re.compile(r"(?<![=!])=(?!=)|\+\+|--")
REASSIGNING = frozenset({*_IMPLICIT_NAMES, "let", "printf", "builtin", "command"})
CD_LIKE = frozenset({"cd", "pushd", "popd", "builtin", "command"})


# Shell operators that end a command segment.
_OPERATORS = frozenset({"|", "||", "&&", ";", "&", "|&"})


# bash_cases' operators: no text tokenizes to them.
CASE, ARM, FALL, ESAC = "case in", ";;", ";&", "in esac"

# Reserved words before a command.
LEADS = frozenset({"if", "while", "until", "then", "do", "!", "{", "time", "elif", "else", ARM, FALL})

_CLOSERS = frozenset({"fi", "done", "}", ESAC})
_LOOPS = frozenset({"for", "select"})
_KEYWORDS = LEADS | _CLOSERS | _LOOPS | {CASE}
_SIGNS = frozenset({"{", "}", CASE, ARM, FALL, ESAC})
_ORDINARY = ShellWord("")

_DECLARATION_BUILTINS = frozenset(
    {"export", "readonly", "local", "declare", "typeset"})

# Nesting beyond this depth refuses the group (and the capture): real
# commands nest parens a few levels, and the bound keeps a command of
# many nested groups from recursing without end.
MAX_NESTED_GROUP_DEPTH = 32


def _reserved(seg: list[ShellWord], k: int) -> ShellWord:
    """seg[k], or an ordinary word when quoted."""
    return seg[k] if k < len(seg) and not seg[k].quoted else _ORDINARY


def _keyword(seg: list[ShellWord], k: int) -> bool:
    word = _reserved(seg, k)
    return word in _KEYWORDS and word.operator == (word in _SIGNS)


def _past_lead(seg: list[ShellWord], k: int) -> int:
    """Past a reserved word and the options of `time`."""
    timed = seg[k] == "time"
    k += 1
    while timed and seg[k:k + 1] in (["-p"], ["--"]):
        k += 1
    return k


def _plain_tests(tokens: list[ShellWord]) -> list[ShellWord]:
    """The tokens, each operator between `[[` and `]]` an ordinary word."""
    plain: list[ShellWord] = []
    depth = 0
    lead, inside = True, False
    for tok in tokens:
        if tok.operator:
            depth += (tok == "(") - (tok == ")" and depth > 0)
            if inside and depth == 0 and tok in _OPERATORS:
                tok = ShellWord(tok)
            else:
                lead = tok in _OPERATORS or tok in LEADS
        elif inside:
            inside = tok != "]]" or tok.quoted
        else:
            inside = lead and depth == 0 and tok == "[[" and not tok.quoted
            lead = lead and tok in LEADS and not tok.quoted
        plain.append(tok)
    return plain


def _segments(tokens: list[ShellWord], tests: bool = True) -> tuple[list[list[str]], list[str | None]]:
    """Command segments, and the operator before each (None first; a closing one appended).

    Shell tokens keep a quoted `|;&` (`grep 'a\\|b' f.py`) inside its word.
    Operators inside a `$( … )` capture or any other `(`-group do not
    split: the group is one segment ending at its matching `)`, so
    `d=$(cd /tmp && mktemp -d probe.XXXXXX)` reaches the capture scan
    whole. A group arriving as its own segment (`( … )` around whole
    commands, redirects aside) is a subshell for `_Scan.segment`. Of
    operators in a row (`&&` then a newline's `;`) the first counts.
    """
    segments: list[list[str]] = []
    ops: list[str | None] = [None]
    current: list[str] = []
    depth = 0
    for tok in tokens:
        if getattr(tok, "operator", False):
            if tok == "(":
                depth += 1
            elif tok == ")" and depth > 0:
                depth -= 1
            if tok in _OPERATORS and depth == 0:
                if tests and "[[" in current:
                    return _segments(_plain_tests(tokens), False)
                if current:
                    segments.append(current)
                    ops.append(tok)
                    current = []
                continue
        current.append(tok)
    if current:
        segments.append(current)
    return segments, ops


def _matching_paren(tokens: list[str], open_idx: int) -> int | None:
    depth = 0
    for idx in range(open_idx, len(tokens)):
        tok = tokens[idx]
        if not getattr(tok, "operator", False):
            continue
        if tok == "(":
            depth += 1
        elif tok == ")":
            depth -= 1
            if depth == 0:
                return idx
    return None


def _unmatched_close(expr: list[str]) -> bool:
    """A `)` operator at depth 0 in the arithmetic expression's tokens.

    A doubled `(( … ))` construct is bash's arithmetic command only when
    its expression balances; a `)` with no `(` before it means the
    construct's own parens do not balance around the expression — that
    spelling is really nested subshells, and bash re-lexes and runs it —
    while a balancing expression is arithmetic whatever else it holds
    (bash evaluates it or refuses to parse, and never touches a file).
    """
    depth = 0
    for tok in expr:
        if not getattr(tok, "operator", False):
            continue
        if tok == "(":
            depth += 1
        elif tok == ")":
            if depth == 0:
                return True
            depth -= 1
    return False


def _capture_close(value: str) -> int | None:
    """Index in `value` of the `)` closing a leading `$(`, or None.

    The close must be the value's LAST character: anything after it (a
    value suffix, a following command) is not modelled. Literal parens
    inside single-quoted spans do not nest. A ", a backtick or a
    backslash in the body leaves the provenance of every later paren unknown — this value's expansion
    form has already flattened quotes and escapes away — so it refuses.
    """
    depth = 1
    idx = 2
    while idx < len(value):
        ch = value[idx]
        if ch in '"`\\':
            return None
        if ch == "'":
            end = value.find("'", idx + 1)
            if end < 0:
                return None
            idx = end + 1
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return idx if idx == len(value) - 1 else None
        idx += 1
    return None


def _quoted_capture_value(value: str) -> list[ShellWord] | None:
    """Inner tokens of a double-quoted capture's `$( … )` value, or None.

    `$(( … ))` is an arithmetic expansion's opener, never a group; token
    level cannot ask for whitespace, so the adjacent spelling refuses. A
    spaced `$( ( … ) )` is a real captured subshell and tokenizes.
    """
    if value[2] == "(":
        return None
    close = _capture_close(value)
    if close is None:
        return None
    return shell_tokens(value[2:close], recover_braces=True)


def _capture_split(raw_segment: list[str]) -> tuple[list[str], list[ShellWord]] | None:
    """Split off a leading assignment's captured substitution: (prefix, inner).

    Three spellings reach the capture: the unquoted `d=$( … )` splits at
    the `(` the tokenizer keeps out of a word — a `NAME=$` word, then the
    `(` operator — the double-quoted `d="$( … )"` stays one word whose
    value is the whole substitution, and any of the declaration builtins
    may lead either (`export d=$( … )`), its option flags
    (`local -r`, `declare -rx`, `--`) skipped as transparent. The
    double-quoted form's inner text is tokenized with its quote
    provenance intact, so a literal paren inside a quoted template does
    not read as substitution nesting; a nested live `$( … )` still
    refuses through the shared dispatch's operator refusal as it does
    elsewhere. Leading `NAME=value` words and declaration builtins may
    precede either, and the closing `)` must end the segment: anything
    after it (a value suffix, a following command) is not modelled, so a
    backtick capture never matches.
    """
    saw_builtin = False
    for idx, tok in enumerate(raw_segment):
        if getattr(tok, "operator", False):
            return None
        if tok in _DECLARATION_BUILTINS:
            saw_builtin = True
            continue
        if saw_builtin and tok.startswith("-"):
            # A builtin's option flags name no word of their own and
            # none of the builtins' options takes one (only `--` ends
            # them), so the flags are transparent. A non-flag
            # word that is not an assignment still refuses below.
            continue
        m = _ASSIGN.match(tok)
        if m is None:
            return None
        value = getattr(tok, "expansion", tok)[m.start(2):]
        nxt = raw_segment[idx + 1] if idx + 1 < len(raw_segment) else None
        if (nxt is not None and getattr(nxt, "operator", False) and nxt == "("
                and value.endswith("$")):
            nxt2 = raw_segment[idx + 2] if idx + 2 < len(raw_segment) else None
            if nxt2 is None or getattr(nxt2, "operator", False) is False \
                    or nxt2 != "(":
                close = _matching_paren(raw_segment, idx + 1)
                if close != len(raw_segment) - 1:
                    return None
                return raw_segment[:idx], cast("list[ShellWord]", raw_segment[idx + 2:close])
            # `$((` is an arithmetic expansion's opener, never a group;
            # token-level whitespace is gone, so the adjacent spelling
            # refuses however it was quoted: the next loop iteration
            # reaches the operator refusal on that `(`.
            continue
        if nxt is None and value.startswith("$("):
            tokens = _quoted_capture_value(value)
            if tokens is not None:
                return raw_segment[:idx], tokens
    return None


def _split_redirects(args: list[str]) -> tuple[list[str], list[str], list[str]]:
    """(operands, output files, stdin files) for one segment's arguments.

    A redirect target is a file the command WRITES, so it must be pulled
    out before operand scanning — otherwise `grep x src.py > out.txt`
    books out.txt as something that was read. Input and fd redirections also
    consume an argument, but neither is a destination operand. Unknown shell
    operators raise ValueError rather than entering the filename heuristics.
    """
    operands: list[str] = []
    writes: list[str] = []
    inputs: list[str] = []
    idx = 0
    while idx < len(args):
        tok = args[idx]
        if not getattr(tok, "operator", False):
            operands.append(tok)
            idx += 1
            continue
        match = re.fullmatch(r"([0-9]*)(>>?|<<<|<|>&|<&|>\||&>>?)", tok)
        if not match or idx + 1 == len(args) or getattr(args[idx + 1], "operator", False):
            raise ValueError("unsupported or incomplete shell redirection")
        fd, operator = match.groups()
        if fd and operator in ("&>", "&>>"):
            # bash keeps a digit before `&>` a plain word (`2&> f` runs `2`
            # as an argument), so an fd-prefixed spelling never reaches
            # this scan as one token; refuse the defensive shape.
            raise ValueError("the stream redirects take no fd prefix")
        target = args[idx + 1]
        if operator in (">", ">>", ">|", "&>", "&>>"):
            writes.append(target)
        elif operator == ">&" and _fold_fd(fd) in ("", "1") \
                and not re.fullmatch(r"[0-9]+|-", target):
            # `>& file` with the fd omitted (or spelled 1, zero-padded
            # included) is bash's stdout+stderr-to-file spelling, `&>`'s
            # twin; against a digit or `-` it is a duplication or
            # close, and a digit fd of 0 or 2+ refuses the filename form
            # outright (ambiguous redirect, nothing runs).
            writes.append(target)
        elif operator == "<" and _fold_fd(fd) in ("", "0"):
            inputs.append(target)
        elif operator in (">&", "<&") and not re.fullmatch(r"[0-9]+|-", target):
            raise ValueError("unsupported descriptor target")
        idx += 2
    return operands, writes, inputs


def expression_names(words: list[str]) -> list[str]:
    return _EXPRESSION_NAME.findall(" ".join(words))


def arithmetic_assigned_names(words: list[str]) -> list[str]:
    texts: list[str] = []
    idx = 0
    while idx < len(words):
        word = words[idx]
        idx += 1
        if getattr(word, "operator", False):
            continue
        if "$((" in word:
            texts.append(word.partition("$((")[2])
        if (word.endswith("$") and idx < len(words) and words[idx] == "("
                and getattr(words[idx], "double_paren", False)):
            close = _matching_paren(words, idx)
            end = len(words) if close is None else close - 1
            texts.append(" ".join(words[idx + 2:end]))
            idx = end + 1
    return [name for text in texts if _ARITHMETIC_ASSIGNMENT.search(text)
            for name in _EXPRESSION_NAME.findall(text)]


def _operand_name(word: str) -> str | None:
    if word.startswith("-"):
        word = word[1:].partition("a")[2] if word[1:2] != "-" else ""
    found = _NAME.match(word)
    return found[0] if found else None


def _behind_builtin(name: str, words: list[str]) -> tuple[str, int]:
    at = 0
    while name in ("builtin", "command"):
        while at < len(words) and words[at] in (("--", "-p") if name == "command" else ("--",)):
            at += 1
        name = posixpath.basename(words[at]) if at < len(words) and words[at][:1] != "-" else ""
        at += 1
    return name, at


def cd_operands(name: str, words: list[str]) -> list[str] | None:
    """The `cd` operands a cd-like builtin amounts to ([]: an unknown cwd), else None."""
    name, at = _behind_builtin(name, words)
    if name not in ("cd", "pushd", "popd") or at and words[at - 1] != name:
        return None  # `command /bin/cd` runs no builtin
    words = words[at:]
    if name == "pushd" and (len(words) == 1 and words[0][:1] not in "-+" or len(words) == 2 and words[0] == "--"):
        return words
    return words if name == "cd" else []


def reassigned_names(name: str, words: list[str]) -> list[str]:
    name, at = _behind_builtin(name, words)
    if name not in REASSIGNING:
        return []
    words = words[at:]
    if name == "let":
        return expression_names(words)
    if name == "printf":
        if not words or not words[0].startswith("-v"):
            return []
        target = _operand_name(words[0][2:] or (words[1] if len(words) > 1 else ""))
        return [target] if target else []
    return [found for word in words if (found := _operand_name(word))
            ] + list(_IMPLICIT_NAMES[name])
