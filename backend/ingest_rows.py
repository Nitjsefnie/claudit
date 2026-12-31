"""One file's fact rows, written only where they changed."""
from __future__ import annotations

from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from operator import itemgetter
from typing import Any

import psycopg
from psycopg.types.numeric import NumericDumper

from backend import db

_SCALES = {"cost_usd": Decimal("0.000001"), "reply_latency_s": Decimal("0.001"),
           "generation_s": Decimal("0.001"), "output_tokens_per_s": Decimal("0.001")}


def _digits(value: Any) -> str:
    # As PG casts float8 to numeric.
    return "%.15g" % value if isinstance(value, float) else str(value)  # pylint: disable=consider-using-f-string


class _CopyNumericDumper(NumericDumper):
    def dump(self, obj):
        return _digits(obj).encode()


def _as_stored(name: str, kind: str, value: Any) -> Any:
    if kind == "numeric":
        return Decimal(_digits(value)).quantize(_SCALES[name], ROUND_HALF_UP)
    if kind == "timestamptz" and isinstance(value, str):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return value
    return value


def _unchanged(new: list[tuple], stored: list[tuple], read: list[tuple[int, str, str]], key: int) -> bool:
    if len(stored) != len(new):
        return False
    ordered = sorted(new, key=itemgetter(slice(key)))
    for at, (i, name, kind) in enumerate(read):
        held, values = [row[at] for row in stored], [row[i] for row in ordered]
        if held == values:
            continue
        if held != [None if value is None else _as_stored(name, kind, value) for value in values]:
            return False
    return True


def replace_rows(cur: psycopg.Cursor, table: str, columns: dict[str, str], rows: list[dict],
                 file_id: int, unread: tuple[str, ...] = ()) -> None:
    """Make `rows` the file's rows, untouched if equal but for `unread` columns.

    `columns` maps names to types, the primary key first."""
    names = ", ".join(columns)
    new = list(map(itemgetter(*columns), rows))
    key = 3 if "idx" in columns else 2
    read = [(i, name, kind) for i, (name, kind) in enumerate(columns.items()) if name not in unread]
    stored = cur.execute(db.sql_text(
        f"SELECT {', '.join(name for _, name, _ in read)} FROM {table} "
        f"WHERE file_id = %s ORDER BY {', '.join(list(columns)[:key])}"), (file_id,)).fetchall()
    if _unchanged(new, stored, read, key):
        return
    if stored:
        cur.execute(db.sql_text(f"DELETE FROM {table} WHERE file_id = %s"), (file_id,))
    if new:
        cur.adapters.register_dumper(None, _CopyNumericDumper)
        with cur.copy(db.sql_text(f"COPY {table} ({names}) FROM STDIN")) as copy:
            copy.set_types(list(columns.values()))
            for row in new:
                copy.write_row(row)
