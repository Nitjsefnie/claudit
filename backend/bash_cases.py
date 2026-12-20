"""`case` statements in the Bash scan: the patterns leave the tokens, marker operators show the arms."""
from __future__ import annotations

from typing import NamedTuple

from backend.bash_literals import ShellWord
from backend.bash_segments import ARM, CASE, ESAC, FALL, LEADS

_LISTED = frozenset({";", "&&", "||", "|", "|&", "&", ARM, FALL, ESAC})
_LEADING = LEADS | {"fi", "done", "function", "coproc"}
_END, _CLOSE, _CASE, _ESAC = (ShellWord(text, operator=True) for text in (";", ")", CASE, ESAC))


class _Open(NamedTuple):
    """An open `(` or `case`, and the state after its close."""
    case: bool
    lead: bool
    until: str
    at: int  # output before it
    tested: bool = False  # an arm ended in `;;&`, so any later arm may run after it


def _blank(tokens: list[ShellWord], i: int) -> bool:
    """A newline, or a line continuation (an empty word) before a word."""
    tok = tokens[i]
    if tok.operator:
        return tok == ";" and not tok.arm_end
    return not tok and i + 1 < len(tokens) and not tokens[i + 1].operator


def _past_pattern(tokens: list[ShellWord], i: int) -> int | None:
    """Past the `)` of the pattern at i; None unless it is words and `|`."""
    if i < len(tokens) and tokens[i].operator and tokens[i] == "(":
        i += 1
    while True:
        words = 0
        start = i
        while i < len(tokens) and (not tokens[i].operator or tokens[i] in ("{", "}")):
            words += bool(tokens[i])
            i += 1
        if i == start or words > 1 or i == len(tokens) or tokens[i] not in ("|", ")"):
            return None
        i += 1
        if tokens[i - 1] == ")":
            return i


class _Marking:
    def __init__(self, tokens: list[ShellWord]) -> None:
        self.tokens = tokens
        self.i = 0
        self.out: list[ShellWord] = []
        self.opened: list[_Open] = []
        self.lead = True  # a reserved word may stand here
        self.until = ""  # ends a test, an array or a case's WORD, where no command starts

    def run(self) -> list[ShellWord]:
        fits = True
        while fits and self.i < len(self.tokens):
            tok = self.tokens[self.i]
            self.i += 1
            if tok.operator and tok == "(":
                fits = self.group(tok)
            elif self.until == "in":
                fits = self.header(tok)
            else:
                fits = self.operator(tok) if tok.operator else self.word(tok)
        for depth, held in enumerate(self.opened):
            if held.case:
                return self.out[:held.at] + [_CLOSE] * depth
        return self.out

    def prior(self) -> ShellWord:
        return self.tokens[self.i - 2] if self.i > 1 else _END

    def in_case(self) -> bool:
        return bool(self.opened) and self.opened[-1].case

    def group(self, tok: ShellWord) -> bool:
        prior = self.prior()
        runs = prior.endswith(("<", ">")) if prior.operator else prior.expansion.endswith("$")
        if self.until == "in" and not runs:
            return False
        array = not prior.operator and prior.endswith("=") and not self.lead
        self.opened.append(_Open(False, not (runs or self.until or array), self.until, 0))
        self.until = "" if runs else self.until or (")" if array else "")
        self.lead = not self.until
        self.out.append(tok)
        return True

    def operator(self, tok: ShellWord) -> bool:
        if tok == ")":
            if self.in_case():
                return False
            _, self.lead, self.until, *_ = self.opened.pop() if self.opened else _Open(False, False, "", 0)
        elif tok.arm_end and not self.until and self.in_case():
            return self.next_arm()
        elif tok not in ("{", "}"):
            self.lead = not self.until and tok in _LISTED
        self.out.append(tok)
        return True

    def word(self, tok: ShellWord) -> bool:
        if tok.quoted:
            self.lead = self.lead and not tok  # a line continuation
        elif self.until:
            if tok == self.until:
                self.until, self.lead = "", True
        elif self.lead:
            if tok == "case":
                self.opened.append(_Open(True, True, "", len(self.out)))
                self.out.append(_CASE)
                self.until = "in"
                return True
            if tok == "esac" and self.in_case():
                self.close()
                return True
            prior = self.prior()
            self.until = "]]" if tok == "[[" else ""
            self.lead = tok in _LEADING or prior in ("function", "coproc") or (
                tok in ("-p", "--") and prior in ("time", "-p", "--"))
        self.out.append(tok)
        return True

    def header(self, tok: ShellWord) -> bool:
        """A case's one WORD, and its `in`."""
        if _blank(self.tokens, self.i - 1) and self.out[-1] is not _CASE:
            return True
        if self.out[-1] is _CASE or self.prior().glued:
            self.out.append(tok)
            return not tok.operator or tok in ("{", "}")
        return tok == "in" and not tok.quoted and self.arm(ARM)

    def next_arm(self) -> bool:
        """The first `;` of `;;`, `;&` or `;;&` is read."""
        ends = self.tokens[self.i:self.i + 2]
        double = ends[:1] == [";"]
        fall = ends[double:double + 1] == ["&"] and (not double or ends[0].arm_end)
        if not fall and (not double or ends[0].arm_end):
            return False
        self.i += double + fall
        if double and fall:
            self.opened[-1] = self.opened[-1]._replace(tested=True)
        return self.arm(FALL if fall or self.opened[-1].tested else ARM)

    def arm(self, marker: str) -> bool:
        while self.i < len(self.tokens) and _blank(self.tokens, self.i):
            self.i += 1
        if self.i < len(self.tokens) and self.tokens[self.i] == "esac" and not self.tokens[self.i].quoted:
            self.i += 1
            self.close()
            return True
        end = _past_pattern(self.tokens, self.i)
        if end is None:
            return False
        self.i, self.until, self.lead = end, "", True
        self.out += [_END, ShellWord(marker, operator=True)]
        return True

    def close(self) -> None:
        self.opened.pop()
        self.out += [_END, _ESAC]
        self.until, self.lead = "", True


def mark_cases(tokens: list[ShellWord]) -> list[ShellWord]:
    """`case W in P) LIST ;; … esac` as `CASE W ; ARM LIST ; … ; ESAC`.

    At any other case the tokens end before the outermost open one, groups closed.
    """
    return _Marking(tokens).run()
