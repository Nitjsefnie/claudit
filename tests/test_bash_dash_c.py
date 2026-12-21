from __future__ import annotations

import io
import itertools
import json
import random
import re
import shlex
from pathlib import Path
import subprocess
import sys

import pytest

import claudit_shell
from backend.bash_churn import _python_scan


# shlex reference: what the scan must find, however it gets there.
_PYTHON_WORD = r"(?:^|[|;&(]|\s)(?:\S*/)?python(?:3(?:\.\d+)?)?"
_PYTHON_STDIN = re.compile(_PYTHON_WORD + r"\s+-(?:\s|$)")
_PYTHON_DASH_C = re.compile(_PYTHON_WORD + r"\s+-c\s")


def _dash_c_sources(text: str) -> list[str]:
    """Script bodies passed as `python3 -c '<code>'`."""
    out: list[str] = []
    for m in _PYTHON_DASH_C.finditer(text):
        try:
            tokens = shlex.split(text[m.end():], comments=False, posix=True)
        except ValueError:
            continue
        if tokens:
            out.append(tokens[0])
    return out


def _budgeted_reference(text: str, budget: int) -> tuple[list[str], int]:
    """Apply the span budget to the reference's candidates."""
    scripts: list[str] = []
    kept_span_chars = 0
    for match in _PYTHON_DASH_C.finditer(text):
        position = match.end()
        stream = io.StringIO(text)
        stream.seek(position)
        lexer = shlex.shlex(stream, posix=True)
        lexer.whitespace_split = True
        lexer.commenters = ""
        try:
            token = lexer.get_token()
            span_chars = stream.tell() - position
            while lexer.get_token() is not None:
                pass
        except ValueError:
            continue
        if token is None or kept_span_chars + span_chars > budget:
            continue
        scripts.append(token)
        kept_span_chars += span_chars
    return scripts, kept_span_chars


@pytest.fixture(name="scripts_of")
def _scripts_of():
    """The Python scripts a command hands the bound reader, in order."""
    seen: list[str] = []

    def reader(source: str) -> tuple[int, int, tuple[str, ...], bool]:
        seen.append(source)
        return 0, 0, (), False

    def scripts_of(command: str) -> list[str]:
        seen.clear()
        claudit_shell.churn(command)
        return seen[:]

    claudit_shell.bind(reader)
    yield scripts_of
    claudit_shell.bind(_python_scan)


_EXHAUSTIVE_TOKENS = (
    "python", "python3", "/", "(", ";", " ", "-c", "x",
)
_RANDOM_TOKENS = _EXHAUSTIVE_TOKENS + (
    "|", "&", "\t", "\u2003", "\u3000", "\x1c", "\xa0", "\u2028",
    "python3.12", ".venv/bin/python", "print(1)", "'a b'", '"c d"',
    "\\'", '\\"', "\n", "-", "'", '"', "\\",
)
_RANDOM_INPUT_COUNT = 3_000
_INVALID_SUFFIX_INPUT_COUNT = 300
_INVALID_PREFIX_TOKENS = tuple(token for token in _RANDOM_TOKENS if not any(char in token for char in "'\"\\"))
_SCRIPT_SPAN_LIMIT = 1_000_000


def _differential_inputs():
    """Exhaust token sequences, then cover less common forms deterministically."""
    for length in range(7):
        for pieces in itertools.product(_EXHAUSTIVE_TOKENS, repeat=length):
            yield "".join(pieces)

    rng = random.Random(25_529_729)
    for _ in range(_RANDOM_INPUT_COUNT):
        yield "".join(rng.choice(_RANDOM_TOKENS) for _ in range(rng.randrange(41)))
    for _ in range(_INVALID_SUFFIX_INPUT_COUNT):
        prefix = "".join(rng.choice(_INVALID_PREFIX_TOKENS) for _ in range(rng.randrange(41)))
        yield prefix + rng.choice(("'", '"', "\\"))


def _unicode_suffix_inputs():
    separators = ("\u3000", "\x1c", "\xa0", "\u2028")
    for separator in separators:
        for ending in ("'", '"', "\\"):
            for count in (1, 2, 4, 8, 16, 32):
                text = f"python{separator}-c{separator}x{separator}" * count
                yield text + ending
        for script in ("value", "'a b'", '"c d"', "\\'", '\\"'):
            yield f"python{separator}-c{separator}{script}{separator}"


@pytest.mark.parametrize("inputs,expected_count", [
    (_differential_inputs, sum(len(_EXHAUSTIVE_TOKENS) ** length for length in range(7))
     + _RANDOM_INPUT_COUNT + _INVALID_SUFFIX_INPUT_COUNT),
    (_unicode_suffix_inputs, 4 * (3 * 6 + 5)),
], ids=["differential", "unicode-suffixes"])
def test_matchers_and_scripts_match_the_shlex_reference(inputs, expected_count, scripts_of):
    checked = 0
    for text in inputs():
        line = text.rpartition("\n")[2] + "  "  # the opener's line, its marker cut
        reads_stdin = "BODY" in scripts_of(text + " <<E\nBODY\nE")
        assert reads_stdin == (_PYTHON_STDIN.search(line) is not None), f"stdin mismatch for {text!r}"
        assert scripts_of(text) == _dash_c_sources(text), f"script mismatch for {text!r}"
        checked += 1

    assert checked == expected_count


@pytest.mark.parametrize("command,expected", [
    ("python -c python -c x", ["python"]),
    ("python -c ''", [""]),
    ("python -c ", []),
    ("python -c x 'unclosed", []),
    ("python -c x python -c y 'unclosed", []),
    ("python -c x \\", []),
    ("/usr/bin/python -c x", ["x"]),
    ("cmd;dir/python -c x", ["x"]),
])
def test_prefix_consumption_and_shlex_suffix_edges(command, expected, scripts_of):
    assert scripts_of(command) == expected


def _run_timing_case(program: str) -> dict:
    completed = subprocess.run(
        [sys.executable, "-c", program], capture_output=True, check=False,
        cwd=Path(__file__).resolve().parents[1], text=True, timeout=120.0)
    assert completed.returncode == 0, completed.stderr
    measurement = json.loads(completed.stdout)
    assert measurement["cpu"] < 5.0, f"{measurement['cpu']:.3f}s CPU"
    return measurement


def _timed_scripts(text_expression: str) -> dict:
    return _run_timing_case(
        "import json\n"
        "from time import process_time\n"
        "import claudit_shell\n"
        "scripts = []\n"
        "claudit_shell.bind(lambda source: (scripts.append(source), (0, 0, (), False))[1])\n"
        f"text = {text_expression}\n"
        "started = process_time()\n"
        "claudit_shell.churn(text)\n"
        "cpu = process_time() - started\n"
        "print(json.dumps({'cpu': cpu, 'count': len(scripts), 'chars': sum(map(len, scripts))}))\n")


@pytest.mark.parametrize("text_expression,expected_count", [
    pytest.param("'(' * 200_000", 0, id="long delimiter run"),
    pytest.param("'cat <<A ' + '(' * 200_000", 0, id="Python stdin matcher"),
    pytest.param("'python3 -c x ' * 20_000", 20_000, id="repeated python -c scripts"),
    pytest.param("('python\\u3000-c\\u3000x\\u3000' * 20_000) + \"'\"", 0,
                 id="unicode whitespace with unmatched quote"),
    # Text the shell syntax scans must not reread from each opener.
    pytest.param("'${' * 400_000", 0, id="unclosed parameter expansions"),
    pytest.param("'a' + '{' * 900_000", 0, id="unclosed braces"),
    pytest.param("'<<' + ' <<' * 300_000", 0, id="openers without a tag"),
])
def test_quadratic_reproducers_finish_within_the_bounded_budget(text_expression, expected_count):
    assert _timed_scripts(text_expression)["count"] == expected_count


@pytest.mark.parametrize("script", ["x", "'two words'", "escaped\\ word", "''", "a\"b\\c\"'d'"])
def test_over_budget_inputs_match_the_budgeted_reference(script, scripts_of):
    text = f"python\u3000-c\u3000{script}\u3000" * 30 + "''" * 20_000 + " python -c last tail"
    expected, kept_span_chars = _budgeted_reference(text, _SCRIPT_SPAN_LIMIT)
    assert kept_span_chars <= _SCRIPT_SPAN_LIMIT
    assert len(expected) < 31
    assert scripts_of(text) == expected


@pytest.mark.parametrize("text_expression,expected_count,syntax_chars,expected_span", [
    # Four initial spans use 959,888 characters; a later 40,106-character
    # span and the final 2-character span also fit, so six scripts are kept.
    pytest.param("('python\\u3000-c\\u3000x\\u3000' * 20_000)", 6, 0, 999_996, id="unicode-separated"),
    pytest.param("('python\\u3000-c\\u3000x\\u3000' * 200) + (\"''\" * 40_000)", 12, 80_000, 987_888, id="empty-quote-tail"),
    # The blank that ends a token counts: one more character drops the second span.
    ("'python\\u3000-c\\u3000x\\u3000' * 2 + 'y' * 499_991 + ' z'", 2, 1, 1_000_000),
    ("'python\\u3000-c\\u3000x\\u3000' * 2 + 'y' * 499_992 + ' z'", 1, 1, 500_007),
])
def test_scripts_stay_within_the_span_budget(text_expression, expected_count, syntax_chars, expected_span):
    measurement = _timed_scripts(text_expression)
    assert measurement["count"] == expected_count
    assert measurement["chars"] + expected_count * syntax_chars == expected_span <= _SCRIPT_SPAN_LIMIT


def test_parse_file_stores_bounded_unicode_command_churn_within_cpu_budget():
    program = r'''
import json
from time import process_time

from tests import bounded_pricing
from backend import pricing
from backend.bash_churn import bash_churn
from backend.parse import parse_file

command = 'python\u3000-c\u3000x\u3000' * 20_000
record = {
    'type': 'assistant', 'timestamp': '2026-09-28T00:00:00Z', 'cwd': '/work', 'requestId': 'issue301',
    'message': {
        'role': 'assistant',
        'model': 'claude-sonnet-4-5',
        'usage': {'input_tokens': 10, 'output_tokens': 5},
        'content': [{'type': 'tool_use', 'id': 'bash1', 'name': 'Bash', 'input': {'command': command}}],
    },
}
blob = (json.dumps(record) + '\n').encode()
expected = bash_churn(command)
pricing.bind_tables()
started = process_time()
parsed = parse_file('issue301.jsonl', blob)
cpu = process_time() - started
tool = parsed['tool_uses'][0]
stored = (tool['lines_added'], tool['lines_deleted'])
assert stored == expected, (stored, expected)
print(json.dumps({'cpu': cpu, 'stored': stored}))
'''
    _run_timing_case(program)
