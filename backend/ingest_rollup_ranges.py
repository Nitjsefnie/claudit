"""The source rows of a scoped rollup's time ranges."""
from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

_FILE_COLUMNS = ("file_key", "project_id", "session_id", "is_main", "agent_type")


def merged_ranges(intervals: Iterable[tuple[datetime, datetime]]
                  ) -> dict[str, list[datetime]]:
    starts: list[datetime] = []
    ends: list[datetime] = []
    for start, end in sorted(intervals):
        if ends and start <= ends[-1]:
            ends[-1] = max(ends[-1], end)
        else:
            starts.append(start)
            ends.append(end)
    return {"range_starts": starts, "range_ends": ends}


def range_rows_sql(table: str, alias: str, predicate: str = "TRUE") -> str:
    # OFFSET 0 prevents flattening: only the timestamp drives the read, and later joins wait.
    return f"""(
          SELECT {alias}.*
            FROM unnest(%(range_starts)s::timestamptz[], %(range_ends)s::timestamptz[])
                 AS span(range_start, range_end)
           CROSS JOIN LATERAL (
             SELECT {alias}.* FROM {table} {alias}
              WHERE {alias}.ts >= span.range_start AND {alias}.ts < span.range_end
                AND {alias}.is_canonical AND {predicate}
             OFFSET 0) AS {alias}
          OFFSET 0) AS {alias}"""


def pair_rows_sql(table: str, alias: str, start: str, predicate: str = "TRUE") -> str:
    """Only the rows of the (projects, starts) pairs, with their file as `f`."""
    rows = range_rows_sql(table, alias, predicate)
    return f"""(
          SELECT {alias}.*, {", ".join(f"f.{name}" for name in _FILE_COLUMNS)}
            FROM {rows}
            JOIN files f ON f.file_id = {alias}.file_id
           WHERE EXISTS (
             SELECT 1 FROM unnest(%(projects)s::text[], %(starts)s::timestamptz[])
                           AS pair(project_id, start)
              WHERE pair.project_id = f.project_id AND pair.start = {start})
          OFFSET 0) AS {alias}
          CROSS JOIN LATERAL (SELECT {", ".join(f"{alias}.{name}" for name in _FILE_COLUMNS)}) AS f"""
