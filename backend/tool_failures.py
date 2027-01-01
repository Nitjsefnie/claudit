"""Failed tool calls by tool and beginning of their message."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from backend import db
from backend.api_common import _iso, model_filter_sql

MAX_GROUPS = 10
# Message text: withheld from guests.
SIGNED_IN_ONLY = ("failures", "failures_omitted")

# Cleaning the whole text takes six times as long.
_MESSAGE = r"""btrim(left(
    regexp_replace(regexp_replace(regexp_replace(regexp_replace(
        left(tu.error_text, 160), '\s+', ' ', 'g'),
        '^ ?\w+:\S+ hook error:', 'hook error:'),
        '(^|[\s"''(\[=`])(~|\.{1,2}|[A-Za-z]:)?[/\\][^\s"'')\]`:,]+', '\1…', 'g'),
        '\d+', 'N', 'g'), 80))"""


def failed_calls(c: Any, since: datetime, hourly: bool, project: str | None, model: str | None) -> dict:
    """The largest groups and the number of calls outside them. Counts what the error rate counts."""
    args = [since, *([project] if project else []), *([model] if model else []), MAX_GROUPS]
    rows = c.execute(db.sql_text(f"""
        SELECT tn.value, COALESCE(NULLIF({_MESSAGE}, ''), k.value) AS message,
               COUNT(*) AS n, MAX(tu.ts) AS last_ts, SUM(COUNT(*)) OVER () AS n_all
          FROM tool_uses tu
          JOIN dim_tool_name tn ON tn.id = tu.tool_name_id
          JOIN dim_model dm ON dm.id = tu.model_id AND dm.value <> ''
          {"JOIN files f ON f.file_id = tu.file_id" if project else ""}
          LEFT JOIN dim_error_kind k ON k.id = tu.error_kind_id
         WHERE tu.is_error AND tu.is_canonical
           AND tu.ts >= {"date_trunc('hour', %s::timestamptz)" if hourly else "%s"}
           {"AND f.project_id = %s" if project else ""}
           {f"AND {model_filter_sql('dm.value')}" if model else ""}
         GROUP BY 1, 2
         ORDER BY n DESC, last_ts DESC, 1, 2
         LIMIT %s"""), args).fetchall()
    return {
        "failures": [{"tool": tool, "message": message, "n": n, "last_ts": _iso(last_ts)}
                     for tool, message, n, last_ts, _ in rows],
        "failures_omitted": int(rows[0][-1]) - sum(row[2] for row in rows) if rows else 0,
    }
