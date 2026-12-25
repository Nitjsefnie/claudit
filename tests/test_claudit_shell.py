"""claudit_shell's contract as a module, and texts at its edges; test_bash_*.py test what it counts and finds."""
from __future__ import annotations

import json
import subprocess
import sys
import time
import tracemalloc
from typing import Any, cast

import claudit_shell
import pytest

from backend.bash_churn import _python_scan, bash_churn

HEREDOC = "python3 - <<'PY'\nbody\nPY"
BRACES = "{a,b}" * 8  # as many words as one expansion may give


@pytest.fixture(name="bind")
def _bind():
    yield claudit_shell.bind
    claudit_shell.bind(_python_scan)


@pytest.mark.parametrize("call,args", [
    (claudit_shell.churn, (None,)),
    (claudit_shell.churn, (b"ls",)),
    (claudit_shell.churn_survives_error, ("ls", None)),
    (claudit_shell.churn_survives_error, (None, "")),
    (claudit_shell.churn_survives_error, ("ls",)),
    (claudit_shell.bind, (None,)),
    (claudit_shell.scan, ()),
    (claudit_shell.scan, (None,)),
    (claudit_shell.scan, ("ls", None)),
    (claudit_shell.scan, ("ls", "", "")),
    (claudit_shell.analyze, ("ls",)),
    (claudit_shell.analyze, ("ls", None)),
    (claudit_shell.windows_absolute, (b"C:/",)), (claudit_shell.program_churn, (None,)), (claudit_shell.program_targets, (b"x",)), (claudit_shell.program_targets, ()),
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
    ("echo \"a\\\nb\" > f", (1, 0)),
    ("echo ${x'y} '}' > f", (1, 0)), (r"printf 'a\nb\n' > `f \`g; echo x > y\``; echo `h", (2, 0)),
    ("echo {1..3} > f", (0, 0)), ("echo {a..c..-2} > f", (0, 0)), ("echo {1.3}{a..}{-}{a..b.}{1..2..} > f", (1, 0)),
    (r"printf 'a\nb\n' > f\$A", (2, 0)), (r"""printf "\$a\nb\n" > f""", (2, 0)), (r"""printf "\`a\nb\n" > f""", (1, 0)),
    ("printf 'a\nb\n' >", (0, 0)), ("printf 'a\nb\n' > f 0> g", (2, 0)), ("ls 0> f", (0, 0)), ("ls 3>&1 > f", (1, 0)),
    ("{ echo a; } > f; { echo b; } > g", (0, 0)), ("echo a; } > f {", (0, 0)), ("{ echo a > f", (0, 0)), ("{ echo a; { echo b; } > f", (0, 0)),
    ("ls { echo a; } > f", (0, 0)), ("{ echo a; } b > f", (0, 0)), ("cat <<E > ''\na\nE", (0, 0)), ("cat <<E >\na\nE", (0, 0)),
    ("[[ a > b && c > d ]]", (0, 0)), ("if [[ a > b ]]; then echo a; fi", (0, 0)), ("[[ a > b ]] > o", (1, 0)), ("[[ a > b ]] && echo a > f", (1, 0)),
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


@pytest.mark.parametrize("command", [
    "cat a.py | head; cp x y; echo hi > z", "python3 - <<'E'\nopen('o','w').write('a\\nb')\nE", "", "cat a.py;" + "x" * 1_000_000,
])
def test_analyze_is_churn_and_scan(command):
    assert claudit_shell.analyze(command, "/w") == (*claudit_shell.churn(command), *claudit_shell.scan(command, "/w"))


@pytest.mark.parametrize("path,expected", [
    (None, False), ("", False), ("C:/x", True), ("C:\\", True), ("C:x", False), ("1:/", False), ("/c/x", False), (r"\\h\s", True), (r"\\h/s", True),
    (r"\\h\\s", False), (r"\\h", False), ("\\\\h\\", False), (r"\\?\x", True), ("\\\\.\\", True), ("//h/s", False),
])
def test_windows_absolute(path, expected):
    assert claudit_shell.windows_absolute(path) is expected


@pytest.mark.parametrize("command,cwd,expected", [
    ("touch ../../x.y ./a//b/ .. .", "/a", ["/x.y", "/a/a/b", "/", "/a"]), ("touch ../../x.y .", "//a/b", ["//x.y", "//a/b"]), ("touch ../x", "///a", ["/x"]),
    ("touch ../x ../../y ../..", "a", ["x", "../y", ".."]), ("touch . b ../../../c", "a/..", [".", "b", "../../../c"]), ("cd /a//b/../c; touch d; cd ''; touch e", "/w", ["/a/c/d", "/a/c/e"]),
    (r"touch 'a\b' 'a\..'; cd 'a\b'; touch ../c", "/w", [r"/w/a\b", r"/w/a\..", "/w/c"]), (r"cd 'a\..'; touch ../c", "/w", ["/w/c"]), ("cd C:; touch x; cd x; touch y", "", ["C:/x", r"C:\x\y"]),
    (r"cd 'a\'; touch b '/w/a\/b'; cd b; touch ../c; cd ..; touch d; cp x y '../e\'; cd ..; touch f", "/w", [r"/w/a\/b", r"/w/a\/c", r"/w/a\/d", r"/w/e\/x", r"/w/e\/y", "/w/f"]),
    (r"touch .. 'x\..\..\y'", r"\\h\s", ["\\\\h\\s\\", r"\\h\s\y"]), ("cd ..; touch x; cd a/b; touch ../y", r"\\h\s\d", [r"\\h\s\x", r"\\h\s\a\y"]),
    (r"touch '\x' C:y d:z c:k", r"C:\a\b", [r"C:\x", r"C:\a\b\y", "d:z", r"c:\a\b\k"]), ("touch x; cd a/b; touch ../y", r"\\?\C:", [r"\\?\C:x", r"\\?\C:a/b\../y"]),
    (r"touch x '\y'; cd 'a\b'; touch ../y", r"\\?\UNC\h\s\p\q", [r"\\?\UNC\h\s\p\q\x", r"\\?\UNC\h\s\y", r"\\?\UNC\h\s\p\q\a\b\../y"]), ("cd x; touch y", r"\\?/a", [r"\\?\a\x\y"]),
    ("cp a b C:; cp null zero /dev/; cp /a/.. d/; cp a/. d/", "/w", [r"C:\a", r"C:\b", "/dev/zero", "/w", "/w/d"]), ("cp a b c", "", ["c/a", "c/b"]), ("cp -t d a b/a", "a", ["a/d/a"]),
    ("cd C:; cp a b x; cd x; cp a b y", "", ["C:/x/a", "C:/x/b", r"C:\x\y\a", r"C:\x\y\b"]), (r"cd ~; cp 'x\y' z /d/; cp z d/; cp a 'D:\'", "/w", ["/d/z", r"D:\a"]), (r"cp a '\\h\s'; cp a b ..", r"C:\d", [r"\\h\s\a", r"C:\a", r"C:\b"]),
])
def test_paths_resolve_lexically(command, cwd, expected):
    assert claudit_shell.scan(command, cwd)[2] == expected


@pytest.mark.parametrize("command,expected", [
    ("cat ${a}b.c; a=x; cat ${a}b.c ${a b.c ${}/x $/x ${1}/x $a/$b/x", ["/w/xb.c"]), ("a='$b'; b=1; cat $a/x", ["/w/$b/x"]), ("a='x*'; cat \"$a\"/y", []),
    ("IFS=; a=b; cat $a/x \"$a\"/y", ["/w/b/y"]), ("a=b; (a=c; cat $a/x); cat $a/x", ["/w/c/x", "/w/b/x"]), ("cat 'a.b\n' a. .b a.123456789 a.12345678 -a.b", ["/w/a.b\n", "/w/.b", "/w/a.12345678"]),
    ("head -n 5 a.b -c 3 d.e; grep -e x.y a b.c; sed -n 1p a -n b", ["/w/a.b", "/w/d.e", "/w/b.c", "/w/a", "/w/b"]), ("cat 0< c.d; cat 3< e.f; cat < -x", ["/w/c.d"]),
    ("bash -c 'function  h  { :; }; {m() { :; }'; cat a.b; h; cat c.d", ["/w/a.b"]), ("bash -c '{function h { :; }; xfunction m { :; }'; m; cat a.b; h; cat c.d", ["/w/a.b"]), ("d=\"$(\"; cat a.b", ["/w/a.b"]),
    ("cat a.b {c,d}.e", []), ("a=x; b=$((a!=1)); c=$((a==1)); cat $a.y", ["/w/x.y"]), ("a='x y'; b=$a; cat \"$b\"/z", ["/w/x y/z"]), ("for a in 1; do " * 4 + "cat $a.x; for b in 1; do cat $b.y; done" + "; done" * 4, ["/w/1.x"]),
    ("".join(f"for x in{' 1' * 16}; do :{' a' * 1000}; cat $x.f{n}; done; " for n in range(7)), ["/w/1.f0", "/w/1.f1", "/w/1.f2", "/w/1.f3"]),  # the walk budget
    ("for \u00e9 in a b; do cd d; done; cat e.f", ["/w/d/d/e.f"]), ("for 1a in a; do cd d; done; cat e.f", []), ("time -p [[ a > b ]] then cat c.d", []),
])
def test_reads_at_the_edge_of_the_grammar(command, expected):
    assert claudit_shell.scan(command, "/w")[1] == expected


@pytest.mark.parametrize("command,cwd", [
    ("'cd a;' * {n}", "/w"), ("'cd a;' * {n}", "C:\\w"), ("'cd a;' * {n}", "\\\\?\\UNC\\h\\s\\a\\b"), ("'cd ' + 'b' * 2 * {n} + ';' + '(touch a);' * {n}", "/w"),
    ("'cd ' + 'b/' * {n} + ';' + '(cd ../c; touch ../a);' * ({n} // 4)", "/w"), ("'cp ' + 'a ' * {n} + 'd/' * {n}", "/w"), ("'X=\"' + 'x' * 3 * {n} + ' \"; ' + 'cat $X/a;' * {n}", "/w"),
    ("\"$(:) '\" + '{{' * 5 * {n} + \"'\"", "/w"), ("'a (' * 2 * {n}", "/w"), ("'for x in a; ' * {n}", "/w"),
    ("'{{\"command\":[' * {n}", None), ("'tools.monitor({{x:' * ({n} // 2) + '1' + '}})' * ({n} // 2)", None), ("'`${{' * {n} + '}}`' * {n}", None),
])
def test_hostile_text_costs_time_in_proportion(command, cwd):
    code = ("import json, sys, time\nimport claudit_shell\n"
            "def cpu(n):\n    text = eval(sys.argv[1].format(n=n))\n    assert len(text) <= 1_000_000\n    started = time.process_time()\n"
            "    _ = claudit_shell.scan(text, sys.argv[2]) if sys.argv[2:] else (claudit_shell.program_churn(text), claudit_shell.program_targets(text))\n    return time.process_time() - started\n"
            "print(json.dumps([cpu(5_000), cpu(80_000)]))")
    args = [sys.executable, "-c", code, command] + ([] if cwd is None else [cwd])
    small, large = json.loads(subprocess.run(args, check=True, capture_output=True, text=True, timeout=60).stdout)
    assert large < 60 * small + 5, (small, large)


@pytest.mark.parametrize("command", [
    pytest.param("touch " + " ".join(f"p{i}{BRACES}" for i in range(5_000)), id="braces"),
    pytest.param("cd /" + "d" * 100_000 + "; " + "; ".join(f"touch p{i}{BRACES}" for i in range(30)), id="long-paths"),
    pytest.param("for x in a b; do " * 4 + ": " + " ".join(f"{'p' * 150}{i}{BRACES}{{a,b}}" for i in range(4_500))
                 + "; done" * 4, id="refused-braces"),
    *[pytest.param("X=" + "x" * 400_000 + "; " + "for x in a b; do " * 4 + body + ":" + "; done" * 4, id=name)
      for name, body in (("assignments", f"({'Y=$X$X; ' * 5}); " * 1_000), ("paths", "(cat $X/a); " * 800))],
])
def test_one_command_keeps_to_its_budgets(command):
    tracemalloc.start()
    try:
        started = time.process_time()
        claudit_shell.scan(command, "/w")
        cpu, peak = time.process_time() - started, tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert cpu < 3 and peak < 128 << 20, (cpu, peak)


@pytest.mark.parametrize("command,expected", [
    (f"touch {{a,b}}; (touch {' '.join([BRACES] * 1_000)}); touch {{c,d}} e; touch f", ["/w/a", "/w/b", "/w/f"]),
    ("X=" + "x" * 900_000 + " Z=z; " + "(: > $X/a); " * 5 + "touch $Z; touch f", ["/w/" + "x" * 900_000 + "/a", "/w/f"]),
    (f"cd /{'d' * 900_000}; touch {' '.join(map(str, range(18)))} /s", [f"/{'d' * 900_000}/{i}" for i in range(17)]),
], ids=["braces", "names", "paths"])
def test_what_is_past_a_budget_is_left_out(command, expected):
    assert claudit_shell.scan(command, "/w")[2] == expected


@pytest.mark.parametrize("program,expected", [
    pytest.param("command:" + "[" * 200_000 + "]" * 200_000 + ", command:@", (1, 0), id="deep-array"),
    pytest.param("command:[" + "1" * 4_301 + ', {"command":@}]', (0, 0), id="long-integer"),
    ('command:[{"command":@}]', (0, 0)), ('command:[{"command":@},x]', (1, 0)), ('command:[[{"command":@}],{"command":[1,{"command":@},', (2, 0)), ('cmd:"cmd":"echo a > f"', (1, 0)),
    ("x = {'cmd' : \"echo a > f\", \"cmd\":\"echo b > g\", cmd\"echo c > h\", cmd: 'echo d > i', $cmd\n:\t\"echo e > j\"}", (3, 0)), (r'cmd:"\u12" cmd:"echo \ud83d\ude00 > f"', (1, 0)), (r'cmd:"echo \"a\nb\" > f\u0020"', (2, 0)),
    ('command:["bash","x","-lc","echo a > f"]', (1, 0)), ('command:["/bin/sh","-c","echo a > f","-c","echo a > g"]', (1, 0)), (r'command:["bash\n","-c","echo a > f"]', (0, 0)), ('command:["node","-c","echo a > f"]', (0, 0)),
    ("command:[\"python3\",\"-c\",\"open('f','w').write('a')\"]", (1, 0)), ('command:[1.5e+3,-0,null,NaN,-Infinity,Infinity,true,false,1E5,2e-3,0,{"command":@}]', (0, 0)), ('command:[01,{"command":@}]', (1, 0)),
    ('command:[1.e3,{"command":@}]', (1, 0)), ('command:[{"a":1,},{"command":@}]', (1, 0)), (r'command:["\u12g4",{"command":@}]', (1, 0)), ('command:["bash","-lc","echo a > f",]', (0, 0)),
])
def test_program_churn(program, expected):
    assert claudit_shell.program_churn(program.replace("@", '["bash","-lc","echo a > f"]')) == expected


@pytest.mark.parametrize("program,expected", [
    ('tools.exec_command({cmd:"cat a.b > c.d",workdir:"/w"})', ("whole", ["/w/a.b"], ["/w/c.d"])), (r'tools.exec_command({cmd:"cat a.b",workdir:"C:\\w"})', ("whole", [r"C:\w\a.b"], [])),
    ('tools.exec_command({cmd:"cat a.b","\'cmd\'":1})', None), ('tools.exec_command({cmd/**/:"cat a.b"})', None), ('tools.exec_command({cmd:"cat a.b",** cmd:1})', ("whole", ["a.b"], [])), ('tools.exec_command({cmd:"cat a.b",*cmd:1})', None),
    ('tools.exec_command({cmd:"cat a.b"},1)', ("whole", ["a.b"], [])), ('tools.exec_command({cmd:"cat a.b"}.x)', None), ('a?.tools.exec_command({cmd:"cat a.b"})', None),
    ('tools.monitor({command:["python3","-c","cat a.b"]})', ("whole", ["a.b"], [])), ('tools.monitor({command:["bash",/**/"-c","cat a.b"]})', None),
    ('tools.exec_command({cmd:"head a.b"});tools.exec_command({cmd:"cat c.d"})', ("slice", ["a.b", "c.d"], [])),
    ('tools.exec_command({cmd:"X=1; cat a.b; touch c"});tools.exec_command({cmd:"cat $X.b a.b; touch c d"})', ("whole", ["a.b"], ["c", "d"])),
    ("x = a\n++ /}/ 2;<cat>", None), ("x = a?.5:1;<cat>", ("whole", ["a.b"], [])), ("/}\\\n/;<cat>", ("whole", ["a.b"], [])), ("// }\r<cat>", ("whole", ["a.b"], [])), ("for x await (y) /}/;<cat>", None),
    ("`${if(}${)/}/}`;<cat>", ("whole", ["a.b"], [])), ("@ /}/;<cat>", None), ("\u0663 / 2;<cat>", ("whole", ["a.b"], [])),
    ("const p = <patch>; tools.apply_patch(p); `p`", (None, [], ["a.b"])), ("const p = <patch>; tools.apply_patch(p); `\\${1}`", None), ("var p = <patch>; tools.apply_patch(p); tools.apply_patch(p)", (None, [], ["a.b"])),
    (r'tools.apply_patch("*** Begin Patch\r\n*** Update File: a.b\r\n*** Move to:  c d \u2028*** Move to: e\n*** Delete File:f\n*** Update File: g\n*** Move to:\n *** Add File: h\n*** add File: i\n***Add File: j\n*** Add File : k\n*** Add File: a.b\n*** Add File: e")', (None, [], ["e", "f", "a.b"])),
    (r'tools.apply_patch("*** Begin Patches*** Add File: a\n*** Move to: z")', (None, [], ["z"])),
    (r'tools.exec_command({cmd:"touch ./a"});tools.apply_patch("*** Begin Patch\n*** Add File: ./a\n*** Add File: a\n*** Add File: C:\\x")', (None, [], ["./a", "a", r"C:\x"])),
])
def test_program_targets(program, expected):
    program = program.replace("<cat>", 'tools.exec_command({cmd:"cat a.b"});').replace("<patch>", r'"*** Begin Patch\n*** Add File: a.b\n+x\n*** End Patch"')
    assert claudit_shell.program_targets(program) == (expected or (None, [], []))


def test_nested_loop_counts_do_not_overflow():
    loops = "for x in a b c d e f g h; do " * 60
    added, deleted = bash_churn(loops + "cat > f <<E\nl1\nl2\nE\n" + "done; " * 60)
    assert (added, deleted) == (2 * 2 ** 40, 0)
