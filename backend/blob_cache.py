"""Best-effort disk blob cache for unchanged R2 objects.

A parser change does not change objects: reuse their bytes across
reparses to avoid repeated GETs. CLAUDIT_R2_BLOB_CACHE selects the
directory. Bucket-qualified keys and listing etags define identity
(SV-FILES-RECORDS). Store raw compressed bytes so cache hits still pay
and stamp inflate work exactly as GETs do.

Read failures are misses, failed stores are dropped, and nothing here
raises. An unusable cache must cost only one hash per fetch."""
from __future__ import annotations


import hashlib
import logging
import os
import tempfile
import threading

from backend.env_config import getenv, require_env

log = logging.getLogger("claudit.blob_cache")

#: The cache directory; unset or blank disables the cache entirely.
_ENV = "CLAUDIT_R2_BLOB_CACHE"
#: Size cap prune() enforces; invalid values fall back to the default.
_CAP_ENV = "CLAUDIT_R2_BLOB_CACHE_MAX_BYTES"
#: The cap holds a compressed bucket across reparses, avoiding prune
#: churn when the whole corpus fits.
DEFAULT_CAP_BYTES = 4 * 1024 ** 3

_fetched_lock = threading.Lock()
#: Bytes fetched since the last in-run prune.
_fetched = 0
_pruning = False


def enabled() -> bool:
    return bool(getenv(_ENV, "").strip())


def _root() -> str:
    return require_env(_ENV).strip()


def _log_safe(value: object) -> str:
    """`value` with control characters (C0, DEL, C1) dropped, so a key
    from a query param cannot forge log lines."""
    return "".join(
        "" if ord(ch) < 0x20 or ord(ch) == 0x7F or 0x80 <= ord(ch) <= 0x9F
        else ch
        for ch in str(value))


def _entry_path(key: str, etag: str) -> str:
    """The entry file for (key, etag): a 2-hex fan-out under the root.
    The digest, never the object key, is the path component.
    """
    digest = hashlib.sha256(f"{key}\0{etag}".encode()).hexdigest()
    return os.path.join(_root(), digest[:2], digest)


def lookup(key: str, etag: str, size: int | None) -> bytes | None:
    """The cached raw bytes for (key, etag), or None; a hit counts as a
    use for prune(). `size`, when given, is the listing's byte length: an
    entry whose length disagrees reads as a miss.
    """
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
    """Write one entry atomically (temp in the entry's fan-out dir,
    then replace), best-effort: False on any failure, never a raise.
    """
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
    """Count a fetched object's bytes (the stores happen in parse
    children) and prune per step of them, bounding the cache during a run.
    """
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
    """Remove one entry. A failure is logged: the bytes stay."""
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
    """Drop the oldest entries (mtime) until the cache fits the cap.

    `cap_bytes` defaults to CLAUDIT_R2_BLOB_CACHE_MAX_BYTES, then to
    DEFAULT_CAP_BYTES. In-flight temps count as entries: a crashed
    writer's temp is the oldest thing in the cache, so it leaves
    first, and a live writer whose temp is taken has its store fail.
    Returns the bytes removed; 0 when disabled or on any failure.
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
    # A negative or garbage cap falls back to the default, not thrashing.
    return value if value >= 0 else DEFAULT_CAP_BYTES
