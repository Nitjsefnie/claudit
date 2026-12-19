"""The disk blob cache: (key, etag)-keyed, best-effort on
every failure, size-capped LRU prune.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
from pathlib import Path

import pytest

from backend import blob_cache


@pytest.fixture(name="cache_root")
def _cache_root(monkeypatch, tmp_path):
    root = tmp_path / "blob-cache"
    monkeypatch.setenv("CLAUDIT_R2_BLOB_CACHE", str(root))
    return root


@pytest.mark.parametrize("root", [None, "   "], ids=["unset", "blank"])
def test_disabled_without_a_root(monkeypatch, root):
    if root is None:
        monkeypatch.delenv("CLAUDIT_R2_BLOB_CACHE", raising=False)
    else:
        monkeypatch.setenv("CLAUDIT_R2_BLOB_CACHE", root)
    assert not blob_cache.enabled()
    assert blob_cache.lookup("claude/k", "e", 1) is None
    assert blob_cache.store("claude/k", "e", b"x") is False
    assert blob_cache.prune() == 0
    assert blob_cache.evict("claude/k", "e") is None
    assert blob_cache.note_fetched(1) is None


@pytest.mark.parametrize("key,etag,data,size", [
    ("claude/p/s/w.jsonl.xz", "etag-a", b"payload-bytes", 13),
    ("claude/k", "e", b"abc", None),
], ids=["matching-size", "unspecified-size"])
def test_store_then_lookup_roundtrip(cache_root, key, etag, data, size):
    assert blob_cache.store(key, etag, data)
    assert blob_cache.lookup(key, etag, size) == data


def test_entry_lives_under_a_hex_fanout_dir(cache_root):
    blob_cache.store("claude/k", "e", b"x")
    files = list(cache_root.glob("*/*"))
    assert len(files) == 1
    assert re.fullmatch(r"[0-9a-f]{2}", files[0].parent.name)
    assert re.fullmatch(r"[0-9a-f]{64}", files[0].name)


def test_etag_and_key_isolate_entries(cache_root):
    blob_cache.store("claude/k", "e1", b"one")
    blob_cache.store("claude/k", "e2", b"two")
    blob_cache.store("claude/other", "e1", b"other")
    assert blob_cache.lookup("claude/k", "e1", 3) == b"one"
    assert blob_cache.lookup("claude/k", "e2", 3) == b"two"
    assert blob_cache.lookup("claude/other", "e1", 5) == b"other"
    blob_cache.store("claude/k", "e1", b"a-longer-body")
    assert blob_cache.lookup("claude/k", "e1", None) == b"a-longer-body"


def test_evict_takes_one_version_and_a_missing_entry_is_fine(cache_root, caplog):
    blob_cache.store("claude/k", "e1", b"one")
    blob_cache.store("claude/k", "e2", b"two")
    for _ in range(2):
        blob_cache.evict("claude/k", "e1")
        assert blob_cache.lookup("claude/k", "e1", None) is None
    assert blob_cache.lookup("claude/k", "e2", None) == b"two"
    assert not caplog.records


def test_evict_that_fails_is_logged_without_control_characters(cache_root, caplog):
    entry_of(cache_root, "claude/k\r\n", "e").mkdir(parents=True)
    blob_cache.evict("claude/k\r\n", "e")
    record, = caplog.records
    assert record.levelno == logging.WARNING and "claude/k " in record.getMessage()
    assert not [ch for ch in record.getMessage() if _is_control(ch)]


@pytest.mark.parametrize("stored,size", [(b"", 1), (b"abc", 99)],
                         ids=["nothing-stored", "size-mismatch"])
def test_lookup_misses(cache_root, stored, size):
    if stored:
        blob_cache.store("claude/k", "e", stored)
    assert blob_cache.lookup("claude/k", "e", size) is None


@pytest.mark.parametrize("read_old", [False, True],
                         ids=["oldest-first", "a-hit-refreshes"])
def test_prune_drops_the_least_recently_used(cache_root, read_old):
    blob_cache.store("claude/old", "e", b"o" * 5)
    os.utime(entry_of(cache_root, "claude/old", "e"), (1000, 1000))
    blob_cache.store("claude/new", "e", b"n" * 5)
    os.utime(entry_of(cache_root, "claude/new", "e"), (2000, 2000))
    if read_old:
        assert blob_cache.lookup("claude/old", "e", 5) is not None
    blob_cache.prune(cap_bytes=5)
    assert entry_of(cache_root, "claude/old", "e").exists() is read_old
    assert entry_of(cache_root, "claude/new", "e").exists() is not read_old


def test_note_fetched_prunes_once_the_step_is_crossed(cache_root, monkeypatch):
    monkeypatch.setenv("CLAUDIT_R2_BLOB_CACHE_MAX_BYTES", "640")
    monkeypatch.setattr(blob_cache, "_fetched", 0)
    for n in range(7):
        blob_cache.store(f"claude/{n}", "e", b"x" * 100)
        os.utime(entry_of(cache_root, f"claude/{n}", "e"), (1000 + n, 1000 + n))
    blob_cache.note_fetched(9)
    assert len(list(cache_root.glob("*/*"))) == 7
    blob_cache.note_fetched(1)
    assert len(list(cache_root.glob("*/*"))) == 6
    assert not entry_of(cache_root, "claude/0", "e").exists()
    blob_cache.store("claude/7", "e", b"x" * 100)
    blob_cache.note_fetched(9)
    assert len(list(cache_root.glob("*/*"))) == 7


def test_note_fetched_skips_a_prune_while_another_runs(cache_root, monkeypatch):
    monkeypatch.setenv("CLAUDIT_R2_BLOB_CACHE_MAX_BYTES", "0")
    calls = []
    monkeypatch.setattr(blob_cache, "prune", lambda: calls.append(1) or (len(calls) == 1 and blob_cache.note_fetched(1)))
    blob_cache.note_fetched(1)
    assert calls == [1]


def entry_of(root: Path, key: str, etag: str) -> Path:
    digest = hashlib.sha256(f"{key}\0{etag}".encode()).hexdigest()
    return root / digest[:2] / digest


def test_prune_sweeps_abandoned_temps_too(cache_root):
    """A crashed writer's temp is old, so the LRU drops it first."""
    tmp = entry_of(cache_root, "claude/k", "e").parent / ".tmp-xyz"
    tmp.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_bytes(b"t" * 4)
    os.utime(tmp, (1000, 1000))
    assert blob_cache.prune(cap_bytes=0) == 4
    assert not tmp.exists()


@pytest.mark.parametrize("cap,evicted", [
    ("5", True), ("garbage", False), ("-1", False),
], ids=["valid-cap", "garbage-default", "negative-default"])
def test_prune_cap_from_env(cache_root, monkeypatch, cap, evicted):
    blob_cache.store("claude/a", "e", b"x" * 10)
    monkeypatch.setenv("CLAUDIT_R2_BLOB_CACHE_MAX_BYTES", cap)
    blob_cache.prune()
    assert (blob_cache.lookup("claude/a", "e", 10) is None) is evicted


def _is_control(ch: str) -> bool:
    """A character _log_safe must drop: C0, DEL, C1."""
    code = ord(ch)
    return code < 0x20 or 0x7F <= code <= 0x9F


def _assert_store_failure_log_is_clean(caplog, key):
    with caplog.at_level(logging.DEBUG, logger="claudit.blob_cache"):
        assert blob_cache.store(key, "e", b"x") is False
    record, = [r for r in caplog.records if r.name == "claudit.blob_cache"]
    message = record.getMessage()
    assert "\n" not in message and "\r" not in message, message
    assert not [ch for ch in message if _is_control(ch)], message


def test_store_failure_log_carries_no_control_characters(monkeypatch, tmp_path, caplog):
    """A key can come from a user query param: no control character may
    reach the log record."""
    blocker = tmp_path / "blocker"
    blocker.write_text("a file, not a directory")
    monkeypatch.setenv("CLAUDIT_R2_BLOB_CACHE", str(blocker / "cache"))
    key = ("claude/p/s/w.jsonl.xz\r\ninjected\x07\x1bline\x00end"
           "\x7f\x85nel")
    _assert_store_failure_log_is_clean(caplog, key)
    assert blob_cache.lookup("claude/k", "e", 1) is None


def test_store_failure_log_scrubs_the_exception_text(cache_root, monkeypatch, caplog):
    """The exception text is tainted like the key: force a failure whose
    message carries control characters, with a clean key."""
    raised = []

    def boom(*_args, **_kwargs):
        exc = ValueError("write failed: path\r\ninjected\x07\x7f\x85end")
        raised.append(exc)
        raise exc

    monkeypatch.setattr(blob_cache.os, "replace", boom)
    _assert_store_failure_log_is_clean(caplog, "claude/k")
    assert any(_is_control(ch) for ch in str(raised[0])), str(raised[0])
