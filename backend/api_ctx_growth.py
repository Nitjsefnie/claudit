"""Context-growth /api/context-growth/{agg,session,traces} endpoints.

Owns per-file trace SQL. The dashboard needs only each session's last turn
and uses the ctx_end_rows projection instead.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from starlette.requests import Request

from backend import db, flags, r2
from backend.api_common import _parse_range, counted_files, CountedFiles, main_file_sql, Phases
from backend.cache import cache_response
from backend.file_timelines import ctx_objects

router = APIRouter()


def ctx_traces_rows(c: Any, since: datetime, project: str | None = None) -> list:
    """Traces of the counted_files files and rollouts with usage.

    Each file is its own conversation, even without a main session file."""
    counted = counted_files(c, since, project)
    return c.execute(
        f"""
        WITH scoped_files AS (
          SELECT f.file_id, f.file_key, f.session_id, f.is_main, f.ctx_input, f.models
          FROM files f
          WHERE (({counted.where}) OR f.file_id = ANY(%s::int[]))
            AND cardinality(f.ctx_input) > 0
        )
        -- A file whose stored list names one model needs one record of it, not
        -- a count of all: nearly every file. LIMIT 1 and the test inside each
        -- probe keep the planner from hashing or counting all of records.
        SELECT sf.file_key, sf.session_id, sf.is_main,
               COALESCE(named.model, file_models.model, '') AS model,
               sf.ctx_input
        FROM scoped_files sf
        LEFT JOIN dim_model one ON cardinality(sf.models) = 1 AND one.value = sf.models[1]
        LEFT JOIN LATERAL (
          SELECT one.value AS model FROM records r
          WHERE r.file_id = sf.file_id AND r.is_canonical AND r.model_id = one.id
          LIMIT 1
        ) named ON true
        LEFT JOIN LATERAL (
          SELECT COALESCE(
                   MODE() WITHIN GROUP (ORDER BY dm.value) FILTER (
                     WHERE dm.value <> '' AND dm.value <> '<synthetic>'
                   ),
                   MODE() WITHIN GROUP (ORDER BY NULLIF(dm.value, ''))
                 ) AS model
          FROM records r
          JOIN dim_model dm ON dm.id = r.model_id
          WHERE one.id IS NULL AND r.file_id = sf.file_id AND r.is_canonical
        ) file_models ON true
        """,
        [*counted.args, counted.rollouts],
    ).fetchall()


def ctx_end_rows(c: Any, counted: CountedFiles, since: datetime | None = None) -> dict:
    """Last context input of each session whose counted main file has a
    timeline, with `since` only if that turn is not older. A NULL input reads None."""
    rows = c.execute(f"""
        SELECT f.session_id, f.ctx_input[cardinality(f.ctx_input)] FROM files f
        WHERE {counted.where} AND f.is_main AND cardinality(f.ctx_input) > 0
          AND (f.ctx_ts[cardinality(f.ctx_ts)] < %s) IS NOT TRUE""", [*counted.args, since]).fetchall()
    out: dict[str, int | None] = {}
    for sid, text in rows:
        try:
            out[sid] = int(text)
        except (TypeError, ValueError):
            out[sid] = None
    return out


# The widest chart is about 1,200 px: a turn every three.
MAX_POINTS = 400


def _name(model: str) -> str:
    """src/dashboard-charts-extra.jsx's shortModelName, which names the curves."""
    return re.sub(r"-[0-9]{8}$", "", re.sub(r"\[[^\]]*\]$", "", (model or "unknown").lower()))


def _step(longest: int) -> int:
    """A power of two, so that the turns of a coarser curve are turns of a finer one."""
    return 1 << max(0, (longest - 1) // MAX_POINTS).bit_length()


def _curve(model: str, traces: list[list[int]]) -> dict:
    """Nearest-rank percentiles over the traces that reach each drawn turn, as src/per-turn-stats.js takes them.
    Turns count from 1, turn 0 is the empty context before the first."""
    traces.sort(key=len, reverse=True)
    longest = len(traces[0])
    turns = sorted({*range(0, longest + 1, _step(longest)), longest})
    out: dict[str, Any] = {"model": model, "count": len(traces), "peak": max(map(max, traces)), "turns": turns,
                           "median": [0], "p25": [0], "p75": [0], "p90": [0], "active": [len(traces)]}
    live = len(traces)
    for turn in turns[1:]:
        while len(traces[live - 1]) < turn:
            live -= 1
        values = sorted(trace[turn - 1] for trace in traces[:live])
        for key, rank in (("median", live // 2), ("p25", live // 4), ("p75", live * 3 // 4), ("p90", live * 9 // 10)):
            out[key].append(values[rank])
        out["active"].append(live)
    return out


def project_traces(rows: list, sessions: bool) -> dict:
    """The curves of each model over its conversations, the most used first, and with `sessions` the single
    ones too, at every `step`th turn of their model's curve."""
    by_model: dict[str, list[list[int]]] = {}
    for (_fk, _sid, _is_main, model, turns) in rows:
        if (name := _name(model)) not in ("<synthetic>", "synthetic"):
            by_model.setdefault(name, []).append([int(value or 0) for value in turns])
    curves = [_curve(name, traces) for name, traces in by_model.items()]
    curves.sort(key=lambda curve: (-curve["count"], curve["model"]))
    if not sessions:
        return {"models": curves}
    return {"models": curves, "traces": [
        {"model": name, "step": step, "turns": trace[step - 1::step]}
        for name, traces in by_model.items() for step in (_step(len(traces[0])),) for trace in traces]}


@router.get("/context-growth/traces")
@cache_response
def context_growth_traces(
    rng: str = Query("30d", alias="range"),
    project: str | None = Query(None),
    sessions: bool = Query(False),
) -> dict:
    """The curves of the Context Growth panel, which fetches them itself, and with `sessions` the
    conversations behind them."""
    delta = _parse_range(rng)
    since = datetime.now(timezone.utc) - delta

    ph = Phases("ctx_traces")
    with db.viz_conn() as c:
        rows = ctx_traces_rows(c, since, project)
    ph.done(files=len(rows))
    return project_traces(rows, sessions)


@router.get("/context-growth/agg")
@cache_response
def context_growth_agg(
    rng: str = Query("30d", alias="range"),
    project: str | None = Query(None),
) -> dict:
    """Distribution stats for context size, computed two ways:
       - per_turn: turns in range of every counted_files file and rollout
       - per_session_final: each session's ctx_end_rows value, its last turn in range
    Returns mean, p50, p90, p99, max, n for both."""
    delta = _parse_range(rng)
    since = datetime.now(timezone.utc) - delta

    with db.viz_conn() as c:
        counted = counted_files(c, since, project)
        per_turn = c.execute(
            db.sql_text(f"""
            SELECT
              COUNT(*) AS n,
              AVG(input_int) AS mean,
              PERCENTILE_CONT(0.5)  WITHIN GROUP (ORDER BY input_int) AS p50,
              PERCENTILE_CONT(0.9)  WITHIN GROUP (ORDER BY input_int) AS p90,
              PERCENTILE_CONT(0.99) WITHIN GROUP (ORDER BY input_int) AS p99,
              MAX(input_int) AS max
            FROM (
              SELECT input_int
              FROM files f, unnest(f.ctx_input, f.ctx_ts) AS turn(input_int, ts)
              WHERE (({counted.where}) OR f.file_id = ANY(%s::int[])) AND (ts IS NULL OR ts >= %s)
            ) t
            """),
            [*counted.args, counted.rollouts, since],
        ).fetchone()

        finals = list(ctx_end_rows(c, counted, since).values())
        per_session = c.execute(
            """
            SELECT
              COUNT(*) AS n,
              AVG(final_input) AS mean,
              PERCENTILE_CONT(0.5)  WITHIN GROUP (ORDER BY final_input) AS p50,
              PERCENTILE_CONT(0.9)  WITHIN GROUP (ORDER BY final_input) AS p90,
              PERCENTILE_CONT(0.99) WITHIN GROUP (ORDER BY final_input) AS p99,
              MAX(final_input) AS max
            FROM unnest(%s::int[]) AS t(final_input)
            """,
            (finals,),
        ).fetchone()

    def _stats(row):
        if row is None:
            return {"n": 0, "mean": 0, "p50": 0, "p90": 0, "p99": 0, "max": 0}
        n, mean, p50, p90, p99, mx = row
        return {
            "n": int(n or 0),
            "mean": int(mean or 0),
            "p50": int(p50 or 0),
            "p90": int(p90 or 0),
            "p99": int(p99 or 0),
            "max": int(mx or 0),
        }

    return {
        "range": rng,
        "project": project,
        "per_turn": _stats(per_turn),
        "per_session_final": _stats(per_session),
    }


@router.get("/context-growth/session/{session_id}")
def context_growth_session(request: Request, session_id: str) -> dict:
    """Main-file context turns, without file_key for guests."""
    with db.viz_conn() as c:
        row = c.execute(main_file_sql(
            "f.file_key, f.ctx_ts, f.ctx_line, f.ctx_input, f.ctx_output, f.turn_count",
            "%s"), (session_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "session not found")
    file_key, timestamps, lines, inputs, outputs, count = row
    turns = ctx_objects(timestamps, lines, inputs, outputs)
    final_ctx = int(inputs[-1] or 0) if inputs else 0
    is_guest = bool(getattr(request.state, "is_guest", False))
    return {
        "session_id": session_id,
        **({} if is_guest else {"file_key": r2.public_key(file_key)}),
        "turns": turns,
        **({"total_turns": count} if flags.CONFIG.collection.enabled("file_extras") else {}),
        "final_ctx": final_ctx,
    }
