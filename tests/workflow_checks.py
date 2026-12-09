"""Shared checks for workflow references and local apt sanitization."""
from __future__ import annotations

import os
import re
import shlex
import subprocess
import tempfile
from collections.abc import Iterator
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"

TIGHTEN_CMD = (
    'python3 "$RUNNER_TEMP/ratchet-repo/scripts/ci/suite_ratchet.py" '
    '--tighten "$RUNNER_TEMP/suite-data/suite-measurement.json" '
    '--thresholds '
    '"$RUNNER_TEMP/ratchet-repo/.github/ci-thresholds.json"')

_PROPERTY = r"[A-Za-z_][A-Za-z0-9_-]*"
_TOKEN = re.compile(r"(?P<string>'(?:[^']|'')*')|(?P<name>" + _PROPERTY + r")|(?P<operator>[^\s])")


def load_workflow(path: Path) -> dict:
    """Read workflow/action YAML with string keys, including on."""
    return yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


def workflow_by_name(name: str) -> dict:
    """A workflow file from the workflows directory, empty when blank."""
    return load_workflow(WORKFLOWS / name) or {}


def job_of(doc: dict, job_id: str) -> dict:
    return doc["jobs"][job_id]


def steps_of(job: dict) -> list:
    return job["steps"]


def run_lines(step: dict) -> list[str]:
    """The step's run block as stripped non-empty lines."""
    return [line.strip() for line in (step.get("run") or "").splitlines() if line.strip()]


def find_step(job: dict, needle: str) -> dict:
    """The one step whose run names needle; fails otherwise."""
    matches = [step for step in steps_of(job) if needle in (step.get("run") or "")]
    assert len(matches) == 1, (needle, [s.get("name") for s in matches])
    return matches[0]


RETRY_HELPER_WRITE = re.compile(r'>\s*"?\$\{?RUNNER_TEMP\}?/retry\.sh"?\s*<<')


def retry_helper_writers(job: dict) -> list[dict]:
    return [step for step in steps_of(job) if RETRY_HELPER_WRITE.search(step.get("run") or "")]


def run_retry_helper_writer(step: dict, runner_temp: Path | str) -> None:
    subprocess.run(["bash", "-e", "-c", step["run"]], check=True, timeout=30,
                   env={"PATH": os.environ["PATH"], "RUNNER_TEMP": str(runner_temp)})


def write_retry_helper(job: dict, runner_temp: Path | str) -> None:
    writers = retry_helper_writers(job)
    assert writers, "the job writes no retry helper"
    for step in writers:
        run_retry_helper_writer(step, runner_temp)


# timeout(1) cannot run a shell-function stub. This stand-in reads only
# `timeout [-k N] N COMMAND`, whole seconds above 0, and runs only a stubbed COMMAND.
TIMEOUT_STUB = r'''
timeout() {
  local grace=1 limit bound seen kill=none state="${CLAUDIT_TIMEOUT_STATE-${TIMEOUT_STATE-}}"
  local only="${CLAUDIT_TIMEOUT_ONLY-${TIMEOUT_ONLY-}}" expire="${CLAUDIT_TIMEOUT_EXPIRE-${TIMEOUT_EXPIRE-}}"
  local status="${CLAUDIT_TIMEOUT_STATUS-${TIMEOUT_STATUS-}}" doubles="${CLAUDIT_TIMEOUT_DOUBLES-${TIMEOUT_DOUBLES-}}"
  if [ "${1:-}" = -k ]; then grace="${2:-}"; kill="$grace"; shift 2; fi
  limit="${1:-}"
  for bound in "$grace" "$limit"; do
    case "$bound" in
      ''|0*|*[!0-9]*) echo "timeout stand-in: unread bound: $*" >&2; return 125 ;;
    esac
  done
  shift
  if [ -n "$state" ]; then
    printf '%s %s\n' "$limit" "$*" >> "$state/calls"
    echo "$kill" >> "$state/kills"
    bound="$state/$(printf '%s' "$*" | cksum | cut -d ' ' -f 1)"
    seen="$(cat "$bound" 2>/dev/null || echo 0)"
    case "$*" in *"$only"*)
      if [ "$seen" -lt "${expire:-0}" ]; then
        echo "$((seen + 1))" > "$bound"
        return "${status:-124}"
      fi ;;
    esac
  fi
  bound="$doubles/${1:-}"
  if declare -F "${1:-}" >/dev/null; then "$@"
  elif [ -f "$bound" ]; then shift; "$bound" "$@"
  else echo "timeout stand-in: not a stubbed command: $*" >&2; return 125
  fi
}
export -f timeout
'''


def bounded_calls(state: Path) -> list[tuple[int, str]]:
    """(seconds, command) per recorded call."""
    lines = (state / "calls").read_text(encoding="utf-8").splitlines()
    return [(int(line.split(" ", 1)[0]), line.split(" ", 1)[1]) for line in lines]


def exec_step(step: dict, tmp_path: Path, matrix: dict[str, str], env: dict[str, str],
              status: int = 0, cwd: Path | None = None) -> tuple[int, bool, list[str], str]:
    """Run a step's script, from `cwd` or a scratch directory, with `python` stubbed to
    exit `status`: the step's exit, whether the one stub call replaced the shell, the
    stub's arguments, stdout."""
    box = Path(tempfile.mkdtemp(dir=tmp_path))
    fake = box / "python"
    fake.write_text('#!/bin/sh\necho "$$" >> "$PID"\nprintf "%s\\n" "$@" >> "$ARGV"\n'
                    'exit "$STATUS"\n', encoding="utf-8", newline="\n")
    fake.chmod(0o755)
    body = step["run"]
    for key, value in matrix.items():
        body = body.replace("${{ matrix." + key + " }}", value)
    assert "${{" not in body, body
    script = box / "step.sh"
    script.write_text(body, encoding="utf-8", newline="\n")
    for name in ("pid", "argv"):
        (box / name).write_text("", encoding="utf-8")
    # The runner's own bash invocation; its step-timeout SIGINT goes to this process.
    with subprocess.Popen(
            ["bash", "--noprofile", "--norc", "-eo", "pipefail", str(script)], cwd=cwd or box,
            stdout=subprocess.PIPE, text=True,
            env=dict(os.environ, **env, PATH=f"{box}{os.pathsep}{os.environ['PATH']}",
                     PID=str(box / "pid"), ARGV=str(box / "argv"), STATUS=str(status))) as run:
        stdout, _ = run.communicate(timeout=30)
    return (run.returncode, (box / "pid").read_text(encoding="utf-8").split() == [str(run.pid)],
            (box / "argv").read_text(encoding="utf-8").splitlines(), stdout)


def _cpu_counters(line: str) -> bool:
    """A /proc/stat aggregate line, through its eighth field, steal."""
    words = line.split()
    return words[:1] == ["cpu"] and len(words) > 8 and all(map(str.isdecimal, words[1:]))


def assert_shards_exec_pytest(job: dict, tmp_path: Path, options: list[str]) -> None:
    """`Run tests`, bounded at 12 of the job's 40 minutes, prints the CPU model, count and
    counters, then execs pytest on each shard's files with `options`; the always()
    step after it prints the counters again."""
    steps = job["steps"]
    run, = [step for step in steps if step.get("name") == "Run tests"]
    after = (steps[steps.index(run) + 1:] or [{}])[0]
    assert (str(run.get("timeout-minutes")), str(job["timeout-minutes"])) == ("12", "40"), (
        run.get("timeout-minutes"), job["timeout-minutes"])
    assert after.get("if") == "always()", after
    shards = []
    for shard in "1234":
        code, execed, argv, stdout = exec_step(run, tmp_path, {"shard": shard}, {}, cwd=ROOT)
        assert (code, execed) == (0, True), (shard, code, execed)
        lines = stdout.splitlines()
        assert (len(lines) == 3 and lines[0].startswith("model name") and lines[1].isdecimal() and _cpu_counters(lines[2])), lines
        assert argv[:2] == ["-m", "pytest"] and argv[len(argv) - len(options):] == options, argv
        files = argv[2:len(argv) - len(options)]
        assert files, shard
        shards += files
    want = {path.relative_to(ROOT).as_posix() for path in (ROOT / "tests").rglob("test_*.py")}
    assert sorted(shards) == sorted(want), sorted(set(shards) ^ want)
    code, _, _, stdout = exec_step(after, tmp_path, {}, {})
    assert code == 0 and [_cpu_counters(line) for line in stdout.splitlines()] == [True], (code, stdout)


LOCAL_REFS = ("./", "$/")
_FAILED = re.compile(r"steps\.([A-Za-z_][\w-]*)\.outcome\s*==\s*'failure'", re.I)


def unwrapped(value: str | None) -> str:
    """Trimmed, out of a `${{ }}` around all of it: an `if:` or a flag means the same either way."""
    text = (value or "").strip()
    return text[3:-2].strip() if text.startswith("${{") and text.endswith("}}") else text


def truth(value: str | None) -> bool | None:
    """A boolean key by meaning: True, False (absent or empty too), None for an expression."""
    return {"true": True, "false": False, "": False}.get(unwrapped(value).lower())


def failure_gate(value: str | None) -> str | None:
    """The step id an `if: steps.<id>.outcome == 'failure'` names, read by meaning; else None."""
    gate = _FAILED.fullmatch(unwrapped(value))
    return gate[1] if gate else None


def inputs(step: dict) -> dict:
    """A step's `with:` keyed case-blind, as the runner matches input names."""
    return {str(key).lower(): value for key, value in (step.get("with") or {}).items()}


def action_name(step: dict) -> str:
    name = step.get("uses", "").partition("@")[0]
    return name if name.startswith(LOCAL_REFS) else name.lower()


def retry_chain_breaks(steps: list[dict], action: str, waits: list[str], overwrites: bool) -> list[str]:
    """The rules three attempts of `action` in a step list break, each retry gated on the one before failing."""
    at = [index for index, step in enumerate(steps) if action_name(step) == action]
    if len(at) != 3:
        return [f"{len(at)} attempts of {action}, not 3"]
    ids = [step["id"] for step in steps if step.get("id")]
    reasons = [f"step ids repeat: {ids}"] * (len(set(ids)) < len(ids))
    for attempt, (before, index) in enumerate(zip([None] + at, at)):
        step = steps[index]
        holds = {"continue-on-error true on attempts 1-2, false on 3": truth(step.get("continue-on-error")) is (attempt < 2),
                 "no `if:` on attempt 1, then `steps.<the attempt before's id>.outcome == 'failure'`":
                 failure_gate(step.get("if")) == steps[before].get("id", "") if before is not None else not unwrapped(step.get("if")),
                 "overwrite true on upload retries alone": truth(inputs(step).get("overwrite")) is (overwrites and attempt > 0),
                 "`sleep <waits[n]>` under the retry's `if:` before retry n": not waits or before is None or any(
                     (wait.get("run") or "").strip() == f"sleep {waits[attempt - 1]}"
                     and unwrapped(wait.get("if")) == unwrapped(step.get("if")) for wait in steps[before + 1:index])}
        reasons += [f"attempt {attempt + 1} of {action} breaks: {rule}" for rule, held in holds.items() if not held]
    return reasons


def is_checkout(step: dict) -> bool:
    """Whether the step runs actions/checkout."""
    return step.get("uses", "").partition("@")[0] == "actions/checkout"


def _expression_bodies(value: str) -> Iterator[str]:
    """Yield expression bodies, honouring quoted delimiters."""
    offset = 0
    while offset < len(value):
        opening = value.find("${{", offset)
        if opening < 0:
            return
        start = opening + 3
        cursor = start
        quoted = False
        while cursor < len(value):
            if value[cursor] == "'":
                if quoted and value.startswith("''", cursor):
                    cursor += 2
                    continue
                quoted = not quoted
            elif not quoted and value.startswith("}}", cursor):
                break
            cursor += 1
        else:
            return
        yield value[start:cursor]
        offset = cursor + 2


def references(value: str, context: str) -> set[tuple[str, ...]]:
    """Static dot/index references inside expressions, excluding string literals."""
    found = set()
    for expression in _expression_bodies(value):
        tokens = [(match.lastgroup, match[0][1:-1].replace("''", "'"))
                  if match.lastgroup == "string" else (match.lastgroup, match[0])
                  for match in _TOKEN.finditer(expression)]
        for index, token in enumerate(tokens):
            if token != ("name", context) or (index and tokens[index - 1][1] == "."):
                continue
            parts = []
            index += 1
            while index < len(tokens):
                if (tokens[index] == ("operator", ".") and index + 1 < len(tokens) and tokens[index + 1][0] == "name"):
                    parts.append(tokens[index + 1][1])
                    index += 2
                elif (tokens[index] == ("operator", "[") and index + 2 < len(tokens)
                      and tokens[index + 1][0] == "string"
                      and tokens[index + 2] == ("operator", "]")):
                    parts.append(tokens[index + 1][1])
                    index += 3
                else:
                    break
            if parts:
                found.add(tuple(parts))
    return found


def _output_redirect(line: str) -> bool | None:
    lexer = shlex.shlex(line, posix=False, punctuation_chars=">")
    lexer.whitespace_split = True
    words = list(lexer)
    targets = [words[index + 1] for index, word in enumerate(words[:-1])
               if word in (">", ">>") and (index == 0 or not words[index - 1].isdigit() or words[index - 1] == "1")]
    if not targets:
        return None
    return targets[-1] in {"$GITHUB_OUTPUT", "${GITHUB_OUTPUT}", '"$GITHUB_OUTPUT"', '"${GITHUB_OUTPUT}"'}


def written_outputs(run: str) -> set[str]:
    """Literal echo assignments, honoring command redirects over group redirects."""
    blocks = [(run, False)]
    blocks += [(body, _output_redirect(tail) is True) for body, tail in re.findall(r"(?ms)^ *\{\n(.*?)^ *\}([^\n]*)", run)]
    found = set()
    for block, inherited in blocks:
        for line in block.splitlines():
            match = re.match(r' *echo ["\']?([A-Za-z_][A-Za-z0-9_-]*)=', line)
            if match:
                target = _output_redirect(line)
                if target is True or (target is None and inherited):
                    found.add(match[1])
    return found


def output_references(value: str, steps: list[dict]) -> set[tuple[str, str]]:
    """Resolve each referenced producer and require its output write."""
    refs = references(value, "steps")
    assert refs, value
    found = set()
    for ref in refs:
        assert len(ref) == 3 and ref[1] == "outputs", ref
        producers = [step for step in steps if step.get("id") == ref[0]]
        assert len(producers) == 1, ref
        assert ref[2] in written_outputs(producers[0].get("run", "")), ref
        found.add((ref[0], ref[2]))
    return found


def dockerfile_from_reference(path: Path) -> str:
    """The FROM reference; raises unless exactly one line starts with FROM and it names a reference."""
    lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.startswith("FROM")]
    assert len(lines) == 1, (path, lines)
    match = re.match(r"FROM\s+([^\s#]+)", lines[0])
    assert match, lines[0]
    return match[1]


def assert_apt_sanitizer(root: Path, step: dict) -> None:
    """Resolve the called local composite and check its Microsoft source removal."""
    ref = step.get("uses", "")
    assert ref.startswith("$/"), ref
    action = yaml.load((root / ref[2:] / "action.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    assert action["runs"]["using"] == "composite"
    assert any(re.search(
        r"\brm\s+-f\s+/etc/apt/sources.list.d/microsoft-prod.list"
        r"\s+/etc/apt/sources.list.d/microsoft-prod.sources",
        item.get("run", "")) for item in action["runs"]["steps"])
