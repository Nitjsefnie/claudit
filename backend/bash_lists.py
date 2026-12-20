"""The cwd and names a Bash list leaves: a command after `&&` or `||` may not run; `&` and `|` run commands in subshells."""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from backend.bash_reads import _Scan

LIST_OPERATORS = frozenset({"&&", "||", "|", "|&", "&"})
_Mark = tuple[str | None, int, int]  # cwd, len(assigned), moves


class ListState:
    """Marks of one and-or list: opened, first element done, current element."""
    defined: tuple[int, int] = 0, 0  # functions known when it, and its current element, opened

    def __init__(self, state: _Scan) -> None:
        self.state = state
        self.opened: _Mark = (None, 0, 0)
        self.first: _Mark | None = None
        self.element: _Mark = self.opened
        self.command = 0
        self.piped = self.tail = False
        self.open()

    def mark(self) -> _Mark:
        return self.state.base, len(self.state.assigned), self.state.moves

    def open(self) -> None:
        self.opened = self.mark()
        self.first, self.tail = None, False
        self.next_element()

    def next_element(self) -> None:
        self.element = self.mark()
        self.command, self.piped = self.element[1], False

    def forget(self, start: int) -> None:
        assigned = self.state.assigned
        self.state.env.update(dict.fromkeys(assigned[start:]))
        del assigned[start:]

    def lastpipe(self) -> bool:
        text = self.state.text
        text[0] = "lastpipe" if "lastpipe" in text[0] else ""
        return bool(text[0])

    def step(self, op: str) -> None:
        """Settle what `op` ends, before the next command runs."""
        state = self.state
        if op in ("|", "|&") or self.piped:
            self.forget(self.command)
            last = op not in ("|", "|&")
            # `shopt -s lastpipe` runs the last command in this shell
            if last and state.moves > self.element[2] and self.lastpipe():
                state.base = None
            else:
                state.base, _, state.moves = self.element
            if not last:
                self.command, self.piped = len(state.assigned), True
                return
        if self.tail:
            state.base = None if state.moves > self.element[2] else state.base
            self.forget(self.element[1])
        if self.first is None:
            self.first = self.mark()
        if op == "&":
            state.base, start, state.moves = self.opened
            self.forget(start)
            self.open()
        elif op not in ("&&", "||"):
            base, names, moves = self.first
            state.base = base if state.moves == moves else None
            self.forget(names)
            self.open()
        else:
            if op == "||" and not self.tail:
                self.tail = True
                state.base = self.opened[0] if state.moves == self.opened[2] else None
                self.forget(self.first[1])
            self.next_element()


def run_list(state: _Scan, segments: list[list[str]], ops: list[str | None]) -> None:
    lists = ListState(state)
    for segment, op in zip(segments, ops):
        if op is not None:
            lists.step(op)
        state.segment(segment)
