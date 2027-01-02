"""Disk cache of R2 objects, so that a reparse fetches nothing that did not change.

CLAUDIT_R2_BLOB_CACHE names the directory. Key and etag identify an entry
(SV-FILES-RECORDS). The bytes are stored compressed: a hit pays the same inflate as a
GET. Nothing here raises: a cache that fails costs one hash a fetch.
"""
from __future__ import annotations


import hashlib
import logging
import os
import tempfile
import threading

from backend.env_config import getenv, require_env

log = logging.getLogger("claudit.blob_cache")

_ENV = "CLAUDIT_R2_BLOB_CACHE"
_CAP_ENV = "CLAUDIT_R2_BLOB_CACHE_MAX_BYTES"
# Enough for a whole compressed bucket: below it a full reparse evicts what it needs next.
DEFAULT_CAP_BYTES = 4 * 1024 ** 3

_fetched_lock = threading.Lock()
# bytes since the last prune of this run
_fetched = 0
_pruning = False


def enabled() -> bool:
    return bool(getenv(_ENV, "").strip())


def _root() -> str:
    return require_env(_ENV).strip()


def _log_safe(value: object) -> str:
    """Without control characters: a key from a query param could forge log lines."""
    return "".join(
        "" if ord(ch) < 0x20 or ord(ch) == 0x7F or 0x80 <= ord(ch) <= 0x9F
        else ch
        for ch in str(value))


def _entry_path(key: str, etag: str) -> str:
    """A digest, never the object key, names the file."""
    digest = hashlib.sha256(f"{key}\0{etag}".encode()).hexdigest()
    return os.path.join(_root(), digest[:2], digest)


def lookup(key: str, etag: str, size: int | None) -> bytes | None:
    """An entry whose length is not `size`, the listing's, is a miss. A hit counts as a use for prune()."""
    if not enabled():
        return None
    try:
        path = _entry_path(key, etag)
        with open(path, "rb") as f:
            data = f.read()
    except (OSError, ValueError):
        return None
    if size is not None and len(data) != size:
        return None
    try:
        os.utime(path)
    except OSError:
        pass
    return data


def store(key: str, etag: str, data: bytes) -> bool:
    """False on any failure."""
    if not enabled():
        return False
    try:
        path = _entry_path(key, etag)
        fanout = os.path.dirname(path)
        os.makedirs(fanout, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=fanout, prefix=".tmp-")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except (OSError, ValueError) as exc:
        log.debug("blob cache: store of %s failed: %s",
                  _log_safe(key), _log_safe(exc))
        return False
    return True


def note_fetched(nbytes: int) -> None:
    """Prunes as they add up, which bounds the cache within a run. The parse children store."""
    global _fetched, _pruning
    if not enabled():
        return
    # shortcut: overshoots by a step plus the in-flight chunk, and a corpus
    # over the cap thrashes on a full reparse; raise the cap.
    step = _cap() // 64
    with _fetched_lock:
        _fetched += nbytes
        # Overlapping walks over-evict.
        if _fetched < step or _pruning:
            return
        _fetched = 0
        _pruning = True
    try:
        prune()
    finally:
        _pruning = False


def evict(key: str, etag: str) -> None:
    """A failure is logged: the bytes stay."""
    if not enabled():
        return
    try:
        os.unlink(_entry_path(key, etag))
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as exc:
        log.warning("blob cache: evict of %s failed: %s",
                    _log_safe(key), _log_safe(exc))


def prune(cap_bytes: int | None = None) -> int:
    """Drop the least recently used entries until the cache fits; return the bytes removed.

    A temporary file counts too: a crashed writer's is the oldest and goes first, and a
    live writer that loses its own has its store fail.
    """
    if not enabled():
        return 0
    if cap_bytes is None:
        cap_bytes = _cap()
    try:
        entries: list[tuple[float, int, str]] = []
        total = 0
        for dirpath, _dirs, files in os.walk(_root()):
            for name in files:
                path = os.path.join(dirpath, name)
                try:
                    st = os.stat(path)
                except FileNotFoundError:
                    continue
                entries.append((st.st_mtime, st.st_size, path))
                total += st.st_size
        removed = 0
        if total > cap_bytes:
            entries.sort()
            for _mtime, size, path in entries:
                if total <= cap_bytes:
                    break
                try:
                    os.unlink(path)
                except FileNotFoundError:
                    continue
                removed += size
                total -= size
        return removed
    except (OSError, ValueError):
        return 0


def _cap() -> int:
    try:
        value = int(getenv(_CAP_ENV, ""))
    except ValueError:
        return DEFAULT_CAP_BYTES
    return value if value >= 0 else DEFAULT_CAP_BYTES
