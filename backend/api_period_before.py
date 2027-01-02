"""/api/period-before: what the time of the same length before a range cost, for the Overview's comparison."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Query, Request

from backend import db
from backend.api_common import _iso
from backend.api_dashboard import usage_source
from backend.api_freshness import FRESHNESS_SQL
from backend.cache import cache_response
from backend.window import parse_window

router = APIRouter()
_SUMS = ("requests", "input_tokens", "cache_read_tokens", "output_tokens", "cost_usd")


@router.get("/period-before")
def period_before_route(request: Request, rng: str = Query("30d", alias="range"), project: str | None = Query(None)) -> dict:
    """A guest gets a copy without the projects: the cached body serves every caller."""
    payload = period_before(rng=rng, project=project)
    if bool(getattr(request.state, "is_guest", False)):
        payload = {key: value for key, value in payload.items() if key != "projects"}
    return payload


def _spent(hours: bool, ends: list[datetime], project: str | None) -> tuple[dict[str, float], dict[tuple[str, str | None], float], dict[str, float]]:
    """The sums between two instants, and the cost by (model, provider) and by project."""
    sums: defaultdict[str, float] = defaultdict(float)
    models: defaultdict[tuple[str, str | None], float] = defaultdict(float)
    projects: defaultdict[str, float] = defaultdict(float)
    with db.viz_conn() as c:
        rows = c.execute(db.sql_text(f"""
            SELECT u.model, u.provider, u.project_id, SUM(u.requests), SUM(u.fresh_tokens + u.cache_creation_tokens + u.cache_read_tokens),
                   SUM(u.cache_read_tokens), SUM(u.output_tokens), SUM(u.cost_usd)
            {usage_source(hours, "AND u.project_id = %s" if project else "")}
            GROUP BY 1, 2, 3
            """), [*ends, *([project] if project else [])]).fetchall()
    for model, provider, project_id, *values in rows:
        for name, value in zip(_SUMS, values):
            sums[name] += float(value or 0)
        models[model, provider or None] += float(values[-1] or 0)
        projects[project_id] += float(values[-1] or 0)
    return sums, models, projects


@cache_response
def period_before(rng: str = Query("30d", alias="range"), project: str | None = Query(None)) -> dict:
    """Only the range where none of it has been read, or the stored requests do not reach back over the whole time before."""
    window = parse_window(rng)
    # A rollup's hour counts whole, and the one the range starts in is the range's.
    until = window.since if window.live else window.since.replace(minute=0, second=0, microsecond=0)
    with db.viz_conn() as c:
        earliest = c.execute("SELECT min(hour) FROM usage_rollup").fetchall()[0][0]
        read = c.execute(FRESHNESS_SQL).fetchall()[0][0]
    # What came after the last reading is in neither.
    length = min(window.until, read or datetime.now(timezone.utc)) - window.since
    if earliest is None or not timedelta() < length <= until - earliest:
        return {"range": rng, "before": None}
    sums, models, projects = _spent(not window.live, [until - length, until], project)
    return {
        "range": rng,
        "before": {"from": _iso(until - length), "until": _iso(until), "seconds": length.total_seconds(), **{name: sums[name] for name in _SUMS}},
        "models": [{"model": model, "provider": provider, "cost_usd": cost} for (model, provider), cost in models.items() if cost > 0],
        "projects": [{"project": name, "cost_usd": cost} for name, cost in projects.items() if cost > 0],
    }
