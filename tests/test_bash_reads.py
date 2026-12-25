from __future__ import annotations

from itertools import product
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

from claudit_shell import scan
import pytest

from backend.bash_churn import bash_churn


_SANITIZED = "asan" in os.environ.get("LD_PRELOAD", "")
_CPU_LIMIT = 60.0 if _SANITIZED else 5.0


def _run_limited_python(code: str, input_text: str = "", *,
                        args: tuple[str, ...] = (),
                        timeout: float = 120.0) -> subprocess.CompletedProcess[str]:
    """Run scanner regressions with a hang guard and Linux memory ceiling, which AddressSanitizer cannot start under."""
    run_options: dict[str, Any] = {
        "input": input_text,
        "text": True,
        "capture_output": True,
        "timeout": timeout,
    }
    if sys.platform.startswith("linux") and not _SANITIZED:
        def set_memory_limit() -> None:
            import resource  # pylint: disable=import-outside-toplevel

            limit = 768 * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_AS, (limit, limit))

        run_options["preexec_fn"] = set_memory_limit

    try:
        completed = subprocess.run(
            [sys.executable, "-c", code, *args],
            check=False,
            **run_options,
        )
    except subprocess.TimeoutExpired:
        pytest.fail(f"child process hang guard tripped after {timeout:g} seconds")
    return completed


@pytest.mark.parametrize("program", ["cp", "mv", "install -m 644"])
@pytest.mark.parametrize("operands,expected", [
    pytest.param('src.txt a{b,c}', ['/work/ac/src.txt', '/work/ac/ab'], id="brace-0"),
    pytest.param('src.txt a{1..3}', [], id="brace-1"),
    pytest.param('src.txt {a..z..2}', [], id="brace-2"),
    pytest.param("src.txt a{b,'c'}", ['/work/ac/src.txt', '/work/ac/ab'], id="brace-3"),
    pytest.param('src.txt {dest}', ['/work/{dest}'], id="brace-4"),
    pytest.param('src.txt a{dest}b', ['/work/a{dest}b'], id="brace-5"),
    pytest.param("src.txt '{a,b}'", ['/work/{a,b}'], id="brace-6"),
    pytest.param('src.txt "{1..3}"', ['/work/{1..3}'], id="brace-7"),
    pytest.param('src.txt a\\{b,c\\}', ['/work/a{b,c}'], id="brace-8"),
    pytest.param('src.txt {a\\,b}', ['/work/{a,b}'], id="brace-9"),
    pytest.param('src.txt )', [], id="brace-10"),
    pytest.param('source.txt dest/.', ['/work/dest/source.txt'], id="terminal-dot"),
    pytest.param('source.txt dest/..', ['/work/source.txt'], id="terminal-dotdot"),
    pytest.param('-T source.txt dest/.', [], id="no-target-directory-0"),
    pytest.param('-T source.txt dest/..', [], id="no-target-directory-1"),
    pytest.param('-T source.txt dest/', [], id="no-target-directory-2"),
    pytest.param('-T source.txt .', [], id="no-target-directory-3"),
    pytest.param('-T source.txt ..', [], id="no-target-directory-4"),
])
def test_copy_destination_spellings(program, operands, expected):
    assert scan(f"{program} {operands}", "/work")[2] == expected


@pytest.mark.parametrize("command,expected", [
    ("mkdir -p /tmp/a && echo {a,b}", ["/tmp/a"]),
    ("cp a.{s,t} dir/", ["/tmp/dir/a.s", "/tmp/dir/a.t"]),
    ("mkdir -p /tmp/a && cp -p /e/x.{s,t} /tmp/a/",
     ["/tmp/a", "/tmp/a/x.s", "/tmp/a/x.t"]),
    ("cp a.{a..z} dir/", ["/tmp/dir"]),
    ("cp a.{$x,y} dir/", ["/tmp/dir"]),
    ("cp $x.{s,t} dir/", ["/tmp/dir"]),
    ('cp "$x"{s,t} dir/', ["/tmp/dir"]),
    ("cp a.{s*,t} dir/", ["/tmp/dir"]),
    ("S=source; cp $S.{s,t} dir/", ["/tmp/dir/source.s", "/tmp/dir/source.t"]),
    ("cp a.{s,t}{1,2} dir/",
     ["/tmp/dir/a.s1", "/tmp/dir/a.s2", "/tmp/dir/a.t1", "/tmp/dir/a.t2"]),
    ("cp a.{s,{t,u}} dir/", ["/tmp/dir/a.s", "/tmp/dir/a.t", "/tmp/dir/a.u"]),
    ("cp a.{s,'t,u'} dir/", ["/tmp/dir/a.s", "/tmp/dir/a.t,u"]),
    ("cp a.{s,'$literal'} dir/", ["/tmp/dir/a.s", "/tmp/dir/a.$literal"]),
    (r"cp a.{s,\*} dir/", ["/tmp/dir/a.s", "/tmp/dir/a.*"]),
    ("cp a.{s,t} -t dir", ["/tmp/dir/a.s", "/tmp/dir/a.t"]),
    ("mkdir -p /tmp/a; cp a.{a..z} dir/; mkdir last", ["/tmp/a", "/tmp/dir", "/tmp/last"]),
    ("cp a.{s,t} 'literal{dir}'/", ["/tmp/literal{dir}/a.s", "/tmp/literal{dir}/a.t"]),
    ("mkdir {one,two}", ["/tmp/one", "/tmp/two"]),
    ("cp a" + "{s,t}" * 20 + " dir/", ["/tmp/dir"]),
    ("mkdir " + "{a,b}" * 9, []), ("mkdir " + "{a,a}" * 8, ["/tmp/aaaaaaaa"]),
    ('D={a,b}; mkdir "$D"', ["/tmp/{a,b}"]),
    ('D={a,b}; cp source "$D"', ["/tmp/{a,b}"]),
    ('D={a,b}; mkdir "$D"; echo {x,y}', ["/tmp/{a,b}"]),
    ('D={a,b} E=destination; mkdir "$D" "$E"', ["/tmp/{a,b}", "/tmp/destination"]),
    ("mkdir D={a,b}", ["/tmp/D=a", "/tmp/D=b"]),
    ('export D={a,b}; mkdir "$D"', ["/tmp/b"]),
    ("gh repo clone o/r /tmp/d", ["/tmp/d"]),
    ("gh repo clone o/r", ["/tmp/r"]),
    ("gh repo clone https://example.test/o/r.git", ["/tmp/r"]),
    ("gh repo clone --branch topic o/r checkout", ["/tmp/checkout"]),
    ("gh repo clone o/r -- --branch main ignored", ["/tmp/r"]),
    ("gh repo clone o/r checkout -- --depth 1 ignored", ["/tmp/checkout"]),
    ("gh repo clone o/r -- $UNKNOWN", ["/tmp/r"]),
    ("cd elsewhere; gh repo clone o/r checkout", ["/tmp/elsewhere/checkout"]),
    ("gh repo view o/r", []),
    ("gh repo clone --unknown o/r", []),
])
def test_brace_expansion_write_targets(command, expected):
    assert scan(command, "/tmp")[2] == expected


@pytest.mark.parametrize("quote", ["", '"'])
@pytest.mark.parametrize("inner,expected", [
    ("mkdir {one,two}", ["/tmp/one", "/tmp/two"]),
    ("mkdir -p /tmp/a && echo {a,b}", ["/tmp/a"]),
    ("cat input.txt; mkdir {one,two}", ["/tmp/one", "/tmp/two"]),
    ("D={a,b}; mkdir $D", ["/tmp/{a,b}"]),
    ("gh repo clone o/r", ["/tmp/r"]),
])
def test_brace_recovery_in_captured_substitutions(inner, expected, quote):
    command = f"d={quote}$({inner}){quote}"
    assert scan(command, "/tmp") == (None, [], expected)
    assert bash_churn(command) == (0, 0)


def test_brace_target_scan_preserves_unknown_heredoc_repeat_count():
    command = "echo {x,y}; for i in a b; do cat > out <<EOF\none\ntwo\nEOF\ndone"
    assert scan(command, "/tmp")[2] == ["/tmp/out"]
    assert bash_churn(command) == (2, 0)


@pytest.mark.parametrize("command,cwd,expected", [
    *[pytest.param(command, '/work', expected, id=f"recorded-{n}") for n, (command, expected) in enumerate([
        ("DIR=/work; sed -i 's/a/b/' $DIR/file.txt", ['/work/file.txt']), ('DIR=/work; cp source.txt "$DIR/file.txt"', ['/work/file.txt']),
        ('DIR=/work; install -m 644 source.txt $DIR/file.txt', ['/work/file.txt']), ('DIR=/work; mv source.txt $DIR/file.txt', ['/work/file.txt']),
        ('DIR=dest; cp -t "$DIR" source.txt', ['/work/dest/source.txt']), ('DIR=dest; install --target-directory="$DIR" source.txt', ['/work/dest/source.txt']),
        ('DIR=dest; mv -t "$DIR" source.txt', ['/work/dest/source.txt']), ('SRC=source.txt; cp $SRC dest/', ['/work/dest/source.txt']),
        ("DIR=dest; cp source.txt '$DIR/file.txt'", ['/work/$DIR/file.txt']), ("DIR=dest; sed -i 's/a/b/' '$DIR/file.txt'", ['/work/$DIR/file.txt']),
        ("DIR=dest; cp -t '$DIR' source.txt", ['/work/$DIR/source.txt']), ('cp source.txt "$UNKNOWN/file.txt"', []), ("sed -i 's/a/b/' $UNKNOWN/file.txt", []), ('cp -t $UNKNOWN source.txt', []),
        ('DIR=$UNKNOWN; cp source.txt $DIR/file.txt', []), ('DIR=/old; DIR=$UNKNOWN; mv source.txt $DIR/file.txt', []),
        ('DIR=\'$LITERAL\'; cp source.txt "$DIR/file.txt"', ['/work/$LITERAL/file.txt'])])],
    pytest.param("FILES='a.md b.md'; sed -i 's/a/b/' $FILES", '/work', [], id="quoted-or-ambiguous-0"),
    pytest.param('FILES="a.md b.md"; sed -i \'s/a/b/\' "$FILES"', '/work', ['/work/a.md b.md'], id="quoted-or-ambiguous-1"),
    pytest.param("DEST='a b'; cp source.txt $DEST", '/work', [], id="quoted-or-ambiguous-2"),
    pytest.param('DEST="a b"; cp source.txt "$DEST"', '/work', ['/work/a b'], id="quoted-or-ambiguous-3"),
    pytest.param("DEST='a b'; install -t $DEST source.txt", '/work', [], id="quoted-or-ambiguous-4"),
    pytest.param('DEST="a b"; install -t "$DEST" source.txt', '/work', ['/work/a b/source.txt'], id="quoted-or-ambiguous-5"),
    pytest.param("DEST='a b'; mv source.txt prefix${DEST}suffix", '/work', [], id="quoted-or-ambiguous-6"),
    pytest.param('DEST="a b"; mv source.txt prefix"${DEST}"suffix', '/work', ['/work/prefixa bsuffix'], id="quoted-or-ambiguous-7"),
    pytest.param("FILES='a.md\tb.md'; sed -i 's/a/b/' $FILES", '/work', [], id="quoted-or-ambiguous-8"),
    pytest.param("FILES='a.md\nb.md'; sed -i 's/a/b/' $FILES", '/work', [], id="quoted-or-ambiguous-9"),
    pytest.param("IFS=,; DEST='a,b'; cp source.txt $DEST", '/work', [], id="quoted-or-ambiguous-10"),
    pytest.param("IFS=$UNKNOWN; DEST='a,b'; cp source.txt $DEST", '/work', [], id="quoted-or-ambiguous-11"),
    pytest.param('IFS=,; DEST="a,b"; cp source.txt "$DEST"', '/work', ['/work/a,b'], id="quoted-or-ambiguous-12"),
    pytest.param("EXTRA='-t elsewhere'; cp source.txt $EXTRA final", '/work', [], id="quoted-or-ambiguous-13"),
    pytest.param('EXTRA=$UNKNOWN; cp source.txt $EXTRA final', '/work', [], id="quoted-or-ambiguous-14"),
    pytest.param("EMPTY=''; cp source.txt $EMPTY final", '/work', [], id="quoted-or-ambiguous-15"),
    pytest.param("cp source.txt 'literal space.txt'", '/work', ['/work/literal space.txt'], id="quoted-or-ambiguous-16"),
    pytest.param('DEST="a b"; cp source.txt \'$DEST\'', '/work', ['/work/$DEST'], id="quoted-or-ambiguous-17"),
    pytest.param("S=/tmp/s && cat > $S/f.py <<'EOF'\nx\nEOF", '/repo', ['/tmp/s/f.py'], id="assignment-and"),
    pytest.param("S=/tmp/s; cat > ${S}/f.py <<'EOF'\nx\nEOF", '/repo', ['/tmp/s/f.py'], id="assignment-semicolon"),
    pytest.param("S=/tmp/s cat > $S/f.py <<'EOF'\nx\nEOF", '/repo', [], id="assignment-prefix"),
])
def test_variable_write_operands(command, cwd, expected):
    assert scan(command, cwd)[2] == expected


@pytest.mark.parametrize("body,expected", [
    pytest.param("for path in ['a.md','b.md']:\n    open(path,'w').write(text)", ['/work/a.md', '/work/b.md'], id="literal-path-0"),
    pytest.param("for path in ('a.md','b.md'):\n    alias=path\n    p=Path(alias)\n    p.write_text(text)", ['/work/a.md', '/work/b.md'], id="literal-path-1"),
    pytest.param("for path in paths:\n    open(path,'w').write(text)", [], id="literal-path-2"),
    pytest.param("path='old.md'\nfor path in paths:\n    open(path,'w').write(text)\nopen(path,'w').write(text)", [], id="literal-path-3"),
    pytest.param("for path in ['a.md']:\n    path=unknown\n    open(path,'w').write(text)", [], id="literal-path-4"),
    pytest.param("for path in ['a.md']:\n    def unused():\n        open(path,'w').write(text)", [], id="literal-path-5"),
    pytest.param("for path in ['a.md']:\n    if Path(path).exists():\n        Path(path).write_text(text)", ['/work/a.md'], id="literal-path-6"),
    pytest.param("p='a.md'; alias=p; p=unknown\nopen(alias,'w').write(text)", ['/work/a.md'], id="literal-path-7"),
    pytest.param("p='a.md'\nimport unknown as p\nopen(p,'w').write(text)", [], id="literal-path-8"),
    pytest.param("for p in ['a.md']:\n    import unknown as p\n    open(p,'w').write(text)", [], id="literal-path-9"),
    pytest.param("for p in ['a.md']:\n    alias=p\n    with open(alias,'w') as handle:\n        handle.write(text)", ['/work/a.md'], id="literal-path-10"),
    pytest.param("p='old.md'\nfor item in ['a.md','b.md']:\n    open(p,'w')\n    p=item", ['/work/old.md', '/work/a.md'], id="body-binding-0"),
    pytest.param("p='old.md'\nfor item in ('a.md','b.md'):\n    alias=p\n    open(alias,'w')\n    p=item", ['/work/old.md', '/work/a.md'], id="body-binding-1"),
    pytest.param("p='old.md'\nfor item in ['a.md','b.md']:\n    open(p,'w')\n    if unknown:\n        p=item", ['/work/old.md'], id="body-binding-2"),
    pytest.param("p='old.md'\nfor item in ['a.md','b.md']:\n    open(p,'w')\n    p=unknown", ['/work/old.md'], id="body-binding-3"),
    pytest.param("for p in ['a.md']:\n    if (p := 'b.md'):\n        open(p,'w')\n    else:\n        open(p,'w')", [], id="condition-literal"),
    pytest.param("for p in ['a.md']:\n    if (p := unknown):\n        open(p,'w')\n    else:\n        open(p,'w')", [], id="condition-unknown"),
    pytest.param("for p in " + repr([f"{idx}.md" for idx in range(1000)]) + ":\n    open(p,'w')", [], id="flat-count-bound"),
    pytest.param("".join("    " * depth + "for p in ['a.md','b.md']:\n" for depth in range(10)) + "    " * 10 + "open(p,'w')", [], id="nesting-depth-bound"),
    ("p='old.md'\nfor item in ['a.md','b.md']:\n    open(p,'w')\n    continue\n    p='unreachable.md'", ["/work/old.md"]),
    ("p='old.md'\nfor item in ['a.md','b.md']:\n    open(p,'w')\n    p=item\n    continue\n    p='unreachable.md'", ["/work/old.md", "/work/a.md"]),
    ("p='old.md'\nfor item in ['a.md','b.md']:\n    open(p,'w')\n    p=item\n    break\n    p='unreachable.md'", ["/work/old.md"]),
    ("p='old.md'\nfor item in ['a.md','b.md']:\n    open(p,'w')\n    if unknown:\n        continue\n        p='unreachable.md'", ["/work/old.md"]),
    ("p='old.md'\nfor item in ['a.md','b.md']:\n    open(p,'w')\n    with manager():\n        continue\n        p='unreachable.md'", ["/work/old.md"]),
    ("p='old.md'\nfor item in ['a.md','b.md']:\n    open(p,'w')\n    try:\n        break\n    finally:\n        p='unreachable.md'", ["/work/old.md"]),
])
def test_python_literal_path_iterations(body, expected):
    assert scan("python3 - <<'PY'\n" + body + "\nPY", "/work")[2] == expected


@pytest.mark.parametrize("command,expected", [
    ("cp src.txt dst.txt", ["/work/dst.txt"]),
    ("cp a.txt b.txt dest/", ["/work/dest/a.txt", "/work/dest/b.txt"]),
    ("cp src.txt dest", ["/work/dest"]),
    ("cp -t dest src.txt", ["/work/dest/src.txt"]),
    ("cp --target-directory=dest a.txt", ["/work/dest/a.txt"]),
    ("cp -T src.txt dst.txt", ["/work/dst.txt"]),
    ("cp --suffix=.bak src.txt dst.txt", ["/work/dst.txt"]),
    ("cp --no-preserve mode src.txt dst.txt", ["/work/dst.txt"]),
    ("cp -vt dest src.txt", ["/work/dest/src.txt"]),
    ("cp -t '$DIR' src.txt", ["/work/$DIR/src.txt"]),
    ("cp -t dest", []),
    ("cp --unknown value src.txt dst.txt", []),
    ("cp *.txt dest/", []),
    ('cp src.txt "$OUT"', []),
    ("cp src.txt '$OUT'", ["/work/$OUT"]),
    ("install -o postgres -g postgres -m 0400 src.dump dst.dump", ["/work/dst.dump"]),
    ("install --owner postgres --group=postgres --mode=0400 -t dest src.dump", ["/work/dest/src.dump"]),
    ("install -d directory", []),
    ("install --strip-program striptool -m0400 src.txt dst.txt", ["/work/dst.txt"]),
    ("install --directory dir.txt", []),
    ("mv README.new.md README.md", ["/work/README.md"]),
    (r"printf 'a\n' > README.new.md; mv README.new.md README.md", ["/work/README.new.md", "/work/README.md"]),
    ("mv -t dest src.txt", ["/work/dest/src.txt"]),
    ("perl -pi -e 's/old/new/g' file.ts", ["/work/file.ts"]),
    ("perl -i.bak -pe 's/old/new/g' README", ["/work/README"]),
    ("perl -i -I lib/ -M Foo -e 's/a/b/' VERSION", ["/work/VERSION"]),
    ("perl -pe 's/old/new/g' file.ts", []),
    (r"sed -i '311a !tests/docs/\ntests/docs/*\n!tests/docs/*.ts' .gitignore", ["/work/.gitignore"]),
    ("sed -i -e 's/a/b/' README VERSION", ["/work/README", "/work/VERSION"]),
    ("sed -i --expression='s/a/b/' README", ["/work/README"]),
    ("sed -i -f program.sed README", ["/work/README"]),
    ("sed -i -- 's/a/b/' README", ["/work/README"]),
    ("printf x > README", ["/work/README"]),
    (r'printf x > "\$OUT"', ["/work/$OUT"]),
    ("printf x 2> errors.txt", ["/work/errors.txt"]),
    ("echo '>' example.txt", []),
    ("cd /other && mv a.md README.md", ["/other/README.md"]),
    *[pytest.param(f"{command} {redirect}", [f"/work/{path}"], id=f"input-or-fd-{n}") for n, ((command, path), redirect) in enumerate(product(
        [("cp src.txt dst.txt", "dst.txt"), ("install -m 644 src.txt dst.txt", "dst.txt"), ("mv README.new.md README.md", "README.md"),
         ("sed -i 's/a/b/' README", "README"), ("perl -pi -e 's/a/b/' README", "README")], ["2>&1", "< input.txt", "0<&3", "<&-", "3< input.txt", "2>&-"]))],
    *[pytest.param(f"{command} '2>&1'", ["/work/2>&1"], id=f"quoted-fd-{n}") for n, command in enumerate(
        ["cp src.txt", "install -m 644 src.txt", "mv src.txt", "sed -i 's/a/b/'", "perl -pi -e 's/a/b/'"])],
    pytest.param('cp src.txt dst.txt > log.txt 2>&1 < input.txt', ['/work/log.txt', '/work/dst.txt'], id="combined-file-input-fd"),
    *[pytest.param("cp src.txt dst.txt " + redirect, [], id=f"refused-redirect-{redirect}") for redirect in ["<>", "><", "2>&", "<", ")"]],
])
def test_explicit_write_destinations(command, expected):
    assert scan(command, "/work")[2] == expected


@pytest.mark.parametrize("command,expected", [
    pytest.param('cat backend/parse.py', ('whole', ['/repo/backend/parse.py']), id="whole-0"),
    pytest.param('less /etc/hosts', ('whole', ['/etc/hosts']), id="whole-1"),
    pytest.param('cat a.py b.py', ('whole', ['/repo/a.py', '/repo/b.py']), id="whole-2"),
    pytest.param('grep -n TODO notes.md', ('slice', ['/repo/notes.md']), id="slice-0"),
    pytest.param("sed -n '1,200p' backend/schema.sql", ('slice', ['/repo/backend/schema.sql']), id="slice-1"),
    pytest.param('head -n 50 out.log', ('slice', ['/repo/out.log']), id="slice-2"),
    pytest.param('tail -20 build.txt', ('slice', ['/repo/build.txt']), id="slice-3"),
    pytest.param("awk '{print $1}' data.csv", ('slice', ['/repo/data.csv']), id="slice-4"),
    *[pytest.param(command, (None, []), id=name) for command, name in (
        ('wc -l backend/parse.py', "measurement-wc"), ('ls -la backend/', "listing"), ('stat backend/parse.py', "metadata-stat"), ('git log --oneline -5', "git-log"), ('python3 script.py', "opaque-script"))],
    pytest.param("grep -n 'a\\|b\\|c' backend/parse.py", ('slice', ['/repo/backend/parse.py']), id="quoted-alternation"),
    pytest.param("grep -e config.py -n TODO notes.md", ('slice', ['/repo/notes.md']), id="value-flag-argument-is-not-a-file"),
    pytest.param("D=backend; grep -n x $D/parse.py", ('slice', ['/repo/backend/parse.py']), id="variable-assigned-in-the-same-command"),
    pytest.param("cat a.py; g() { head b.py; }; g; cat c.py", ('whole', ['/repo/a.py']), id="function-call-reads-nothing"),
])
def test_content_read_classification(command, expected):
    kind, reads, _ = scan(command, "/repo")
    assert (kind, reads) == expected


@pytest.mark.parametrize("command,expected", [
    *[pytest.param(command, (None, [], ['/repo/foo.py']), id=name) for command, name in (
        ("sed -i 's/a/b/' foo.py", "in-place"), ("sed -i.bak -e 's/a/b/' foo.py", "backup-expression"), ("sed --in-place 's/a/b/' foo.py", "long-in-place"), ("sed -i -n 's/a/b/p' foo.py", "in-place-quiet"))],
    pytest.param("sed 's/a/b/' foo.py", ('slice', ['/repo/foo.py'], []), id="script-with-slashes"),
    pytest.param("cat *.py", (None, [], []), id="unexpanded-glob"),
    pytest.param("grep TODO src.py > out.txt", ('slice', ['/repo/src.py'], ['/repo/out.txt']), id="redirect-is-a-write"),
    pytest.param("cat a.py >> log.txt", ('whole', ['/repo/a.py'], ['/repo/log.txt']), id="append-redirect"),
    pytest.param("cat a.py | tee copy.py", ('whole', ['/repo/a.py'], ['/repo/copy.py']), id="tee"),
    pytest.param("cat 'unterminated.py", (None, [], []), id="unbalanced-quote-yields-nothing"),
    pytest.param("cat a.py a.py", ('whole', ['/repo/a.py'], []), id="duplicate-paths-collapse"), pytest.param("for x in a; do :; done; true & cd s; cat r.txt | head", ('slice', ['/repo/s/r.txt'], []), id="walked-pipeline-read"),
    pytest.param("python3 x.py >/dev/null 2>&1", (None, [], []), id="null-sink-redirect"),
    pytest.param("bash -c 'cat a.py' && sudo grep x b.py", ('slice', ['/repo/a.py', '/repo/b.py'], []), id="nested-and-wrapped-reads"),
    pytest.param("cat $1/x.py > $OUT/y.py", (None, [], []), id="runtime-variable-paths-name-no-file"),
    pytest.param("A0=xy A1=$A0$A0 A2=$A1$A1 A3=$A2$A2; cat $A3/x", ('whole', ['/repo/xyxyxyxyxyxyxyxy/x'], []), id="short-chained-assignment-expansion"),
    pytest.param("cat > f.py <<'EOF'\n\"\"\"Rebuild INDEX.md from a/b.txt. Run os.path.dirname.\"\"\"\nEOF\n", (None, [], ['/repo/f.py']), id="heredoc-body-is-not-scanned"),
])
def test_read_and_write_classification(command, expected):
    assert scan(command, "/repo") == expected


@pytest.mark.parametrize("command,expected", [
    pytest.param("python3 - <<'PY'\nopen('out.md', 'w').write('x')\nPY\n", ['/repo/out.md'], id="open-write"),
    pytest.param("python3 - <<'PY'\nwith open('out.md', mode='a') as fh:\n    fh.write('x')\nPY\n", ['/repo/out.md'], id="open-append-keyword"),
    pytest.param("python3 - <<'PY'\nimport pathlib\npathlib.Path('out.md').write_text('x')\nPY\n", ['/repo/out.md'], id="pathlib"),
    pytest.param("python3 - <<'PY'\nfrom pathlib import Path\np = Path('/abs/out.md')\np.write_text(p.read_text().replace('a', 'b'))\nPY\n", ['/abs/out.md'], id="path-replace"),
    pytest.param("python3 - <<'PY'\np = 'out.md'\nt = open(p).read()\nopen(p, 'w').write(t)\nPY\n", ['/repo/out.md'], id="path-binding"),
    pytest.param("python3 - <<'PY'\nprint(open('in.md').read())\nPY\n", [], id="read-only"),
    pytest.param('python3 -c "open(\'gen.txt\',\'w\').write(\'x\')"', ['/repo/gen.txt'], id="dash-c"),
    pytest.param(".venv/bin/python - <<'PY'\np = 'backend/x.py'; t = open(p).read()\nopen(p, 'w').write(t)\nPY\n", ['/repo/backend/x.py'], id="interpreter-path"),
    pytest.param("python3 - <<'PY'\ndef sub(path, old, new):\n    t = open(path).read(); assert old in t\n    open(path, 'w').write(t.replace(old, new))\n"
                 "sub('a/x.md', 'old', 'new')\nsub('a/y.md', 'old', 'new')\nPY\n", ["/repo/a/x.md", "/repo/a/y.md"], id="helper-with-literal-paths"),
])
def test_python_write_targets(command, expected):
    assert scan(command, "/repo")[2] == expected


def _stdin_script(path: str) -> str:
    return f"python3 - <<'PY'\nopen('{path}','w')\nPY\n"


@pytest.mark.parametrize("command,expected", [
    ("uv run " + _stdin_script("/o/f"), ["/o/f"]),
    ("cd s && uv run --no-sync --python 3.12 python -c \"open('a','w')\"", ["/w/s/a"]),
    ("uv run -p 3.12 --project d --with a --with b --with-requirements r --extra e --frozen --offline --no-project --isolated "
     + _stdin_script("a"), ["/w/a"]),
    ("uv run cd s; touch a; uv sync; uv run pytest > o", ["/w/a", "/w/o"]),
    ("uv run --directory d " + _stdin_script("a"), []),
    ("uv run --directory d touch a; uv pip install touch b", []), ("uv venv v; $L a; sed -i 's/a.wait()/b/' f; touch k", ["/w/f", "/w/k"]),
    ("ssh host uv run " + _stdin_script("a"), []),
])
def test_uv_run_wraps_the_command_behind_its_options(command, expected):
    assert scan(command, "/w")[2] == expected


@pytest.mark.parametrize("command,expected", [
    (f'v="$({_stdin_script("/o/s")})"', ["/o/s"]),
    (f'{_stdin_script("t.py")}v="$({_stdin_script("/o/s")})"', ["/w/t.py", "/o/s"]),
    (_stdin_script("t.py") + "git commit -m \"$(cat <<'EOF'\nit's (a \"b\nEOF\n)\" && touch k", ["/w/t.py", "/w/k"]),
    (f'cd s; echo "a $({_stdin_script("1")}) $(cd t; {_stdin_script("2")})"$({_stdin_script("3")})"$({_stdin_script("4")})"; {_stdin_script("5")}',
     ["/w/s/1", "/w/s/t/2", "/w/s/3", "/w/s/4", "/w/s/5"]),
    (f'a="$({_stdin_script("1")})" b="$(echo "$(uv run {_stdin_script("2")})")"; {_stdin_script("3")}', ["/w/1", "/w/2", "/w/3"]),
    (f'gh pr create --title "a b" --body "$(python3 - "$x y" {_stdin_script("a").removeprefix("python3 - ")})"', ["/w/a"]),
    ("v=\"$(python3 -c \"open('a','w')\")\"; echo \"$(python3 -c 'print(\"\\n\", open(\"b\",\"w\"))')\"", ["/w/a", "/w/b"]),
    ('echo "($(grep "a > b" f) lines)" > o; touch "$(touch a)/$(touch b)"', ["/w/o", "/w/a", "/w/b"]),
    (f'ssh host "$({_stdin_script("a")})"', ["/w/a"]),
    (f'ssh host "{_stdin_script("a")}"', []),
    (f'v="$(ssh host "cd s && {_stdin_script("a")}")"', []),
    (f"echo '$({_stdin_script('a')})'", []),
    (f'echo "\\$({_stdin_script("a")})"', []),
    ('echo "${x:-$(touch a)}"', []), (': ${x:-"$(touch a)"}; echo "${x:-${y}$(touch b)}"', []), ('echo "${y}$(touch a)"', ["/w/a"]),
    (': ${x:-${y}$(touch a) $(touch b)} ${x:-${y}"$(touch c)"}; touch k', ["/w/k"]), (': ${x:-"${y}"}"$(touch a)" \\${"$(touch b)"', ["/w/a", "/w/b"]),
    ('echo "${x:-"$(touch a)$(touch b)"}$(touch c)"; echo "${x:-"b"}$(touch d)"', ["/w/c", "/w/d"]),
    ('x=1; echo "${x:-"$(date)"$(touch e)}"', []), ('echo "${x:-"$(date)"$(touch e)}$(touch b)"$(touch c)', ["/w/b", "/w/c"]),
    ('echo "${x:-"${y:-"$(date)"$(touch e)}$(touch f)"}"', []), ('echo "${x:-"$(date)"}"$(touch b)', ["/w/b"]), ('echo "${x:-"$(date)${y}$(touch a)"}"$(touch b)', ["/w/b"]),
])
def test_quoted_substitutions_run_where_they_stand(command, expected):
    assert scan(command, "/w")[2] == expected


@pytest.mark.parametrize("command,expected", [
    ('echo "$(echo "see #12")" && \\\n  touch k', ["/w/k"]), ('v="$(echo "see #1" && \\\n  touch a)"; touch k', ["/w/a", "/w/k"]),
    ('v="$(grep "it\'s" f; \\\n  touch a)"; touch k', ["/w/a", "/w/k"]), ('v="$(x # "it\'s"\n touch a)" && \\\n touch k', ["/w/a", "/w/k"]),
    ('v="$(echo "$((1+2)) #" \'"\' "#" \\\n > a)"#b && \\\n touch k', ["/w/a", "/w/k"]),
    ('v="$(case x in x) echo "a b";; esac)" && \\\n touch k', ["/w/k"]), ('v="$(cat <<\'E\'\nit\'s\\\nE\n)" && \\\n touch k', ["/w/k"]),
    ('v="$(cat <<\\E\nit\'s\nE\n)" && \\\n touch k', ["/w/k"]), ("bash -c 'v=\"$(echo \"see #1\")\" && \\\n touch k'", ["/w/k"]),
    ('v="' + "$( (" * 20 + "x" + ") )" * 20 + '" && \\\n touch k', ["/w/k"]),
])
def test_a_continued_command_books_what_its_one_line_form_does(command, expected):
    assert scan(command, "/w")[2] == scan(command.replace(" \\\n", " "), "/w")[2] == expected


@pytest.mark.parametrize("command,cwd,expected", [
    pytest.param("cat 'C:/Users/Sample/f.py'", 'D:\\other', ('whole', ['C:\\Users\\Sample\\f.py'], []), id="whole-path-0"),
    pytest.param("cat 'C:\\Users\\Sample\\f.py'", 'D:\\other', ('whole', ['C:\\Users\\Sample\\f.py'], []), id="whole-path-1"),
    pytest.param("cat 'C:/Users/Sample/f.py'", '/work', ('whole', ['C:\\Users\\Sample\\f.py'], []), id="whole-path-2"),
    pytest.param("cat 'C:/Users/Sample/./pkg/../f.py'", '', ('whole', ['C:\\Users\\Sample\\f.py'], []), id="whole-path-3"),
    pytest.param("cat 'src/f.py'", 'C:/Users\\Sample/work', ('whole', ['C:\\Users\\Sample\\work\\src\\f.py'], []), id="whole-path-4"),
    pytest.param("cat 'src\\f.py'", 'C:\\work', ('whole', ['C:\\work\\src\\f.py'], []), id="whole-path-5"),
    pytest.param("cat '..\\f.py'", 'C:\\work\\pkg', ('whole', ['C:\\work\\f.py'], []), id="whole-path-6"),
    pytest.param("cat 'C:\\work\\README'", 'D:\\other', ('whole', ['C:\\work\\README'], []), id="whole-path-7"),
    pytest.param("cat 'src\\README'", 'C:\\work', ('whole', ['C:\\work\\src\\README'], []), id="whole-path-8"),
    pytest.param("cat 'C:f.py'", 'C:\\work', ('whole', ['C:\\work\\f.py'], []), id="whole-path-9"),
    pytest.param("cat 'D:f.py'", 'C:\\work', ('whole', ['D:f.py'], []), id="whole-path-10"),
    pytest.param('cat /etc/hosts', 'C:\\work', ('whole', ['/etc/hosts'], []), id="whole-path-11"),
    pytest.param('cat /c/Users/Sample/f.py', 'C:\\work', ('whole', ['/c/Users/Sample/f.py'], []), id="whole-path-12"),
    pytest.param('cat //server/share/f.py', '/work', ('whole', ['//server/share/f.py'], []), id="whole-path-13"),
    pytest.param('cat pkg/../f.py', '/work', ('whole', ['/work/f.py'], []), id="whole-path-14"),
    pytest.param("cat 'pkg\\f.py'", '/work', ('whole', ['/work/pkg\\f.py'], []), id="whole-path-15"),
    pytest.param("cat '\\\\server\\share\\pkg\\..\\f.py'", 'C:\\work', ('whole', ['\\\\server\\share\\f.py'], []), id="whole-path-16"),
    pytest.param('cat f.py', '\\\\server\\share\\work', ('whole', ['\\\\server\\share\\work\\f.py'], []), id="whole-path-17"),
    pytest.param("cat '\\\\?\\C:\\work\\.\\f.py'", 'D:\\work', ('whole', ['\\\\?\\C:\\work\\.\\f.py'], []), id="whole-path-18"),
    pytest.param("grep 'word\\b' 'src\\f.py'", 'C:\\work', ('slice', ['C:\\work\\src\\f.py'], []), id="pattern-and-operand-backslashes"),
    pytest.param("grep 'C:\\Users\\Sample' docs.txt", '/work', ('slice', ['/work/docs.txt'], []), id="windows-pattern-posix-cwd"),
    pytest.param("grep 'C:\\Users\\Sample' docs.txt", 'C:/work', ('slice', ['C:\\work\\docs.txt'], []), id="windows-pattern-windows-cwd"),
    *[pytest.param(command, r'C:\work', (None, [], []), id=f"windows-no-expansion-{n}") for n, command in enumerate(
        [r"cat C:/work/*.py", r'cat "C:/work/$MISSING/f.py"', r'sed -i "s/a/b/" "$MISSING/f.py"', r'cp f.py "$MISSING/out.py"'])],
    pytest.param('cd "C:/Users/Sample/project" && sed -i "s/a/b/" pkg/f.py', r'C:\Users\Sample\project',
                 (None, [], [r'C:\Users\Sample\project\pkg\f.py']), id="windows-cd-keeps-recorded-cwd"),
])
def test_target_resolution_uses_recorded_path_flavor(command, cwd, expected):
    assert scan(command, cwd) == expected


@pytest.mark.parametrize("program", ["cp", "mv", "install -m 644"])
@pytest.mark.parametrize("operands,cwd,expected", [
    pytest.param("'D:\\src\\f.py' out/", 'C:\\work', 'C:\\work\\out\\f.py', id="source-flavor-0"),
    pytest.param("'src\\f.py' 'out\\'", 'C:\\work', 'C:\\work\\out\\f.py', id="source-flavor-1"),
    pytest.param("'D:\\src\\f.py' 'C:\\out\\'", 'C:\\work', 'C:\\out\\f.py', id="source-flavor-2"),
    pytest.param("'src\\f.py' out/", '/work', '/work/out/src\\f.py', id="source-flavor-3"),
    pytest.param("f.py '\\\\server\\share'", 'C:\\work', '\\\\server\\share\\f.py', id="source-flavor-4"),
    pytest.param("file.py '\\\\?\\C:\\out\\'", 'C:\\work', '\\\\?\\C:\\out\\file.py', id="device-drive"),
    pytest.param("file.py '\\\\?\\UNC\\server\\share\\out\\'", 'C:\\work', '\\\\?\\UNC\\server\\share\\out\\file.py', id="device-unc"),
    pytest.param("file.py '\\\\?\\C:\\out\\.\\'", 'C:\\work', '\\\\?\\C:\\out\\.\\file.py', id="verbatim-dot"),
    pytest.param("file.py '\\\\server\\share\\out\\'", 'C:\\work', '\\\\server\\share\\out\\file.py', id="unc"),
    pytest.param("file.py '/work/out/'", 'C:\\work', '/work/out/file.py', id="posix-destination"),
])
def test_copy_destinations_use_path_flavor(program, operands, cwd, expected):
    assert scan(program + " " + operands, cwd)[2] == [expected]


@pytest.mark.parametrize("command,cwd,expected", [
    pytest.param('cd "$MISSING" && cat f.py', 'C:/work', (None, [], []), id="unknown-cd-relative-read"),
    pytest.param('cd "C:/work/$MISSING" && cat f.py', 'C:/work', (None, [], []), id="partial-cd-relative-read"),
    pytest.param('cd "$MISSING" && cp f.py out/', 'C:/work', (None, [], []), id="unknown-cd-relative-write"),
    pytest.param('cd "$MISSING" && cat "C:/known/f.py"', 'D:/work', ('whole', ['C:\\known\\f.py'], []), id="unknown-cd-absolute-read"),
    pytest.param("echo x > ~/f.txt; tee ~/a | sed -i s/x/y/ ~/b; cp f ~/c; mkdir ~u/d; git clone u ~/e; D=~/g; touch $D/h",
                 '/w', (None, [], []), id="tilde-targets"),
    pytest.param("echo x > '~/f.txt'", '/w', (None, [], ['/w/~/f.txt']), id="quoted-tilde-target"),
    pytest.param("cd ~ && touch a; cd /w; cd ~/x && touch b; cd /w; cd && touch c; cd /w; cd -; touch d", '/w', (None, [], []), id="home-and-previous-cd"),
    pytest.param("cd - && touch /abs/a", '/w', (None, [], ['/abs/a']), id="previous-cd-absolute-write"),
    pytest.param("python3 -c \"open('a.txt','w')\" && cd sub && true", '/w', (None, [], ['/w/a.txt']), id="dash-c-before-cd"),
    pytest.param("python3 - <<'PY'\nopen('h.txt','w')\nPY\ncd sub && python3 -c \"open('c.txt','w')\"; cd ..; python3 -c \"open('c.txt','w')\"", '/w', (None, [], ['/w/h.txt', '/w/sub/c.txt', '/w/c.txt']), id="scripts-at-their-cwd"),
    pytest.param("echo \"<<A\nopen('x.txt','w')\nA\n\"; python3 - <<'PY'\nprint(1)\nPY", '/w', (None, [], []), id="quoted-heredoc-opener-unpairs-scripts"),
    pytest.param("python3 - <&-; cd a; python3 - <<'PY'\nopen('h.txt','w')\nPY\necho \"<<EOF\"\nEOF", '/w', (None, [], []), id="shifted-heredoc-marker"),
    pytest.param('D=x; echo a > "~/$D"', '/w', (None, [], ['/w/~/x']), id="quoted-tilde-with-variable"),
    pytest.param("cd -P x && touch a; cd /w; cd -L -- y && touch b", '/w', (None, [], ['/w/x/a', '/w/y/b']), id="cd-options-keep-cwd"),
    pytest.param("cd -@ x && touch a; cd /w; cd -- -P && touch b", '/w', (None, [], ['/w/-P/b']), id="cd-option-grammar"),
])
def test_targets_with_unknown_cwd_or_home(command, cwd, expected):
    assert scan(command, cwd) == expected


@pytest.mark.parametrize("command,expected", [
    pytest.param("if true; then touch a; fi; for f in x y; do touch $f; done", ['/w/a', '/w/x', '/w/y'], id="if-and-literal-loop"),
    pytest.param("sudo touch a; env A=1 touch b; time touch c; env > e", ['/w/a', '/w/b', '/w/c', '/w/e'], id="wrappers"),
    pytest.param("sudo -u r nice -n 5 timeout 9 nohup env -i -u X A=1 touch a; sudo -D /x touch b; time -o f touch c; nohup A=1 touch d", ['/w/a'], id="wrapper-options"),
    pytest.param("x=$(touch a) y=$(touch b); echo $(touch inner) > out", ['/w/a', '/w/b', '/w/inner', '/w/out'], id="substitutions"),
    pytest.param("tee $(pwd)/f; x=/a; x=$(echo b); touch $x", [], id="substitution-values-unknown"),
    pytest.param("bash -c \"echo x > f.txt\"; D=d; bash -c 'touch $D'; (cd s; bash -c 'touch a; cd ~ && touch b'; touch c); f=x; bash -c 'touch \"\\$f\"'; echo $(touch '$f')", ['/w/f.txt', '/w/s/a', '/w/s/c', '/w/$f'], id="bash-c"),
    pytest.param("for f in $L; do touch $f; done; for f in {a,b}; do touch $f; done; for g in a b; do touch $g; break; done; for h in a; do touch $h; done", ['/w/a'], id="unknown-loop-words"),
    pytest.param("if true; then :; cd s; else cd /w; fi; touch k; cd /w; until cd s; do cd ..; done; touch k; cd /w; if x; then cd s; fi; touch a; cd /w; while x; do cd s; done; touch b; cd /w; if x; then cd s; else touch d; fi; cd /w; if x; then f() { :; }; cd s; fi; touch e", [], id="uncertain-cd"),
    pytest.param("for d in a b; do cd $d; touch f; done; touch g; cd /w; for d in s do; do cd $d; done; touch h; cd /w; for d in s t; do :; 'done'; cd $d; done; touch m; cd /w; f=a; { f=b; } > $f.log; { cd s; }; touch n", ['/w/a/f', '/w/a/b/f', '/w/a/b/g', '/w/s/do/h', '/w/s/t/m', '/w/s/n'], id="certain-loop-cd"),
    pytest.param("for d in a; do cd $d; done > log; touch f", ['/w/log', '/w/a/f'], id="compound-redirect-at-opening-cwd"),
    pytest.param("f=a; for f in b c; do :; done > $f.log; D=s; for x in b; do D=t; done > $D/o.txt; for y in b; do :; done > $y.log", [], id="loop-redirect-expands-before-body"),
    *[pytest.param(command, expected, id=f"pipe-or-background-{n}") for n, (command, expected) in enumerate([
        ("{ cd s; } && touch k &", ['/w/s/k']), ("{ cd s; touch a; } && touch k & touch z", ['/w/s/a', '/w/s/k', '/w/z']), ("echo x && { cd s; } && touch k & touch z", ['/w/s/k', '/w/z']), ("for d in s; do cd $d; done && touch k &", ['/w/s/k']), ("echo | for d in /x; do cd $d; done; touch k", ['/w/k']), ("echo | { cd /x; }; touch k", ['/w/k']), ("echo | { f=/x/y; }; touch $f", []), ("for x in a; do :; done; true | cd /x; touch k", ['/w/k']), ("for x in a; do :; done; echo | cd /x && touch k", ['/w/k']),
        ("{ :; }; if true; then cd s; fi && touch k & touch z", ['/w/z']), ("cd s && for d in t; do cd $d; done & touch k", ['/w/k']), ("{ cd s; } && for d in t; do cd $d; done & touch k", ['/w/k']), ("{ for d in s; do cd $d; done; } & touch k", ['/w/k']), ("echo |\nfor d in s; do cd $d; done; touch n", ['/w/n']), ("for x in a; do :; done; true | f=/x/y; touch $f", []), ("for x in a; do :; done; true |& cd /x; touch k", ['/w/k']), ("for x in a; do :; done; true | f=x; cd /x; touch $f", []), ("for d in a b; do touch $d; cd s & done", ['/w/a', '/w/b']), ("for d in a b; do touch $d; cd s &\ndone", ['/w/a', '/w/b']),
        ("cd s & for f in k; do touch $f; done", ['/w/k']), ("cd s & if true; then touch k; fi", ['/w/k']), ("f=y & for g in a; do touch $f; done", []), ("f=/y & for g in a; do touch $f; done", []), ("{ cd s; } >o & touch k", ['/w/o', '/w/k']), ("{ cd s; } 2>/dev/null & touch k", ['/w/k']), ("{ cd s; } >o | cat; touch k", ['/w/o', '/w/k']), ("for d in a b; do touch x$f; f=q & done", []), ("for d in a b; do touch $d; { cd s; } & done", ['/w/a', '/w/b']), ("timeout 60 pytest 2>&1 | tee /tmp/out.log", ['/tmp/out.log']), ("sudo apt-get install x 2>&1 | tee /tmp/apt.log", ['/tmp/apt.log']), ("for x in a; do :; done; ls | grep x; cat > /abs/f <<EOF\nz\nEOF", ['/abs/f']), ("f=/a; true | cat; echo $(touch $f/k; touch /b/m)", ['/a/k', '/b/m']), ("git commit -m 'fix for a bug' | tail -1; touch stamp", ['/w/stamp']), ("for x in a; do :; done; echo z | tee m.log; touch k", ['/w/m.log', '/w/k']), ("for x in a; do :; done; f=q; true & touch x$f", ['/w/xq']), ("for d in s t; do cd $d; touch m & done; touch k", ['/w/s/m', '/w/s/t/m', '/w/s/t/k']), ("for f in a b; do touch $f & done; touch c$f", ['/w/a', '/w/b', '/w/cb']), ("{ cd s; } && touch k & touch z", ['/w/s/k', '/w/z']), ("shopt -s lastpipe; true | { cd s; }; touch k", []), ("if cd s & then touch a; fi; touch b", ['/w/a', '/w/b']), ("f=a; while f=b | x; do cd s & done; touch k; touch x$f", ['/w/k'])])],
    *[pytest.param(command, expected, id=f"unopened-structure-{n}") for n, (command, expected) in enumerate([("g2() { if false; then cd s; fi; touch k; }; g2; touch k2", []), ("cd s; g2() { true & touch k; }; cd t; g2", []), ("cd s; g2() { true | touch k; }; cd t; g2", []), ("f=q; g2() { while false; do f=n; done; touch x$f; }; g2; touch z$f", []), ("g2() { if true; then cd s; fi > o; touch k; }; g2; touch k2", []), ("g2() { for x in a b; do cd s; done; touch k; }; g2; touch k2", []), ("if :; then :; fi; { cd s; f() { :; } > x; }; touch k", ['/w/s/k']), ("for x in a; do :; done; { cd s; f() { :; } > x; } > o; touch k", ['/w/o', '/w/s/k']), ("for x in a; do :; done; { cd s; f() { :; } > x; } > /abs/o; touch k", ['/abs/o', '/w/s/k']), ("if :; then :; fi; { cd s; coproc { while :; do :; done; } > x; }; touch k", []), ("if :; then :; fi; { cd s; coproc { :; } > x; }; touch k", []), ("if :; then :; fi; coproc for x in a; { cd s; }; touch k", []), ("v=$(cd s; fd() case y in y) cd t;; esac); touch k", ['/w/k']), ("v=$(function fd case y in y) cd t;; esac); touch k", ['/w/k']), ("v=$(function fd ( ) case y in y) cd t;; esac); touch k", ['/w/k']), ("v=$(coproc case y in y) cd t;; esac); touch k", ['/w/k']), ("v=$(coproc N case y in y) cd t;; esac); touch k", ['/w/k']), ("function g\n{ true; cd s; touch k; }; touch /abs/k; if :; then :; fi", ['/abs/k']), ("g()\n{ :; cd s; }; if :; then touch k /abs/k; fi", ['/w/k', '/abs/k']), ("case y in y) cd s; coproc case x in x) touch a /abs/a;; esac;; esac; touch k /abs/k", ['/abs/a', '/abs/k']), ("case x in x) f() { cd s; };; y) touch a;; esac; touch k /abs/k", ['/w/a', '/w/k', '/abs/k']), ("true && \\\n case x in x) cd s;; esac; touch k /abs/k", ['/abs/k'])])],
    *[pytest.param(command, expected, id=f"function-{n}") for n, (command, expected) in enumerate([
        ("g() { if true; then :; fi; }; touch k", ['/w/k']), ("g() { cd s; touch m; }; touch a; g; touch k /abs/k", ['/w/a', '/abs/k']), ("g() { cd s; }; (g; touch a); touch k; x=$(g; touch b); touch j; g | cat; touch c /abs/c", ['/w/k', '/w/j', '/abs/c']), ("f=q; g() { f=n; }; touch x$f; g; touch y$f", ['/w/xq']), ("g() { touch \"$1\"; } > r; touch k; g a; touch j", ['/w/k']), ("run() { \"$@\"; }; run cd s; touch k", []), ("g() { touch a; }; if x; then g() { touch b; }; fi; g; touch k", []), ("g() { cd s; }; export -f g; bash -c 'g; touch k'; touch j", ['/w/j']), ("g() { touch m; }; bash -c 'g; touch k /abs/k'; touch j", ['/abs/k', '/w/j']), ("function g\n{ touch m; }\ntouch k; g; touch j /abs/j", ['/w/k', '/abs/j']), ("g() if true; then cd s; fi; touch k /abs/k", ['/abs/k']), ("g() if true; then cd /b; fi; (cd /a; g; touch k)", []), ("g() { cd /b; }; (cd /a; true | true; g; touch k)", []), ("g() { cd /b; }; (cd /a; true; g; touch k); touch j", ['/w/j']), ("g()\n( touch m )\ntouch k", ['/w/k']), ("g () ( cd s; touch m ) > o; cd t; touch k; g; touch j", ['/w/t/k']), ("function g ( cd s; touch m ); touch k; g; touch j", ['/w/k']), ("function g() { touch m; }; touch k; time g; touch j", ['/w/k']), ("g( ) # c\n\n{ touch m; }; touch k; ! \\g; touch j", ['/w/k']), ("g() { { touch a; }; h() { touch b; }; for x in c; do touch $x; done; }; touch k; h; touch j", ['/w/k']), ("g() { cp() { touch c; }; }; touch k; cp a b", ['/w/k']), ("for f in a b; do g() { touch $f; }; touch $f; g; touch k; done", ['/w/a']), ("for f in a b; do function g { touch $f; }; touch $f; done; while x; do h() { :; }; done; touch k", ['/w/a', '/w/b', '/w/k']), ("for f in a b; do a=(); touch $f; done", ['/w/a', '/w/b']),
        ("x=$(g() { touch m; }; g); (cp() { :; }); touch k; cp a b; touch j", ['/w/k']), ("g() { touch m; } | x; g; touch /abs/k", ['/abs/k']), ("g() { touch m; } | g; touch /abs/k", ['/abs/k']), ("g() { touch m; } & g; touch /abs/k", ['/abs/k']), ("x | g() { touch m; }; g; touch /abs/k", ['/abs/k']), ("x | { g() { touch m; }; }; g; touch /abs/k", ['/abs/k']), ("g() { touch m; } && x | y & g; touch /abs/k", ['/abs/k']), ("g() { coproc { cd s; }; touch a; }; touch k /abs/k", ['/abs/k']), ("g() { for ((;;)) { cd s; }; touch m; }; touch /abs/k", ['/abs/k']), ("'g'() { cd s; }; touch k /abs/k", ['/abs/k']), ("export() { :; }; f=a; export f=b; touch $f", []), ("{ g() (touch a) }; touch k /abs/k", ['/w/k', '/abs/k']), ("g() ((1)); touch k", ['/w/k']), ("g()\n((1)); if :; then touch k /abs/k; fi", ['/abs/k']), ("g() { cd s; }; f=a; f=b g > $f.o 2>&1; touch k $f; g > o", ['/w/a.o']), ("g() { cd s; }; f=q; f=n \"g\"; touch /abs/x$f", []), ("f=q; g() { :; }; f=n touch y$f; touch /abs/x$f; touch k", ['/w/yq', '/abs/xq', '/w/k']), ("c=g; g() { cd s; }; c=h $c; touch k", []), ("c=g; o=p; g() { touch $f; }; f=b $c > $o.o; h=x touch j", ['/w/p.o']), ("g() { cd s; }; > o f=b g; touch k", ['/w/o']), ("g() { :; }; f=a; a+=1 f=b sudo touch $f; touch k", ['/w/a', '/w/k']), ("g() { cd s; }; > o 2>&1 g; touch k", ['/w/o']), ("g() { :; }; > o 2>&1; < <(x) g; touch k", []), ("g() { :; }; < r > o touch a; touch k", ['/w/o', '/w/a', '/w/k']),
        ("g() { :; }; <<P python3 - <<Q\nopen('a','w')\nP\nopen('b','w')\nQ", ['/w/b']), ("g() { :; }; a=(x \"$y\"); touch k; a+=(x \"$1\"); touch j", ['/w/k', '/w/j']), ("g() { cd s; }; true && \\\n g; touch k", []), ("true && \\\n g() { cd /b; }; (cd /a; g; touch k)", []), ("g() { :; }; builtin cp a b; touch k", ['/w/k']), ("g() { cd s; }; c=g; $c; touch k", []), ("g() { :; }; c=cd; $c s; touch k; builtin $c t; touch j", ['/w/s/k', '/w/s/t/j']), ("g() { :; }; $c; touch k", []), ("g() { :; }; ~/bin/x; [ -f x ]; [[ -f y ]]; touch k", ['/w/k']), ("g() { :; }; command $c s; touch k", []), ("g() { eval \"$1\"; }; g 'cd s'; touch k", []), ("g() { cd s; }; env g; command g; sudo g; nohup g; timeout 5 g; builtin g; touch k", ['/w/k']), ("g() { :; }; g <(x); touch k", []), ("if x; then cd() { :; }; fi; cd s; touch k /abs/k", ['/abs/k']), ("read() { :; }; f=x; read f; touch $f", []), ("g() { cd s; }; x && g; touch k /abs/k", ['/abs/k']), ("g() { cd s; }; case x in x) g;; y) touch a;; esac; touch k", []), ("f=a; g() { read f; }; x | g; touch $f", []), ("a() { b; }; b() { exit; }; for d in s t; do cd $d; touch m; a; done", ['/w/s/m']), ("f=q; b=0; declare f b=1; touch x$f; touch x$b", ['/w/xq']), ("f=a; run() { \"$@\"; }; run read f <<< b; touch /abs/x$f", []), ("run() { \"$@\"; }; { run cd s; } > o; x | run; touch k /abs/k", ['/abs/k']), ("g() { cd s; }; bash -c 'cd /a; g() { :; }; touch /a/k; g; touch k; h() { touch /b/m; }; h'; touch j", ['/a/k', '/w/j']), ("{ g() { (touch a) }; touch m; }; cd s; g", ['/w/m']), ("{ g() { (( 1 )) }; touch m; }; cd s; g", ['/w/m']), ("for i in 1 2; do g; g() { cd s; }; done; touch j", []), ("while [ ! -e x ]; do g && touch x; g() { cd s; }; done; touch j", []), ("g() { touch m; }; touch k", ['/w/k']), ("g; g() { cd s; }; touch k", []), ("true() { :; }; true; touch k", []), ("bash -c 'g() { cd s; }; g; touch k'; d=\"$(h() { cd s; }; h; touch j)\"", []), ("g() { :; }; for f in a b; do touch $f; g; done", ['/w/a']), ("g() { touch /abs/m; }; g", []), ("g() { :; }; eval x; touch k", []), ("g() { :; }; `c`; touch k", [])])],
    pytest.param("for f in a b; do touch $f; exit; done; for g in a b; do touch $g; return; done", [], id="loop-exit-or-return"),
    pytest.param("f=x; for i in $((f=2)); do :; done; touch $f", [], id="for-header-arithmetic"),
    pytest.param("f=a; if false; then f=b; fi; touch $f; g=a; while false; do g=b; done; touch $g; h=a; for x in $L; do h=b; done; touch $h; i=a; if x; then i=b; else touch $i; fi; if x; then for j in a; do :; done; fi; touch $j; for x in s t; do m=$x; done; touch $m", ['/w/t'], id="names-set-in-uncertain-bodies"),
    *[pytest.param(command, expected, id=f"case-{n}") for n, (command, expected) in enumerate([
        ("touch a; ! touch d; x=$(touch e; case $x in a) :;; esac); touch h", ['/w/a', '/w/d', '/w/e', '/w/h']), ("case cd in cd) touch a;; esac; touch k", ['/w/a', '/w/k']), ("case x in x) :;; esac; touch /abs/k", ['/abs/k']), ("case x in (x|y) cd s; touch a;; *) touch b; esac; touch k", ['/w/s/a', '/w/b']), ("case x in x) cd s;& y) touch a;; esac", []), ("case x in x) :;& y) touch a;; esac > o", ['/w/a', '/w/o']), ("case $(touch w) in *) :;; esac; touch k", ['/w/w', '/w/k']), ("case x in esac; touch k", ['/w/k']), ("f=a; case x in x) f=b;; y) touch $f;; esac; touch $f", []), ("x=$(case a in a) touch e;; esac); ( case a in a) cd s;; esac; ); touch k", ['/w/e', '/w/k']), ("case x in x) for f in a b; do touch $f; done;; esac", ['/w/a', '/w/b']), ("case x in x) touch a;\n touch b;;\n esac", ['/w/a', '/w/b']),
        ("case x in x) cd s;; esac; touch c", []), ("f=a; case x in x) f=b;; esac; touch $f", []), ("if true; then case x in x) cd s;; esac; fi; touch c", []), ("time -p case x in x) cd s;; esac; touch c", []), ("bash -c 'case x in x) cd s;; esac; touch c'", []), ("f=a; (case y in y) :;; esac; f=b); touch $f", ['/w/a']), ("case $x in a|esac) cd s;; (esac) touch b;; esac; touch /abs/g", ['/w/b', '/abs/g']), ("case x in x) cd s;; esac; python3 -c \"open('/abs/p','w')\"; python3 - <<'PY'\nopen('/abs/h','w')\nPY", ['/abs/p', '/abs/h']), ("f=a; case x in x) cd s & touch $f;; y) f=b | cd t; touch c;; esac; touch k", ['/w/a', '/w/c', '/w/k']), ("case x in x) f=b;& y) touch q$f;; esac", []), ("case x in x) cd s;;& y) touch a;; z) touch b;; esac", []), ("case x in x) cd s;;& y) :;; x) touch a;; esac", []), ("case x in x) :;;& y) :;; x) touch a;; esac", ['/w/a']), ("case x in x) cd s;; y) :;; x) touch a;; esac", ['/w/a']), ("case x in x) cd s;; y) :;& z) touch a;; *) touch b; esac", ['/w/b']), ("f=a; case x in x) touch $f;; esac > $f.log", ['/w/a', '/w/a.log']), ("cd s; case x in x) cd t; touch a;; esac & touch k; case x in x) cd t;; esac | cat; touch j", ['/w/s/t/a', '/w/s/k', '/w/s/j']), ("x && case y in y) cd s;; esac; touch k", []), ("x && case y in y) cd s & esac; touch k", ['/w/k']),
        ("case x\nin # c\n (x) # no;;\n touch a # ;; esac\n ;; # d\n\nesac # e\ntouch k", ['/w/a', '/w/k']), ("case \"$x\" \\\n in a | \\\n \"\") touch a;; \\\n esac; touch k", ['/w/a', '/w/k']), ("case in in in) touch a;; 'esac'|{) touch b;; ''|\\esac|'case') touch c;; esac; touch k", ['/w/a', '/w/b', '/w/c', '/w/k']), ("case x in x) case y in y) touch a;; esac esac; case z in z) (touch b) esac; case z in z) { touch c; } esac; case z in z) for f in d; do touch $f; done esac; touch k", ['/w/a', '/w/b', '/w/c', '/w/d', '/w/k']), ("case x$(case a in a) touch a;; esac)y$(touch b) in x) touch c;; esac; touch k", ['/w/a', '/w/b', '/w/c', '/w/k']), ("case x in x) if (true) then touch a; fi;; y) if [[ x && esac == y ]] then touch b; fi;; z) touch c;; esac; touch k", ['/w/a', '/w/b', '/w/c', '/w/k']), ("case x in x) v=( y\nesac\ncase ) esac; touch a;; y) echo { esac; touch /abs/b;; z) touch /abs/c;; esac; touch /abs/k", ['/w/a', '/abs/b', '/abs/c', '/abs/k']), ("case x in x) cat > h <<E ;;\n;; esac\nE\ny) touch b;; esac; touch k", ['/w/h', '/w/b', '/w/k']), ("for d in s t; do case $d in s) touch $d.x;; *) touch $d.y; esac; done; for f in a b; do case $f in a) break;; esac; touch $f; done; for f in a b; do case while in x) :;; *) touch $f; esac; done", ['/w/s.x', '/w/s.y', '/w/t.x', '/w/t.y', '/w/a', '/w/b']),
        ("touch a; case x in x) touch b;; esac; case x in @(a|x)) touch c;; esac; touch /abs/k", ['/w/a', '/w/b']), ("( touch a; case x in x) case $(touch b) in y z) :;; esac;; esac ); touch /abs/k", ['/w/a']), ("x=$(touch a; case x in x) touch b ); touch /abs/k", ['/w/a']), ("touch a; case x in x) touch b;;; esac; touch /abs/k", ['/w/a']), ("touch a; case x y in x) touch b;; esac; touch /abs/k", ['/w/a']), ("touch a; case x in x) touch b;; y", ['/w/a']), ("case y in x) cd s;; y) x || touch b;; esac", ['/w/b']), ("case x in x) for ((;;)); do touch a; break; done;; esac; touch k", ['/w/a', '/w/k']), ("case x in x) touch a; 'esac'; touch b;; esac; touch k", ['/w/a', '/w/b', '/w/k'])])],
    pytest.param("echo case; touch q; grep case f > o; for case in a; do :; done > p; echo x > case; touch r", ['/w/q', '/w/o', '/w/p', '/w/case', '/w/r'], id="case-not-in-command-position"),
    *[pytest.param(head + body + "<<'PY'\nopen('a','w')\nPY\n" + tail, [], id=f"skipped-scan-books-no-script-{n}") for n, (head, body, tail) in enumerate([
        ("echo $( $( $( $( " + ": " * 21846 + " ) ) ) ); ", "(cd s && python3 - ", ")"), ("echo " + "$( " * 33, "(cd s && python3 - ", ") " + " )" * 33), ("( " * 33, "(cd s && python3 - ", ") " + " )" * 33), ("( " * 32, "bash -c 'cd s; python3 - ' ", " )" * 32), ("echo " + "$( " * 32, "bash -c 'cd s; python3 - ' ", " )" * 32)])],
    pytest.param("cd s && sudo python3 -c \"open('a','w')\"", ['/w/s/a'], id="wrapped-script-tied"),
    pytest.param("env cd s; touch a; nohup cd s; timeout 5 cd s; A=1 time cd s; nice cd s; sudo cd /tmp; touch b; sudo cd s && python3 -c \"open('c','w')\"; time cd s; ! cd t; touch d", ['/w/a', '/w/b', '/w/c', '/w/s/t/d'], id="wrapped-cd-runs-as-a-child"),
    pytest.param("env -C s python3 -c \"open('a','w')\"; sudo -D s python3 -c \"open('b','w')\"", [], id="refused-wrapper-books-no-script"),
    pytest.param("f=x; time -p -- for f in a b; do touch $f; done", ['/w/a', '/w/b'], id="time-before-loop"),
    pytest.param("i=x; for ((i=0;i<2;i++)); do touch $i; done", [], id="arithmetic-for-names-unknown"),
    pytest.param("f=x; while read f; do touch $f; done < list; g=y; read -r g; touch $g; i=x; read -ai; touch $i; j=x; builtin read j <<< z; touch $j; k=x; command unset k; touch $k; p=x; builtin -- read p <<< z; touch $p; l=x; command -p read l; touch $l; m=x; command -- read m <<< z; touch $m; foo=x; read -rafoo; touch $foo", [], id="read-names-unknown"),
    pytest.param("f=x; read -r f <<< y; touch $f; g=x; read -r g 0<<< y; touch $g; h=x; read h < <(echo y); touch $h", [], id="read-names-past-redirects"),
    pytest.param("f=x; printf -v f y; touch $f; g=x; printf -v 'g[1]' %s y; touch $g; h=x; printf -vh y; touch $h", [], id="printf-v-names-unknown"),
    pytest.param("f=x; let f=2; touch $f; g=x; let 'g = 2' h++; touch $g", [], id="let-names-unknown"),
    pytest.param("f=x; (( f = 2 )); touch $f; g=x; ((g+=1)) && touch $g; h=x; (( h++ , i = 1 )); touch $h; j=x; echo $((j=2)); touch $j; k=x; m=$((k++)); touch $k; n=x; echo \"$((n+=1))\"; touch $n; o=x; echo \"$((1))\"$((o=2)); touch $o", [], id="arithmetic-command-names-unknown"),
    pytest.param("f=x; getopts ab f; touch $f; g=x; getopts ab g -a; touch $g; OPTARG=y; OPTIND=z; getopts ab g; touch $OPTARG $OPTIND", [], id="getopts-names-unknown"),
    pytest.param("f=x; mapfile -t f < l; touch $f; g=x; readarray g < l; touch $g; MAPFILE=y; mapfile < l; touch $MAPFILE", [], id="mapfile-names-unknown"),
    pytest.param("f=x; unset f; touch $f; g=x; unset -v g; touch $g", [], id="unset-names-unknown"),
    *[pytest.param(command, expected, id=f"{rule}-{n}") for rule, rows in [
        ("and-or", [("cd s && touch a", ['/w/s/a']), ("S=/tmp/s && cat > $S/f", ['/tmp/s/f']), ("cd x && S=/a && cat > $S/f", ['/a/f']), ("true || touch g", ['/w/g'])]), ("and-or-tail", [("cd s || touch g", []), ("false && cd s || touch k", []), ("a || cd s && touch k", []), ("cd s && touch a || touch b && touch c", ['/w/s/a']), ("f=a; x && f=/x || touch $f/k", []), ("x || f=/x && touch $f/k", [])]),
        ("list-end", [("cd /x || exit 1; touch a", ['/x/a']), ("cd s && touch a || touch b; touch c", ['/w/s/a', '/w/s/c']), ("mkdir d && cd d && touch a; touch b", ['/w/d', '/w/d/a']), ("f=a; false && f=b; touch $f", []), ("f=a; true || f=b; touch $f", []), ("[ -f x ] && OUT=b; touch $OUT", []), ("x || cd s; touch a", []), ("cd s || true; python3 -c \"open('a','w')\"", ['/w/s/a'])]),
        ("background", [("cd s & touch a", ['/w/a']), ("cd s && touch a & touch b", ['/w/s/a', '/w/b']), ("f=x & touch $f", []), ("cd s &\ntouch a; cd t &&\ntouch b", ['/w/a', '/w/t/b'])]), ("pipeline", [("cd s | true; touch a", ['/w/a']), ("cd s |& true; touch a", ['/w/a']), ("cd s | touch a", ['/w/a']), ("true | cd s; touch a", ['/w/a']), ("cd s; cd t | true; touch a", ['/w/s/a']), ("f=a; f=b | true; touch $f", []), ("true && cd s | true; touch b", ['/w/b']), ("x && cd s | true && cd t; touch b", []), ("true && true | cd s | true || touch a; touch b", ['/w/a', '/w/b'])]),
        ("cd-like", [("pushd s; touch a", ['/w/s/a']), ("pushd s && touch a", ['/w/s/a']), ("pushd s; popd; touch a", []), ("pushd +1; touch a", []), ("builtin cd s; touch a", ['/w/s/a']), ("command -p cd s; touch a", ['/w/s/a']), ("command -v cd s; touch a", ['/w/a']), ("builtin; command -p; builtin --; command /bin/cd s; touch a", ['/w/a']), ("command cd s; builtin -- pushd -- t; touch a; pushd -n /x; touch b; pushd; touch c", ['/w/s/t/a']), ("env pushd s; touch a; env builtin cd s; touch b", ['/w/a', '/w/b'])]),
        ("here-string", [("cd s && touch m <<< z; touch k", ['/w/s/m', '/w/s/k']), ("cat <<< z\ntouch k", ['/w/k']), ("jq . <<< \"$x\" > /o/f; cat 0<<< z >> f 2>&1", ['/o/f', '/w/f']), ("cd s <<< z; touch k", ['/w/s/k']), ("cd s <> o; touch k /x/k", ['/x/k']), ("cat <<< `date` > c; cat <<< $(touch e)", ['/w/c', '/w/e'])]), ("lastpipe", [("shopt -s lastpipe; true | cd s; touch k", []), ("shopt -s lastpipe; f=a; true | f=b; touch $f", []), ("shopt -s lastpipe; ( true | cd s; touch k ); cd t | true; touch j", ['/w/j']), ("shopt -s lastpipe; x && true | cd s; touch k", []), ("shopt -s lastpipe; x && cd s | true; touch k", ['/w/k'])]),
        ("inline-script", [("echo bash -c 'cd s; python3 - ' <<'PY'\nopen('a','w')\nPY", []), ("ssh host python3 - <<'PY'\nopen('a','w')\nPY", []), ("docker exec -i c python3 - <<'PY'\nopen('a','w')\nPY", []), ("ssh host python3 -c \"open('a','w')\"", []), ("f=a; python3 -c \"open('$f','w')\"; f=b", ['/w/a']), ("f=a; python3 - <<PY\nopen('$f','w')\nPY\n(cd s; python3 - <<PY\nopen('x$f','w')\nPY\n); echo $(python3 - <<PY\nopen('y$f','w')\nPY\n); f=b", ['/w/a', '/w/s/xa', '/w/ya']), ("for f in a b; do python3 -c \"open('$f','w')\"; done", ['/w/a', '/w/b']), ("for f in a b; do python3 - <<PY\nopen('$f','w')\nPY\ndone", ['/w/a', '/w/b']), ("f=a; ( f=b; python3 -c \"open('$f','w')\" ); python3 -c \"open('$f','w')\"", ['/w/b', '/w/a']), ("f=a; f=b | true; python3 -c \"open('$f','w')\"", []), ("if :; then :; fi; f=a; x | y; python3 -c \"open('$f','w')\"; python3 -c \"open('/abs/k','w')\"", ['/w/a', '/abs/k']), ("python3 - <<A <<B\nopen('a','w')\nA\nopen('b','w')\nB", ['/w/b']), ("python3 - <<A < l\nopen('a','w')\nA", []), ("python3 - > >(cat <<'PY'\nopen('a','w')\nPY\n)", []), ("cat - <<'PY' | python3 -\nopen('a','w')\nPY", []), ("cd s; python3 - <<'PY'\nopen('a','w').write('<&')\nPY", ['/w/s/a']), ("cd s; sudo python3 - <<PY\nopen('a','w')\nPY", ['/w/s/a']), ("f=a; python3 - <<'PY'\nopen('$f','w')\nPY\nf=$(echo c)", ['/w/$f']), ("for f in a b; do python3 -c 'open(\"$f\",\"w\")'; done", ['/w/$f']), ("f=a; python3 -c \"open('\\$f','w')\"", ['/w/$f']), ("f=a; python3 -c \"open('\\$f','w'); open('$f','w'); open('b','w')\"", ['/w/b']), ("f=a; python3 -c 'open(\"$f\",\"w\");'\"open('$f','w'); open('b','w')\"", ['/w/b']), ("f=a; python3 - <<PY\nopen('\\$f','w')\nopen('$f','w')\nopen('b','w')\nPY", ['/w/a', '/w/b']), ("python3 <<PY -\nopen('a','w')\nPY", ['/w/a']), ("python3 2>e - <<PY\nopen('a','w')\nPY", ['/w/a', '/w/e']), ("python3 >o -c \"open('a','w')\"", ['/w/a', '/w/o']), ("bash -c 'cd s; python3 -c \"open(\\\"k\\\",\\\"w\\\")\"'", ['/w/s/k']), ("python3 gen.py <<A; python3 - <<B\nopen('a','w')\nA\nopen('b','w')\nB", ['/w/b']), ("python3 gen.py - <<PY\nopen('a','w')\nPY", []), ("python3 x.py -c \"open('a','w')\"", []), ("python3 - <<PY 3<l\nopen('a','w')\nPY", ['/w/a']), (".venv/bin/python3.15 - 0<<PY '<x'\nopen('a','w')\nPY", ['/w/a']), ("python3 -c; touch k", ['/w/k'])]), ("backtick", [("cd `echo s | head -1`; touch k", []), ("cd `ls -d s | head -1` && touch k", []), ("cd s && x `a & b`; touch k", ['/w/s/k']), ("f=`a && cd t || b`; touch k $f; echo `c; d` > o", ['/w/o']), ("x=`true; cd s; python3 - <<P\nopen('a','w')\nP\n`; x=`cd s && python3 -c \"open('b','w')\"`", []), ("cd s && x `a \\`b | c\\` & d`; touch k", ['/w/s/k']), ("x=`pushd s; python3 - <<P\nopen('a','w')\nP\n`; touch k", ['/w/k']), ("x=`popd; python3 - <<P\nopen('a','w')\nP\n`", [])]), ("test-operators", [("cd s && [[ -f a || -d t ]] && touch k", ['/w/s/k']), ("cd s && [[ -f a && ! -f b ]]; touch k", ['/w/s/k']), ("x=ab; cd s && if [[ $x =~ a|b ]]; then touch k; fi", ['/w/s/k']), ("cd s && [[ a && \"]]\" ||\n b ]] && touch k", ['/w/s/k']), ("echo [[ ; touch k; echo ]]", ['/w/k']), ("[[ ( a || b ) && -z $(touch q | c) ]] && touch k", ['/w/q', '/w/k']), ("{ [[ x || y ]] && f=k && touch $f; }", ['/w/k']), ("(( 1 | [[ )); touch /abs/k", ['/abs/k'])]),
        ("walked-list", [("cd s && if x; then touch a; fi || touch b", ['/w/s/a']), ("for d in s; do cd $d; done && touch k", ['/w/s/k']), ("x && for d in s; do cd $d; done; touch k", []), ("if :; then :; fi; cd /x || { echo fail; exit 1; }; touch a", ['/x/a']), ("if :; then :; fi; cd s || x | y; touch a", ['/w/s/a']), ("if :; then :; fi; [[ -f a ]] || cd s <<< z; touch a", []), ("if cd s; then :; else x || touch k; fi", []), ("if x; then :; elif y || f=a; then touch $f; fi", []), ("while x || cd s; do touch a; break; done", []), ("f=p; for d in s t; do cd $d || y; touch $d$f; y && f=q; done", ['/w/s/sp']), ("if [[ x ]] then touch a; fi; if (y) then touch b; fi; z && f=a && { (y) }; touch $f", ['/w/a', '/w/b']), ("for ((i=0;i<2;i++)) do cd s; touch a; done; touch k", []), ("for ((i=0;i<2;i++)); do touch a; done; touch k", ['/w/a', '/w/k']), ("if cd s && x; then cd /w; else touch a /abs/a; fi", ['/abs/a'])]), ("group", [("x && { cd s; touch a; }; touch b", ['/w/s/a']), ("{ cd s; } || touch g", []), ("{ cd s; } > out; touch a", ['/w/out', '/w/s/a']), ("cd t && { x & echo $! > pid; }", ['/w/t/pid']), ("x && { true; cd s; }; touch b", []), ("x && { true; f=a; }; touch $f", []), ("x || { cd /a; f=b; touch b; } && touch c $f; touch d $f", ['/a/b']), ("x && { { f=a; } }; { (cd s) }; touch $f; touch k", ['/w/k']), ("y && for d in s; { f=a; cd s; }; touch k $f", []), ("cat <<E | awk '{ print }' ${x}\n{ a; }\nE\ntouch a", ['/w/a']), ("for ((i=0;i<2;i++)) { cd s; touch a; }; touch k", []), ("x && { f=a; time -p (y) }; touch $f", []), ("{ x && f=a && (y) }; touch $f", []), ("x && { cd s & }; touch b", ['/w/b']), ("true && { cd s & cd t; }; touch b", [])])] for n, (command, expected) in enumerate(rows)],
    ("[[ a > b ]]; [[ a < b ]]; if [[ a > b ]]; then touch k; fi; ! [[ a > b ]] && time -p [[ (a > b) && c > d ]]", ['/w/k']), ("[[ a > b ]] > o", ['/w/o']),
    ("[[ $(touch x > y) > b && \"$(touch z)\" > $([[ a > b ]] && echo > v) ]]; echo [[ a > c ]]", ['/w/y', '/w/x', '/w/z', '/w/v', '/w/c']),
    ("(( 1 | [[ )) > o; x | [[ a > b ]]; case x in x) [[ a > b ]];; esac", ['/w/o']),
    *[(f"f=a; python3 - <<{tag}\nopen('$f','w')\nPY\ntouch k", ['/w/$f', '/w/k']) for tag in ("\\PY", "PY''", "P'Y'", "'P'Y", "\"P\"'Y'")], ("cat <<\\EOF > o\nEOF\ncat <<EOF-1 > p\nEOF\ntouch k", ['/w/o', '/w/k']),
    ("python3 -c 're.sub(r\"<<\\s*\", x)'\ntouch k", ['/w/k']),
    ("echo '<<A' > o; echo 'c' > p", ['/w/o', '/w/p']), ("f=a; python3 - <<PY\nopen('\\x24f','w')\nPY", []), ("f=a g=c; python3 -c \"open('\\x24g','w'); open('b$f','w'); open('c\\x24{f}','w')\"", ['/w/ba']),
    ("f=a; python3 - <<PY\n# $fo $ {f}\nopen('\\x24f','w')\nopen('${f}.x','w')\nPY", ['/w/a.x']),
    *[pytest.param(prefix * 2000 + "read x; touch a", ['/w/a'], id=f"{prefix}chain") for prefix in ("builtin ", "command ")],
])
def test_writes_inside_compounds_wrappers_and_substitutions(command, expected):
    assert scan(command, '/w')[2] == expected


def test_unrolled_loops_share_one_budget_through_nested_scans():
    command = "touch f"
    for level in range(6):
        body = f"( {command} )" if level % 2 else f"x=$({command})"
        command = f"for v in {' '.join(map(str, range(16)))}; do {body}; done"
    started = time.process_time()
    assert scan(command, "/w")[2] == ["/w/f"]
    assert time.process_time() - started < 1.0


def test_40_assignment_chain_is_bounded_and_keeps_literal_read():
    command = (
        "A0=xy " + " ".join(
            f"A{i}=$A{i - 1}$A{i - 1}" for i in range(1, 41)
        ) + "; cat /tmp/$A40 /tmp/f"
    )
    code = """
import json
import sys
import time
from claudit_shell import scan
command = sys.stdin.read()
started = time.process_time()
result = scan(command)
elapsed = time.process_time() - started
print(json.dumps([result, elapsed]))
"""
    completed = _run_limited_python(code, command)
    assert completed.returncode == 0, completed.stderr
    result, elapsed = json.loads(completed.stdout)
    # An earlier doubled assignment exceeds the per-expansion cap, leaving
    # A40 unknown; the separate /tmp/f operand remains a whole-file read.
    assert result == ["whole", ["/tmp/f"], []]
    assert elapsed < _CPU_LIMIT


def test_scan_cumulative_expansion_budget_refuses_later_operands():
    value = "x" * 900_000
    command = "A=" + value + " B=y; cat $A$A/g " + " ".join(
        f"$A/{letter}" for letter in "abcde"
    ) + " $B/f"
    kind, reads, writes = scan(command)
    # Four 900k expansions fit under the 4M per-call budget; the fifth
    # would exceed it even though each individual result is under 1M,
    # and nothing expands after it. $A$A/g is over 1M by itself.
    assert kind == "whole"
    assert [path[-2:] for path in reads] == ["/a", "/b", "/c", "/d"]
    assert not writes


def test_parse_file_keeps_literal_read_after_assignment_expansion_cap():
    fixture = (Path(__file__).resolve().parents[1] / "fixtures" / "parser" /
               "bash_chained_assignment_budget.jsonl")
    code = """
import json
import sys
import time
from pathlib import Path
from tests import bounded_pricing
from backend import pricing
from backend.parse import parse_file
path = Path(sys.argv[1])
data = path.read_bytes()
pricing.bind_tables()
started = time.process_time()
parsed = parse_file(path.name, data)
elapsed = time.process_time() - started
tool = parsed["tool_uses"][0]
print(json.dumps([tool["read_targets"], tool["read_kind"],
                  elapsed]))
"""
    completed = _run_limited_python(code, args=(str(fixture),))
    assert completed.returncode == 0, completed.stderr
    targets, kind, elapsed = json.loads(completed.stdout)
    assert targets == ["/tmp/f"]
    assert kind == "whole"
    assert elapsed < _CPU_LIMIT


@pytest.mark.parametrize("command", [
    "$(" * 1_000_000,
    "true " + "x " * 1_000_000,
], ids=["unclosed-command-substitution", "many-benign-words"])
def test_scan_skips_over_limit_text(command):
    code = """
import json
import sys
import time
from claudit_shell import scan
text = sys.stdin.read()
started = time.process_time()
result = scan(text)
elapsed = time.process_time() - started
print(json.dumps([result, elapsed]))
"""
    completed = _run_limited_python(code, command)
    assert completed.returncode == 0, completed.stderr
    result, elapsed = json.loads(completed.stdout)
    assert result == [None, [], []]
    assert elapsed < _CPU_LIMIT


@pytest.mark.parametrize("command", ["echo " + "$(( " * 100_000, 'echo "' + "$((" * 100_000 + '"', "echo " + "$( " * 80_000 + " echo $((f=2))" + " )" * 80_000, 'echo "$( ' * 100_000, 'echo ' + '"$(' * 300_000, 'echo "' + '$(: ' * 100_000 + '"',
                                     " ".join(f"a{i}=1" for i in range(32_000)) + "; echo " + "$(:) " * 32_000,
                                     "for v in " + "1 " * 16 + "; do " + "x=$(:); " * 20_000 + "done", "sudo env A=1 nice " * 20_000 + ":", "} 2>&1" * 16_000, "case x in x) " * 40_000, "case x in x) " * 20_000 + ":; " + "esac; " * 20_000, "case $x in " + "a|b) f=$x; cd $f;; " * 25_000 + "esac", "x && { " * 10_000 + "".join(f"a{i}=1; " for i in range(20_000)) + "}; " * 10_000, "for x in a; do :; done; " + "".join(f"a{i}=1|" for i in range(30_000)) + ":", "x=$(for v in " + " ".join(f"w{i}" for i in range(16)) + "; do cat " + " ".join(f"$v/{i}.c" for i in range(2000)) + "; done)", "".join(f"f{i}() {{ f{i + 1}; f{i + 1}; }}; " for i in range(40)) + "f40() { :; }; f0", "g() { :; }; " + "\\\n " * 60_000 + "g", "x() " * 60_000, "f() { :; " * 20_000, "".join(f"f{i}() {{ :; }}; " for i in range(9000)) + "(g() { :; }; g); " * 7000, "".join(f"f{i}() {{ :; }}; " for i in range(9000)) + "f1; $x; eval y; " * 9000, "g() { " * 10_000 + ":; " + "}; " * 10_000])
def test_unclosed_arithmetic_and_nested_substitutions_stay_linear(command):
    code = """
import sys
import time
from claudit_shell import scan
started = time.process_time()
assert scan(sys.stdin.read(), '/w') == (None, [], [])
print(time.process_time() - started)
"""
    completed = _run_limited_python(code, command, timeout=60.0)
    assert completed.returncode == 0, completed.stderr
    assert float(completed.stdout) < _CPU_LIMIT


def test_command_at_size_limit_is_still_scanned():
    prefix = "cat /tmp/f; "
    command = prefix + "x" * (1_000_000 - len(prefix))
    assert scan(command) == ("whole", ["/tmp/f"], [])
