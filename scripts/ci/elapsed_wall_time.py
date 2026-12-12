#!/usr/bin/env python3
"""Report each elapsed wall time in the test modules named; exit 1 on any.

That is one wall-clock reading less another. Contract: tests/test_elapsed_wall_time.py.
"""
from __future__ import annotations

import argparse
import ast
import sys
from collections.abc import Iterable, Iterator
from pathlib import Path

CLOCKS = ("monotonic", "monotonic_ns", "perf_counter", "perf_counter_ns", "time", "time_ns")
MESSAGE = ("elapsed wall time measures the runner: judge by the order of events, the timeouts passed or CPU time"
           " (time.process_time); a real-time bound is only a hang guard, the timeout of a wait")


def _imported_clocks(nodes: Iterable[ast.AST]) -> Iterator[str]:
    """Each wall clock as the file calls it: `time.monotonic`, or `now` after `from time import monotonic as now`."""
    for node in nodes:
        if isinstance(node, ast.Import):
            yield from (f"{alias.asname or alias.name}.{clock}" for alias in node.names if alias.name == "time" for clock in CLOCKS)
        elif isinstance(node, ast.ImportFrom) and node.module == "time":
            yield from (alias.asname or alias.name for alias in node.names if alias.name in CLOCKS)


def _assignments(nodes: Iterable[ast.AST]) -> Iterator[tuple[ast.expr, ast.expr]]:
    """(target, value), a tuple's members one by one."""
    for node in nodes:
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) and node.value:
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                if isinstance(target, ast.Tuple) and isinstance(node.value, ast.Tuple):
                    yield from zip(target.elts, node.value.elts)
                else:
                    yield target, node.value


def _name(node: ast.expr) -> str:
    """An attribute goes by its own name: `self.started` is also read as `child.started`."""
    return f".{node.attr}" if isinstance(node, ast.Attribute) else ast.unparse(node)


def _subtractions(nodes: Iterable[ast.AST]) -> Iterator[tuple[int, tuple[ast.expr, ast.expr]]]:
    for node in nodes:
        if isinstance(node, (ast.BinOp, ast.AugAssign)) and isinstance(node.op, ast.Sub):
            yield node.lineno, (node.left, node.right) if isinstance(node, ast.BinOp) else (node.target, node.value)


def elapsed_lines(source: str) -> list[int]:
    nodes = list(ast.walk(ast.parse(source)))
    clocks, assigned = set(_imported_clocks(nodes)), list(_assignments(nodes))
    clocks |= {ast.unparse(target) for target, value in assigned if ast.unparse(value) in clocks}

    def called(node: ast.expr) -> bool:
        return isinstance(node, ast.Call) and ast.unparse(node.func) in clocks

    readings = {_name(target) for target, value in assigned if called(value)}
    return sorted(line for line, sides in _subtractions(nodes) if all(called(side) or _name(side) in readings for side in sides))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="+", type=Path)
    found = [f"{path}:{line}: {MESSAGE}" for path in parser.parse_args(argv).paths
             for line in elapsed_lines(path.read_text(encoding="utf-8"))]
    print(*found, sep="\n", end="\n" if found else "")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
