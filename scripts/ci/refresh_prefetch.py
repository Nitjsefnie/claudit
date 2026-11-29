"""Refresh reads on a pool; each outcome returns or raises as its sequential read would."""
from __future__ import annotations

import hashlib
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Iterable, TypeVar

FETCH_WORKERS = 4
Key = TypeVar("Key")


def rotated(keys: list[Key], stamp: str) -> list[Key]:
    offset = int(hashlib.sha256(stamp[:13].encode()).hexdigest(), 16) % max(len(keys), 1)
    return keys[offset:] + keys[:offset]


def prefetch(read: Callable[[Key], object],
             keys: Iterable[Key]) -> dict[Key, Callable[[], object]]:
    with ThreadPoolExecutor(FETCH_WORKERS) as pool:
        futures = {key: pool.submit(read, key) for key in keys}
    return {key: future.result for key, future in futures.items()}
