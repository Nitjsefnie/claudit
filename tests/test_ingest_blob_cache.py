"""The disk blob cache through the ingest's fetch path.

The cache unit's own tests live in test_blob_cache.py; these pin the
wiring: the listing identity reaching the fetch callable, a hit
answering without the GET, and the run's end-of-walk prune.
"""
from __future__ import annotations

import types
from unittest import mock

import pytest

# The fixtures register on import; pylint only sees names nobody calls.
from test_ingest import (  # pylint: disable=unused-import
    _fresh_db_fixture, _mini_r2_env_fixture,
)

from backend import blob_cache, ingest, ingest_fetch


def test_fetch_and_parse_forwards_the_listing_identity_only_when_cached(
        monkeypatch, tmp_path):
    """The etag/size pair reaches the fetch callable only with the blob
    cache on; off, the original fetch(key) shape is spoken."""
    calls: list[tuple] = []

    def fetch(key, *rest):
        calls.append((key, rest))
        return b"payload"

    def parse_file(key, data):
        return {"agent_type_in_band": True, "data": data}

    ingest_fetch.fetch_and_parse("k", None, fetch, parse_file,
                                 etag="e1", size=8)
    assert calls == [("k", ())]

    monkeypatch.setenv("CLAUDIT_R2_BLOB_CACHE", str(tmp_path / "cache"))
    ingest_fetch.fetch_and_parse("k", None, fetch, parse_file,
                                 etag="e1", size=8)
    assert calls[-1] == ("k", ("e1", 8))


def test_fetch_and_parse_answers_a_cache_hit_without_a_fetch(
        monkeypatch, tmp_path):
    """The money path: a cached (key, etag) parses identically with the
    object's file gone from the mirror."""
    mirror = tmp_path / "claude" / "p" / "s"
    mirror.mkdir(parents=True)
    body = b"x\n"
    (mirror / "w.jsonl").write_bytes(body)
    monkeypatch.setenv("CLAUDIT_R2_ENDPOINT", f"{(tmp_path).as_uri()}/")
    monkeypatch.setenv("CLAUDIT_R2_BUCKET", "claude")
    monkeypatch.setenv("CLAUDIT_R2_BLOB_CACHE", str(tmp_path / "cache"))
    key = "claude/p/s/w.jsonl"

    def parse_file(key, data):
        return {"agent_type_in_band": True, "data": data}

    first = ingest_fetch.fetch_and_parse(
        key, None, ingest_fetch.fetch_with_retry, parse_file,
        etag="e1", size=len(body))
    (mirror / "w.jsonl").unlink()
    second = ingest_fetch.fetch_and_parse(
        key, None, ingest_fetch.fetch_with_retry, parse_file,
        etag="e1", size=len(body))
    assert second == first


@pytest.mark.parametrize("timed", [False, True], ids=["bare", "timed"])
def test_parse_wire_passes_the_listing_identity(timed):
    """Both child paths forward the listing identity and return their shape."""
    recorded: list[tuple] = []

    def parse_call(key, sidecar_key, etag=None, size=None):
        recorded.append((key, sidecar_key, etag, size))
        return {}

    item = (types.SimpleNamespace(key="claude/p/s/k.jsonl",
                                  sidecar_key=None, etag="e9", size=7),
            None, None)
    result = ingest_fetch.parse_wire(item, parse_call, timed)
    assert recorded == [("claude/p/s/k.jsonl", None, "e9", 7)]
    assert result == (({}, {}) if timed else {})


@pytest.mark.parametrize("raised,failure", [
    (None, False), (ingest.IngestAborted("stop"), True),
    (RuntimeError("boom"), True),
], ids=["ok", "aborted", "fatal"])
def test_ingest_run_populates_and_prunes_the_blob_cache(
        fresh_db, mini_r2_env, monkeypatch, tmp_path, raised, failure):
    """Fetches store entries and every run ends with one prune, an
    aborted or failed walk included, and each fetched file reaches the
    in-run bound with its listed size."""
    cache_dir = tmp_path / "cache"
    monkeypatch.setenv("CLAUDIT_R2_BLOB_CACHE", str(cache_dir))
    pruned: list[int] = []
    fetched: list[int] = []
    monkeypatch.setattr(blob_cache, "prune",
                        lambda *a, **k: pruned.append(1) or 0)
    monkeypatch.setattr(blob_cache, "note_fetched", fetched.append)
    if raised is not None:
        monkeypatch.setattr(ingest, "_delete_orphans",
                            mock.Mock(side_effect=raised))
    result = ingest.run_ingest(trigger="manual")
    assert bool(result["error"]) is failure
    assert pruned == [1]
    assert fetched and all(n > 0 for n in fetched)
    assert any(cache_dir.rglob("*")), "the run's fetches stored nothing"
