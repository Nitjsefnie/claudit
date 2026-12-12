"""scripts/ci/progress_watchdog.py: when it stops a child, on a fake clock, and that a real group
it stops is gone: a pipe the group holds reaches its end."""
from __future__ import annotations

import os
import signal
import subprocess
import sys
from types import SimpleNamespace

import pytest
from tests.ci_script import CI, load_ci_script

WATCHDOG = str(CI / "progress_watchdog.py")
HANG_S = 60  # a hang guard; every real child outlives it
pytestmark = pytest.mark.skipif(os.name == "nt", reason="process groups are POSIX")
# Prints once the child and its grandchild, deaf to SIGTERM so only the group's SIGKILL ends it, are both set up.
GROUP = r"""
import signal, subprocess, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN) if "ignore" in sys.argv else None
code = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('ready', flush=True); time.sleep(300)"
subprocess.Popen([sys.executable, "-c", code])
time.sleep(300)
"""


def _command(stall: str, code: str, *args: str) -> list[str]:
    return [WATCHDOG, "--stall", stall, "--sample", "0.1", "--grace", "0.3", *args, "--", sys.executable, "-c", code]


def _simulate(monkeypatch, watched, ends: float, deaf: bool = False) -> tuple[int, list[tuple[float, int]]]:
    """(status, [(clock, signal to the group)]) with a 1.5 s window, 0.25 s samples and a 0.5 s grace, of a child
    that writes two levels below the directory every 1.25 s up to 5 s and exits 7 at `ends`."""
    watchdog, now, kills, due = load_ci_script("progress_watchdog"), [0.0], [], [1.25, 2.5, 3.75, 5.0]
    (watched / "archives" / "partial").mkdir(parents=True)

    class Child:
        pid = 2**30  # above every platform's limit: a signal that missed the recorder reaches no process

        def __init__(self, _command, start_new_session):
            assert start_new_session

        def wait(self, timeout):
            if kills and not (deaf and kills[-1][1] == signal.SIGTERM):
                return -kills[-1][1]
            now[0] += timeout
            if due and due[0] <= now[0]:  # sizes 1, 2, 1, 2: it grows and shrinks
                (watched / "archives" / "partial" / "f").write_text("x" * (1 + len(due) % 2), encoding="utf-8")
                due.pop(0)
            if now[0] >= ends:
                return 7
            raise subprocess.TimeoutExpired("child", timeout)

    monkeypatch.setattr(watchdog, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(watchdog.subprocess, "Popen", Child)
    monkeypatch.setattr(watchdog.signal, "signal", lambda *_args: None)
    monkeypatch.setattr(watchdog.os, "killpg", lambda _pid, sig: kills.append((now[0], sig)))
    return watchdog.main(["--stall", "1.5", "--sample", "0.25", "--grace", "0.5", "--watch", str(watched), "--", "build"]), kills


def test_a_child_that_keeps_writing_is_never_stopped(tmp_path, monkeypatch, capsys):
    status, kills = _simulate(monkeypatch, tmp_path, ends=6.25)
    err = capsys.readouterr().err
    assert (status, err, kills) == (7, "", []), err


@pytest.mark.parametrize("deaf, killed", [(False, 6.5), (True, 7.0)], ids=["obeys-term", "ignores-term"])
def test_a_child_that_stops_writing_is_stopped_once_the_window_has_passed(tmp_path, monkeypatch, capsys, deaf, killed):
    status, kills = _simulate(monkeypatch, tmp_path, ends=20, deaf=deaf)
    assert (status, kills) == (124, [(6.5, signal.SIGTERM), (killed, signal.SIGKILL)])
    assert capsys.readouterr().err == f"progress_watchdog.py: build wrote nothing to {tmp_path} for 1.5 s; stopped it\n"


@pytest.mark.parametrize("stall, code, status, said", [
    ("0.2", "import time; time.sleep(300)", 124, "wrote nothing to {} for 0.2 s; stopped it\n"),
    ("600", "import os; os.kill(os.getpid(), 9)", 137, ""),
], ids=["silent", "fails-on-its-own"])
def test_the_script_reports_how_its_child_ended(tmp_path, stall, code, status, said):
    proc = subprocess.run(_command(stall, code, "--watch", str(tmp_path)), capture_output=True, text=True, check=False, timeout=HANG_S)
    assert proc.returncode == status, proc.stderr
    assert proc.stderr == (said and f"progress_watchdog.py: {sys.executable} {said.format(tmp_path)}")


@pytest.mark.parametrize("ignore", [False, True], ids=["obeys-term", "ignores-term"])
def test_a_signal_to_the_watchdog_stops_the_child_with_its_group(ignore):
    with subprocess.Popen([*_command("600", GROUP), *["ignore"] * ignore], stdout=subprocess.PIPE, text=True) as watchdog:
        assert watchdog.stdout is not None and watchdog.stdout.readline() == "ready\n"
        watchdog.send_signal(signal.SIGTERM)
        watchdog.communicate(timeout=HANG_S)  # returns only once no process of the group holds the pipe
        assert watchdog.returncode == 128 + signal.SIGTERM
