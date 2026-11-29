from __future__ import annotations

import http.client
import json
import queue
import sys
import threading
import time
import urllib.error
from dataclasses import dataclass
from typing import Callable

FETCH_DEADLINE_S = 480
FETCH_ATTEMPT_S = 60
FETCH_NOTICE_S = 30

_deadline_at: float | None = None
_failed_url: str | None = None
_last_url: str | None = None
_now = time.monotonic
_lock = threading.Lock()


@dataclass
class Budget:
    requests: int = 0
    attempts: int = 0
    retries: int = 0
    retry_sleep_s: float = 0.0
    attempt_s: float = 0.0
    slowest_s: float = 0.0
    slowest_url: str | None = None


_budget = Budget()


class FetchDeadlineError(TimeoutError):
    pass


class _IncompleteReadWithURL(http.client.IncompleteRead):
    def __init__(self, error: http.client.IncompleteRead, url: str) -> None:
        super().__init__(error.partial, error.expected)
        self.url = url

    def __str__(self) -> str:
        return f"{self.url}: {super().__str__()}"


def _expired(url: str, *, already: bool = False) -> FetchDeadlineError:
    global _failed_url  # pylint: disable=global-statement
    with _lock:
        if _failed_url is None:
            _failed_url = url
    state = "already spent" if already else "expired"
    return FetchDeadlineError(f"{url}: fetch deadline {state}")


def deadline_error() -> FetchDeadlineError | None:
    # Under concurrent reads _last_url is the request started last; it ran.
    with _lock:
        failed, deadline_at, last = _failed_url, _deadline_at, _last_url
    if failed is not None:
        return FetchDeadlineError(f"{failed}: fetch deadline expired")
    if deadline_at is not None and last is not None and _now() >= deadline_at:
        return FetchDeadlineError(f"fetch deadline expired after {last}")
    return None


def report_deadline(label: str) -> None:
    if (expired := deadline_error()) is not None:
        print(f"{label}: {expired}", file=sys.stderr)


def budget_summary(deferred: int | None = None) -> str:
    with _lock:
        b, deadline_at = _budget, _deadline_at
        elapsed = 0.0 if deadline_at is None else _now() - deadline_at + FETCH_DEADLINE_S
        return (f"fetch budget: requests {b.requests}, attempts {b.attempts}, retries {b.retries}, "
                f"retry sleep {b.retry_sleep_s:.1f} s, attempt time {b.attempt_s:.1f} s, "
                f"slowest attempt {b.slowest_s:.1f} s ({b.slowest_url}), "
                f"elapsed {elapsed:.1f} of {FETCH_DEADLINE_S:g} s"
                + ("" if deferred is None else f", deferred {deferred}"))


def report_budget(label: str, deferred: int | None = None) -> None:
    if _deadline() is not None:
        print(f"{label}: {budget_summary(deferred)}", file=sys.stderr)


def _record_attempt(url: str, seconds: float) -> None:
    with _lock:
        _budget.attempts += 1
        _budget.attempt_s += seconds
        if seconds >= _budget.slowest_s:  # >= so a first 0 s attempt still names its URL
            _budget.slowest_s, _budget.slowest_url = seconds, url


def _deadline() -> float | None:
    with _lock:
        return _deadline_at


def _remaining(url: str) -> float:
    deadline_at = _deadline()
    assert deadline_at is not None
    remaining = deadline_at - _now()
    if remaining <= 0:
        raise _expired(url, already=True)
    return remaining


def _load(url: str, open_url: Callable, result: queue.Queue) -> None:
    try:
        with open_url(url) as response:
            value = json.load(response)
    except BaseException as exc:  # the caller must receive even non-Exception failures
        result.put((_now(), None, exc))
    else:
        result.put((_now(), value, None))


def _attempt(url: str, open_url: Callable) -> object:
    start = _now()
    end = start + min(FETCH_ATTEMPT_S, _remaining(url))
    notice = start + FETCH_NOTICE_S
    result: queue.Queue = queue.Queue(maxsize=1)
    worker = threading.Thread(target=_load, args=(url, open_url, result), daemon=True)
    worker.start()
    try:
        while True:
            worker.join(max(0.0, min(end, notice) - _now()))
            if not worker.is_alive():
                completed, value, error = result.get_nowait()
                if completed < end:
                    if error is not None:
                        raise error
                    return value
            now = _now()
            if now >= end:
                if (deadline_at := _deadline()) is not None and now >= deadline_at:
                    raise _expired(url)
                raise TimeoutError(f"{url}: fetch attempt timed out after {FETCH_ATTEMPT_S:g} seconds")
            if now >= notice:
                print(f"fetching {url}: {now - start:.1f} seconds elapsed", file=sys.stderr, flush=True)
                notice += FETCH_NOTICE_S
    finally:
        _record_attempt(url, _now() - start)


def _with_url(url: str, exc: Exception) -> Exception:
    if url in str(exc):
        return exc
    if isinstance(exc, urllib.error.HTTPError):
        exc.msg = f"{url}: {exc.msg}"
    elif isinstance(exc, urllib.error.URLError):
        exc.reason = f"{url}: {exc.reason}"
    elif isinstance(exc, http.client.IncompleteRead):
        return _IncompleteReadWithURL(exc, url)
    elif isinstance(exc, (UnicodeDecodeError, UnicodeEncodeError, UnicodeTranslateError)):
        exc.reason = f"{url}: {exc.reason}"
    elif isinstance(exc, OSError) and exc.strerror is not None:
        exc.strerror = f"{url}: {exc.strerror}"
    else:
        message = f"{url}: {exc}"
        exc.args = (message,)
        if url not in str(exc):
            try:
                wrapped = type(exc)(message)
            except Exception:  # pylint: disable=broad-exception-caught
                return RuntimeError(message)
            if url not in str(wrapped):
                return RuntimeError(message)
            return wrapped
    return exc


def fetch_json(url: str, open_url: Callable, sleep: Callable,
               transient: Callable, attempts: int, backoff: float) -> object:
    global _deadline_at, _last_url  # pylint: disable=global-statement
    with _lock:
        if _deadline_at is None:
            _deadline_at = _now() + FETCH_DEADLINE_S
    try:
        _remaining(url)
        with _lock:
            _last_url = url
            _budget.requests += 1
        for attempt in range(attempts):
            try:
                return _attempt(url, open_url)
            except FetchDeadlineError:
                raise
            except Exception as exc:
                if not transient(exc) or attempt + 1 == attempts:
                    raise
                pause = min(backoff * 2 ** attempt, _remaining(url))
                print(f"{url}: attempt {attempt + 1} of {attempts} failed "
                      f"({str(exc).removeprefix(f'{url}: ')}); retrying in {pause:.1f} seconds",
                      file=sys.stderr, flush=True)
                with _lock:
                    _budget.retries += 1
                    _budget.retry_sleep_s += pause
                sleep(pause)
        raise AssertionError("unreachable: every attempt returns or raises")
    except Exception as exc:
        wrapped = _with_url(url, exc)
        if wrapped is exc:
            raise
        raise wrapped from exc
