"""Pytest plugin: threads and, by tests/child_site, Python children start late.

    python -m pytest -p scripts.ci.late_starts tests/test_x.py

Contract: tests/test_perturbed_leg_bench.py.
"""
from __future__ import annotations

import shlex
import threading
from time import sleep  # tests patch time.sleep

import pytest

CHILD_DELAY_ENV = "CLAUDIT_TEST_CHILD_DELAY_S"
CHILD_DELAY_S = 1.25
THREAD_DELAY_S = 0.5
LATE = pytest.StashKey[bool]()


def pytest_addoption(parser):
    parser.addoption("--late-third", type=int, choices=range(3),
                     help="start late only in the tests whose index leaves this remainder modulo 3")


def pytest_collection_finish(session):
    third = session.config.getoption("late_third")
    for index, item in enumerate(session.items):
        item.stash[LATE] = third in (None, index % 3)


def _start_late(thread, start=threading.Thread.start):
    if thread.name.endswith("(run_blocking_portal)"):  # anyio: its starter waits unbounded
        start(thread)
        return
    run = thread.run

    def late_run():
        sleep(THREAD_DELAY_S)
        del thread.run  # a ref cycle
        run()

    thread.run = late_run
    start(thread)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_protocol(item):
    if not item.stash[LATE]:
        return (yield)
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(CHILD_DELAY_ENV, str(CHILD_DELAY_S))
        patch.setattr(threading.Thread, "start", _start_late)
        return (yield)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item):
    report = yield
    if report.failed and item.stash[LATE]:
        report.sections.append(("late starts", (
            f"This test's Python children started {CHILD_DELAY_S} s late and its threads {THREAD_DELAY_S} s late. To repeat that:\n"
            f"python -m pytest -p scripts.ci.late_starts {shlex.quote(item.nodeid)}")))
    return report
