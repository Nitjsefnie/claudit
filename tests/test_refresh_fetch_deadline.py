from __future__ import annotations

import contextlib
import email.message
import http.client
import io
import json
import socketserver
import subprocess
import sys
import threading
import urllib.error

import pytest

from tests.test_refresh_pricelog import pricelog

HANG_S = 60  # how long a blocked side blocks: a bounded fetch is over long before


def _limits(monkeypatch, *, deadline=480.0, attempt=3600.0, notice=0.01):
    # Under a test's own clock, the notice interval is the real pause between two looks at it.
    guard = pricelog.refresh_fetch_deadline
    monkeypatch.setattr(guard, "FETCH_DEADLINE_S", deadline)
    monkeypatch.setattr(guard, "FETCH_ATTEMPT_S", attempt)
    monkeypatch.setattr(guard, "FETCH_NOTICE_S", notice)
    return guard


def _raising(error):
    def fail(*_args):
        raise error
    return fail


def test_deadline_stops_a_trickling_body_and_later_urls(monkeypatch):
    guard, now = _limits(monkeypatch), [100.0]
    monkeypatch.setattr(guard, "_now", lambda: now[0])
    release = threading.Event()
    opened, ended = [], []

    class Trickle(io.BytesIO):
        def read(self, *args):
            now[0] += 480.0
            release.wait(HANG_S)
            ended.append(True)
            return super().read(*args)

    def open_response(url):
        opened.append(url)
        return Trickle(b'{}')

    monkeypatch.setattr(pricelog, "_open", open_response)
    monkeypatch.setattr(pricelog, "_sleep", lambda _seconds: None)
    url = "https://example.invalid/trickle"
    try:
        with pytest.raises(TimeoutError) as error:
            pricelog._fetch_json(url)  # pylint: disable=protected-access
        assert url in str(error.value) and "expired" in str(error.value)
        assert not ended, "the fetch waited for the body to end"
        later = "https://example.invalid/later"
        with pytest.raises(TimeoutError) as spent:
            pricelog._fetch_json(later)  # pylint: disable=protected-access
        assert later in str(spent.value) and "already" in str(spent.value)
        assert opened == [url]
        assert url in str(guard.deadline_error())
    finally:
        release.set()


def test_deadline_stops_a_real_loopback_server_waiting_on_headers(monkeypatch):
    guard, now = _limits(monkeypatch), [100.0]
    monkeypatch.setattr(guard, "_now", lambda: now[0])
    monkeypatch.setattr(pricelog, "_sleep", lambda _seconds: None)
    release, ended, open_url = threading.Event(), [], pricelog._open  # pylint: disable=protected-access

    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            now[0] += 480.0
            release.wait(HANG_S)
            self.request.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}")

    def open_response(address):
        try:
            return open_url(address)
        finally:  # also when the socket's own timeout ends it
            ended.append(address)

    monkeypatch.setattr(pricelog, "_open", open_response)

    server = socketserver.TCPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}/stall"
    try:
        with pytest.raises(TimeoutError) as error:
            pricelog._fetch_json(url)  # pylint: disable=protected-access
        assert url in str(error.value)
        assert not ended, "the fetch waited for the headers"
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=HANG_S)
    assert not thread.is_alive()


def test_in_flight_notices_are_flushed_each_interval(monkeypatch):
    _limits(monkeypatch, notice=0.04)
    release = threading.Event()
    flushes = []

    class Notices(io.StringIO):
        def flush(self):
            super().flush()
            flushes.append(True)
            if len(flushes) >= 2:
                release.set()

    notices = Notices()
    monkeypatch.setattr("sys.stderr", notices)

    def delayed_open(_url):
        release.wait(HANG_S)
        return io.BytesIO(b'{}')

    monkeypatch.setattr(pricelog, "_open", delayed_open)
    url = "https://example.invalid/notices"
    try:
        assert pricelog._fetch_json(url) == {}  # pylint: disable=protected-access
        lines = notices.getvalue().splitlines()
        assert len(flushes) >= 2 and len(lines) >= 2
        assert all(url in line and "second" in line for line in lines)
        assert float(lines[1].rsplit(": ", 1)[1].split()[0]) > 0
    finally:
        release.set()


@pytest.mark.parametrize("done, ended, noticed", [(175.0, 175.0, (30, 60)), (1e9, 200.0, (30, 60, 90))], ids=["finishes", "expires"])
def test_default_notice_cadence_and_no_wait_past_the_limit(monkeypatch, capsys, done, ended, noticed):
    guard, now = pricelog.refresh_fetch_deadline, [100.0]
    monkeypatch.setattr(guard, "FETCH_ATTEMPT_S", 100.0)
    monkeypatch.setattr(guard, "_now", lambda: now[0])
    monkeypatch.setattr(pricelog, "FETCH_ATTEMPTS", 1)
    monkeypatch.setattr("time.sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))

    class Worker:
        def __init__(self, target, args, daemon):
            self.target, self.args = target, args
            self.alive = True
            self.calls = 0
            assert daemon

        def start(self):
            pass

        def join(self, timeout):
            self.calls += 1
            assert self.calls < 9, "the fetch spins"
            now[0] = min(done, now[0] + timeout)
            if now[0] == done:
                self.target(*self.args)
                self.alive = False

        def is_alive(self):
            return self.alive

    monkeypatch.setattr(guard.threading, "Thread", Worker)
    monkeypatch.setattr(pricelog, "_open", lambda _url: io.BytesIO(b'{}'))
    url = "https://example.invalid/cadence"
    with contextlib.nullcontext() if done == ended else pytest.raises(TimeoutError):
        assert pricelog._fetch_json(url) == {}  # pylint: disable=protected-access
    assert now[0] == ended
    assert capsys.readouterr().err.splitlines() == [f"fetching {url}: {at}.0 seconds elapsed" for at in noticed]


class _OwnString(Exception):
    def __str__(self):
        return "opaque failure"


class _TwoArguments(_OwnString):
    def __init__(self, first, second):
        super().__init__(first, second)


class _RefusesCopy(_OwnString):
    def __init__(self, message):
        if message.startswith("https://"):
            raise RuntimeError("cannot reconstruct")
        super().__init__(message)


class _StoredMessage(Exception):
    def __init__(self, message):
        super().__init__(message)
        self.message = message

    def __str__(self):
        return self.message


@pytest.mark.parametrize("error, raised", [
    (TimeoutError("silent"), TimeoutError),
    (urllib.error.URLError("resolution failed"), urllib.error.URLError),
    (urllib.error.HTTPError("https://example.invalid/http", 404, "missing",
                            email.message.Message(), None), urllib.error.HTTPError),
    (http.client.IncompleteRead(b"x", 8), http.client.IncompleteRead),
    (json.JSONDecodeError("invalid", "x", 0), json.JSONDecodeError),
    (ValueError("bad input"), ValueError),
    (ValueError("https://example.invalid/failure: broken"), ValueError),
    (_OwnString(), RuntimeError), (_TwoArguments(1, 2), RuntimeError), (_RefusesCopy("offline"), RuntimeError),
    (_StoredMessage("offline"), _StoredMessage),
])
def test_every_final_error_names_its_url(monkeypatch, error, raised):
    monkeypatch.setattr(pricelog, "_open", _raising(error))
    monkeypatch.setattr(pricelog, "_sleep", lambda _seconds: None)
    url = "https://example.invalid/failure"
    with pytest.raises(raised) as caught:
        pricelog._fetch_json(url)  # pylint: disable=protected-access
    assert str(caught.value).count(url) == 1


def test_backoff_is_clamped_to_the_remaining_run_deadline(monkeypatch):
    guard = _limits(monkeypatch, deadline=3.0)
    now = [100.0]
    sleeps = []
    opened = []
    monkeypatch.setattr(guard, "_now", lambda: now[0])

    def fail(url):
        opened.append(url)
        raise TimeoutError("offline")

    def sleep(seconds):
        sleeps.append(seconds)
        now[0] += seconds

    monkeypatch.setattr(pricelog, "_open", fail)
    monkeypatch.setattr(pricelog, "_sleep", sleep)
    url = "https://example.invalid/backoff"
    with pytest.raises(TimeoutError) as caught:
        pricelog._fetch_json(url)  # pylint: disable=protected-access
    assert url in str(caught.value)
    assert sleeps == [2.0, 1.0]
    assert opened == [url, url] and "attempts 2, retries 2, retry sleep 3.0 s," in guard.budget_summary()


def test_a_backoff_error_names_the_fetch_url(monkeypatch):
    monkeypatch.setattr(pricelog, "_open", _raising(TimeoutError("offline")))
    monkeypatch.setattr(pricelog, "_sleep", _raising(OSError("sleep failed")))
    url = "https://example.invalid/backoff-error"
    with pytest.raises(OSError) as caught:
        pricelog._fetch_json(url)  # pylint: disable=protected-access
    assert url in str(caught.value)


def test_a_retry_is_announced_and_the_budget_summary_counts_every_attempt(monkeypatch, capsys):
    guard = _limits(monkeypatch, deadline=480.0, attempt=60.0, notice=30.0)
    now = [5000.0]
    monkeypatch.setattr(guard, "_now", lambda: now[0])
    assert guard.budget_summary().endswith("elapsed 0.0 of 480 s")
    steps = iter([(5.0, TimeoutError("offline")), (7.0, None), (1.0, None)])

    def open_url(_url):
        seconds, error = next(steps)
        now[0] += seconds
        if error is not None:
            raise error
        return io.BytesIO(b'{}')

    def sleep(seconds):
        print("slept", file=sys.stderr)
        now[0] += seconds

    monkeypatch.setattr(pricelog, "_open", open_url)
    monkeypatch.setattr(pricelog, "_sleep", sleep)
    slow, fast = "https://example.invalid/slow", "https://example.invalid/fast"
    assert pricelog._fetch_json(slow) == {} and pricelog._fetch_json(fast) == {}  # pylint: disable=protected-access
    assert capsys.readouterr().err.splitlines() == [
        f"{slow}: attempt 1 of 3 failed (offline); retrying in 2.0 seconds", "slept"]
    assert guard.budget_summary() == (
        "fetch budget: requests 2, attempts 3, retries 1, retry sleep 2.0 s, attempt time 13.0 s, "
        f"slowest attempt 7.0 s ({slow}), elapsed 15.0 of 480 s")


def test_deadline_is_shared_across_fetches_and_armed_at_the_first(monkeypatch):
    guard = pricelog.refresh_fetch_deadline
    now = [10000.0]
    monkeypatch.setattr(guard, "_now", lambda: now[0])
    opened = []

    def response(url):
        opened.append(url)
        return io.BytesIO(b'{}')

    monkeypatch.setattr(pricelog, "_open", response)
    first = "https://example.invalid/first"
    second = "https://example.invalid/second"
    third = "https://example.invalid/third"
    assert pricelog._fetch_json(first) == {}  # pylint: disable=protected-access
    now[0] += 479.0
    assert pricelog._fetch_json(second) == {}  # pylint: disable=protected-access
    now[0] += 1.0
    with pytest.raises(TimeoutError) as caught:
        pricelog._fetch_json(third)  # pylint: disable=protected-access
    assert third in str(caught.value) and "already" in str(caught.value)
    assert opened == [first, second] and f"requests 2, attempts 2, retries 0, retry sleep 0.0 s, attempt time 0.0 s, slowest attempt 0.0 s ({second})," in guard.budget_summary()


def test_deadline_can_expire_after_the_last_successful_fetch(monkeypatch):
    guard = _limits(monkeypatch, deadline=480.0)
    now = [10000.0]
    monkeypatch.setattr(guard, "_now", lambda: now[0])
    monkeypatch.setattr(pricelog, "_open", lambda _url: io.BytesIO(b'{}'))
    url = "https://example.invalid/last-fetch"
    assert pricelog._fetch_json(url) == {}  # pylint: disable=protected-access
    now[0] += 480.0
    assert str(guard.deadline_error()) == f"fetch deadline expired after {url}"


def test_two_concurrent_attempts_are_both_counted(monkeypatch):
    """A read of `attempts` meets the other recorder's read (bounded) unless that one is held at the module lock,
    which breaks the meeting: without the lock both read 0 and one attempt is lost."""
    guard, meeting = pricelog.refresh_fetch_deadline, threading.Barrier(2, timeout=30)

    class Witness:  # the module lock; a recorder made to wait for it breaks the meeting
        lock = threading.Lock()

        def __enter__(self):
            if not self.lock.acquire(blocking=False):
                meeting.abort()
                self.lock.acquire()

        def __exit__(self, *_exc):
            self.lock.release()

    class Racy(guard.Budget):
        def __getattribute__(self, name):
            value = super().__getattribute__(name)
            with contextlib.suppress(threading.BrokenBarrierError):
                _ = name == "attempts" and meeting.wait()
            return value

    monkeypatch.setattr(guard, "_lock", Witness())
    monkeypatch.setattr(guard, "_budget", Racy())
    threads = [threading.Thread(target=guard._record_attempt, args=(f"https://example.invalid/{s}", s)) for s in (1.0, 2.0)]  # pylint: disable=protected-access
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(HANG_S)
    budget = guard._budget  # pylint: disable=protected-access
    assert (budget.attempts, budget.attempt_s, budget.slowest_s, budget.slowest_url) == (2, 3.0, 2.0, "https://example.invalid/2.0")


def test_a_worker_base_exception_reaches_its_caller(monkeypatch):
    monkeypatch.setattr(pricelog, "_open", _raising(SystemExit(17)))
    with pytest.raises(SystemExit) as caught:
        pricelog._fetch_json("https://example.invalid/interrupted")  # pylint: disable=protected-access
    assert caught.value.code == 17


@pytest.mark.parametrize("limit, taken", [(1.0, 1.1), (None, 60.1), (1.0, 0.9)], ids=["past-a-set-limit", "past-the-default-sixty", "just-inside"])
def test_a_completion_is_judged_against_its_attempt_limit(monkeypatch, capsys, limit, taken):
    guard, now, url = pricelog.refresh_fetch_deadline, [100.0], "https://example.invalid/late"
    if limit is not None:
        _limits(monkeypatch, deadline=10.0, attempt=limit, notice=2.0)
    monkeypatch.setattr(guard, "_now", lambda: now[0])
    monkeypatch.setattr(pricelog, "FETCH_ATTEMPTS", 1)
    monkeypatch.setattr(pricelog, "_open", lambda _url: now.__setitem__(0, now[0] + taken) or io.BytesIO(b'{"ok": true}'))
    if taken < (limit or 60.0):
        assert pricelog._fetch_json(url) == {"ok": True} and not capsys.readouterr().err  # pylint: disable=protected-access
    else:
        with pytest.raises(TimeoutError, match=f"{url}: fetch attempt timed out after {limit or 60:g} seconds"):
            pricelog._fetch_json(url)  # pylint: disable=protected-access


def test_an_attempt_timeout_can_retry_and_succeed(monkeypatch, capsys):
    guard, now = _limits(monkeypatch, attempt=60.0), [100.0]
    monkeypatch.setattr(guard, "_now", lambda: now[0])
    release = threading.Event()
    opened = []
    sleeps = []

    def open_response(url):
        opened.append(url)
        if len(opened) == 1:
            now[0] += 60.0
            release.wait(HANG_S)
        return io.BytesIO(b'{"ok": true}')

    monkeypatch.setattr(pricelog, "_open", open_response)
    monkeypatch.setattr(pricelog, "_sleep", sleeps.append)
    url = "https://example.invalid/attempt-retry"
    try:
        assert pricelog._fetch_json(url) == {"ok": True}  # pylint: disable=protected-access
        assert opened == [url, url] and sleeps == [2.0] and capsys.readouterr().err.count(url) == 1
        assert guard.deadline_error() is None
    finally:
        release.set()


def test_invalid_utf8_keeps_its_error_type_and_names_the_url(monkeypatch):
    monkeypatch.setattr(pricelog, "_open", lambda _url: io.BytesIO(b'\xff'))
    url = "https://example.invalid/invalid-body"
    with pytest.raises(UnicodeDecodeError) as caught:
        pricelog._fetch_json(url)  # pylint: disable=protected-access
    assert url in str(caught.value)


def test_error_annotations_keep_errno_and_filename(monkeypatch):
    monkeypatch.setattr(pricelog, "_open", _raising(FileNotFoundError(2, "missing", "/missing")))
    url = "https://example.invalid/filesystem"
    with pytest.raises(FileNotFoundError) as caught:
        pricelog._fetch_json(url)  # pylint: disable=protected-access
    assert url in str(caught.value)
    assert caught.value.errno == 2 and caught.value.filename == "/missing"


def test_url_error_keeps_the_underlying_reason_readable(monkeypatch, capsys):
    monkeypatch.setattr(pricelog, "_open", _raising(urllib.error.URLError(OSError(5, "unavailable"))))
    monkeypatch.setattr(pricelog, "_sleep", lambda _seconds: None)
    url = "https://example.invalid/reason"
    with pytest.raises(urllib.error.URLError) as caught:
        pricelog._fetch_json(url)  # pylint: disable=protected-access
    assert caught.value.reason == f"{url}: [Errno 5] unavailable" and capsys.readouterr().err.count("retrying in") == 2


def test_abandoned_worker_does_not_delay_process_exit():
    script = """
import io, sys, threading
sys.path.insert(0, 'scripts/ci')
import refresh_pricelog as p
p.refresh_fetch_deadline.FETCH_DEADLINE_S = 0.05
p.refresh_fetch_deadline.FETCH_ATTEMPT_S = 0.05
def stalled(_url):
    threading.Event().wait(600)
    return io.BytesIO(b'{}')
p._open = stalled
try:
    p._fetch_json('https://example.invalid/process')
except TimeoutError as exc:
    print(exc)
    raise SystemExit(0)
raise SystemExit(1)
"""
    try:
        result = subprocess.run([sys.executable, "-c", script], capture_output=True,
                                text=True, timeout=60, check=False)
    except subprocess.TimeoutExpired:
        pytest.fail("process did not exit while its finite worker was stalled")
    assert result.returncode == 0, result.stderr
    assert "https://example.invalid/process" in result.stdout
