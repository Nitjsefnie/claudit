"""R2 S3 client with a file:// local-mirror mode.

Keys are <bucket>/<object-key> everywhere outside; key_layout takes the object key alone.
"""
from __future__ import annotations

import hashlib
import lzma
import os
import re
import threading
import time
from datetime import datetime, timezone
from typing import Callable, Iterable, Iterator, NamedTuple
from urllib.parse import urlparse

from backend.env_config import getenv
from backend import blob_cache, r2_client, r2_list, r2_list_timing, timing

# S3's grammar, which R2 follows.
_BUCKET_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")
_BUCKET_ENV = "CLAUDIT_R2_BUCKET"
_BUCKET_SEP = "+"
_DEFAULT_BUCKET = "claude"


class R2Object(NamedTuple):
    key: str
    etag: str
    size: int
    last_modified: datetime


def buckets() -> list[str]:
    """CLAUDIT_R2_BUCKET's names, joined there by '+'. Called before serving, so an invalid one aborts the start."""
    raw = getenv(_BUCKET_ENV) or _DEFAULT_BUCKET
    names: list[str] = []
    for piece in raw.split(_BUCKET_SEP):
        name = piece.strip()
        if not _BUCKET_NAME_RE.match(name):
            raise ValueError(
                f"CLAUDIT_R2_BUCKET entry {name!r} is not a valid S3 bucket "
                + "name (3-63 chars of a-z, 0-9 and '-')"
            )
        if name not in names:
            names.append(name)
    return names


def split_key(key: str) -> tuple[str, str]:
    """key_layout's classify() and project_marker() take the second part."""
    bucket, sep, object_key = key.partition("/")
    if not sep or not object_key:
        raise ValueError(f"file key has no bucket segment: {key!r}")
    return bucket, object_key


def public_key(key: str | None) -> str | None:
    """A stored key without its bucket, for response bodies: no client learns which buckets a deploy reads (SV-FILES-RECORDS).
    
    Any other value, None included, comes back as it is.
    """
    if not key:
        return key
    bucket, sep, object_key = key.partition("/")
    if sep and bucket in buckets():
        return object_key
    return key


def redact(text: str | None) -> str | None:
    """Scrub the mirror root and the bucket names from free text bound for a response.
    
    Best effort, a second line behind keeping such text out of responses.
    """
    if not text:
        return text
    out = text
    file_mode, root = _is_file_mode()
    if file_mode and root:
        # the root ends with a slash; the second covers a mention without it
        out = out.replace(root, "<mirror>/")
        out = out.replace(root.rstrip("/"), "<mirror>")
    for bucket in buckets():
        out = out.replace(f"/{bucket}/", "/<bucket>/")
        out = out.replace(f" {bucket}/", " <bucket>/")
        out = out.replace(f"'{bucket}'", "'<bucket>'")
        if out.startswith(f"{bucket}/"):
            out = out.replace(f"{bucket}/", "<bucket>/", 1)
    return out


def _configured(key: str) -> tuple[str, str]:
    """Every read goes through here: a bucket not configured is not ours to serve."""
    bucket, object_key = split_key(key)
    if bucket not in buckets():
        raise ValueError(
            f"bucket {bucket!r} is not configured in CLAUDIT_R2_BUCKET"
        )
    return bucket, object_key


def _is_file_mode() -> tuple[bool, str]:
    endpoint = getenv("CLAUDIT_R2_ENDPOINT", "")
    if endpoint.startswith("file://"):
        parsed = urlparse(endpoint)
        path = parsed.path
        # file:///C:/mirror/ parses to /C:/mirror/, which ntpath reads as a path without a drive.
        if len(path) >= 3 and path[0] == "/" and path[2] == ":" \
                and path[1].isalpha():
            path = path[1:]
        return True, path
    return False, ""


def _safe_join(root: str, key: str) -> str:
    """Path traversal: '?path=../../../etc/passwd' of a sidecar request must not leave the mirror."""
    base = os.path.realpath(root)
    full = os.path.realpath(os.path.join(base, key))
    if not (full == base or full.startswith(base + os.sep)):
        raise PermissionError(f"key escapes bucket root: {key!r}")
    return full


def _scan_root(root: str, bucket: str, multi: bool) -> str | None:
    """File mode's root of a bucket: `<root>/<bucket>`, or the root for a mirror of one bucket without that directory.
    
    None with several buckets and no directory: a shared root cannot tell their
    objects apart. A listing must refuse that, since the orphan sweep deletes what a
    listing does not show. A request can name the bucket, so the path is built from
    the configured name and joined through _safe_join.
    """
    names = buckets()
    if bucket not in names:
        raise ValueError(
            f"bucket {bucket!r} is not configured in CLAUDIT_R2_BUCKET"
        )
    # from here on the configured string, not the caller's
    bucket = names[names.index(bucket)]
    candidate = _safe_join(root, bucket)
    if os.path.isdir(candidate):
        return candidate
    return None if multi else root


def _rethrow_walk_error(err: OSError) -> None:
    """os.walk swallows an error by default: a partial listing would make the orphan sweep delete live history."""
    raise err


def _list_keys_file(root: str, bucket: str, prefix: str,
                    multi: bool) -> Iterator[R2Object]:
    scan_root = _scan_root(root, bucket, multi)
    if scan_root is None:
        # never an empty listing: the orphan sweep would delete the bucket's history
        raise FileNotFoundError(
            f"no mirror directory for configured bucket {bucket!r}; "
            "listing refused rather than report a possibly-partial walk"
        )
    if not os.path.isdir(scan_root):
        # a mirror that is missing or not mounted yet: as above
        raise FileNotFoundError(
            f"bucket root {scan_root!r} is not a directory; listing "
            "refused rather than report a possibly-partial walk"
        )
    prefix_path = _safe_join(scan_root, prefix) if prefix else scan_root
    if not os.path.isdir(prefix_path):
        return

    for dp, _dirs, fns in os.walk(prefix_path, followlinks=True,
                                  onerror=_rethrow_walk_error):
        for fn in fns:
            full = os.path.join(dp, fn)
            rel = os.path.relpath(full, scan_root).replace(os.sep, "/")
            try:
                st = os.stat(full)
            except FileNotFoundError:
                # vanished since it was listed: the sweep may see it gone
                continue
            except OSError as err:
                # still there but not readable (no x on the directory, a denied target): the sweep must not lose it
                raise OSError(
                    f"cannot stat {full!r} while listing bucket "
                    f"{bucket!r}"
                ) from err
            etag = hashlib.sha1(
                f"{int(st.st_mtime_ns)}:{st.st_size}".encode()
            ).hexdigest()
            yield R2Object(
                key=f"{bucket}/{rel}",
                etag=etag,
                size=st.st_size,
                last_modified=datetime.fromtimestamp(
                    st.st_mtime, tz=timezone.utc
                ),
            )


def _list_keys_s3(bucket: str, prefix: str) -> Iterator[R2Object]:
    s3 = _boto_client()
    paginator = s3.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        for o in page.get("Contents", []):
            yield R2Object(
                key=f"{bucket}/{o['Key']}",
                etag=str(o["ETag"]).strip('"'),
                size=int(o["Size"]),
                last_modified=o["LastModified"],
            )


def list_keys(prefix: str = "", split_points: Callable[[], Iterable[str]] = tuple
              ) -> Iterator[R2Object]:
    """`prefix` starts with the bucket it lists. File mode and a prefix never call `split_points`."""
    file_mode, root = _is_file_mode()
    names = buckets()
    if not file_mode and not prefix:
        timer = r2_list_timing.ListTiming(names) if r2_list_timing.LIST_TIMING_ON else None
        splits: dict[str, list[str]] = {}
        for key in split_points():
            bucket, object_key = split_key(key)
            splits.setdefault(bucket, []).append(object_key)
        if timer is not None:
            timer.splits_read()
        yield from (R2Object(*row) for row in r2_list.list_keys(names, _boto_client, splits, timer))
        return
    multi = len(names) > 1
    for bucket in names:
        oprefix = ""
        if prefix:
            if not prefix.startswith(bucket + "/"):
                continue
            oprefix = prefix[len(bucket) + 1:]
        if file_mode:
            yield from _list_keys_file(root, bucket, oprefix, multi)
        else:
            yield from _list_keys_s3(bucket, oprefix)


def get_object(key: str, etag: str | None = None,
               size: int | None = None) -> bytes:
    """One object's bytes, inflated.
    
    With `etag` the disk blob cache answers first and stores a miss, as the object's
    raw bytes; `size` checks an entry's length. Without it the cache is not asked.
    """
    file_mode, root = _is_file_mode()
    bucket, object_key = _configured(key)
    if etag is not None:
        cached = blob_cache.lookup(key, etag, size)
        if cached is not None:
            return maybe_inflate(key, cached)
    if file_mode:
        scan_root = _scan_root(root, bucket, len(buckets()) > 1)
        if scan_root is None:
            raise FileNotFoundError(
                f"no mirror directory for bucket {bucket!r}"
            )
        full = _safe_join(scan_root, object_key)
        with open(full, "rb") as f:
            data = f.read()
    else:
        s3 = _boto_client()
        data = s3.get_object(Bucket=bucket, Key=object_key)["Body"].read()
    if etag is not None:
        blob_cache.store(key, etag, data)
    return maybe_inflate(key, data)


def maybe_inflate(key: str, data: bytes) -> bytes:
    """On the GET path and on a cache hit alike, so both stamp the decompress time."""
    if not key.endswith(".xz"):
        return data
    started = time.perf_counter() if timing.TIMING_ON else None
    data = lzma.decompress(data)
    if started is not None:
        _tls.decompress_s = (getattr(_tls, "decompress_s", 0.0)
                             + time.perf_counter() - started)
    return data


def pop_decompress_seconds() -> float:
    """This thread's decompress seconds since the last call, stamped only with the timing flag on."""
    value = getattr(_tls, "decompress_s", 0.0)
    _tls.decompress_s = 0.0
    return value


def get_stream(key: str):
    """The caller closes it; an .xz key's stream inflates on read."""
    file_mode, root = _is_file_mode()
    bucket, object_key = _configured(key)
    if file_mode:
        scan_root = _scan_root(root, bucket, len(buckets()) > 1)
        if scan_root is None:
            raise FileNotFoundError(
                f"no mirror directory for bucket {bucket!r}"
            )
        full = _safe_join(scan_root, object_key)
        if key.endswith(".xz"):
            return lzma.LZMAFile(full)
        return open(full, "rb")
    s3 = _boto_client()
    raw = s3.get_object(Bucket=bucket, Key=object_key)["Body"]
    if key.endswith(".xz"):
        return lzma.LZMAFile(raw)
    return raw


_tls = threading.local()


def _boto_client():
    """One S3 client per thread, for its connections and TLS sessions.
    
    A fork inherits the client and its open SSL streams, and both processes on one
    stream corrupt it: a client of another pid is dropped, not closed, since a close
    could write to the stream. r2_client.build serialises the making, which is not
    documented thread-safe.
    """
    client = getattr(_tls, "client", None)
    if client is not None and getattr(_tls, "pid", None) == os.getpid():
        return client

    client = r2_client.build()
    _tls.client = client
    _tls.pid = os.getpid()
    return client
