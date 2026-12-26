from __future__ import annotations

from claudit_shell import scan
import pytest


@pytest.mark.parametrize("command,expected", [
    ("mkdir /tmp/rc", ["/tmp/rc"]), ("mkdir -p /tmp/rc", ["/tmp/rc"]), ("mkdir rc", ["/work/rc"]), ("mkdir -p a b", ["/work/a", "/work/b"]),
    ("mkdir -m 700 secret", ["/work/secret"]), ("mkdir --mode=700 secret", ["/work/secret"]),
    ("mkdir -pm700 one two", ["/work/one", "/work/two"]), ("mkdir --unknown x", []), ("mkdir *.py", []), ("mkdir $UNKNOWN/x", []),
    ("FLAGS=' -p'; mkdir $FLAGS x", []),
    ("mkdir -p /tmp/ai-researcher-wt && git worktree add"
     " /tmp/ai-researcher-wt/issue200 -b issue-200 main",
     ["/tmp/ai-researcher-wt", "/tmp/ai-researcher-wt/issue200"]),
    ("git worktree add /tmp/wt main", ["/tmp/wt"]), ("git worktree add /tmp/wt", ["/tmp/wt"]), ("git worktree add -b feat /tmp/wt main", ["/tmp/wt"]),
    ("git worktree add --detach /tmp/wt", ["/tmp/wt"]), ("git worktree add --track=inherit /tmp/wt main", ["/tmp/wt"]),
    ("git worktree add", []), ("git worktree add --unknown /tmp/wt", []), ("git -C /x worktree add /tmp/wt", []),
    ("git worktree add *.py", []), ("git worktree add $UNKNOWN/wt", []), ("git worktree add '$D/wt'", ["/work/$D/wt"]), ("git log --oneline -5", []),
    ("git clone https://github.com/x/y /tmp/clone-x", ["/tmp/clone-x"]),
    ("git clone https://github.com/x/y", ["/work/y"]), ("git clone https://github.com/x/y.git", ["/work/y"]),
    ("git clone git@github.com:x/y.git", ["/work/y"]), ("git clone https://github.com/x/y/", ["/work/y"]),
    ("git clone -b main https://github.com/x/y /tmp/clone-x", ["/tmp/clone-x"]),
    ("git clone --origin upstream https://github.com/x/y /tmp/clone-x", ["/tmp/clone-x"]),
    ("git clone --depth 1 https://github.com/x/y", ["/work/y"]), ("git clone https://github.com/x/y.git /tmp/clone-x", ["/tmp/clone-x"]),
    ("git clone '$U'", ["/work/$U"]), ("git clone \"$U\"", []), ("git clone -c http.sslVerify=false https://github.com/x/y", ["/work/y"]),
    ("git clone -c http.sslVerify=false https://github.com/x/y /tmp/clone-x", ["/tmp/clone-x"]),
    ("git clone --config http.sslVerify https://github.com/x/y /tmp/clone-x", []),
    ("git clone --unknown-flag value https://github.com/x/y /tmp/clone-x", []),
    ("git clone", []), ("git clone https://github.com/x/y /tmp/one /tmp/two", ["/tmp/one"]), ("git clone https://github.com/x/*.git", []),
    ("mktemp -d /tmp/probe.XXXXXX", ["/tmp/probe.XXXXXX"]), ("mktemp /tmp/f.XXXXXX", ["/tmp/f.XXXXXX"]), ("mktemp -d", []),
    ("mktemp -d '$T'", ["/work/$T"]), ("mktemp -d *.py", []), ("mktemp -d -p /x probe.XXXXXX", []), ("mktemp -d --tmpdir=/x probe.XXXXXX", []),
    ("mktemp --dry-run /tmp/f.XXXXXX", []), ("mktemp -u /tmp/f.XXXXXX", []), ("mktemp --unknown x", []),
    ("mkdir -p /tmp/w && cd /tmp/w && git clone https://github.com/x/y", ["/tmp/w", "/tmp/w/y"]),
    ("d=$(mktemp -d /tmp/probe.XXXXXX)", ["/tmp/probe.XXXXXX"]), ('d="$(mktemp -d /tmp/probe.XXXXXX)"', ["/tmp/probe.XXXXXX"]),
    ("d=$(mkdir /tmp/rc)", ["/tmp/rc"]), ("d=$(mkdir -p /tmp/a /tmp/b)", ["/tmp/a", "/tmp/b"]),
    ("d=$(cd /tmp && mktemp -d probe.XXXXXX)", ["/tmp/probe.XXXXXX"]), ("T=/tmp d=$(mktemp -d $T/probe.XXXXXX)", ["/tmp/probe.XXXXXX"]),
    ("d=$(mktemp -d /tmp/p.XX", []), ("d=$(mktemp -d /tmp/p.XX)/f", ["/tmp/p.XX"]), ("e=y d=$(mktemp -d /tmp/p.XX) cmd", ["/tmp/p.XX"]),
    ("d=`mktemp -d /tmp/probe.XXXXXX`", []), ("d=$(mktemp -d \"$(dirname f)/p.XX\")", []),
    # a literal paren inside the quoted template is quote
    # provenance, not substitution nesting.
    ("d=\"$(mktemp '/tmp/p(1).XXXXXX')\"", ["/tmp/p(1).XXXXXX"]), ("d=\"$( (mktemp -d /tmp/probe.XXXXXX) )\"", ["/tmp/probe.XXXXXX"]),
    ("d=\"$(mktemp -d x)y)\"", []), ("d=\"$(mktemp -d `x`)\"", []), ('d="$(mktemp -d /tmp/p\\.XX)"', []), ("d=\"$(mktemp '/tmp/p.XX\" z)", []),
    ("d=\"$(mktemp -d \\\"/tmp/p.XX\\\")\"", []),
    # a declaration builtin, its option flags as transparent as the bare
    # builtin is, runs the substitution before it sets its other names.
    *[(f"{words}=$(mktemp -d /tmp/probe.XXXXXX)", ["/tmp/probe.XXXXXX"]) for words in (
        "export d", "local d", "readonly d", "declare d", "typeset d", "local -r d", "declare -x d", "local -rx d",
        "readonly -a arr", "declare -A map", "local -n ref", "declare -- d")],
    ("export d=$(mktemp -d /tmp/p.XX) extra", ["/tmp/p.XX"]),
    ("res=$((x > y))", []),  # arithmetic expansion, not a group write
    ("local -r d=\"$(mktemp '/tmp/p(1).XX')\"", ["/tmp/p(1).XX"]), ("declare -r T=/tmp d=$(mktemp -d $T/probe.XXXXXX)", []),
])
def test_what_makes_a_directory_or_a_temporary_file_writes_it(command, expected):
    assert scan(command, "/work")[2] == expected


@pytest.mark.parametrize("command,expected", [
    ("d=$(head -50 f.py)", (None, [], [])), ("d=$(head -50 f.py); cat g.py", ("whole", ["/work/g.py"], [])),
    ("d=$(cd /tmp && mktemp -d probe.XXXXXX); cat out.py",
     ("whole", ["/work/out.py"], ["/tmp/probe.XXXXXX"])),
    ("(a)) | cat f.py", ("whole", ["/work/f.py"], [])),
    (". ./env.sh; cat f.py /abs/f.py", ("whole", ["/abs/f.py"], [])),
    ("source .venv/bin/activate && cat f.py && touch k", ("whole", ["/work/f.py"], ["/work/k"])),
])
def test_only_transcript_reads_at_a_known_path_are_booked(command, expected):
    """A capture's stdout feeds a variable, not the transcript: its inner reads and slice/whole kind
    stay unbooked, and a `cd` inside moves only the nested scan. A stray `)` leaves the read behind the
    pipe booked; after a sourced file, which may `cd`, only an absolute path is known, unless it is a `bin/activate`."""
    assert scan(command, "/work") == expected


@pytest.mark.parametrize("command,writes", [
    ("source ./env.sh; touch k /abs/k", ["/abs/k"]), (". ./env.sh; touch k /abs/k", ["/abs/k"]),
    ("source mybin/activate; touch k", []), (". ./env.sh > o; cd s; touch k; cd /x; touch k", ["/w/o", "/x/k"]),
    ("(. ./env.sh; touch a); touch k", ["/w/k"]), ("bash -c '. ./env.sh; touch a'; touch k", ["/w/k"]),
    ("sudo source ./env.sh; touch k", ["/w/k"]), (". ./env.sh | cat; touch k", ["/w/k"]),
    ("x || . ./env.sh; touch k /abs/k", ["/abs/k"]), ("if x; then . ./env.sh; fi; touch k /abs/k", ["/abs/k"]),
    ("builtin source ./env.sh; touch k", []), ("command . ./env.sh; touch k", []),
    ("source bin/activate; touch k", ["/w/k"]), (". .venv/bin/activate 2>/dev/null; touch k", ["/w/k"]),
    ('. "$V/bin/activate"; touch k', ["/w/k"]), ("source $V/bin/activate; touch k", ["/w/k"]),
    ("builtin source v/bin/activate; touch k", ["/w/k"]), ("command . v/bin/activate; touch k", ["/w/k"]),
    ("f=/w/k; . ./env.sh; touch $f", []), ("f=k; . ./env.sh; cd /w; touch $f", []), ("f=k; . v/bin/activate; touch $f", ["/w/k"]),
    ("f=/w/k; source ./env.sh; { touch $f; }; f=/w/j; touch $f", ["/w/j"]), ("f=/w/k; { . ./env.sh; }; touch $f", []),
    ("g() { :; }; f=/w/k; . ./env.sh; touch $f; f=/w/j; touch $f", ["/w/j"]), ("f=k; { . v/bin/activate; }; touch $f", ["/w/k"]),
])
def test_only_a_sourced_activate_keeps_the_cwd_and_names_known(command, writes):
    assert scan(command, "/w")[2] == writes


@pytest.mark.parametrize("command,writes", [
    ("eval cd s; touch k /abs/k", ["/abs/k"]), ("eval 'cd s'; touch k", []), ("builtin eval cd s; touch k", []),
    ("f=j; eval x; cd /a; touch $f; f=k; touch $f", ["/a/k"]), ("eval x > o; cd /a; touch k", ["/w/o", "/a/k"]),
    ("f=j; x && eval y && f=k; touch /abs/$f; f=m; touch /abs/$f", ["/abs/m"]), ("f=k; eval x <> o; touch /abs/$f", []),
    ("f=k; (eval x; touch $f /abs/$f j; f=i; touch /abs/$f); touch $f", ["/abs/i", "/w/k"]),
    ("f=k; x=$(eval y; touch j /abs/$f); touch $f", ["/w/k"]), ("sudo eval x; touch k", ["/w/k"]),
    ('eval "$(touch a)"; cd /a && touch k', ["/w/a", "/a/k"]), ("IFS=,; (eval x; f=a,b; touch /abs/$f)", []),
    ("CDPATH=t; cd s; touch k; cd /a; touch k", ["/a/k"]), ("export CDPATH=t; pushd s; touch k", []),
    ("CDPATH=t cd s; touch k", []), ("CDPATH=t; (cd s; touch k); touch k", ["/w/k"]), ("CDPATH+=:t; cd s; touch k", []),
    ("cd s; CDPATH=t; touch k", ["/w/s/k"]), ("CDPATH= cd s; unset CDPATH; cd t; touch k", ["/w/s/t/k"]),
    ("f=k; f+=j; touch $f", []), ("f=k; export f+=j; touch $f", []), ("f=k; f+=j touch $f", ["/w/k"]),
    ("f=k; declare -n g=f; touch $g; f=j; touch $f; touch j", ["/w/j"]), ("f=k; local -n g=f; (f=j; touch $f)", []),
    ("f=k; typeset -gn g=f; touch $f; bash -c 'f=j; touch $f'", ["/w/j"]), ("f=k; export -n f; touch $f", ["/w/k"]),
    ("> o cd s; touch k", []), ("2>&1 cd s; touch k", []), ("f=k; >> o eval x; touch /abs/$f", []),
    ("> o cd s > p; touch k", ["/w/p"]), ("> o ls s; > o sudo cd s; > o; touch k", ["/w/k"]),
    ("echo > {a,b}; touch k", ["/w/k"]), ("(touch a) > {b,c}", []), ("tee a 2>> x{1..3}; echo >& {a,b}", []),
    ("cat <<< {a,b} > o; touch a <<< x{b,c} d", ["/w/o", "/w/a", "/w/d"]),
    ("for x do cd s; touch a; done; touch k", ["/w/s/a"]), ("select x do cd s; touch a; done; touch k", ["/w/s/a"]),
    ("for x; do cd s; touch a; done; touch /abs/k", ["/w/s/a", "/abs/k"]),
    ("unset A; A=1 touch $A", []), ("A=2; A=1 touch $A", ["/w/2"]), ("A=1 touch b; touch $A", ["/w/b"]),
    ("A=2; A=1 touch b > $A.o; A=1 > o; touch $A", ["/w/2.o", "/w/b", "/w/1"]), ("A=2; A=1 < <(x) y; touch $A", []),
    ("A=2; x=$(A=1 touch $A) y; A=1 export B=3 C=$A; touch $A; touch $C; touch $B", ["/w/2", "/w/3"]),
    ("A=1; export B=$A; touch $B", ["/w/1"]), ("cd x y; touch a", []), ("cd -P -- s t; touch a", []),
    ("! cd s && touch a", []), ("! cd s; touch a", ["/w/s/a"]), ("! cd s && touch a; touch b", ["/w/s/b"]),
    ("! { cd s; } && touch a", []), ("{ ! cd s; } && touch a", []), ("! true && touch a", ["/w/a"]),
    ("! cd /a && cd /b && touch a", ["/b/a"]), ("! cd s | x && touch a", ["/w/a"]),
    ("if ! cd s; then touch a; fi", []), ("while ! cd s; do touch a; done", []), ("until ! cd s; do touch a; done", []),
    ("if cd s; then touch a; fi", ["/w/s/a"]), ("if ! cd s; x; then touch a; fi", []),
    ("if ! x; then touch a; fi; ! cd s", ["/w/a"]), ("cd s 2>&1 > o; touch a", ["/w/o", "/w/s/a"]),
    ("if { ! cd s; }; then touch a; fi", []), ("if x; then ! cd s; touch a; fi", ["/w/s/a"]),
    ('S=/a; eval "$c" | tee $S/o; touch $S/k', ["/a/o", "/a/k"]), ('S=/a; eval "$c" & touch $S/k', ["/a/k"]),
    ("D=a:~/x; touch $D", []), ("export D=a:~/x E=b; touch $D; touch $E", ["/w/b"]), ("D=a:b'c':~; touch \"$D\"", []),
    ('D="a:~/x"; touch $D', ["/w/a:~/x"]), ("D=a:'~'/x; E=a\\:~b; F=a=~:b; touch $D $E $F", ["/w/a:~/x", "/w/a:~b", "/w/a=~:b"]),
    ("S=/a; { eval x; S=/b; } | y; touch $S/k", []), ("S=/a; shopt -s lastpipe; x | eval y; touch $S/k", []),
    ("> o A=1 cd s; touch k /abs/k", ["/abs/k"]), ("B=1; > o B=2; touch $B", []), ("read CDPATH; cd s; touch k /abs/k", ["/abs/k"]),
    ("f=k; < l read f; touch x$f", []), ("f=k; > o unset f; touch x$f", []), ("! cd s || exit 1; touch a /abs/a", ["/abs/a"]),
    ("unset A; export A=1 B=$A; touch $B", []), ("A=2; export A=1 B=$A; touch $B; touch $A", ["/w/2", "/w/1"]),
    ("touch k; { touch a k; } > {b,c}; touch j", ["/w/k", "/w/j"]), ("{ touch a; } 2>&1 <<< {b,c}", ["/w/a"]),
    ("export T=/t d=$(touch $T/k); touch $T/j", ["/t/j"]), ("T=/a; T=/t export d=$(touch $T/k)", ["/a/k"]),
    ("f=a; > o export f=b g=$f; touch $f $g", ["/w/b", "/w/a"]), ("f() { :; }; g=a; > o export g=b; touch $g", ["/w/o", "/w/b"]),
    ("> o export CDPATH=t; cd s; touch k", []),
    ("! cd s && x || exit 1; touch a /abs/a", ["/abs/a"]), ("! cd s && x && touch b; touch a", ["/w/s/a"]),
    ("f() { :; }; touch k; { touch a k; f; } > {b,c}", ["/w/k"]), ("f() { :; }; { touch a; f; } > /abs/o", ["/w/a", "/abs/o"]),
    ("f() { :; }; for x in 1 2; do touch $x; f; done > {b,c}", []), ("f() { :; }; { touch a; f; } > o", ["/w/a"]),
    ("T=/a; T=/t d=$(touch $T/k) e=1", ["/t/k"]), ("T=/a; T=/t d=\"$(touch $T/k)\" true", ["/t/k"]), ("T=/a; d=$(touch $T/k) T=/t", ["/a/k"]),
    ("T=/a; T=/t echo $(touch $T/k)", ["/a/k"]), ("T=/a; T=/t export d=$(touch $T/k) e=1", ["/a/k"]),
    ("{ touch a; for x do :; done; } > {b,c}", []), ("{ touch a; for x do :; done > {b,c}; }", ["/w/a"]),
    ('x=1; echo "${x:-"a $(touch e)"}$(touch b)" $(touch c)', ["/w/b", "/w/c"]), ('echo "${x:-"a $(touch e)"}"', ["/w/e"]), ('x=; echo "${x:-"a $(touch e)"}"', ["/w/e"]),
    ('x=; echo "${x-"a $(touch e)"}"', []), ('x=1; echo "${x:+"a $(touch e)"}"', ["/w/e"]), ('x=1; echo "${x}" "a $(touch e)"', ["/w/e"]),
    ("f=a; builtin export f=b; touch $f", []), ("f=a; T=1 command export f=b; touch $f", []), ("f=a; builtin export f; touch $f", ["/w/a"]),
    ("f=a; builtin export g=b > o; touch $f", ["/w/o", "/w/a"]),
    ("T=/a; T=/t A=(1 2) d=$(touch $T/k) e=1", ["/t/k"]), ("T=/a; T=/t A=(1 2) echo $(touch $T/k)", ["/a/k"]), ("A=/a; A=(/x) d=$(touch \"$A/k\") e=1", []),
    ('x=1; echo "${x:-"a; $(touch e)"}$(touch b)"; touch c', ["/w/b", "/w/c"]), ('x=; echo "${x:-"a; $(touch e)"}"', ["/w/e"]),
    ('x=1 d="${x:-"a $(touch e)"}"', []), ('x=1 echo "${x:-"a $(touch e)"}"', ["/w/e"]), ('x=1; x= d="${x:-"a $(touch e)"}"', ["/w/e"]),
    ("touch j; { touch a; for ((;;)) do break; done; } > {b,c}", ["/w/j"]), ("{ touch a; for ((;;)) do break; done; } > /abs/o", ["/w/a", "/abs/o"]),
    ("f=a; builtin declare -n r=f; r=b; touch $f", []), ("f=a; > o command local -n r=f; touch $f", []), ("f=a; builtin declare r=f; touch $f", ["/w/a"]),
    ('echo "${x:-"$(date)"}$(touch b) {}"', ["/w/b"]), ('echo "${x:-"$(date)"{}$(touch b)"', ["/w/b"]), ('echo "${x:-"$(date)" $(touch b) {}"', []),
    ("T=/a; A=(1) T=/t; touch $T/k", []), ('A=(x y); touch "$A/k"', []), ('declare -a A=(x y); touch "$A/k"', []), ("T=/a; A=(1); touch $T/k", ["/a/k"]), ("T=/a; A=(1 # one\nT=2\n); touch $T/k", ["/a/k"]),
    ("A=(); T=/a; touch $T/k", ["/a/k"]), ("T=/a; A=(1) B=(2) T=/t; touch $T/k", []), ("T=/a; A=(1) T=/t d=$(touch $T/k); touch $T/j", ["/t/k"]),
    ('x=1; echo "${x:-"a; touch e"}"', []), ('echo "${x:-"a; touch e"}"; touch k', ["/w/k"]), ('cd s && echo "${x:-"a & b"}"; touch k', ["/w/s/k"]), ('d=/a; d="${x:-"b; c"}"; touch $d/k', []),
    ('touch "${x:-"a && b"}"; touch j', ["/w/j"]), ('echo "${x:-"a > f; $(touch e; touch f) | ${y}"}$(touch b)" > o; touch k', ["/w/e", "/w/f", "/w/b", "/w/o", "/w/k"]),
])
def test_a_write_the_shell_may_make_elsewhere_is_left_out(command, writes):
    assert scan(command, "/w")[2] == writes


@pytest.mark.parametrize("command,expected", [
    ("export cat f.py", (None, [], [])),
    ("export PATH=/usr/bin:$PATH grep x f.py", (None, [], [])),
    ("readonly x=1", (None, [], [])),
    ("local -a arr=(x y)", (None, [], [])),
    # A bare assignment list behind the builtin still carries.
    ("export T=/tmp; cat $T/f.py", ("whole", ["/tmp/f.py"], [])),
    # negative space: the flags stay transparent on the
    # still-refusing arms too — a capture behind them books no intake,
    # a plain assignment behind them invents no target, and a flag
    # followed by a non-assignment still refuses the segment.
    ("local -r f=$(cat a.py)", (None, [], [])), ("local -r x=plain.txt", (None, [], [])), ("export -f myfunc", (None, [], [])),
    ("declare -r x=1 cat f.py", (None, [], [])),
])
def test_declaration_builtin_args_are_not_commands(command, expected):
    """The builtin's non-assignment words are identifier
    arguments bash rejects, never a command that runs."""
    assert scan(command, "/work") == expected
