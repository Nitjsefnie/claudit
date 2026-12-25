"""Redirect fd prefixes are read by value, as Bash does: `01>&` is fd 1 and `00<` is fd 0."""
from __future__ import annotations

from claudit_shell import scan
import pytest


@pytest.mark.parametrize("command,expected", [
    ("cat < f.txt", ("whole", ["f.txt"], [])),
    ("cat 0< f.txt", ("whole", ["f.txt"], [])),
    ("tee 1>& f.txt", (None, [], ["f.txt"])),
    ("tee >& f.txt", (None, [], ["f.txt"])),
    ("cat 00< f.txt", ("whole", ["f.txt"], [])),
    ("tee 01>& f.txt", (None, [], ["f.txt"])),
    # fd 1 opened for reading is neither stdin nor a write destination.
    ("cat 01< f.txt", (None, [], [])),
])
def test_scan_reads_a_redirect_fd_by_value(command, expected):
    assert scan(command) == expected


@pytest.mark.parametrize("command,expected", [
    ("cat 2> f.txt", (None, [], ["f.txt"])),
    ("cat 2>&1", (None, [], [])),
    ("tee >&2", (None, [], [])),
])
def test_scan_keeps_non_fd_one_and_zero_redirections(command, expected):
    """An fd of 2 writes its target; a duplication books no file."""
    assert scan(command) == expected
