"""Cost or tokens by project over time: the largest projects' columns, and how often each project led."""
from __future__ import annotations

from collections import Counter, defaultdict, deque
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from fastapi import APIRouter, Query

from backend import buckets, db
from backend.api_common import _iso
from backend.api_dashboard import usage_source
from backend.cache import cache_response
from backend.constants import WEEK_S
from backend.window import parse_window, Window

router = APIRouter()

DAY_S = 86_400
ROLLING_DAYS = 7
LARGEST = 10  # as many as the totals beside it name (dashboard_build)
_MEASURE_SQL = {
    "cost": "u.cost_usd",
    "tokens": "u.fresh_tokens + u.output_tokens + u.cache_creation_tokens + u.cache_read_tokens",
}


def _rolled(days: dict[datetime, dict[str, float]], first: datetime, end: datetime) -> dict[datetime, dict[str, float]]:
    """Each day from `first` to `end` with the sum of the days up to it, one without use included."""
    last: deque[dict[str, float]] = deque(maxlen=ROLLING_DAYS)
    out = {}
    start = buckets.start_of(min(days), DAY_S)
    while start < end:
        at = start + timedelta(seconds=DAY_S // 2)
        last.append(days.get(at, {}))
        if at >= first:
            total: Counter[str] = Counter()
            for day in last:
                total.update(day)
            out[at] = dict(total)
        start = buckets.start_after(start, DAY_S)
    return out


def _columns(columns: dict[datetime, dict[str, float]], largest: list[str]) -> dict[str, Any]:
    led: Counter[str] = Counter()
    others: set[str] = set()
    out = []
    for at, parts in sorted(columns.items()):
        used = {project: value for project, value in parts.items() if value > 0}
        if not used:
            continue
        led[min(used.items(), key=lambda row: (-row[1], row[0]))[0]] += 1
        rest = used.keys() - set(largest)
        others |= rest
        out.append({"ts": _iso(at), "parts": [used.get(project, 0) for project in largest],
                    "other": sum(used[project] for project in rest)})
    return {"projects": largest, "others": len(others), "columns": out,
            "led": [{"project": project, "n": n} for project, n in sorted(led.items(), key=lambda row: (-row[1], row[0]))]}


def _read(window: Window, width: int, since: datetime, measured: str) -> tuple[dict[datetime, dict[str, float]], dict[str, float]]:
    """Each column's projects from `since` on, and the projects' sums inside the window."""
    in_range = "u.hour >= %s" if window.live else "u.hour >= date_trunc('hour', %s::timestamptz)"
    with db.viz_conn() as c:
        rows = c.execute(db.sql_text(f"""
            SELECT {buckets.middle_sql("u.hour", width)} AS at, u.project_id, SUM({measured}) AS value,
                   SUM({measured}) FILTER (WHERE {in_range}) AS in_range
            {usage_source(not window.live)}
            GROUP BY 1, 2
            """), [window.since, since, window.until]).fetchall()
    columns: dict[datetime, dict[str, float]] = {}
    totals: defaultdict[str, float] = defaultdict(float)
    for at, project, value, inside in rows:
        columns.setdefault(at.astimezone(timezone.utc), {})[project] = float(value or 0)
        totals[project] += float(inside or 0)
    return columns, totals


@router.get("/project-course")
@cache_response
def project_course(
    rng: str = Query("30d", alias="range"),
    measure: Literal["cost", "tokens"] = "cost",
    rolling: bool = False,
) -> dict:
    """Columns of hours for up to two days, of weeks beyond MAX_DAYS, else of days;
    `rolling` gives each day the sum of the seven days up to it. The projects named are
    the range's largest, in the totals' order; `led` counts every project."""
    now = datetime.now(timezone.utc)
    window = parse_window(rng)
    end = min(window.until, now)
    width = WEEK_S if window.bucket_s == WEEK_S else 3600 if window.bucket_s < 1800 else DAY_S
    rolling = rolling and width == DAY_S
    since = window.since
    if rolling:
        since = buckets.start_of(since, DAY_S) - timedelta(days=ROLLING_DAYS - 1.5)
        since = buckets.start_of(since, DAY_S)
    columns, totals = _read(window, width, since, _MEASURE_SQL[measure])
    if rolling and columns:
        first = buckets.start_of(max(window.since, min(columns) - timedelta(seconds=DAY_S // 2)), DAY_S)
        columns = _rolled(columns, first, end)
    largest = [project for project, value in sorted(totals.items(), key=lambda row: (-row[1], row[0])) if value > 0][:LARGEST]
    return {"range": rng, "measure": measure, "rolling": rolling, "bucket_s": width, **_columns(columns, largest)}
