"""scripts/ci/elapsed_wall_time.py: which subtractions it calls an elapsed wall time."""
from __future__ import annotations

import pytest

from tests.ci_script import load_ci_script

checker = load_ci_script("elapsed_wall_time")

REPORTED = {
    "two calls, by a name": "import time\nt = time.monotonic()\nwork()\nassert time.monotonic() - t < 3",
    "two names": "import time\nt = time.time()\nu = time.time()\nwork()\nspent = u - t",
    "a nanosecond clock": "import time\nt = time.perf_counter_ns()\nwork()\nassert (time.perf_counter_ns() - t) / 1e9 < 3",
    "a module alias": "import time as clock\nt = clock.perf_counter()\nwork()\nassert clock.perf_counter() - t < 3",
    "a function import": "from time import time\nt = time()\nwork()\nassert time() - t < 3",
    "a function alias": "from time import monotonic as now\nt = now()\nwork()\nassert now() - t < 3",
    "a clock by another name": "import time\nnow = time.monotonic\nt = now()\nassert now() - t < 3",
    "an attribute, through another name": "import time\nself.t: float = time.time_ns()\nwork()\nassert time.time_ns() - child.t < 3",
    "a tuple assignment": "import time\nt, seen = time.monotonic(), []\nwork()\nassert time.monotonic() - t < 3",
    "in place": "import time\nt = time.monotonic_ns()\nspent = time.monotonic_ns()\nspent -= t",
}
ALLOWED = {
    "CPU time": "import time\nt = time.process_time()\nassert time.process_time() - t < 3\nu = time.thread_time()\nassert time.thread_time() - u < 3",
    "a polling deadline": "import time\nend = time.monotonic() + 10\nwhile time.monotonic() < end:\n    wait(end - time.monotonic())",
    "a timestamp moved by a constant": "import time\nnow = time.time()\nstale = time.time() - 3600\nolder = now - DAY\nmiddle = (now + time.time()) / 2",
    "another module's time": "from datetime import time\nt = time()\nassert time() - t",
}


@pytest.mark.parametrize("source", REPORTED.values(), ids=REPORTED)
def test_an_elapsed_wall_time_is_reported_at_its_last_line(source):
    assert checker.elapsed_lines(source) == [len(source.splitlines())]


@pytest.mark.parametrize("source", ALLOWED.values(), ids=ALLOWED)
def test_a_cpu_time_a_deadline_and_a_moved_timestamp_are_not(source):
    assert checker.elapsed_lines(source) == []


def test_the_script_names_each_place_and_fails(tmp_path, capsys):
    paths = [tmp_path / "test_a.py", tmp_path / "test_b.py"]
    for path, source in zip(paths, (REPORTED["two names"], ALLOWED["CPU time"])):
        path.write_text(source, encoding="utf-8")
    assert checker.main([str(path) for path in paths]) == 1
    assert capsys.readouterr().out == f"{paths[0]}:5: {checker.MESSAGE}\n"
    assert checker.main([str(paths[1])]) == 0
