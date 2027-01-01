"""scripts/ci/wall_clock_margins.py: which lines it refuses, and by which rule."""
from __future__ import annotations

import pytest

from tests.ci_script import load_ci_script

checker = load_ci_script("wall_clock_margins")

ELAPSED = {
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
    "compared, a margin added": "import time\nt = time.monotonic()\nwork()\nassert done and time.monotonic() < t + 0.5",
    "compared, a margin taken off": "import time\nt = time.monotonic()\nu = time.monotonic()\nassert t > u - LIMIT",
    "compared as they are": "import time\nt = time.monotonic()\nu = time.monotonic()\nassert t <= u",
}
_LOGGED_MS = "import re\ndef ms(field):\n    m = re.search(rf'{field}=(\\d+)ms', line)\n    return int(m.group(1))\n"
LOGGED = {
    "a match": "import re\ngap = re.search(r'gap=([\\d.]+)ms', line)\nassert gap and float(gap.group(1)) <= max(100, total)",
    "a tuple of matches": "import re\na, b = re.search(r'a=(\\d+)s', line), 1\nx, y = (int(m.group(1)) for m in (a, b))\nassert x < 5",
    "a helper's answer": _LOGGED_MS + "assert ms('parse') + ms('persist') <= 100",
    "two durations": _LOGGED_MS + "fetch = ms('fetch')\nassert fetch < ms('inflate')",
    "each of them": "import re\nassert all(int(ms) < 100 for ms in re.findall(r'=(\\d+)ms', line))",
}
SHORT = {
    "a run": "import subprocess\nsubprocess.run(['x'], check=False, timeout=3)",
    "a run by another name": "from subprocess import check_output as out\nout(['x'], timeout=29.9)",
    "a bound by name": "import subprocess\nLIMIT = 10\nsubprocess.check_call(['x'], timeout=LIMIT)",
    "a communicate": "out, err = anything.communicate(timeout=5)",
    "a communicate by position": "out, err = anything.communicate(None, 5)",
    "a process from with": "import subprocess\nwith subprocess.Popen(['x']) as proc:\n    status = proc.wait(10)",
    "an assigned process": "import subprocess\nself.proc = subprocess.Popen(['x'])\nserver.proc.wait(timeout=5)",
    "a wait in a block that expects another error": "import subprocess, pytest\nwith pytest.raises(OSError):\n    subprocess.run(['x'], timeout=5)",
    "an asserted wait": "assert started.wait(5), 'never started'",
    "an asserted wait, by keyword and name": "LIMIT = 1\nassert ready and started.wait(timeout=LIMIT)",
    "an asserted wait, compared with True": "assert started.wait(5) is True",
}
ALLOWED = {
    "CPU time": "import time\nt = time.process_time()\nassert time.process_time() - t < 3\nu = time.thread_time()\nassert time.thread_time() - u < 3",
    "a polling deadline": "import time\nend = time.monotonic() + 10\nwhile time.monotonic() < end:\n    wait(end - time.monotonic())\nassert time.monotonic() < end",
    "a timestamp moved by a constant": "import time\nnow = time.time()\nstale = time.time() - 3600\nolder = now - DAY\nmiddle = (now + time.time()) / 2",
    "another module's time": "from datetime import time\nt = time()\nassert time() - t",
    "a reading compared with another value": "import time\nt = time.time()\nassert t < expiry + 5",
    "a frozen clock": "import time\nnow = time.time()\nassert time.time() == now",
    "a process wait meant to expire": "import subprocess, pytest\nproc = subprocess.Popen(['x'])\nwith pytest.raises(subprocess.TimeoutExpired):\n    proc.wait(timeout=0.5)",
    "hang guards": "import subprocess\nsubprocess.run(['x'], timeout=30)\nassert started.wait(60)\nsubprocess.run(['x'])\nassert started.wait()",
    "a wait that must not end": "assert not started.wait(0.2)\nassert started.wait(5) is False",
    "a pause": "started.wait(0.3)",
    "bounds it cannot read": "import subprocess\nsubprocess.run(['x'], timeout=limit)\nassert started.wait(2 * n)\nn = 5\nn = 60\nassert started.wait(n)",
    "a logged duration that was booked": _LOGGED_MS + "assert ms('parse') > 0 and ms('wait') == 0 and 0 <= ms('persist')",
    "a logged count": "import re\nrows = int(re.search(r'rows=(\\d+)\\b', line).group(1))\nassert rows < 5",
    "another module's run": "import asyncio\nasyncio.run(main(), timeout=3)",
}


@pytest.mark.parametrize("source, rule", [(source, rule) for rule, sources in (("ELAPSED", ELAPSED), ("LOGGED", LOGGED), ("SHORT", SHORT)) for source in sources.values()],
                         ids=[*ELAPSED, *LOGGED, *SHORT])
def test_a_margin_is_refused_at_its_last_line(source, rule):
    assert checker.margins(source) == [(len(source.splitlines()), getattr(checker, rule))]


@pytest.mark.parametrize("source", ALLOWED.values(), ids=ALLOWED)
def test_a_cpu_time_a_deadline_a_hang_guard_and_a_pause_are_not(source):
    assert checker.margins(source) == []


def test_the_script_names_each_place_and_fails(tmp_path, capsys):
    paths = [tmp_path / "test_a.py", tmp_path / "test_b.py"]
    for path, source in zip(paths, (ELAPSED["two names"], ALLOWED["CPU time"])):
        path.write_text(source, encoding="utf-8")
    assert checker.main([str(path) for path in paths]) == 1
    assert capsys.readouterr().out == f"{paths[0]}:5: {checker.ELAPSED}\n"
    assert checker.main([str(paths[1])]) == 0
