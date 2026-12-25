from __future__ import annotations

from claudit_shell import scan
import pytest


@pytest.mark.parametrize("command,expected", [
    ("(echo x > out.txt)", (None, [], ["/w/out.txt"])),
    ("(cd sub && cat a.py)", ("whole", ["/w/sub/a.py"], [])),
    ("(cat a.py; cat b.py) > c.txt", ("whole", ["/w/a.py", "/w/b.py"], ["/w/c.txt"])),
    ("cat a.py && (echo y > o.txt)", ("whole", ["/w/a.py"], ["/w/o.txt"])),
    ("(cd /sub && cat a.py); cat b.py", ("whole", ["/sub/a.py", "/w/b.py"], [])),
    # The unspaced `((` is an arithmetic command and books nothing; the pair spaced apart is a nested subshell.
    ("( ( echo x > deep.txt ) )", (None, [], ["/w/deep.txt"])),
    ("( ( ( echo x > deepest.txt ) ) )", (None, [], ["/w/deepest.txt"])),
    ("( (cat a.py) )", ("whole", ["/w/a.py"], [])),
    ("( (cat a.py) ) > c.txt", ("whole", ["/w/a.py"], ["/w/c.txt"])),
    ("((x > y))", (None, [], [])),
    # With an undoubled close Bash reads it again as a nested subshell, and the tail redirect runs.
    ("((x) > wide.txt)", (None, [], ["/w/wide.txt"])),
    ("((cat a.py) > c.txt)", ("whole", ["/w/a.py"], ["/w/c.txt"])),
    # So it does at a doubled close when the expression holds an unmatched `)`.
    ("((cat a.py); (echo y > f.txt))", ("whole", ["/w/a.py"], ["/w/f.txt"])),
    ("((echo hi); echo y > f.txt)", (None, [], ["/w/f.txt"])),
    ("((x); y)", (None, [], [])),
    # A balancing expression is arithmetic whatever it holds, and never touches a file.
    ("((x > y ; z))", (None, [], [])),
    ("(( (x) ; y ))", (None, [], [])),
    ("((x > y && z))", (None, [], [])),
    # A redirect behind it still runs: Bash opens the target before the evaluation.
    ("((x)) > wide.txt", (None, [], ["/w/wide.txt"])),
    ("(( echo x > o.txt )) > wide.txt", (None, [], ["/w/wide.txt"])),
    ("((x)) >| wide.txt", (None, [], ["/w/wide.txt"])),
    ("((x)) &> wide.txt", (None, [], ["/w/wide.txt"])),
    ("((x)) &>> wide.txt", (None, [], ["/w/wide.txt"])),
    ("((x)) < in.txt", (None, [], [])),
    ("( (cat a.py); echo x > b.txt )", ("whole", ["/w/a.py"], ["/w/b.txt"])),
    ("{ cat f.py; }", ("whole", ["/w/f.py"], [])), ("case x in x) cat a.py | head;; *) cat b.py;; esac", ("slice", ["/w/a.py", "/w/b.py"], [])), ("case x in x) cat a.py;; esac < in.txt", ("whole", ["/w/a.py"], [])),
    ("{ (cd /x && cat f.py); cat g.py; }", ("whole", ["/x/f.py", "/w/g.py"], [])),
    ("(cat a.py) | head -c 1", ("slice", ["/w/a.py"], [])),
    ("(cat a.py) < in.txt", ("whole", ["/w/a.py", "/w/in.txt"], [])),
])
def test_subshell_and_group_commands_are_scanned(command, expected):
    """A `( …)` is scanned like a `{ …; }` group, but its `cd` stays inside."""
    assert scan(command, "/w") == expected


@pytest.mark.parametrize("command", [
    "(cat a.py",            # unclosed group books nothing
    "(cat a.py) foo",       # words after the close: not a redirect
    "(echo x) < in.txt",    # a non-reading group takes no stdin input
    # In arithmetic, spaced or not, `>` is a comparison.
    "(( echo x > o.txt ))",
    "(( x + 1 ))",
    "((x)) foo",            # words after the arithmetic close: no parse
])
def test_subshell_refusals_stay_conservative(command):
    assert scan(command, "/w") == (None, [], [])


@pytest.mark.parametrize("depth,expected", [
    (32, (None, [], ["/w/f.txt"])),
    (33, (None, [], [])),
])
def test_nested_capture_depth_bound(depth, expected):
    # Unspaced captures would be arithmetic as groups, so they drive the bound here.
    command = "echo x > f.txt"
    for k in range(depth):
        command = f"d{k}=$(" + command + ")"
    assert scan(command, "/w") == expected


@pytest.mark.parametrize("depth,expected", [
    (32, (None, [], ["/w/f.txt"])),
    (33, (None, [], [])),
])
def test_nested_group_depth_bound(depth, expected):
    command = "echo x > f.txt"
    for _ in range(depth):
        command = "( " + command + " )"
    assert scan(command, "/w") == expected


def test_deeply_nested_groups_stay_bounded():
    assert scan("(" * 100_000 + ")" * 100_000, "/w") == (None, [], [])
