"""Line churn read from Bash command text, nothing executed; a write of unknown size counts one line per call."""
import re
import warnings

import pytest
from claudit_shell import churn_survives_error, scan

from backend.bash_churn import bash_churn


@pytest.mark.parametrize("command,expected", [
    ('echo "EXIT=$?" > out.txt', (1, 0)),
    ('echo "exit=$?" >> out.txt', (1, 0)), ("cat > f <<< z\nl1\nl2", (1, 0)), ("tee f <<< z", (1, 0)), (r"printf 'a\nb\n' | tee f <<< z", (1, 0)), (r"printf 'a\nb\n' > f 0<<< z", (2, 0)), ("cat <<< z; for f in a b; do\ncat > $f <<E\nl1\nE\ndone", (2, 0)),
    ('timeout 500 python3 -u scripts/run.py > out.txt 2>&1; echo "EXIT=$?" >> out.txt', (1, 0)),
    ('{ python3 scripts/run.py; echo "EXIT=$?"; } > out.txt', (1, 0)),
    ('echo "EXIT=$?" | tee out.txt copy.txt', (1, 0)),
    ('echo "EXIT=$?" < input.txt | tee out.txt', (1, 0)),
    ('echo "EXIT=$?" | tee out.txt 3< input.txt', (1, 0)),
    ('echo "EXIT=$?"', (0, 0)),
    ('echo "EXIT=$?" > /dev/null', (0, 0)),
    ('echo "EXIT=$?" | tee /dev/null', (0, 0)),
    ('echo "EXIT=$?" > /dev/null | tee out.txt', (0, 0)),
    ('echo "EXIT=$?" 2> out.txt', (0, 0)),
    ('echo "EXIT=$?" | sed s/EXIT/exit/ > out.txt', (1, 0)),
    ("echo 'echo \"EXIT=$?\" > out.txt'", (0, 0)),
    ('echo "$UNKNOWN" > out.txt', (1, 0)),
    ('echo "EXIT=$?$UNKNOWN" > out.txt', (1, 0)),
    ('echo "EXIT=$?" "$UNKNOWN" > out.txt', (1, 0)),
    ('echo -e "EXIT=$?" > out.txt', (1, 0)),
    ('echo "EXIT=$?" | tee out.txt < /dev/null', (0, 0)),
    ('echo "EXIT=$?" | tee out.txt < input.txt', (1, 0)),
    ('echo "EXIT=$?" | tee out.txt 0<&3', (1, 0)),
    ('echo "EXIT=$?" | tee out.txt <&-', (0, 0)),
    ('echo "EXIT=$?" | tee out.txt 0< input.txt', (1, 0)),
    ('echo "EXIT=$?" | tee out.txt 00< /dev/null', (0, 0)),
    ('echo "EXIT=$?" | tee out.txt 000< /dev/null', (0, 0)),
    ('echo "EXIT=$?" | tee out.txt 00<&-', (0, 0)),
    ('echo "EXIT=$?" | tee out.txt 1< /dev/null', (1, 0)),
    ('echo "EXIT=$?" | tee out.txt 01< /dev/null', (1, 0)),
    # `1<` is never stdin: only the fd's value keeps real.txt here.
    ('cat < real.txt 1< /dev/null > f.txt', (1, 0)),
    *[(r"printf 'a\nb\n' | tee out.txt " + redirect, expected) for redirect, expected in [
        ("< /dev/null", (0, 0)), ("< input.txt", (1, 0)), ("0<&3", (1, 0)),
        ("<&-", (0, 0)), ("0< input.txt", (1, 0)),
    ]],
    (r"printf 'a\nb\n' < input.txt | tee out.txt", (2, 0)),
    (r"printf 'a\nb\n' | tee out.txt 3< input.txt", (2, 0)),
    (r"printf 'a\nb\n' | tee first.txt | tee second.txt < input.txt", (2, 0)),
])
def test_exit_marker_payloads(command, expected):
    assert bash_churn(command) == expected


def test_loop_carried_path_bindings_do_not_multiply_churn():
    command = ("python3 - <<'PY'\np='old.md'\n"
               "for item in ['a.md','b.md']:\n"
               "    open(p,'w').write('literal\\npayload')\n"
               "    p=item\nPY")
    assert scan(command)[2] == ["old.md", "a.md"]
    assert bash_churn(command) == (1, 0)


@pytest.mark.parametrize("command,expected", [
    (r"printf 'a\nb\nc\n' > probe.txt", (3, 0)),
    (r"printf 'a\nb\n' > f; echo k=~/y >> f", (3, 0)),
    (r"printf '%s\n' 'a' 'b' > probe.txt", (2, 0)),
    (r"printf '%% %s %s\n' a b c d > probe.txt", (2, 0)),
    (r"printf '%s' a b > probe.txt", (1, 0)),
    (r"printf '%s' 2 > probe.txt", (1, 0)),
    *[(rf"printf 'a\n' {tail}", (0, 0)) for tail in ("2> probe.txt", ">&2", "| tee /dev/null", "> /dev/null", "")],
    *[(rf"printf 'a\n' {tail}", (1, 0)) for tail in ("> probe.txt 2>&1", ">| probe.txt", "&> probe.txt", "&>> probe.txt")],
    (r"printf 'a\n' | tee --unknown probe.txt", (0, 0)),
    (r"printf 'a\n' | tee /dev/null > probe.txt", (1, 0)),
    (r"printf 'a\n' > /dev/null | tee probe.txt", (0, 0)),
    (r"printf '%s\n' '$LITERAL' > probe.txt", (1, 0)),
    (r"printf 'a\n' | tee a.txt b.txt", (1, 0)),
    (r'printf "%s\n" "$UNKNOWN" > probe.txt', (1, 0)),
    ("printf '%s\\n' \"'$UNKNOWN'\" > probe.txt", (1, 0)),
    ("sed -i '2a text\ns/old/new/' README", (1, 0)),
    (r"sed -i '2a one\\ntwo' README", (1, 0)),
    (r"printf '%d\n' 42 > probe.txt", (1, 0)),
    (r"printf 'a\n' | sed s/a/b/ > probe.txt", (1, 0)),
    (r"printf 'a\n' | tee a.txt | sed s/a/b/ > b.txt", (1, 0)),
    (r"{ printf 'a\n'; sed -n '1,2p' old.txt; printf 'b\n'; } > probe.txt", (2, 0)),
    ("{\n printf 'a\\n';\n} > README.new.md\nmv README.new.md README.md\n", (1, 0)),
    (r"cd /work && { printf 'a\n'; sed -n '1,3p' README.md; } > README.new.md && mv README.new.md README.md", (1, 0)),
    (r"{ printf 'a\n'; } | sed s/a/b/ > probe.txt", (1, 0)),
    (r"{ printf 'a\n' > /dev/null; } > probe.txt", (0, 0)),
    # Escaped quotes are literal bytes, so this > is real shell syntax.
    (r"echo \"printf 'a\\n' > probe.txt\"", (1, 0)),
    (r"printf 'a\n' > \"$OUT\"", (1, 0)),
    ("printf 'unterminated", (0, 0)),
    (r"sed -i '311a !tests/docs/\ntests/docs/*\n!tests/docs/*.ts' .gitignore", (3, 0)),
    (r"sed '2a one\ntwo' README > out.txt", (2, 0)),
    (r"sed '2a one\ntwo' README | head -1 > out.txt", (1, 0)),
    (r"sed -i '2a text' README > out.txt", (1, 0)),
    (r"sed '2a one\ntwo' README", (0, 0)),
    (r"sed -i 's/a/b/' README", (1, 1)),
    (r"sed -i '/regex/a text' README", (1, 0)),
    (r"sed -i -f dynamic.sed -e '2a text' README", (1, 0)),
    (r"sed -i '2a text'", (0, 0)),
    ("sed -i '2a\\\none\\\ntwo' README", (2, 0)),
    ("cp src.txt dst.txt; mv dst.txt final.txt", (1, 0)),
    (r"perl -pi -e 's/(a)/$1$1/g' file.ts", (1, 0)),
    pytest.param('echo "EXIT=$?" | tee out.txt <<\'EOF\'\na\nb\nEOF', (2, 0),
                 id='test_receiving_heredoc_replaces_exit_marker'),
    pytest.param("cat > /tmp/f.txt <<'EOF'\nalpha\nbeta\nEOF\n", (2, 0), id='test_cat_heredoc_into_file_counts_body_lines'),
    pytest.param("cat >> notes.md <<'EOF'\na\nb\nc\nEOF\n", (3, 0), id='test_cat_append_heredoc_counts_body_lines'),
    pytest.param("cat > existing.py <<'EOF'\nnew\nEOF\n", (1, 0), id='test_overwrite_heredoc_reports_zero_deletions'),
    pytest.param("tee -a /etc/hosts <<'EOF'\n1.2.3.4 host\nEOF\n", (1, 0), id='test_tee_heredoc_counts_body_lines'),
    pytest.param("cat <<'EOF' > out.txt\nx\ny\nEOF\n", (2, 0), id='test_redirect_written_after_the_opener_still_counts'),
    pytest.param("cat > f <<'EOF'\nEOF\n", (0, 0), id='test_empty_heredoc_body_counts_zero'),
    pytest.param("cat > f <<EOF\none\ntwo\nEOF\n", (2, 0), id='test_unquoted_heredoc_tag_is_recognised'), ("cat > f <<E\na \\\nb\nE", (1, 0)), ("cat > f <<'E'\na \\\nb\nE", (2, 0)), ("cat > f <<E\na \\\\\nb\nE", (2, 0)), ("cat > f <<E\na\nE\\\n\ntouch k", (1, 0)),
    *[(f"{opened}for x in a b; do cat > f <<E\nl1\nl2\nE\ndone{closed}", (4, 0)) for opened, closed in [
        ("", ""), ("{ ", "; }"), ("( ", " )"), ("if ", "; then :; fi"), ("while ", "; do break; done"), ("until ", "; do :; done"),
        ("if x; then ", "; elif x; then :; fi"), ("if x; then :; elif ", "; then :; else :; fi"), ("if x; then :; else ", "; fi"), ("! ", ""),
        ("case a in a) ", ";; esac"), ("case a in b) y;; (a) ", ";; esac"), ("g() ", "; g"), ("function g ", "; g"), ("coproc N ", "")]],
    *[(f"{line} <<E\nl1\nl2\nE", (added, 0)) for line, added in [
        ("[[ a > b ]] && cat", 0), ("[[ a > b ]] && cat > f", 2), ("(( a > b )) && cat", 0), ("(( a > b )) && cat > f", 2),
        ("echo $((a > b)) && cat", 0), ('echo "$((a > b))" $((a>b)) && cat > f', 2), ("x=$((a) | (cat > f))", 2),
        ("if ((a>(b>c))); then cat; fi", 0), ("((x); (cat > f))", 2)]],
    *[(f"{opened} for x in a b; do cat > f <<E\nl1\nl2\nE\ndone", (added, 0)) for opened, added in [
        ("while echo {", 2), ("while echo $(x) {", 2), ("while cat < <(x) {", 2), ("f() {", 4), ("function f {", 4), ("coproc {", 4),
        ("coproc N {", 4), ("case x in x) {", 4), ("for ((;;)) {", 4), ("if x; then {", 4), ("while echo function f {", 2),
        ("while echo do", 2), ("while echo !", 2), ("while (x) do", 4), ("while [[ a ]] do", 4),
        ("for ((;;)) do", 4), ("if if x; then y; fi then", 4), ("while for y in z; do x; done do", 4), ("case x in x) !", 4),
        ("while case x in x) y;; esac do", 4), ("coproc", 4), ("while echo coproc", 2),
        ("while echo $(case a in a) { x; } esac) {", 2)]],
    *[(f"x=$(case a in {arm}) {{ for x in a b; do cat > f <<E\nl1\nl2\nE\ndone; }};; esac)", (4, 0)) for arm in [
        "a", "(a", "b) y;; a|c", "b) case b in b) y;; esac;; a"]],
    ("cat <<\\EOF > o\nl1\nEOF", (1, 0)), ("cat <<\\EOF > o\na \\\nb\nEOF", (2, 0)),
    pytest.param("cat > f <<-'EOF'\n\ta\n\tb\n\tEOF\n", (2, 0), id='test_dash_suppressed_heredoc_terminator_is_recognised'),
    pytest.param("cat > a <<'A'\n1\n2\nA\n"
                 "cat >> b <<'B'\n3\nB\n", (3, 0),
                 id='test_multiple_file_heredocs_in_one_command_sum'),
    pytest.param("git add x && git commit -q -F - <<'EOF'\n"
                 "fix: a thing\n\nbody line\nEOF\n", (0, 0),
                 id='test_commit_message_heredoc_is_not_churn'),
    pytest.param("git commit -m \"$(cat <<'EOF'\nsubject\n\nbody\nEOF\n)\"\n", (0, 0),
                 id='test_commit_message_via_command_substitution_is_not_churn'),
    pytest.param("psql -d db <<'SQL'\nSELECT 1;\nSQL\n", (0, 0), id='test_psql_heredoc_is_not_churn'),
    pytest.param("python3 -m pytest tests/ -q > /tmp/out.txt", (1, 0), id='test_output_capture_redirect_uses_write_estimate'),
    pytest.param("ls -la /root && git status --porcelain", (0, 0), id='test_plain_command_yields_zero'),
    pytest.param("", (0, 0), id='test_empty_command_yields_zero'),
    pytest.param("git apply <<'PATCH'\n"
                 "--- a/x.py\n"
                 "+++ b/x.py\n"
                 "@@ -1,3 +1,4 @@\n"
                 " ctx\n"
                 "-old one\n"
                 "-old two\n"
                 "+new one\n"
                 "+new two\n"
                 "+new three\n"
                 "PATCH\n", (3, 2),
                 id='test_inline_git_apply_counts_hunk_lines'),
    pytest.param("patch -p1 <<'DIFF'\n"
                 "--- a/y\n"
                 "+++ b/y\n"
                 "@@ -1 +1 @@\n"
                 "-a\n"
                 "+b\n"
                 "DIFF\n", (1, 1),
                 id='test_inline_patch_command_counts_hunk_lines'),
    pytest.param("python3 - <<'PY'\n"
                 "import pathlib\n"
                 "p = pathlib.Path('backend/db.py')\n"
                 "s = p.read_text()\n"
                 "s = s.replace('a\\nb', 'x\\ny\\nz')\n"
                 "p.write_text(s)\n"
                 "PY\n", (3, 2),
                 id='test_python_heredoc_literal_replace_counts_both_sides'),
    pytest.param("python3 - <<'PY'\n"
                 "import re, pathlib\n"
                 "p = pathlib.Path('f')\n"
                 "p.write_text(re.sub('old', 'new\\nnew2', p.read_text()))\n"
                 "PY\n", (2, 1),
                 id='test_python_heredoc_re_sub_literals_counted'),
    pytest.param("python3 - <<'PY'\n"
                 "s = open('f').read()\n"
                 "print(s.replace('a', 'b\\nc'))\n"
                 "PY\n", (0, 0),
                 id='test_python_heredoc_that_never_writes_is_not_churn'),
    pytest.param("python3 - <<'PY'\n"
                 "import pathlib, sys\n"
                 "old, new = sys.argv[1], sys.argv[2]\n"
                 "p = pathlib.Path('f')\n"
                 "p.write_text(p.read_text().replace(old, new))\n"
                 "PY\n", (1, 0),
                 id='test_python_replace_with_non_literal_arguments_uses_write_estimate'),
    pytest.param("python3 - <<'PY'\n"
                 "import pathlib\n"
                 "pathlib.Path('f').write_text('one\\ntwo\\nthree\\n')\n"
                 "PY\n", (3, 0),
                 id='test_python_write_text_of_a_string_literal_counts_as_added'),
    pytest.param("python3 -c 'import pathlib\np=pathlib.Path(\"f\")\n"
                 "p.write_text(p.read_text().replace(\"a\", \"b\\nc\"))'", (2, 1),
                 id='test_python_dash_c_literal_replace_is_counted'),
    pytest.param("python3 - <<'PY'\n"
                 "def broken(:\n"
                 "PY\n", (0, 0),
                 id='test_syntactically_invalid_python_yields_zero'),
    pytest.param("node - <<'JS'\n"
                 "require('fs').writeFileSync('f', 'a\\nb')\n"
                 "JS\n", (0, 0),
                 id='test_non_python_interpreter_heredoc_yields_zero'),
    pytest.param("python3 - <<'PY'\n"
                 "import pathlib\n"
                 "p = pathlib.Path('enroll.go')\n"
                 "old = 'a\\nb\\n'\n"
                 "new = 'x\\n'\n"
                 "s = p.read_text()\n"
                 "assert s.count(old) == 1\n"
                 "p.write_text(s.replace(old, new))\n"
                 "PY\n", (1, 2),
                 id='test_python_replace_through_single_assignment_literals_is_counted'),
    pytest.param("python3 - <<'PY'\n"
                 "import pathlib\n"
                 "p = pathlib.Path('f')\n"
                 "new = 'one'\n"
                 "new = new + open('other').read()\n"
                 "p.write_text(p.read_text().replace('old', new))\n"
                 "PY\n", (1, 0),
                 id='test_python_replace_through_a_rebound_name_uses_write_estimate'),
    pytest.param("python3 - <<'PY'\n"
                 "import pathlib\n"
                 "p = pathlib.Path('f')\n"
                 "s = p.read_text()\n"
                 "for new in ('a', 'b'):\n"
                 "    s = s.replace('old', new)\n"
                 "p.write_text(s)\n"
                 "PY\n", (1, 0),
                 id='test_python_replace_through_a_loop_variable_uses_write_estimate'),
    pytest.param("python3 - <<'PY'\n"
                 "p = 'a.md'; t = open(p).read()\n"
                 "old = 'x\\ny'\n"
                 "new = 'z'\n"
                 "open(p, 'w').write(t.replace(old, new))\n"
                 "p = 'b.md'; t = open(p).read()\n"
                 "old = 'q'\n"
                 "new = 'r\\ns\\nt'\n"
                 "open(p, 'w').write(t.replace(old, new))\n"
                 "PY\n", (4, 3),
                 id='test_python_replace_through_sequentially_rebound_names_is_counted'),
    pytest.param("python3 - <<'PY'\n"
                 "import re\n"
                 "def sub(path, old, new):\n"
                 "    t = open(path, encoding='utf-8').read()\n"
                 "    assert old in t, (path, old)\n"
                 "    open(path, 'w', encoding='utf-8').write(t.replace(old, new))\n"
                 "sub('a.md', 'one\\ntwo', 'three')\n"
                 "sub('b.md', 'four', 'five\\nsix')\n"
                 "PY\n", (3, 3),
                 id='test_python_replace_through_a_local_helper_is_counted'),
    pytest.param("python3 - <<'PY'\n"
                 "import sys\n"
                 "def sub(path, old, new):\n"
                 "    open(path, 'w').write(open(path).read().replace(old, new))\n"
                 "sub('a.md', sys.argv[1], sys.argv[2])\n"
                 "PY\n", (1, 0),
                 id='test_python_helper_called_with_variable_strings_uses_write_estimate'),
    pytest.param("python3 - <<'PY'\n"
                 "def sub(path, old, new):\n"
                 "    open(path, 'w').write(open(path).read().replace(old, new))\n"
                 "PY\n", (0, 0),
                 id='test_python_helper_body_is_not_counted_on_its_own'),
    pytest.param("grep x f.py 2>| g.txt", (1, 0), id='test_stream_redirect_into_a_pipe_target_counts_the_churn_line'),
    pytest.param("echo hi >& both.txt", (1, 0), id='test_echo_into_fd_dup_filename_books_its_payload'),
    pytest.param("cat <<EOF 1>&2\nline1\nline2\nline3\nEOF\n", (0, 0), id='test_heredoc_cat_through_an_fd_dup_books_no_churn_case'),
    pytest.param("cat <<EOF f1> out.txt\nl1\nl2\nl3\nEOF\n", (1, 0), id='test_word_adjacent_digit_is_a_word_not_an_fd_prefix'),
    pytest.param("cat <<EOF 0> f.txt\nline1\nline2\nline3\nEOF\n", (0, 0), id='test_heredoc_sink_line_stays_off_for_a_bare_fd_zero'),
    ("printf '%s' {text} > out.txt", (1, 0)),
    ("printf '%s\\n' a{b,c} > out.txt", (0, 0)),
    ("printf '%s\\n' '{a,b}' > out.txt", (1, 0)),
    ("{ printf '%s\\n' {text}; } > out.txt", (1, 0)),
    ("printf 'a\\nb\\n' | tee out.txt <<'EOF'\nx\nEOF", (1, 0)),
    ("printf 'a\\nb\\n' | tee out.txt 0<<'EOF'\nx\nEOF", (1, 0)),
    ("printf 'a\\nb\\n' | tee out.txt <<-'EOF'\nx\nEOF", (1, 0)),
    ("printf 'a\\nb\\n' | tee out.txt", (2, 0)),
    ("tee out.txt <<'EOF'\nx\nEOF", (1, 0)),
    ("printf 'a\\nb\\n' | tee first.txt\ntee out.txt <<'EOF'\nx\nEOF", (3, 0)),
    ("echo hi 01> f.txt", (1, 0)),
    ("echo hi 001> f.txt", (1, 0)),
    ("echo hi 01> /dev/null", (0, 0)),
    *[(f"{interp} - <<'PY'\np = 'f.md'\nt = open(p).read()\n"
       "open(p, 'w').write(t.replace('a\\nb', 'c'))\nPY\n", (1, 2))
      for interp in (".venv/bin/python", "/usr/bin/python3", "./venv/bin/python3.13")],
])
def test_literal_shell_payloads(command, expected):
    assert bash_churn(command) == expected


@pytest.mark.parametrize("body,expected", [
    ("marker='end\\n'; entry='new\\n'; p=Path('README.md')\n"
     "p.write_text(p.read_text().replace(marker, entry + marker))", (1, 0)),
    ("old='a'; new=old + '\\nb'; new=new + '\\nc'\n"
     "open('f','w').write(text.replace(old, new))", (3, 1)),
    ("new='a'; new=unknown + new\nopen('f','w').write(text.replace('b',new))", (1, 0)),
    ("new=1 + 'a'\nopen('f','w').write(text.replace('b',new))", (1, 0)),
    ("new=Path('a') + 'b'\nopen('f','w').write(text.replace('b',new))", (1, 0)),
    ("p=Path('a'); new=p + 'b'\nopen('f','w').write(text.replace('b',new))", (1, 0)),
    ("for p in ['a.md', 'b.md']:\n    if Path(p).exists():\n"
     "        Path(p).write_text(text.replace('old','new\\nnew'))", (1, 0)),
    pytest.param("x='a'\n" + "x=x+x\n" * 30 + "open('f','w').write(x)", (1, 0),
                 id="payload-growth-bound"),
    pytest.param("new=" + "+".join(["'a'"] * 100) + "\nopen('f','w').write(new)", (1, 0),
                 id="concatenation-depth-bound"),
])
def test_python_bounded_literal_expressions(body, expected):
    assert bash_churn("python3 - <<'PY'\n" + body + "\nPY") == expected


def test_parsing_a_body_with_a_bad_escape_emits_no_warning():
    """Ingest parses about 200k scripts nobody will edit: a leaked SyntaxWarning would flood the journal."""
    cmd = ("python3 - <<'PY'\n"
           "import pathlib\n"
           "pathlib.Path('f').write_text('cost: \\$5')\n"
           "PY\n")
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        bash_churn(cmd)
    assert [str(w.message) for w in caught] == []


def test_lone_heredoc_write_does_not_survive_an_error():
    cmd = "cat > missing/f.py <<'EOF'\nx\nEOF\n"
    assert churn_survives_error(cmd, "bash: missing/f.py: No such file or directory") is False


@pytest.mark.parametrize("context,expected", [
    ("cat <<E | tee >&2", []),
    ("tee <<E >&2", []),
    ("cat <<E | tee f.txt >&2", ["f.txt"]),
    ("cat <<E | tee -a log.txt", ["log.txt"]),
    ("cat <<E | tee 2.py", ["2.py"]),
    ("cat <<E | tee <f.txt", []),
    ("cat <<E | tee <f.txt out.txt", ["out.txt"]),
    ("cat <<E | tee 2<f.txt", []),
    ("cat <<E | tee 3<in.txt", []),
    ("cat <<E | tee 2<f.txt out.txt", ["out.txt"]),
    ("cat <<E | tee <<$TAG", []),
    ("cat <<E | tee 2<<$TAG", []),
    ("cat <<E | tee 'open", []),
    ("cat <<E > 'a b.txt' | tee c.txt | tee d.txt", ["a b.txt", "c.txt"]),
    ("cat <<E > a.txt | tee ; b.txt", ["a.txt"]),
])
def test_tee_arm_books_no_operator_tokens(context, expected):
    """The tee arm reads raw shlex tokens, where `>&2` looks like a path."""
    command = context + "\nbody\nE\npython3 run.py"
    assert churn_survives_error(command, "Exit code 1") is bool(expected)
    for word in {*expected, *re.findall(r"[\w.]+", context.partition("tee")[2])}:
        assert churn_survives_error(command, f"bash: {word}: Permission denied") is (
            bool(expected) and word not in expected), word


@pytest.mark.parametrize("fd", ["11>", "10>", "100>"])
def test_heredoc_sink_line_through_multi_digit_fds(fd):
    """Bash opens f.txt for any fd: a write of unknown size, one line as for a single-digit fd."""
    command = f"cat <<EOF {fd} f.txt\nline1\nline2\nline3\nEOF\n"
    assert bash_churn(command) == (1, 0)


def test_folded_fd_zero_narrows_other_sink_and_replaces_stdin():
    """`00>` is `0>`, no other sink; `00<` replaces stdin."""
    assert bash_churn("cat /dev/null 00> f.txt") == (0, 0)
    assert bash_churn("cat /dev/null 0> f.txt") == (0, 0)
    assert bash_churn(r"printf 'a\nb\n' | tee g.txt 00< f.txt") == (1, 0)


@pytest.mark.parametrize("redirect,expected", [
    ('> f.txt', (3, 0)),
    ('>| f.txt', (3, 0)), ('&> f.txt', (3, 0)), ('&>> f.txt', (3, 0)),
    ('>& f.txt', (3, 0)),
    ('1> f.txt', (3, 0)),
    ('1>& f.txt', (3, 0)),
    ('01> f.txt', (3, 0)),
    ('>&2', (0, 0)),
    ('2>&1', (0, 0)),
    ('>&-', (0, 0)),
    ('2> f.txt', (1, 0)),
    ('21> f.txt', (1, 0)),
])
def test_heredoc_cat_redirects(redirect, expected):
    """Only stdout-to-file redirects book the body; higher fds book a sink line."""
    command = f"cat <<EOF {redirect}\nline1\nline2\nline3\nEOF\n"
    assert bash_churn(command) == expected


@pytest.mark.parametrize("command,text,expected", [
    pytest.param("mkdir -p d && cat > d/f.py <<'EOF'\nx\nEOF\npython3 d/f.py", 'bash: d/f.py: Permission denied', False,
                 id='heredoc_write_whose_target_failed_does_not_survive'),
    pytest.param("cat > f.py <<'EOF'\nx\nEOF\npython3 f.py", 'No space left on device', False,
                 id='disk_failure_never_survives-No space left on device'),
    pytest.param("cat > f.py <<'EOF'\nx\nEOF\npython3 f.py", 'Read-only file system', False, id='disk_failure_never_survives-Read-only file system'),
    pytest.param("python3 - <<'PY'\nt = open('f').read(); assert 'a' in t\nopen('f', 'w').write(t.replace('a', 'b'))\nPY\ngit diff --stat", 'AssertionError', False,
                 id='python_edit_body_does_not_survive_an_error'),
    pytest.param('cat <<E | tee >&2 real.txt\nbody\nE\npython3 2.py', "python3: cannot open file '2.py': No such file or directory", True,
                 id='fd_dup_target_is_not_an_error_line_path'),
    pytest.param('cat <<E | tee >&2\nbody\nE\npython3 2.py', "python3: cannot open file '2.py': No such file or directory", False,
                 id='tee_into_stderr_alone_has_no_survivable_write'),
])
def test_heredoc_error_survival(command, text, expected):
    assert churn_survives_error(command, text) is expected
