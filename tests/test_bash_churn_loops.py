"""Heredoc churn inside shell loops: a literal word list multiplies a body's lines, any other loop counts it once."""
from claudit_shell import scan
import pytest

from backend.bash_churn import bash_churn

BODY = "l1\nl2\nl3"


def _loop(header: str, body: str = BODY) -> str:
    return f"{header}; do\ncat > out_$f.txt <<EOF\n{body}\nEOF\ndone"


@pytest.mark.parametrize('header, expected', [
    pytest.param('for f in a b', (6, 0), id='two-words'), pytest.param('for f in a b c d', (12, 0), id='four-words'),
    pytest.param('for f in "a b" \'c d\'', (6, 0), id='quoted-spaces'), pytest.param('time for f in a b', (6, 0), id='timed'),
    pytest.param('time -p for f in a b', (6, 0), id='timed-posix'), pytest.param('x | time -- for f in a b', (6, 0), id='timed-options-end'),
    pytest.param('echo time for f in a b', (3, 0), id='time-as-an-argument'), pytest.param('for f in "rollout-*.jsonl" x', (6, 0), id='quoted-glob'),
    pytest.param('for f in', (0, 0), id='empty-list'), pytest.param('for f in $LIST', (3, 0), id='variable'),
    pytest.param('for f in "$@"', (3, 0), id='positional'), pytest.param('for f in *.py', (3, 0), id='glob'),
    pytest.param('for f in a $(ls)', (3, 0), id='substitution'), pytest.param('for f', (3, 0), id='implicit-args'),
    pytest.param('while read f', (3, 0), id='while'), pytest.param('until false', (3, 0), id='until'),
])
def test_loop_iteration_count(header, expected):
    assert bash_churn(_loop(header)) == expected


def test_nested_literal_loops_multiply():
    cmd = ("for a in 1 2; do\nfor b in x y z; do\n"
           "cat > f_$a$b <<EOF\nl1\nEOF\ndone\ndone")
    assert bash_churn(cmd) == (6, 0)


def test_only_the_heredoc_inside_the_loop_repeats():
    cmd = ("cat > before <<EOF\nb1\nEOF\n"
           "for f in a b c; do\ncat > $f <<EOF\nin1\nin2\nEOF\ndone\n"
           "cat > after <<EOF\na1\nEOF")
    assert bash_churn(cmd) == (1 + 3 * 2 + 1, 0)


@pytest.mark.parametrize("body,added", [
    ("for ((;;)) do cat > g <<E\nl1\nl2\nE\nbreak; done; cat > f <<E\nl1\nl2\nE", 8), ("while (y) do x; done; cat > f <<E\nl1\nl2\nE", 4),
    ("cat > f <<E\nl1\nl2\nE\nbreak", 2), ("cat > f <<E\nl1\nl2\nE\ny && break", 4), ("cat > f <<E\nl1\nl2\nE\ny ||\nbreak", 4),
    ("cat > f <<E\nl1\nl2\nE\nif y; then break; fi", 4), ("cat > f <<E\nl1\nl2\nE\ny || continue; break", 4), ("cat > f <<E\nl1\nl2\nE\necho break", 4), ("echo y > done; cat > f <<E\nl1\nl2\nE", 4),
])
def test_a_loop_writes_a_heredoc_in_each_pass_it_runs(body, added):
    assert bash_churn(f"for x in a b; do {body}\ndone") == (added, 0)


@pytest.mark.parametrize("command,added", [
    ("for x in a b; { HERE}", 4), ("for x in a b; { { y; }; HERE}; HERE", 6), ("for ((;;)) { HERE}; { HERE}", 4), ("for x in a b; { HEREbreak; }", 2),
    ("for x in a b; do HEREexit; done; HERE", 4), ("for x in a b; do HEREexit $?; done", 2), ("for x in a b; do HEREbreak 1; done", 2), ("for x in a b; do HEREecho exit; done", 4),
    ("for x in a b; do HEREy || exit; done", 4), ("for x in a b; do HEREif y; then exit; fi; done", 4), ("for x in a b; do HERE(exit); done", 4), ("for x in a b; do HEREy || continue; exit; done", 4),
    ("for y in 1 2; do HEREfor x in a b; do HEREbreak 2; done; done", 4), ("for y in 1 2; do for x in a b; do HEREbreak 1; done; done", 4), ("for z in 1 2; do for y in 1 2; do for x in a b; do HEREbreak 2; done; z; done; done", 4),
    ("for z in 1 2; do for y in 1 2; do { for x in a b; do HEREexit; done; }; done; done", 2), ("for y in 1 2; do for x in; do exit; done; HEREdone", 4), ("for y in 1 2; do for x in a b; do HEREexit; done | z; done", 4),
    ("for y in 1 2; do (for x in a b; do HEREexit; done); done", 4), ("for y in 1 2; do z && for x in a b; do HEREexit; done; done", 4), ("for y in 1 2; do if z; then w; for x in a b; do HEREexit; done; fi; done", 4),
    ("for y in 1 2; do case $y in 1) z; for x in a b; do HEREexit; done;; esac; done", 4), ("for y in 1 2; do for x in a b; do HEREexit; done; z || continue; done", 4), ("for y in 1 2; do { y || continue; }; HEREbreak; done", 4), ("for y in 1 2; do HEREwhile z; do exit; done; done", 4),
])
def test_an_exit_or_a_break_ends_the_loops_around_it(command, added):
    assert bash_churn(command.replace("HERE", "cat > f <<E\nl1\nl2\nE\n")) == (added, 0)


@pytest.mark.parametrize("command,added", [("x=1; HERE", 0), ("x=; HERE", 2), ("HERE", 2), ("for x in a '' ''; do HERE; done", 4)])
def test_a_default_bash_does_not_run_writes_nothing(command, added):
    command = command.replace("HERE", 'echo "${x:-"a $(cat > e <<E\nl1\nl2\nE\n)"}"')
    assert (bash_churn(command), scan(command, "/w")[2]) == ((added, 0), ["/w/e"] if added else [])


def test_a_do_that_is_an_argument_opens_no_loop():
    """`echo do` is a word, not the loop keyword."""
    cmd = "echo for x in a b do; cat > f <<EOF\nl1\nEOF"
    assert bash_churn(cmd) == (1, 0)


def test_the_session_loop_that_found_this():
    """Shape of the dispatch-brief loop: `${pair%%:*}` targets, a
    quoted word list whose words contain `*` and `/`, and a body that
    expands `$repo`. Two iterations, so twice the body."""
    body = "\n".join(f"line {i} $repo" for i in range(26))
    cmd = ("S=/tmp/s; mkdir -p $S/a $S/b\n"
           'for pair in "codex:codexmeter:rollout-*.jsonl (x/y)" "kimi:kimimeter:K"; do\n'
           "key=${pair%%:*}; rest=${pair#*:}; repo=${rest%%:*}\n"
           f"cat > $S/merge-$key/brief.md <<EOF\n{body}\nEOF\n"
           "done; ls $S/merge-*/")
    assert bash_churn(cmd) == (52, 0)


@pytest.mark.parametrize("close,expected", [
    # A user-written stdin close, by fd value, unpairs the markers, so the loop counts once; `1<&-` closes no stdin.
    ("<&-", (2, 0)),
    ("0<&-", (2, 0)),
    ("00<&-", (2, 0)),
    ("1<&-", (4, 0)),
])
def test_a_stdin_close_in_a_loop_is_read_by_fd_value(close, expected):
    cmd = f"for x in W1 W2; do cat <<EOF > f.txt {close}\nl1\nl2\nEOF\ndone"
    assert bash_churn(cmd) == expected
