"""Pytest plugin: cut a test or a run that goes past its time bound while the reports can still be written.

    python -m pytest -p scripts.ci.time_bounds --test-bound=360 --run-bound=780 tests/test_x.py

Contract: tests/test_time_bounds.py.
"""
from __future__ import annotations

import _thread
import faulthandler
import math
import os
import signal
import sys
import threading
import traceback
from os import _exit  # tests and coverage replace os._exit
from time import monotonic, sleep  # tests replace time.sleep

import pytest
from _pytest.junitxml import xml_key

STARTED = monotonic()
GRACE_S = 30.0
POLL_S = 0.5
SLOWEST = 10
SIGNAL = signal.SIGBREAK if sys.platform == "win32" else signal.SIGALRM
MAIN_THREAD = threading.get_ident()


class RunningTest:
    def __init__(self, item):
        self.item, self.start = item, monotonic()
        self.phase, self.in_phase, self.failed = "setup", False, False
        self.why, self.cut_at, self.interrupted = "", math.inf, False


RUNNING = pytest.StashKey[RunningTest]()


def pytest_addoption(parser):
    parser.addoption("--test-bound", type=float, default=math.inf, metavar="SECONDS",
                     help="fail a test whose setup, call and teardown take longer, and go on")
    parser.addoption("--run-bound", type=float, default=math.inf, metavar="SECONDS",
                     help="fail the test running this long after the start, and stop")


@pytest.hookimpl(tryfirst=True)
def pytest_sessionstart(session):
    session.config.pluginmanager.register(Bounds(session))


def _phase(when):
    # Innermost, so an interrupt cannot cut another plugin's wrapper in half.
    @pytest.hookimpl(wrapper=True, trylast=True)
    def hook(self, item):
        test = item.stash[RUNNING]
        test.phase, test.in_phase = when, True
        try:
            return (yield)
        finally:
            test.in_phase = False
    return hook


class Bounds:
    def __init__(self, session):
        self.session = session
        self.test_bound, self.run_bound = map(session.config.getoption, ("test_bound", "run_bound"))
        self.running, self.ended, self.cut_at = None, [], math.inf
        # Capture takes the descriptor over while a test runs. Never closed: the exit itself can hang.
        self.log = os.fdopen(os.dup(sys.stderr.fileno()), "w", encoding="utf-8")
        signal.signal(SIGNAL, self.on_signal)
        threading.Thread(target=self.watch, name="time-bounds", daemon=True).start()

    pytest_runtest_setup, pytest_runtest_call, pytest_runtest_teardown = map(_phase, ("setup", "call", "teardown"))

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_protocol(self, item):
        self.running = test = item.stash[RUNNING] = RunningTest(item)
        try:
            return (yield)
        finally:
            self.running = None
            self.ended.append((monotonic() - test.start, item.nodeid))

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_makereport(self, item):
        report, test = (yield), item.stash[RUNNING]
        test.failed = test.failed or report.failed
        if test.why and report.when == "teardown" and not test.failed:  # the interrupt was swallowed
            report.outcome, report.longrepr = "failed", test.why
        return report

    @pytest.hookimpl(wrapper=True, trylast=True)
    def pytest_runtestloop(self, session):
        try:
            return (yield)
        except session.Failed:
            if self.cut_at == math.inf:
                raise
            session.testsfailed = session.testsfailed or 1
            return True  # pytest-cov writes no report when the loop raises

    def on_signal(self, _signum, _frame):
        __tracebackhide__ = True  # pylint: disable=unused-variable
        test = self.running
        if test and test.why and test.in_phase and not test.interrupted:
            test.interrupted = True
            pytest.fail(test.why)

    def watch(self):
        while True:
            sleep(POLL_S)
            now, test = monotonic(), self.running
            run_over = now - STARTED >= self.run_bound
            if run_over and self.cut_at == math.inf:
                self.cut_at = now
                self.session.shouldfail = f"the run went past --run-bound={self.run_bound:g} s"
                self.cut(self.session.shouldfail, test, now, self.slowest())
            elif test and not test.why and (run_over or now - test.start >= self.test_bound):
                self.cut(self.session.shouldfail or f"the test went past --test-bound={self.test_bound:g} s", test, now)
            if test and test.why and not test.interrupted:
                interrupt(self.on_signal)
            # With no test running, the reports and the exit have a second grace after the first.
            if now - (test.cut_at if test else self.cut_at + GRACE_S) >= GRACE_S:
                self.end(test, now)

    def slowest(self):
        slowest = sorted(self.ended, reverse=True)[:SLOWEST]
        return f"\n{len(self.ended)} tests had ended, the slowest:" + "".join(
            f"\n  {seconds:.1f} s {nodeid}" for seconds, nodeid in slowest)

    def cut(self, why, test, now, rest=""):
        running = (f"{test.item.nodeid} had been running for {now - test.start:.1f} s, now in its {test.phase}"
                   if test else "no test was running")
        self.say(f"{why}: {running}{rest}")
        if test and not test.why:
            test.cut_at, test.why = now, why

    def say(self, text):
        print(f"\ntime bounds: {text}", file=self.log, flush=True)
        faulthandler.dump_traceback(self.log)

    def end(self, test, now):
        """Write the JUnit report pytest cannot, and leave."""
        try:
            why = f"{test.why if test else self.session.shouldfail}, and its grace of {GRACE_S:g} s"
            self.say(f"{why}: ending the process{self.slowest()}")
            if xml := self.session.config.stash.get(xml_key, None):
                if test:
                    xml.pytest_runtest_logreport(pytest.TestReport(
                        test.item.nodeid, test.item.location, {}, "failed", why, test.phase, duration=now - test.start))
                else:
                    xml.pytest_internalerror(why)
                xml.pytest_sessionfinish()
        except Exception:
            traceback.print_exc(file=self.log)
        finally:
            _exit(pytest.ExitCode.TESTS_FAILED)


def interrupt(handler):
    """Run `handler` in the main thread, unless a test has put another in its place."""
    if signal.getsignal(SIGNAL) != handler:
        return
    if sys.platform == "win32":
        _thread.interrupt_main(SIGNAL)  # wakes no blocked call
    else:
        signal.pthread_kill(MAIN_THREAD, SIGNAL)
