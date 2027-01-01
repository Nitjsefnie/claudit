#!/usr/bin/env python3
"""Report each wall-clock margin a slow runner can break in the test modules named; exit 1 on any.

Contract: tests/test_wall_clock_margins.py.
"""
from __future__ import annotations

import argparse
import ast
import re
import sys
from collections.abc import Iterable, Iterator
from pathlib import Path

CLOCKS = ("monotonic", "monotonic_ns", "perf_counter", "perf_counter_ns", "time", "time_ns")
RUNS = ("run", "call", "check_call", "check_output")
HANG_GUARD_S = 30
ELAPSED = ("judges elapsed wall time, which measures the runner: judge by the order of events, the timeouts passed"
           " or CPU time (time.process_time)")
SHORT = (f"waits under {HANG_GUARD_S} s for a process or an asserted event, which a slow runner outlasts:"
         f" a real-time bound is only a hang guard, {HANG_GUARD_S} s or more")

LOGGED = ("judges a duration read from a log line, which measures the runner: give the code a clock the test moves"
          " and assert the exact figure")
LOGGED_DURATION = re.compile(r"=\([^()]*\)m?s\b")


def _imported(nodes: Iterable[ast.AST], module: str, names: tuple[str, ...]) -> Iterator[str]:
    """Each of the module's names as the file writes it: `time.monotonic`, or `now` after an import as `now`."""
    for node in nodes:
        if isinstance(node, ast.Import):
            yield from (f"{alias.asname or alias.name}.{name}" for alias in node.names if alias.name == module for name in names)
        elif isinstance(node, ast.ImportFrom) and node.module == module:
            yield from (alias.asname or alias.name for alias in node.names if alias.name in names)


def _bindings(nodes: Iterable[ast.AST]) -> Iterator[tuple[ast.expr, ast.expr]]:
    """(target, value), a tuple's members one by one."""
    for node in nodes:
        if isinstance(node, ast.withitem) and node.optional_vars:
            yield node.optional_vars, node.context_expr
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) and node.value:
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                if isinstance(target, ast.Tuple) and isinstance(node.value, ast.Tuple):
                    yield from zip(target.elts, node.value.elts)
                else:
                    yield target, node.value


def _name(node: ast.expr) -> str:
    """An attribute goes by its own name: `self.started` is also read as `child.started`."""
    return f".{node.attr}" if isinstance(node, ast.Attribute) else ast.unparse(node)


def _calls(node: ast.expr, functions: set[str]) -> bool:
    return isinstance(node, ast.Call) and ast.unparse(node.func) in functions


def _method(node: ast.AST) -> str:
    return node.func.attr if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) else ""


def _demanded(test: ast.expr) -> Iterator[ast.expr]:
    """The parts of an assertion's test that must be true."""
    if isinstance(test, ast.BoolOp):
        for value in test.values:
            yield from _demanded(value)
    elif isinstance(test, ast.Compare) and ast.unparse(test.comparators[0]) == "True" and isinstance(test.ops[0], (ast.Is, ast.Eq)):
        yield test.left
    else:
        yield test


def _elapsed(nodes: list[ast.AST], bindings: list[tuple[ast.expr, ast.expr]]) -> Iterator[int]:
    clocks = set(_imported(nodes, "time", CLOCKS))
    clocks |= {ast.unparse(target) for target, value in bindings if ast.unparse(value) in clocks}
    readings = {_name(target) for target, value in bindings if _calls(value, clocks)}

    def read(node: ast.expr) -> bool:
        return _calls(node, clocks) or _name(node) in readings

    def moved(node: ast.expr) -> bool:
        return read(node) or isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub)) and (
            moved(node.left) or moved(node.right))

    for node in nodes:
        if isinstance(node, (ast.BinOp, ast.AugAssign)) and isinstance(node.op, ast.Sub):
            if all(map(read, (node.left, node.right) if isinstance(node, ast.BinOp) else (node.target, node.value))):
                yield node.lineno
        elif isinstance(node, ast.Assert):
            for part in ast.walk(node.test):
                if isinstance(part, ast.Compare) and any(isinstance(op, (ast.Lt, ast.LtE, ast.Gt, ast.GtE)) for op in part.ops) and all(
                        map(moved, (part.left, *part.comparators))):
                    yield part.lineno


def _logged(nodes: list[ast.AST], bindings: list[tuple[ast.expr, ast.expr]]) -> Iterator[int]:
    """A duration a pattern such as `total=(\\d+)ms` captured, in an assertion by order; above 0 only says that it was booked."""
    returns = {inner: node.name for node in nodes if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
               for inner in ast.walk(node) if isinstance(inner, ast.Return) and inner.value}  # the innermost function comes last
    loops = [(node.target, node.iter) for node in nodes if isinstance(node, (ast.For, ast.comprehension))]
    values, functions = set[str](), set[str]()

    def logged(node: ast.AST) -> bool:
        return any(isinstance(part, ast.Constant) and isinstance(part.value, str) and LOGGED_DURATION.search(part.value)
                   or isinstance(part, ast.Name) and part.id in values
                   or isinstance(part, ast.Call) and ast.unparse(part.func) in functions for part in ast.walk(node))

    known = -1
    while known < len(values) + len(functions):
        known = len(values) + len(functions)
        values |= {part.id for target, value in (*bindings, *loops) if logged(value) for part in ast.walk(target) if isinstance(part, ast.Name)}
        functions |= {name for node, name in returns.items() if logged(node)}
    for node in nodes:
        for part in ast.walk(node.test) if isinstance(node, ast.Assert) else ():
            if isinstance(part, ast.Compare) and any(isinstance(op, (ast.Lt, ast.LtE, ast.Gt, ast.GtE)) for op in part.ops):
                sides = [part.left, *part.comparators]
                if any(map(logged, sides)) and not any(isinstance(side, ast.Constant) and side.value == 0 for side in sides):
                    yield part.lineno


def _meant_to_expire(nodes: list[ast.AST]) -> set[ast.AST]:
    """Everything in a block that expects subprocess.TimeoutExpired."""
    raises, expired = set(_imported(nodes, "pytest", ("raises",))), set(_imported(nodes, "subprocess", ("TimeoutExpired",)))
    return {inner for node in nodes if isinstance(node, ast.With) and any(
        _calls(item.context_expr, raises) and expired & set(map(ast.unparse, ast.walk(item.context_expr))) for item in node.items)
            for inner in ast.walk(node)}


def _short(nodes: list[ast.AST], bindings: list[tuple[ast.expr, ast.expr]]) -> Iterator[int]:
    runs, popen = set(_imported(nodes, "subprocess", RUNS)), set(_imported(nodes, "subprocess", ("Popen",)))
    processes = {_name(target) for target, value in bindings if _calls(value, popen)}
    numbers: dict[str, list[float]] = {}
    for target, value in bindings:
        if isinstance(value, ast.Constant) and isinstance(value.value, (int, float)):
            numbers.setdefault(_name(target), []).append(value.value)
    expiring = _meant_to_expire(nodes)
    waits = [node for node in nodes if isinstance(node, ast.Call) and node not in expiring and (
        _calls(node, runs) or _method(node) == "communicate"
        or isinstance(node.func, ast.Attribute) and node.func.attr == "wait" and _name(node.func.value) in processes)]
    waits += [part for node in nodes if isinstance(node, ast.Assert) for part in _demanded(node.test)
              if isinstance(part, ast.Call) and _method(part) == "wait"]
    for wait in waits:
        places = {"wait": wait.args[:1], "communicate": wait.args[1:2]}
        for bound in [word.value for word in wait.keywords if word.arg == "timeout"] or places.get(_method(wait), []):
            values = [bound.value] if isinstance(bound, ast.Constant) else numbers.get(_name(bound), [])
            if values and all(isinstance(value, (int, float)) and value < HANG_GUARD_S for value in values):
                yield bound.lineno


def margins(source: str) -> list[tuple[int, str]]:
    nodes = list(ast.walk(ast.parse(source)))
    bindings = list(_bindings(nodes))
    return sorted({(line, rule) for rule, find in ((ELAPSED, _elapsed), (LOGGED, _logged), (SHORT, _short)) for line in find(nodes, bindings)})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="+", type=Path)
    found = [f"{path}:{line}: {rule}" for path in parser.parse_args(argv).paths
             for line, rule in margins(path.read_text(encoding="utf-8"))]
    print(*found, sep="\n", end="\n" if found else "")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
