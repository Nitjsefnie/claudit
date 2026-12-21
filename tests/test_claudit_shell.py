"""claudit_shell's contract as a module; what it counts is tested in test_bash_churn*.py."""
from __future__ import annotations

from typing import Any, cast

import claudit_shell
import pytest

from backend.bash_churn import _python_scan, bash_churn

HEREDOC = "python3 - <<'PY'\nbody\nPY"


@pytest.fixture(name="bind")
def _bind():
    yield claudit_shell.bind
    claudit_shell.bind(_python_scan)


@pytest.mark.parametrize("call,args", [
    (claudit_shell.churn, (None,)), (claudit_shell.churn, (b"ls",)), (claudit_shell.churn_survives_error, ("ls", None)),
    (claudit_shell.churn_survives_error, (None, "")), (claudit_shell.churn_survives_error, ("ls",)), (claudit_shell.bind, (None,)),
])
def test_arguments_are_checked(call, args):
    with pytest.raises(TypeError):
        cast(Any, call)(*args)


@pytest.mark.parametrize("answer", [None, (1, 0, ()), (1, 0, (), 1), ("1", 0, (), False), (1, None, (), False)])
def test_an_answer_of_another_shape_is_refused(bind, answer):
    bind(lambda source: answer)
    with pytest.raises(TypeError):
        claudit_shell.churn(HEREDOC)


def test_an_exception_of_the_python_reader_reaches_the_caller(bind):
    def reader(source):
        raise KeyboardInterrupt(source)

    bind(reader)
    with pytest.raises(KeyboardInterrupt, match="body"):
        claudit_shell.churn(HEREDOC)
    bind(lambda source: (1 << 80, 0, (), False))
    with pytest.raises(OverflowError):
        claudit_shell.churn(HEREDOC)


@pytest.mark.parametrize("text", ["é", "\u4e2d", "\U0001f600", "\ud800"])
def test_text_of_every_width_reaches_the_reader_unchanged(bind, text):
    seen = []
    bind(lambda source: (seen.append(source), (2, 1, (), False))[1])
    assert claudit_shell.churn(f"python3 - <<'PY'\n{text}\nPY\necho {text} > {text}") == (3, 1)
    assert seen == [text]


@pytest.mark.parametrize("command,expected", [
    ("printf 'a\\n' > f\x00", (0, 0)),
    ("x" * 1_000_001 + "; echo a > f", (0, 0)),
    ("echo a > f; " + "x" * 999_988, (1, 0)),
    ("echo a \u00b2> f", (0, 0)),
    ("curl -O 'http://[bad/x'", (0, 0)),
    ("curl -O http://example.test/a/..", (0, 0)),
    ("echo a > f\u3000g", (0, 0)), ("# only a comment", (0, 0)), ("echo a > f # > g", (1, 0)),
    ("echo \"a\\\nb\" > f", (0, 0)),
    ("echo ${x'y} '}' > f", (1, 0)), (r"printf 'a\nb\n' > `f \`g; echo x > y\``; echo `h", (2, 0)),
    ("echo {1..3} > f", (0, 0)), ("echo {a..c..-2} > f", (0, 0)), ("echo {1.3}{a..}{-}{a..b.}{1..2..} > f", (1, 0)),
    (r"printf 'a\nb\n' > f\$A", (2, 0)), (r"""printf "\$a\nb\n" > f""", (2, 0)), (r"""printf "\`a\nb\n" > f""", (1, 0)),
    ("printf 'a\nb\n' >", (0, 0)), ("printf 'a\nb\n' > f 0> g", (2, 0)), ("ls 0> f", (0, 0)), ("ls 3>&1 > f", (1, 0)),
    ("{ echo a; } > f; { echo b; } > g", (0, 0)), ("echo a; } > f {", (0, 0)), ("{ echo a > f", (0, 0)), ("{ echo a; { echo b; } > f", (0, 0)),
    ("ls { echo a; } > f", (0, 0)), ("{ echo a; } b > f", (0, 0)), ("cat <<E > ''\na\nE", (0, 0)), ("cat <<E >\na\nE", (0, 0)),
    ("cat <<9 > f\na\nb\n9", (0, 0)), ("cat <<'E > f\na\nb\nE", (0, 0)), ("xgit apply <<E\n+a\nE", (0, 0)),
])
def test_text_at_the_edge_of_the_grammar(command, expected):
    assert bash_churn(command) == expected


@pytest.mark.parametrize("command,expected", [
    ("sed -i 5,d f", (1, 0)), ("sed -i 5,7d f", (0, 0)), ("sed -i 's/a/b' f", (1, 0)), (r"sed -i 's//b\nc/' f", (1, 0)),
    ("sed -i 's/a/b/;p' f", (1, 0)), (r"sed -i '1a a\nb;p' f", (1, 0)), ("sed -i saabac f", (1, 0)), ("sed --bogus a > f", (1, 0)),
    (r"echo -e 'a\nb\' > f", (1, 0)), (r"echo -e 'a\nb\cc' > f", (2, 0)), (r"printf 'a\nb%' > f", (1, 0)),
    (r"printf 'a\nb\q' > f", (1, 0)), (r"printf -- 'a\nb\n' > f", (2, 0)), ("cp --bogus a b", (0, 0)), ("cp a", (0, 0)),
    ("cp -t d", (0, 0)), ("install -d a b", (0, 0)), ("install -m 600 a b", (1, 0)), ("install -m 600 /dev/null b", (0, 0)),
    ("rsync a :b:c", (0, 0)), ("rsync a C:/x", (1, 0)), (r"rsync a '\\host\share:x'", (1, 0)), (r"rsync a '\\?\x:y'", (1, 0)),
    (r"rsync a '\\h:x'", (0, 0)), ("rsync -n a b", (0, 0)), ("tar -tf a -C b", (0, 0)), ("unzip -l a -d b", (0, 0)),
    ("curl -o f", (0, 0)), ("curl http://h/x", (0, 0)), ("wget x", (0, 0)), ("wget file:/a/b", (1, 0)), ("git clone", (0, 0)),
    ("git clone '*'", (0, 0)), ("git checkout a", (0, 0)), ("git checkout -p -- a", (0, 0)), ("gcc --version -o x", (0, 0)),
    ("perl -pi -c x y", (0, 0)), ("rustfmt --check x", (0, 0)), ("git restore -S x", (0, 0)),
])
def test_what_a_command_line_declares(command, expected):
    assert bash_churn(command) == expected


@pytest.mark.parametrize("target,error,expected", [
    ("d/e/f.py", "mkdir: cannot create directory 'd/e/': File exists", False),
    ("d/e/f.py", "mkdir: cannot create directory 'd/x': File exists", True),
    ("d/e/f.py", "mkdir: cannot create directory '' and cannot create directory `d//", False),
    ("/r/f", "mkdir: cannot create directory '/'", False), ("d/e/", "ls: q: Permission denied", False),
    ("d/e/", "fine", True), ("aabaac", "aabaabaac: cannot create", False), ("aabaac", "aabaaba: cannot create", True),
    ("f", "f\u2028a: Permission denied", True), ("f", "cannot create directory", True),
])
def test_which_write_an_error_reports(target, error, expected):
    command = f"mkdir -p d/e && cat > {target} <<E\nx\nE\npython3 y"
    assert claudit_shell.churn_survives_error(command, error) is expected


def test_nested_loop_counts_do_not_overflow():
    loops = "for x in a b c d e f g h; do " * 60
    added, deleted = bash_churn(loops + "cat > f <<E\nl1\nl2\nE\n" + "done; " * 60)
    assert added >= 2 ** 40 and deleted == 0
