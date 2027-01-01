"""The dashboard costs that rest on a guessed rate (SV-RATE-ESTIMATES)."""
from __future__ import annotations

from collections.abc import Iterable

from backend import db, pricing
from backend.api_common import Phases


def estimated_models(costs: Iterable[tuple[str, str | None, float]]) -> list[dict]:
    """The models without a listed price and what they cost, costliest first.

    `costs` are (model, provider, cost) parts: whether a rate is a guess depends on no time."""
    sums: dict[tuple[str, str | None], float] = {}
    for model, provider, cost in costs:
        sums[model, provider or None] = sums.get((model, provider or None), 0.0) + float(cost or 0)
    return [{"model": model, "provider": provider, "cost_usd": cost}
            for (model, provider), cost in sorted(sums.items(), key=lambda item: -item[1])
            if cost > 0 and pricing.resolve(model, None, provider).estimated]


def query_estimates(c, ph: Phases, src: dict, hourly_rows: list | None) -> dict:
    """The guessed models of the range, and the projects and sessions that used them.

    `hourly_rows` is None where no panel needs them. Without a guess this asks nothing more."""
    if hourly_rows is None:
        costs = ph.execute("model_costs", c, db.sql_text(
            f"SELECT u.model, u.provider, SUM(u.cost_usd) {src['roll_src']} GROUP BY 1, 2"),
            src["roll_args"]).fetchall()
    else:
        costs = [(row[1], row[3], row[16]) for row in hourly_rows]
    models = estimated_models(costs)
    users = ph.execute("estimated", c, db.sql_text(f"""
        SELECT DISTINCT u.project_id, u.session_id {src["roll_src"]}
           AND u.cost_usd > 0 AND (u.model, COALESCE(u.provider, '')) IN (
                 SELECT * FROM unnest(%s::text[], %s::text[]))
        """), [*src["roll_args"], [m["model"] for m in models],
               [m["provider"] or "" for m in models]]).fetchall() if models else []
    return {"models": models, "projects": {project for project, _ in users},
            "sessions": {session for _, session in users}}
