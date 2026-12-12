"""Orphan-sweep cache eviction tests: deleted transcripts leave the cache."""
import shutil
import tempfile
from pathlib import Path

import pytest

from backend import blob_cache, cache, db, ingest
from tests import mini_mirror, scratch_db

_REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(name="fresh_db")
def _fresh_db_fixture(monkeypatch):
    yield from scratch_db.scratch_viz_database(monkeypatch, "ingest")


@pytest.fixture(name="mini_r2_env")
def _mini_r2_env_fixture(monkeypatch):
    src = _REPO_ROOT / "fixtures/r2_mini"
    tmp = tempfile.mkdtemp(prefix="sv-ingest-")
    shutil.copytree(src, Path(tmp) / "r2")
    monkeypatch.setenv("CLAUDIT_R2_ENDPOINT", f"file://{tmp}/r2/")
    yield Path(tmp) / "r2" / "claude"
    shutil.rmtree(tmp)


def test_orphan_sweep_evicts_deleted_files_from_both_caches(
        fresh_db, mini_r2_env, monkeypatch, tmp_path):
    """A deleted transcript leaves memory and disk, one with a sidecar too;
    a survivor's entries are untouched."""
    monkeypatch.setenv("CLAUDIT_R2_BLOB_CACHE", str(tmp_path))
    ingest.run_ingest(trigger="manual")
    with db.viz_conn() as c:
        etags = dict(c.execute("SELECT file_key, r2_etag FROM files").fetchall())
    doomed = {"claude/projA/sess-B/sess-B.jsonl", "claude/projB/sess-C/agent-aaaa.jsonl"}
    assert ["+" in etags[key] for key in sorted(doomed)] == [False, True]
    for key, etag in etags.items():
        cache.transcript_cache.put(cache.transcript_key(key, etag), b"body")
        assert blob_cache.lookup(key, etag, None)

    for key in doomed:
        (mini_r2_env.parent / key).unlink()
    (mini_r2_env / "projB" / "sess-C" / "agent-aaaa.meta.json").unlink()
    result = ingest.run_ingest(trigger="manual")
    assert result["deleted"] == 2

    for key, etag in etags.items():
        cached = (cache.transcript_cache.get(cache.transcript_key(key, etag)),
                  blob_cache.lookup(key, etag, None))
        assert [body is None for body in cached] == [key in doomed] * 2, key


def test_full_scope_orphan_sweep_evicts_cached_transcripts(
        fresh_db, mini_r2_env):
    """An empty seen_keys listing deletes every file and evicts all its cached bytes."""
    ingest.run_ingest(trigger="manual")
    with db.viz_conn() as c:
        keys = [
            cache.transcript_key(fk, etag)
            for fk, etag in c.execute(
                "SELECT file_key, r2_etag FROM files").fetchall()
        ]
    # The mirror's transcript count, read from its tree: it carries the
    # lane layout's wires too, and what is asserted is that
    # the sweep takes exactly the rows the listing held.
    transcripts = mini_mirror.counts()["transcripts"]
    assert len(keys) == transcripts
    assert len(set(keys)) == transcripts
    for key in keys:
        cache.transcript_cache.put(key, b'{"body": true}\n')

    for p in mini_r2_env.rglob("*.jsonl"):
        p.unlink()
    result = ingest.run_ingest(trigger="manual")
    assert result["deleted"] == transcripts

    for key in keys:
        assert cache.transcript_cache.get(key) is None
