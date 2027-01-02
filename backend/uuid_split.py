"""Lossless split of records.uuid into storage slots (SV-CANONICAL-FLAG).

A canonical lowercase UUID goes to uuid_col, one with an INT4 counter (no leading
zeros) to uuid_col and seq, any other text to fallback. A stored GENERATED text would
undo the saving. schema_dims.sql's CHECKs keep the slots' texts disjoint, so grouping by
all three equals grouping by text; uuid_col alone would merge U with U:n.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from typing import LiteralString, NamedTuple, cast

# A larger counter goes to fallback.
INT4_MAX = 2_147_483_647

# The text PostgreSQL renders for uuid::text. An uppercase, unhyphenated or braced form
# casts too, but would read back differently. `\Z`, not `$`, which also matches before a
# trailing newline: "U\n" would crash the persist, and "U:5\n" merge with "U:5".
# schema_dims.sql's third CHECK mirrors both; PostgreSQL's `$` has no such exception.
_CANONICAL_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")

# A Codex request's identity.
_SPLIT_RE = re.compile(
    r"^([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-"
    r"[0-9a-f]{12}):([0-9]+)\Z")


class UuidParts(NamedTuple):
    """uuid_col (with or without seq), or fallback, or none for NULL."""

    uuid_col: str | None
    seq: int | None
    fallback: str | None


def split_uuid(value: str | None) -> UuidParts:
    """Called at persist, after the NUL strip."""
    if value is None:
        return UuidParts(None, None, None)
    if _CANONICAL_RE.match(value):
        return UuidParts(value, None, None)
    match = _SPLIT_RE.match(value)
    if match:
        counter = match.group(2)
        number = int(counter)
        # a leading zero (':007') would not read back
        if str(number) == counter and number <= INT4_MAX:
            return UuidParts(match.group(1), number, None)
    return UuidParts(None, None, value)


def reconstruct(parts: UuidParts) -> str | None:
    """For tests and reports: uuid_text_sql in Python, compared with it by a test."""
    if parts.fallback is not None:
        return parts.fallback
    if parts.uuid_col is None:
        return None
    if parts.seq is None:
        return parts.uuid_col
    return f"{parts.uuid_col}:{parts.seq}"


# LiteralString is what psycopg's execute() takes. Every alias is a literal of our own.


def uuid_text_sql(alias: str = "r") -> LiteralString:
    """The inner COALESCE keeps a pure uuid, which a NULL seq would turn into NULL."""
    return cast(LiteralString,
                f"COALESCE({alias}.fallback, {alias}.uuid_col::text || "
                f"COALESCE(':' || {alias}.seq::text, ''))")


def uuid_present_sql(alias: str = "r") -> LiteralString:
    return cast(LiteralString,
                f"({alias}.uuid_col IS NOT NULL OR "
                f"{alias}.fallback IS NOT NULL)")


def uuid_absent_sql(alias: str = "r") -> LiteralString:
    """A CHECK refuses a seq without a uuid_col."""
    return cast(LiteralString,
                f"({alias}.uuid_col IS NULL AND "
                f"{alias}.fallback IS NULL)")


def uuid_partition_sql(alias: str = "r") -> LiteralString:
    """Equal iff the texts are, by the CHECKs, and compares 16 bytes instead of built text."""
    return cast(LiteralString,
                f"({alias}.uuid_col, {alias}.seq, {alias}.fallback)")


def uuid_probe_sql(alias: str = "r") -> LiteralString:
    """`U:5` also finds `U` and `U:6`, all their rows too, so ranking them is right."""
    return cast(LiteralString,
                f"({alias}.uuid_col = ANY(%(uuid_cols)s::uuid[]) OR "
                f"{alias}.fallback = ANY(%(uuid_fallbacks)s::text[]))")


def uuid_probe_params(values: Iterable[str]) -> dict[str, list[str]]:
    parts = [split_uuid(value) for value in sorted(values)]
    return {
        "uuid_cols": list(dict.fromkeys(p.uuid_col for p in parts if p.uuid_col)),
        "uuid_fallbacks": [p.fallback for p in parts if p.fallback is not None],
    }
