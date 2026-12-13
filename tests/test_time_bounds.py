"""scripts/ci/time_bounds.py over a child pytest, and the workflow steps that load it."""
from __future__ import annotations

import re
import shlex
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest

from scripts.ci import time_bounds
from tests.workflow_checks import ROOT, WORKFLOWS, action_name, inputs, load_workflow

# A test passes its bound by moving the plugin's clock, so nothing waits for one.
CONFTEST = """
import pathlib, time, pytest
from scripts.ci import time_bounds
time_bounds.ahead = 0
time_bounds.monotonic = lambda: time.monotonic() + time_bounds.ahead
@pytest.hookimpl(wrapper=True)
def pytest_runtestloop():
    result = yield
    pathlib.Path(__file__).with_name("covered").touch()  # pytest-cov reports here, never after a raise
    return result
def pytest_runtest_logreport(report):
    if report.nodeid.endswith("test_between") and report.when == "setup":
        time_bounds.ahead += 1000
        time.sleep(4 * time_bounds.POLL_S)
"""
HEAD = """
import contextlib, signal, sys, threading, time
from scripts.ci import time_bounds
def wait():
    while sys.platform == "win32":  # which wakes no blocked call
        time.sleep(0.05)
    time.sleep(600)
"""
SUITE = HEAD + """
def test_quick():
    pass
def test_slow():
    time_bounds.ahead += 100
def test_cut(request):
    time_bounds.ahead += 1000
    {}
def test_last():
    pass
"""
SWALLOWED = """time_bounds.GRACE_S = 1
    while True:
        with contextlib.suppress(BaseException):
            wait()"""
NO_HANDLER = "time_bounds.GRACE_S = 1; signal.signal(time_bounds.SIGNAL, signal.SIG_DFL); time.sleep(600)"
TEARDOWN = "time_bounds.GRACE_S = 1; request.addfinalizer(lambda: time.sleep(600)); wait()"
EXIT = """def linger():
        threading.main_thread().join()
        time_bounds.ahead += 1000
        time.sleep(600)
    threading.Thread(target=linger).start()
    wait()"""
COLLECTION = "time_bounds.GRACE_S = 1; time_bounds.ahead += 1000; time.sleep(600)"
FINISHED = [("test_quick", []), ("test_slow", [])]
ENDS_AT_ONCE = pytest.mark.parametrize("body,result", [
    ("wait()", "failure"), ("with contextlib.suppress(BaseException): wait()", "error")], ids=["raised", "swallowed"])


def _run(tmp_path, suite, bound):
    """The child pytest, and each JUnit case's name with its result tags."""
    for name, text in (("conftest.py", CONFTEST), ("test_mini.py", suite)):
        (tmp_path / name).write_text(text, encoding="utf-8", newline="\n")
    junit = tmp_path / "junit.xml"
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "scripts.ci.time_bounds", bound, f"--rootdir={tmp_path}",
         f"--junitxml={junit}", str(tmp_path / "test_mini.py"), "-q", "-p", "no:cacheprovider"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=120, check=False)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    return proc, [(case.get("name"), [result.tag for result in case]) for case in ET.parse(junit).iter("testcase")]


@ENDS_AT_ONCE
def test_a_test_past_its_bound_fails_with_its_stack_and_the_next_one_runs(tmp_path, body, result):
    proc, cases = _run(tmp_path, SUITE.format(body), "--test-bound=360")
    assert cases == [*FINISHED, ("test_cut", [result]), ("test_last", [])]
    assert "the test went past --test-bound=360 s" in proc.stdout
    assert re.search(r"test_mini\.py::test_cut had been running for 10\d\d\.\d s", proc.stderr)
    assert re.search(r"test_mini\.py\", line \d+ in test_cut", proc.stderr)


@ENDS_AT_ONCE
def test_the_run_bound_names_the_running_and_slowest_tests_and_every_report_is_written(tmp_path, body, result):
    proc, cases = _run(tmp_path, SUITE.format(body), "--run-bound=780")
    assert cases == [*FINISHED, ("test_cut", [result])]
    assert re.search(r"test_mini\.py::test_cut had been running for 10\d\d\.\d s", proc.stderr)
    assert re.search(r"1\d\d\.\d s test_mini\.py::test_slow\n +\d\.\d s test_mini\.py::test_quick\n", proc.stderr)
    assert re.search(r"test_mini\.py\", line \d+ in test_cut", proc.stderr)
    assert re.search(r"!! the run went past --run-bound=780 s !!", proc.stdout) and f"1 {result[:4]}" in proc.stdout
    assert (tmp_path / "covered").exists()


def test_a_cut_between_two_phases_fails_the_test_and_not_pytest(tmp_path):
    _, cases = _run(tmp_path, HEAD + "def test_between():\n    wait()\ndef test_last():\n    pass\n", "--test-bound=360")
    assert cases == [("test_between", ["failure"]), ("test_last", [])]


@pytest.mark.parametrize("suite,bound,reported", [
    (SUITE.format(SWALLOWED), "--test-bound=360", [*FINISHED, ("test_cut", ["failure"])]),
    (SUITE.format(NO_HANDLER), "--run-bound=780", [*FINISHED, ("test_cut", ["failure"])]),
    (SUITE.format(TEARDOWN), "--test-bound=360", [*FINISHED, ("test_cut", ["failure"]), ("test_cut", ["error"])]),
    (SUITE.format(EXIT), "--run-bound=780", [*FINISHED, ("test_cut", ["failure"])]),
    (HEAD + COLLECTION, "--run-bound=780", [("internal", ["error"])]),
], ids=["swallowed", "no handler", "stuck teardown", "stuck exit", "stuck collection"])
def test_a_run_that_outlives_the_grace_is_ended_with_its_report(tmp_path, suite, bound, reported):
    proc, cases = _run(tmp_path, suite, bound)
    assert cases == reported
    assert "ending the process" in proc.stderr


def test_every_sharded_test_step_is_cut_while_its_report_can_still_be_uploaded():
    steps = [step for path in sorted(WORKFLOWS.glob("*.yml")) for job in load_workflow(path)["jobs"].values()
             for step in job.get("steps", []) if action_name(step) == "nitjsefnie-actions/test-ratchet/run"]
    assert steps
    for step in steps:
        args = shlex.split(inputs(step)["args"])
        assert ("-p", "scripts.ci.time_bounds") in zip(args, args[1:])
        test_bound, run_bound = (float(next(arg for arg in args if arg.startswith(name)).partition("=")[2])
                                 for name in ("--test-bound=", "--run-bound="))
        # After the cut a test gets one grace to end, the reports and the exit a second.
        assert test_bound < run_bound <= 60 * int(step["timeout-minutes"]) - 60 - 2 * time_bounds.GRACE_S
