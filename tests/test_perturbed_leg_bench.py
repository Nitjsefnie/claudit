"""The perturbed-data leg's attribution bench under test.

These tests drive ``scripts/ci/perturbed_leg_bench.py`` over a MINIMAL
synthetic pricing.json, constants module and parser-version module in
tmp_path, over a one-test pytest subprocess, never the real tree: the
tree's own pricing.json is never mutated. The end-to-end, interrupt
and step-exec tests are POSIX-only; the report-shape and other wiring
tests run everywhere.
"""
from __future__ import annotations

import fnmatch
import importlib.util
import json
import os
import re
import signal
import subprocess
import sys
import time
from decimal import Decimal
from pathlib import Path

import pytest
import yaml

from tests.refresh_fixture_builders import seed_doc
from tests.workflow_checks import exec_step, workflow_by_name

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "ci" / "perturbed_leg_bench.py"

RATES = {"fresh": 1.0, "create_5m": 1.25, "create_1h": 2.0, "read": 0.1, "output": 5.0}

POSIX = pytest.mark.skipif(
    sys.platform == "win32",
    reason="needs getrusage(2), POSIX signals or a real bash (bare bash on Windows is the WSL stub)")


def _load():
    spec = importlib.util.spec_from_file_location("perturbed_leg_bench", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["perturbed_leg_bench"] = module
    spec.loader.exec_module(module)
    return module


bench = _load()


def _seed_tree(tmp_path: Path) -> tuple[Path, Path, Path]:
    pricing_path = tmp_path / "pricing.json"
    constants_path = tmp_path / "constants.py"
    parser_path = tmp_path / "parser_version.py"
    doc = seed_doc(models={"acme/acme-9": [{"from": None, **RATES}]}, fetched="2026-06-01T00:00:00Z")
    pricing_path.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    constants_path.write_text(
        '"""Synthetic constants."""\nPRICING_VERSION = "5"\nMARKER_READER_VERSION = "1"\n', encoding="utf-8")
    parser_path.write_text('"""Synthetic parser version."""\nPARSER_VERSION = "81"\n', encoding="utf-8")
    return pricing_path, constants_path, parser_path


def _over(paths: tuple[Path, Path, Path]) -> list[str]:
    """The bench's options that name the synthetic tree."""
    return ["--pricing", str(paths[0]), "--constants", str(paths[1]), "--parser-version", str(paths[2])]


def _mini_suite(tmp_path: Path, *, passing: bool = True) -> list[str]:
    mini = tmp_path / "test_mini.py"
    mini.write_text(f"def test_one():\n    assert {passing}\n", encoding="utf-8")
    return [str(mini), "-q", "--tb=no", "-p", "no:cacheprovider"]


@POSIX
def test_a_passing_run_records_both_phases(tmp_path):
    args = _mini_suite(tmp_path)
    measurement = bench.measure([42], *_seed_tree(tmp_path), args)
    assert measurement["instrument"] == bench.INSTRUMENT
    (seed_run,) = measurement["seeds"]
    assert seed_run["seed"] == 42
    assert set(seed_run["phases"]) == {"perturb", "suite"}
    for phase in seed_run["phases"].values():
        # The string contract: one decimal place; fullmatch raises on a float.
        assert re.fullmatch(r"\d+\.\d", phase["wall_s"])
        assert re.fullmatch(r"\d+\.\d", phase["cpu_s"])
        assert phase["exit_code"] == 0
    assert measurement["pytest_args"] == args
    assert measurement["tests_tree_lines"] > 0


@POSIX
def test_two_seeds_sum_and_start_pristine(tmp_path):
    pricing_path, constants_path, parser_path = _seed_tree(tmp_path)
    args = _mini_suite(tmp_path)
    measurement = bench.measure([42, 43], pricing_path, constants_path, parser_path, args)
    assert [run["seed"] for run in measurement["seeds"]] == [42, 43]
    for phase in bench.PHASES:
        for column in ("wall_s", "cpu_s"):
            total = Decimal(measurement["totals"][phase][column])
            per_seed = sum((Decimal(run["phases"][phase][column]) for run in measurement["seeds"]), Decimal("0"))
            assert total == per_seed
    # The last seed's perturbation is the only one on disk: exactly
    # five appended entries per row, not ten -- seed 43 did not
    # perturb seed 42's tree.
    doc = json.loads(pricing_path.read_text(encoding="utf-8"))
    entries = doc["models"]["acme/acme-9"]
    assert len(entries) == 6  # 1 real + 5 appended
    assert len(doc["models"]["claude-opus-4-7"]) == 6, "every row perturbs"
    constants_text = constants_path.read_text(encoding="utf-8")
    assert 'PRICING_VERSION = "6"' in constants_text  # 5 + one bump
    parser_text = parser_path.read_text(encoding="utf-8")
    assert 'PARSER_VERSION = "82"' in parser_text  # 81 + one bump


@POSIX
def test_a_failing_suite_stops_the_run_and_is_the_exit(tmp_path):
    code = bench.main([
        "--seed", "42", "--seed", "43", *_over(_seed_tree(tmp_path)),
        "--pytest-args", " ".join(_mini_suite(tmp_path, passing=False)),
        "--measurement", str(tmp_path / "leg-measurement.json"),
        "--summary", str(tmp_path / "summary.md"),
    ])
    assert code == 1
    measurement = json.loads((tmp_path / "leg-measurement.json").read_text(encoding="utf-8"))
    assert [run["seed"] for run in measurement["seeds"]] == [42]
    # The step summary names the seed that failed and its exit.
    rows = [line.strip("|").split("|") for line in (tmp_path / "summary.md").read_text(
        encoding="utf-8").splitlines() if line.startswith("| 42 | suite |")]
    assert [row[-1].strip() for row in rows] == ["1"]


# First on every mini child's path: records each sleep the real one asks for, so nothing waits.
RECORDER = """
import builtins, os, runpy, threading, time
setting = lambda name: os.environ.get(f"CLAUDIT_{name}", os.environ.get(name))
def note(what):
    with open(setting("RECORD"), "a", encoding="utf-8") as stream:
        stream.write(what + "\\n")
builtins.note = note
time.sleep = lambda seconds: note("late " + ("child" if threading.current_thread() is threading.main_thread() else "thread")) if seconds > 0 else None
runpy.run_path(setting("REAL_SITE"))
"""
LATE_SUITE = """
import subprocess, sys, threading, pytest
from anyio.from_thread import start_blocking_portal
def in_a_thread(what):
    thread = threading.Thread(target=note, args=(what,))
    thread.start()
    thread.join()
@pytest.fixture
def around(monkeypatch):
    monkeypatch.setattr("time.sleep", None)
    in_a_thread("setup")
    yield
    in_a_thread("teardown")
@pytest.mark.parametrize("index", range(4))
def test_starts(index, around):
    subprocess.run([sys.executable, "-c", f"note('child {index}')"], check=True)
    with start_blocking_portal() as portal:
        portal.call(note, "portal")
"""


@POSIX
def test_three_consecutive_seeds_each_start_another_third_of_the_tests_late(tmp_path, monkeypatch):
    (tmp_path / "sitecustomize.py").write_text(RECORDER, encoding="utf-8")
    mini = tmp_path / "test_mini.py"
    mini.write_text(LATE_SUITE, encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    monkeypatch.setenv("CLAUDIT_RECORD", str(tmp_path / "record"))
    monkeypatch.setenv("CLAUDIT_REAL_SITE", str(ROOT / "tests" / "child_site" / "sitecustomize.py"))
    monkeypatch.delenv("CLAUDIT_TEST_CHILD_DELAY_S", raising=False)  # this test may itself be a late one
    measurement = bench.measure([42, 43, 44], *_seed_tree(tmp_path), [str(mini), "-q", "-p", "no:cacheprovider"])
    assert [run["phases"]["suite"]["exit_code"] for run in measurement["seeds"]] == [0, 0, 0]
    expected = []
    for remainder in range(3):
        for index in range(4):
            late = ["late thread"], ["late child"], [], ["late thread"]  # a portal's thread is never late
            for sleeps, start in zip(late, ("setup", f"child {index}", "portal", "teardown")):
                expected += [*sleeps, start] if index % 3 == remainder else [start]
    assert (tmp_path / "record").read_text(encoding="utf-8").splitlines() == expected


OLD, NEW = ({"RECORD": f"{age}-record", "REAL_SITE": f"{age}.py"} for age in ("old", "new"))


@pytest.mark.parametrize("prefixed,bare,recorded", [
    ({}, OLD, {"old-record": "old\n"}), (NEW, OLD, {"new-record": "new\n"}),
    (NEW | {"RECORD": ""}, OLD, {}), (NEW | {"REAL_SITE": ""}, OLD, {}),
], ids=["bare names alone", "both set", "empty record", "empty real site"])
def test_the_recorder_reads_each_prefixed_name_and_falls_back_to_the_bare_one(tmp_path, prefixed, bare, recorded):
    for age in ("old", "new"):
        (tmp_path / f"{age}.py").write_text(f"note('{age}')\n", encoding="utf-8")
    proc = subprocess.run([sys.executable, "-S", "-c", RECORDER], cwd=tmp_path, capture_output=True, text=True, check=False,
                          env={**os.environ, **bare, **{f"CLAUDIT_{name}": value for name, value in prefixed.items()}})
    assert {path.name: path.read_text(encoding="utf-8") for path in tmp_path.glob("*-record")} == recorded, proc.stderr


def test_a_failure_under_late_starts_names_them_and_the_command_to_repeat_it(tmp_path):
    mini = tmp_path / "test_mini.py"
    mini.write_text("def test_late():\n    assert False\ndef test_not():\n    assert False\n", encoding="utf-8")
    plugin = ["-m", "pytest", "-p", "scripts.ci.late_starts"]
    proc = subprocess.run([sys.executable, *plugin, "--late-third=0", f"--rootdir={tmp_path}", str(mini), "-p", "no:cacheprovider"],
                          cwd=ROOT, capture_output=True, text=True, check=False)
    late, _, rest = proc.stdout.partition("_ test_not _")
    assert "late starts" in late and " ".join(["python", *plugin, "test_mini.py::test_late"]) in late
    assert proc.returncode == 1 and rest and "late starts" not in rest


def test_the_default_pytest_args_are_the_legs_historical_invocation():
    # The workflow passes no --pytest-args (pinned below), so this constant IS what the leg runs.
    assert bench.DEFAULT_PYTEST_ARGS == [
        "tests/", "-q", "--tb=short", "-ra", "-o", "faulthandler_timeout=240",
        "--durations=20", "--junitxml=pytest-junit.xml"]


def test_a_perturb_failure_names_it_and_is_nonzero(tmp_path, capsys):
    paths = _seed_tree(tmp_path)
    paths[0].write_text(json.dumps({"models": {}, "providers": {}}), encoding="utf-8")
    assert bench.main(["--seed", "42", *_over(paths), "--pytest-args", " ".join(_mini_suite(tmp_path))]) == 1
    # The "names it" half: the handler prints the perturbation's own
    # error, naming the document, before returning nonzero.
    captured = capsys.readouterr()
    assert "no rate rows" in captured.err
    assert str(paths[0]) in captured.err


def _early(tmp_path: Path, *argv: str) -> tuple[Path, Path, list[str]]:
    """A command line over the synthetic tree and a summary that already holds a line."""
    paths = _seed_tree(tmp_path)
    summary = tmp_path / "summary.md"
    summary.write_text("earlier\n", encoding="utf-8", newline="\n")
    return paths[0], summary, [*argv, *_over(paths), "--summary", str(summary)]


def _unmeasured_row(summary: Path) -> dict:
    """The fields of the one row appended below the summary's earlier line."""
    lines = summary.read_text(encoding="utf-8").splitlines()
    assert lines[:1] == ["earlier"] and len(lines) == 2, lines
    fields, _, outcome = lines[1].partition(" failed ")
    assert outcome.startswith("before a measurement")
    return dict(field.split("=") for field in fields.split())


def test_a_refused_pricing_document_still_writes_a_summary_row(tmp_path):
    pricing_path, summary, argv = _early(
        tmp_path, "--seed", "1794300000", "--shard", "3", "--of", "4")
    pricing_path.write_text("not json", encoding="utf-8", newline="\n")
    assert bench.main(argv) == 1
    assert _unmeasured_row(summary) == {"seed": "1794300000", "shard": "3", "of": "4"}


def test_a_bad_shard_argument_still_writes_a_summary_row(tmp_path):
    _, summary, argv = _early(tmp_path, "--seed", "7", "--shard", "5", "--of", "4")
    assert bench.main(argv) == 1
    assert _unmeasured_row(summary) == {"seed": "7", "shard": "5", "of": "4"}


def test_an_uncaught_error_still_writes_a_summary_row(tmp_path, monkeypatch):
    _, summary, argv = _early(tmp_path, "--seed", "11", "--seed", "12")
    monkeypatch.setattr(bench, "measure", lambda *args, **kwargs: {}["uncaught"])
    with pytest.raises(KeyError):
        bench.main(argv)
    assert _unmeasured_row(summary) == {"seed": "11,12"}


def test_a_usage_error_past_the_parser_still_writes_a_summary_row(tmp_path):
    _, summary, argv = _early(tmp_path, "--seed", "9", "--shard", "3")
    with pytest.raises(SystemExit) as left:
        bench.main(argv)
    assert left.value.code == 2
    assert _unmeasured_row(summary) == {"seed": "9", "shard": "3"}


@pytest.mark.parametrize("suite_exit", [0, 1])
def test_a_measured_run_writes_its_table_and_no_other_row(tmp_path, monkeypatch, suite_exit):
    _, summary, argv = _early(tmp_path, "--seed", "42")
    monkeypatch.setattr(bench, "_suite_phase", lambda _args: {
        "wall_s": "0.3", "cpu_s": "0.2", "exit_code": suite_exit})
    measurement_path = tmp_path / "measurement.json"
    assert bench.main([*argv, "--measurement", str(measurement_path)]) == suite_exit
    text = summary.read_text(encoding="utf-8")
    assert text == bench.summary_markdown(
        json.loads(measurement_path.read_text(encoding="utf-8")))
    assert [line for line in text.splitlines() if "suite" in line and "42" in line] == [
        f"| 42 | suite | 0.3 | 0.2 | {suite_exit} |"]


def _blocked(tmp_path: Path, *argv: str) -> tuple[Path, Path, list[str]]:
    """The early command line with its summary below a regular file, where no append can land."""
    pricing_path, parent, args = _early(tmp_path, *argv)
    return pricing_path, parent / "row.md", [*args[:-1], str(parent / "row.md")]


def _append_reports(capsys, blocked: Path) -> list[str]:
    """The stderr lines naming the summary the bench could not append to."""
    return [line for line in capsys.readouterr().err.splitlines() if str(blocked) in line]


def test_a_refused_pricing_document_exits_one_when_the_row_cannot_be_appended(tmp_path, capsys):
    pricing_path, blocked, argv = _blocked(tmp_path, "--seed", "7")
    pricing_path.write_text("not json", encoding="utf-8", newline="\n")
    assert bench.main(argv) == 1
    assert len(_append_reports(capsys, blocked)) == 1


def test_a_bad_shard_argument_exits_one_when_the_row_cannot_be_appended(tmp_path, capsys):
    _, blocked, argv = _blocked(tmp_path, "--seed", "7", "--shard", "5", "--of", "4")
    assert bench.main(argv) == 1
    assert len(_append_reports(capsys, blocked)) == 1


def test_an_uncaught_error_stays_the_error_when_the_row_cannot_be_appended(
        tmp_path, monkeypatch, capsys):
    _, blocked, argv = _blocked(tmp_path, "--seed", "11")
    monkeypatch.setattr(bench, "measure", lambda *args, **kwargs: {}["uncaught"])
    with pytest.raises(KeyError):
        bench.main(argv)
    assert len(_append_reports(capsys, blocked)) == 1


def test_a_usage_error_exits_two_when_the_row_cannot_be_appended(tmp_path, capsys):
    _, blocked, argv = _blocked(tmp_path, "--seed", "9", "--shard", "3")
    with pytest.raises(SystemExit) as left:
        bench.main(argv)
    assert left.value.code == 2
    assert len(_append_reports(capsys, blocked)) == 1


def test_an_unwritable_table_stays_the_error_and_the_row_is_still_tried(
        tmp_path, monkeypatch, capsys):
    _, blocked, argv = _blocked(tmp_path, "--seed", "42")
    monkeypatch.setattr(bench, "_suite_phase", lambda _args: {
        "wall_s": "0.3", "cpu_s": "0.2", "exit_code": 0})
    with pytest.raises(OSError):
        bench.main(argv)
    assert len(_append_reports(capsys, blocked)) == 1


def _synthetic_measurement() -> dict:
    return {
        "instrument": bench.INSTRUMENT,
        "note": bench.TELEMETRY_NOTE,
        "pytest_args": ["tests/", "-q"],
        "tests_tree_lines": 12345,
        "seeds": [{"seed": 42, "phases": {
            "perturb": {"wall_s": "0.2", "cpu_s": "0.2", "exit_code": 0},
            "suite": {"wall_s": "421.0", "cpu_s": "376.4", "exit_code": 0}}}],
        "totals": {"perturb": {"wall_s": "0.2", "cpu_s": "0.2"},
                   "suite": {"wall_s": "421.0", "cpu_s": "376.4"}},
    }


def test_the_report_names_every_seed_phase_and_column():
    text = bench.report(_synthetic_measurement())
    for needle in ("42", "perturb", "suite", "wall_s", "cpu_s",
                   "exit_code", "421.0", "12345"):
        assert needle in text
    assert "telemetry" in text


def test_the_summary_markdown_carries_the_table():
    text = bench.summary_markdown(_synthetic_measurement())
    assert text.startswith("### Perturbed leg attribution")
    for needle in ("| seed | phase |", "| 42 | perturb |", "| 42 | suite |",
                   "| total | perturb |", "| total | suite |",
                   "exit_code", "12345"):
        assert needle in text


def _workflow_doc():
    return yaml.load((ROOT / ".github" / "workflows" / "test-data.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader) or {}


def test_the_leg_runs_one_seed_and_shard_per_matrix_job():
    job = _workflow_doc()["jobs"]["perturbed-suite"]
    strategy = job.get("strategy") or {}
    # The seeds are independent trees: fail-fast would discard one still to run.
    assert strategy.get("fail-fast") == "false", strategy
    # The leg's seed policy: a dropped or added seed fails here.
    assert (strategy.get("matrix") or {}).get("seed") == [
        "42", "1234567891", "1720000001"], strategy
    assert {int(seed) % 3 for seed in strategy["matrix"]["seed"]} == {0, 1, 2}, "a third of the tests never starts late"
    assert strategy["matrix"].get("shard") == ["1", "2", "3", "4"]
    assert job["timeout-minutes"] == "20"
    # The job outlasts its bounded steps summed, with room for the unbounded ones.
    assert sum(int(step["timeout-minutes"]) for step in job["steps"]
               if "timeout-minutes" in step) < int(job["timeout-minutes"])
    assert job["name"] == (
        "perturbed suite (seed ${{ matrix.seed }}, shard ${{ matrix.shard }} of 4)")
    save, = [step for step in job["steps"] if step.get("name") == "Save the pip cache"]
    assert save["if"] == (
        "github.event_name == 'push' && github.ref == 'refs/heads/master' "
        "&& matrix.seed == '42' && matrix.shard == 1")
    steps = [step for step in job["steps"] if "perturbed_leg_bench" in (step.get("run") or "")]
    assert len(steps) == 1
    # Join backslash continuations, as the shell does.
    joined = steps[0]["run"].replace("\\\n", " ")
    lines = [line.strip() for line in joined.splitlines() if line.strip()]
    assert len(lines) == 1
    # Exact: a loop over the seeds, a dropped --summary or a trailing `|| true` (the
    # bench's exit must be the step's) all fail.
    assert " ".join(lines[0].split()) == (
        "exec python scripts/ci/perturbed_leg_bench.py "
        '--seed "${{ matrix.seed }}" '
        '--shard "${{ matrix.shard }}" --of 4 '
        '--measurement "perturbed-${{ matrix.seed }}-${{ matrix.shard }}.json" '
        '--summary "$GITHUB_STEP_SUMMARY"')
    assert "--pytest-args" not in lines[0]


def test_the_leg_step_no_longer_runs_pytest_directly():
    job = _workflow_doc()["jobs"]["perturbed-suite"]
    for step in job["steps"]:
        assert "python -m pytest" not in (step.get("run") or "")


@POSIX
@pytest.mark.parametrize("workflow,job_name,step_name,matrix", [
    ("test-data.yml", "perturbed-suite", "Perturb and test", {"seed": "42", "shard": "1"}),
    ("test-data-explore.yml", "perturbed-suite-explore",
     "Perturb and test, per wall-clock seed", {"seed-index": "1", "shard": "1"}),
])
def test_the_perturbed_steps_exec_the_bench_under_a_step_timeout(
        tmp_path, workflow, job_name, step_name, matrix):
    job = workflow_by_name(workflow)["jobs"][job_name]
    step, = [step for step in job["steps"] if step.get("name") == step_name]
    assert step["shell"] == "bash"
    # The step timeout must fire before the job limit, so the summary and later steps land.
    assert int(job["timeout-minutes"]) - int(step["timeout-minutes"]) >= 5
    code, execed, argv, _ = exec_step(step, tmp_path, matrix, {
        "CLAUDIT_SEED_BASE": "1700000000",
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md")})
    assert (code, execed) == (0, True)
    assert argv[0] == "scripts/ci/perturbed_leg_bench.py"


@POSIX
@pytest.mark.parametrize("child", ["interrupted", "ignores_sigint"])
def test_an_interrupt_reaches_pytest_and_the_measurement_is_still_written(tmp_path, child):
    ready = tmp_path / "ready"
    mini = tmp_path / "test_hang.py"
    mini.write_text(
        "import pathlib, signal, time\n"
        "def test_hang():\n"
        + ("    signal.signal(signal.SIGINT, signal.SIG_IGN)\n"
           if child == "ignores_sigint" else "")
        + f"    pathlib.Path({str(ready)!r}).write_text('', encoding='utf-8')\n"
        "    time.sleep(120)\n", encoding="utf-8", newline="\n")
    junit = tmp_path / "junit.xml"
    measurement_path = tmp_path / "measurement.json"
    summary_path = tmp_path / "summary.md"
    args = [sys.executable, str(SCRIPT), "--seed", "42", "--seed", "43", *_over(_seed_tree(tmp_path)),
            "--pytest-args", f"{mini} -q -p no:cacheprovider --junitxml={junit}",
            "--measurement", str(measurement_path), "--summary", str(summary_path)]
    # Its own session, so teardown can reap a pytest child the bench left behind.
    with subprocess.Popen(args, start_new_session=True) as bench_run:
        try:
            deadline = time.monotonic() + 120
            while not ready.exists():
                assert bench_run.poll() is None and time.monotonic() < deadline
                time.sleep(0.05)
            # The runner signals the step's entry process only, never its group.
            os.kill(bench_run.pid, signal.SIGINT)
            assert bench_run.wait(timeout=60) != 0
        finally:
            try:
                os.killpg(bench_run.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    measurement = json.loads(measurement_path.read_text(encoding="utf-8"))
    assert [run["seed"] for run in measurement["seeds"]] == [42]
    suite_exit = {"interrupted": 2, "ignores_sigint": -signal.SIGKILL}[child]
    assert measurement["seeds"][0]["phases"]["suite"]["exit_code"] == suite_exit
    assert "| 42 | suite |" in summary_path.read_text(encoding="utf-8")
    # pytest writes its report only when the interrupt reached it, not a kill.
    assert junit.exists() == (child == "interrupted")


def test_the_interrupt_grace_leaves_the_bench_time_to_write_before_sigterm():
    # The runner sends SIGTERM 7.5 s after the step-timeout SIGINT; Popen.wait first waits 0.25 s.
    write_s = 1.0
    assert bench.INTERRUPT_GRACE_S + 0.25 + write_s <= 7.5


@POSIX
@pytest.mark.parametrize("shard,expected", [
    (None, ["a", "b", "c", "d"]), (1, ["a", "d"]), (2, ["b", "c"]),
])
def test_cli_selects_exact_shard_files(tmp_path, monkeypatch, capsys, shard, expected):
    paths = _seed_tree(tmp_path)
    (tmp_path / "tests").mkdir()
    for index, name in enumerate("abcd"):
        (tmp_path / "tests" / f"test_{name}.py").write_text(
            f"def test_{name}():\n"
            f"    with open('executed', 'a', encoding='utf-8') as stream:\n"
            f"        stream.write('{name}\\n')\n"
            "    import os\n"
            "    assert os.environ['CLAUDIT_PERTURBED_DATA'] == '1'\n"
            + "\n" * (3 - index), encoding="utf-8")
    monkeypatch.setattr(bench, "REPO_ROOT", tmp_path)
    monkeypatch.setenv("PYTHONPATH", str(ROOT), prepend=os.pathsep)  # the bench loads scripts.ci.late_starts
    measurement_path = tmp_path / "measurement.json"
    summary_path = tmp_path / "summary.md"
    args = ["--seed", "42", *_over(paths),
            "--measurement", str(measurement_path), "--summary", str(summary_path)]
    if shard is not None:
        args += ["--shard", str(shard), "--of", "2"]
    assert bench.main(args) == 0
    assert sorted((tmp_path / "executed").read_text(encoding="utf-8").splitlines()) == expected
    measurement = json.loads(measurement_path.read_text(encoding="utf-8"))
    flags = bench.DEFAULT_PYTEST_ARGS[1:]
    assert measurement["pytest_args"] == (
        ["tests/", *flags] if shard is None else
        [*(f"tests/test_{name}.py" for name in expected), *flags])
    assert measurement["tests_tree_lines"] == 26
    if shard is not None:
        assert (measurement["shard"], measurement["of"]) == (shard, 2)
        assert f"shard {shard} of 2" in capsys.readouterr().out
        assert f"shard {shard} of 2" in summary_path.read_text(encoding="utf-8")


def test_combine_runs_after_failed_shards_and_publishes_measurements():
    jobs = _workflow_doc()["jobs"]
    suite = jobs["perturbed-suite"]
    upload, = [step for step in suite["steps"] if step.get("name") == "Upload the shard measurement"]
    assert upload["if"] == "${{ !cancelled() }}"
    assert "continue-on-error" not in suite
    assert all("continue-on-error" not in step for step in suite["steps"])
    combine = jobs["perturbed-combine"]
    assert combine["needs"] == ["perturbed-suite"]
    assert combine["if"] == "${{ !cancelled() }}"
    step, = [step for step in combine["steps"] if "run" in step]
    assert " ".join(step["run"].replace("\\\n", " ").split()) == (
        "python scripts/ci/perturbed_leg_combine.py --measurements shard-data "
        "--seed 42 --seed 1234567891 --seed 1720000001 --of 4 "
        '--summary "$GITHUB_STEP_SUMMARY"')


def test_the_junit_report_upload_stays_outside_the_combine_pattern():
    jobs = _workflow_doc()["jobs"]
    junit, = [arg for arg in bench.DEFAULT_PYTEST_ARGS if arg.startswith("--junitxml=")]
    uploads = [step for step in jobs["perturbed-suite"]["steps"]
               if step.get("uses", "") == "$/.github/actions/artifact-upload"
               and step["with"]["path"] == junit.partition("=")[2]]
    upload, = uploads
    assert upload.get("if") == "${{ !cancelled() }}"
    name = upload["with"]["name"]
    # One artifact per seed and shard, or the uploads would collide.
    assert "${{ matrix.seed }}" in name and "${{ matrix.shard }}" in name
    download, = [step for step in jobs["perturbed-combine"]["steps"]
                 if step.get("uses", "") == "$/.github/actions/artifact-download"]
    pattern = download["with"]["pattern"]
    concrete = name.replace("${{ matrix.seed }}", "42").replace("${{ matrix.shard }}", "1")
    # The combine step reads every json under what it downloads: the report must not be
    # ingested as a measurement, while the measurement upload (the control) is.
    measurement, = [step for step in jobs["perturbed-suite"]["steps"]
                    if step.get("name") == "Upload the shard measurement"]
    assert fnmatch.fnmatchcase(measurement["with"]["name"].replace(
        "${{ matrix.seed }}", "42").replace("${{ matrix.shard }}", "1"), pattern)
    assert not fnmatch.fnmatchcase(concrete, pattern)
