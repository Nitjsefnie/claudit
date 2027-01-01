from __future__ import annotations

import sys
import threading

import pytest
from fastapi import HTTPException

from backend import cache as cache_mod
from backend.cache import _IdleLRU, _TTLCache, cache_response


def test_ttlcache_clear():
    c = _TTLCache(ttl_seconds=60)
    c.put("k", {"v": 1})
    c.clear()
    assert c.get("k") is None


def test_cache_response_decorator_caches_and_bypasses():
    calls = []

    @cache_response
    def endpoint(rng: str = "30d", fresh: int = 0) -> dict:
        calls.append(rng)
        return {"range": rng, "n": len(calls)}

    first = endpoint(rng="30d", fresh=0)
    second = endpoint(rng="30d", fresh=0)
    assert first == second
    assert len(calls) == 1

    bypass = endpoint(rng="30d", fresh=1)
    assert len(calls) == 2                    # fresh=1 skips the cache
    assert bypass["n"] == 2


def test_the_first_request_after_an_ingest_recomputes_once_and_falls_back_to_the_old_answer():
    """A page asks once when the ingest is announced: what it gets is what it shows."""
    calls = []

    @cache_response
    def endpoint(rng: str = "30d", fresh: int = 0) -> dict:
        calls.append(rng)
        if len(calls) == 3:
            raise RuntimeError("no database")
        return {"n": len(calls)}

    assert endpoint(rng="30d", fresh=0) == {"n": 1}
    cache_mod.response_cache.invalidate()
    assert [endpoint(rng="30d", fresh=0) for _ in range(2)] == [{"n": 2}] * 2
    cache_mod.response_cache.invalidate()
    assert endpoint(rng="30d", fresh=0) == {"n": 2}, "a failed recompute answers with the entry it has"
    assert endpoint(rng="30d", fresh=0) == {"n": 4}


def test_idle_lru_thread_safety():
    """Concurrent get/put must not raise 'OrderedDict mutated during iteration'.
    The race window is the idle-eviction scan over a few hundred live entries on every put."""
    lru = _IdleLRU(max_bytes=65536, idle_seconds=1200)
    errors: list[BaseException] = []
    n_threads = 8
    barrier = threading.Barrier(n_threads)

    def worker(tid: int) -> None:
        try:
            barrier.wait(timeout=30)
            for i in range(2000):
                key = f"k{tid}-{i % 50}"
                if i % 2:
                    lru.get(key)
                else:
                    lru.put(key, b"x" * 32)
        except BaseException as exc:  # the test IS the handler here
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(tid,), name=f"idle-lru-{tid}") for tid in range(n_threads)]
    old_interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
    finally:
        sys.setswitchinterval(old_interval)
    assert not any(t.is_alive() for t in threads), "a worker hung"
    assert not errors


def test_idle_lru_refuses_oversized_entry():
    """A value larger than max_bytes is not cached at all, and an existing
    entry under the same key is untouched by an oversized put."""
    lru = _IdleLRU(max_bytes=1024, idle_seconds=1200)

    lru.put("big", b"x" * 2048)
    assert lru.get("big") is None
    assert lru._size == 0  # pylint: disable=protected-access
    assert len(lru._items) == 0  # pylint: disable=protected-access

    lru.put("k", b"small")
    lru.put("k", b"x" * 2048)
    assert lru.get("k") == b"small"    # the old entry still stands
    assert lru._size == len(b"small")  # pylint: disable=protected-access


def test_idle_lru_evict_drops_entry_and_byte_count():
    """evict() pops one key and fixes the size accounting; a missing key
    is a no-op, and the surviving entry keeps its bytes counted."""
    lru = _IdleLRU(max_bytes=1024, idle_seconds=1200)
    lru.put("gone", b"x" * 300)
    lru.put("kept", b"y" * 200)
    assert lru._size == 500  # pylint: disable=protected-access

    lru.evict("gone")
    assert lru.get("gone") is None
    assert lru.get("kept") == b"y" * 200
    assert lru._size == 200  # pylint: disable=protected-access
    assert len(lru._items) == 1  # pylint: disable=protected-access

    lru.evict("missing")  # no-op, no raise
    assert lru._size == 200  # pylint: disable=protected-access
    assert len(lru._items) == 1  # pylint: disable=protected-access


def test_ttl_cache_cap_evicts_expired_then_oldest(monkeypatch):
    """Over cap, expired entries go first, then the oldest by timestamp."""
    clock = {"t": 1000.0}
    monkeypatch.setattr(cache_mod.time, "time", lambda: clock["t"])
    c = _TTLCache(ttl_seconds=60, max_entries=3)

    c.put("e", "E")                    # t=1000; will expire
    clock["t"] = 1035.0
    c.put("f", "F")
    clock["t"] = 1070.0
    c.put("g", "G")
    clock["t"] = 1090.0
    c.put("h", "H")

    assert c.get("e") is None
    assert c.get("f") == "F"           # fresh beats expired
    assert c.get("g") == "G"
    assert c.get("h") == "H"
    assert len(c._items) == 3  # pylint: disable=protected-access

    clock["t"] = 1091.0
    c.put("i", "I")
    assert c.get("f") is None          # the oldest entry went instead
    assert c.get("g") == "G"
    assert c.get("h") == "H"
    assert c.get("i") == "I"
    assert len(c._items) == 3  # pylint: disable=protected-access


def test_ttl_cache_evicts_key_lock_with_entry(monkeypatch):
    """A key's lock is reclaimed whenever its entry is dropped: on cap
    eviction and on clear(). An expiry drops nothing — the
    entry is served stale — so its lock stays with it."""
    clock = {"t": 1000.0}
    monkeypatch.setattr(cache_mod.time, "time", lambda: clock["t"])
    c = _TTLCache(ttl_seconds=60, max_entries=2)

    # expiry serves stale, drops nothing
    c.put("exp", 1)
    exp_lock = c.lock_for("exp")
    clock["t"] += 1000.0
    assert c.get("exp") is None                 # the raw accessor reads absent
    assert c.get_entry("exp") == (1, True)      # the serving path reads stale
    assert "exp" in c._key_locks  # pylint: disable=protected-access
    assert c.lock_for("exp") is exp_lock

    c.put("cap1", 1)
    c.lock_for("cap1")
    clock["t"] += 1.0
    c.put("cap2", 2)
    c.lock_for("cap2")
    clock["t"] += 1.0
    c.put("cap3", 3)
    c.lock_for("cap3")
    assert "cap1" not in c._key_locks  # pylint: disable=protected-access
    assert "cap2" in c._key_locks  # pylint: disable=protected-access
    assert "cap3" in c._key_locks  # pylint: disable=protected-access

    c.lock_for("solo")
    c.clear()
    assert len(c._key_locks) == 0  # pylint: disable=protected-access


def test_ttl_cache_keeps_held_lock_through_eviction(monkeypatch):
    """Reclaim is non-blocking: a lock someone still holds survives the
    sweep that drops its entry. Single-flighting then degrades to a
    duplicate compute, never to incorrect data (last put wins)."""
    clock = {"t": 1000.0}
    monkeypatch.setattr(cache_mod.time, "time", lambda: clock["t"])

    # expiry (drops nothing) while the lock is held
    c = _TTLCache(ttl_seconds=60)
    c.put("k", 1)
    held = c.lock_for("k")
    assert held.acquire(blocking=False)
    clock["t"] += 1000.0
    assert c.get("k") is None
    assert c.lock_for("k") is held    # kept — someone is on it
    held.release()

    c2 = _TTLCache(ttl_seconds=60)
    c2.put("k", 1)
    held2 = c2.lock_for("k")
    assert held2.acquire(blocking=False)
    c2.clear()
    assert c2.lock_for("k") is held2  # kept through the reclaim sweep
    held2.release()


def test_response_cache_keys_bounded_under_free_text_churn(monkeypatch):
    """model= is free text a guest can mint freely (POST /login/guest), so
    keys minted from it must not grow the response cache without bound."""
    monkeypatch.setattr(cache_mod, "response_cache", _TTLCache(ttl_seconds=3600, max_entries=8))

    @cache_response
    def endpoint(model: str = "", fresh: int = 0) -> dict:
        return {"model": model}

    for i in range(32):
        endpoint(model=f"guest-model-{i}")
    assert len(cache_mod.response_cache._items) <= 8  # pylint: disable=protected-access


def test_response_cache_is_capped():
    """The shipped response cache itself carries the cap."""
    assert cache_mod.response_cache.max_entries is not None


@pytest.mark.parametrize("keys", [
    [f"invalid-{i}" for i in range(300)], ["invalid"] * 2,
], ids=["distinct-query-values", "same-key-retry"])
def test_failing_requests_reclaim_locks(monkeypatch, keys):
    c = _TTLCache(ttl_seconds=3600, max_entries=256)
    monkeypatch.setattr(cache_mod, "response_cache", c)

    @cache_response
    def endpoint(rng: str) -> dict:
        if rng == "valid":
            return {"range": rng}
        raise HTTPException(status_code=400, detail="invalid range")

    for key in keys:
        with pytest.raises(HTTPException, match="invalid range"):
            endpoint(rng=key)
        assert len(c._key_locks) == 0  # pylint: disable=protected-access
        assert len(c._items) == 0  # pylint: disable=protected-access

    assert endpoint(rng="valid") == {"range": "valid"}
    assert len(c._items) == 1  # pylint: disable=protected-access


def test_inline_miss_across_an_invalidate_is_stored_stale(monkeypatch):
    """A compute that starts before the ingest's invalidate() and returns
    after it must not be stored fresh: the wrapper captures the
    generation before calling the endpoint and stamps the entry with it."""
    c = _TTLCache(ttl_seconds=3600)
    monkeypatch.setattr(cache_mod, "response_cache", c)

    @cache_response
    def endpoint() -> dict:
        c.invalidate()  # the ingest finishes mid-compute
        return {"v": "old"}

    assert endpoint() == {"v": "old"}
    key = endpoint.__qualname__ + ":[]"
    assert c.get_entry(key) == ({"v": "old"}, True) and c.outdated(key), (
        "an entry computed across the invalidation is born stale")


def test_background_refresh_across_an_invalidate_is_stored_stale(monkeypatch):
    """The same race on the stale-while-revalidate path: a refresh whose
    compute straddles an invalidate() is stored stale, and the served
    value stays the stale one."""
    class _InlinePool:
        def submit(self, fn, *args, **kwargs):
            fn(*args, **kwargs)

    c = _TTLCache(ttl_seconds=-1)  # every entry is past its TTL
    monkeypatch.setattr(cache_mod, "response_cache", c)
    monkeypatch.setattr(cache_mod, "_refresh_pool", _InlinePool())
    calls = []

    @cache_response
    def endpoint(rng: str = "30d", fresh: int = 0) -> dict:
        calls.append(1)
        if len(calls) == 2:
            c.invalidate()  # the ingest finishes mid-refresh
        return {"n": len(calls)}

    assert endpoint(rng="30d", fresh=0) == {"n": 1}
    assert endpoint(rng="30d", fresh=0) == {"n": 1}, (
        "the stale value is still served while the refresh runs")
    key = endpoint.__qualname__ + ":" + repr(
        sorted({"rng": "30d", "fresh": 0}.items()))
    assert c.get_entry(key) == ({"n": 2}, True) and c.outdated(key), (
        "a refresh that computed across the invalidation is born stale")


class _CountingPool:
    """Records submitted tasks instead of running them. The defect under
    test is about how many pool slots a warm spends and how many hops the
    recompute takes, both of which a pool that runs everything inline
    would hide."""

    def __init__(self):
        self.tasks = []
        self.submitted = 0

    def submit(self, fn, *args, **kwargs):
        self.submitted += 1
        self.tasks.append(lambda: fn(*args, **kwargs))

    def run_one(self):
        self.tasks.pop(0)()

    def run_all(self):
        while self.tasks:
            self.run_one()


def _key_for(fn, kwargs):
    return fn.__qualname__ + ":" + repr(sorted(kwargs.items()))


def test_warm_recomputes_a_stale_entry_in_one_hop(monkeypatch):
    """One pool task must do the recompute: a call through the decorated
    endpoint would defer it to a second. Checked after exactly one task, since
    a full drain hides the difference."""
    calls = []

    @cache_response
    def endpoint(rng: str = "all") -> dict:
        calls.append(rng)
        return {"n": len(calls)}

    pool = _CountingPool()
    monkeypatch.setattr(cache_mod, "_refresh_pool", pool)
    cache_mod.response_cache.clear()

    endpoint(rng="all")
    assert len(calls) == 1
    cache_mod.response_cache.invalidate()  # the ingest's invalidate()

    cache_mod.warm(endpoint, rng="all")
    warm_run_before = cache_mod.response_cache.outcomes()["warm_run"]

    pool.run_one()
    outcomes = cache_mod.response_cache.outcomes()
    assert outcomes["warm_run"] - warm_run_before == 1, (
        "the warm's own recompute counted no warm_run outcome")
    entry = cache_mod.response_cache.get_entry(_key_for(endpoint, {"rng": "all"}))
    assert entry is not None, "warm() dropped the entry"
    assert entry[1] is False, (
        "the warm's own task left the entry stale, so it still serves "
        f"pre-ingest data until a second, deferred task runs: {entry[0]!r}")
    assert len(calls) == 2, "warm() did not recompute the stale entry"
    assert not pool.tasks, (
        f"the warm queued {len(pool.tasks)} further task(s); it must do "
        "the work itself")

    pool.run_all()
    assert pool.submitted == 1, (
        f"warming one stale entry spent {pool.submitted} refresh-pool "
        "slots; it must spend one and do the recompute itself")


def test_warm_reclaims_the_lock_of_a_failing_endpoint(monkeypatch):
    """A failed compute stores no entry, so nothing that drops entries would
    reclaim its lock: each failing key would leak one at every ingest."""
    class _Boom(RuntimeError):
        pass

    @cache_response
    def endpoint(rng: str = "all") -> dict:
        raise _Boom("compute failed")

    pool = _CountingPool()
    monkeypatch.setattr(cache_mod, "_refresh_pool", pool)
    cache_mod.response_cache.clear()

    err_before = cache_mod.response_cache.outcomes()["warm_error"]
    for i in range(50):  # distinct keys, and NO clear() between them
        cache_mod.warm(endpoint, rng=f"r{i}")
    pool.run_all()  # the warms must actually RUN, or no lock is ever taken
    outcomes = cache_mod.response_cache.outcomes()
    assert outcomes["warm_error"] - err_before == 50, (
        f"a failing warm counted "
        f"{outcomes['warm_error'] - err_before} warm_error outcome(s)")

    cache = cache_mod.response_cache
    locks = cache._key_locks  # pylint: disable=protected-access
    claims = cache_mod._refreshing  # pylint: disable=protected-access
    assert not locks, (
        f"failing warms leaked {len(locks)} single-flight lock(s): "
        f"{sorted(locks)[:3]}")
    # A claim kept on the raise path would suppress every later refresh of its key.
    # Only this test's keys: `_refreshing` is process-global.
    mine = {_key_for(endpoint, {"rng": f"r{i}"}) for i in range(50)}
    assert not (claims & mine), (
        f"failing warms leaked {len(claims & mine)} refresh claim(s); every "
        "later refresh of those keys is now suppressed: "
        f"{sorted(claims & mine)[:3]}")


def test_warm_skips_a_key_that_is_already_fresh(monkeypatch):
    """`warm()` must not recompute a key another actor already refreshed."""
    calls = []

    @cache_response
    def endpoint(rng: str = "all") -> dict:
        calls.append(rng)
        return {"n": len(calls)}

    pool = _CountingPool()
    monkeypatch.setattr(cache_mod, "_refresh_pool", pool)
    cache_mod.response_cache.clear()

    endpoint(rng="all")
    cache_mod.warm(endpoint, rng="all")
    skip_before = cache_mod.response_cache.outcomes()["warm_skip_fresh"]
    pool.run_all()
    assert len(calls) == 1, "warm() recomputed an already-fresh entry"
    outcomes = cache_mod.response_cache.outcomes()
    assert outcomes["warm_skip_fresh"] - skip_before == 1, (
        "the skip counted no warm_skip_fresh outcome")


def test_warm_claims_the_key_while_it_computes(monkeypatch):
    """A request that finds an expired entry while it is warmed schedules a
    refresh; only the claim in `_refreshing` keeps the key from computing twice.
    The body sees what a concurrent `_schedule_refresh` would read."""
    pool = _CountingPool()
    monkeypatch.setattr(cache_mod, "_refresh_pool", pool)
    cache_mod.response_cache.clear()

    observed = []

    @cache_response
    def endpoint(rng: str = "all") -> dict:
        claimed = cache_mod._refreshing  # pylint: disable=protected-access
        observed.append(key in claimed)
        return {"n": len(observed)}

    key = _key_for(endpoint, {"rng": "all"})

    endpoint(rng="all")
    cache_mod.response_cache.invalidate()    # the ingest's invalidate()
    cache_mod.warm(endpoint, rng="all")
    pool.run_all()

    assert len(observed) == 2, (
        f"expected the seed and one warm compute, saw {len(observed)}")
    assert observed[1] is True, (
        "the warm's compute ran without claiming the key in `_refreshing`, "
        "so a request hitting the stale entry meanwhile schedules a second "
        "compute of the same key")
