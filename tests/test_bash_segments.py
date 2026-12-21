"""Read/write-target scanning of fd-prefixed redirects.

A redirect's fd prefix is read by VALUE, not by spelling: bash ignores
leading zeros, so `01>&` is fd 1 and `00<` is fd 0.
"""
from __future__ import annotations

from claudit_shell import scan
import pytest


@pytest.mark.parametrize("command,expected", [
    ("cat < f.txt", ("whole", ["f.txt"], [])),
    ("cat 0< f.txt", ("whole", ["f.txt"], [])),
    ("tee 1>& f.txt", (None, [], ["f.txt"])),
    ("tee >& f.txt", (None, [], ["f.txt"])),
    # a zero-padded fd is read by value: `00<` is fd 0, so it IS an
    # input redirect and f.txt is booked as read.
    ("cat 00< f.txt", ("whole", ["f.txt"], [])),
    # `01>&` is fd 1, so it IS bash's stdout-to-file write of f.txt
    # (the un-folded spelling fell to the descriptor-target refusal and
    # dropped the whole command).
    ("tee 01>& f.txt", (None, [], ["f.txt"])),
    # fd 1 opened for reading is neither stdin nor a write destination.
    ("cat 01< f.txt", (None, [], [])),
])
def test_scan_reads_a_redirect_fd_by_value(command, expected):
    """The fd prefix is folded before the fd tests, so a zero-padded
    spelling books the target bash would."""
    assert scan(command) == expected


@pytest.mark.parametrize("command,expected", [
    ("cat 2> f.txt", (None, [], ["f.txt"])),
    ("cat 2>&1", (None, [], [])),
    ("tee >&2", (None, [], [])),
])
def test_scan_keeps_non_fd_one_and_zero_redirections(command, expected):
    """The fold narrows nothing away: an fd of 2 still writes its target
    and a duplication (`2>&1`, `>&2`) still books no file."""
    assert scan(command) == expected
