"""/api/sessions* endpoints: paginated list, detail, transcript, sidecar."""
from __future__ import annotations

import base64
import lzma
from datetime import datetime
from typing import Any

from botocore.exceptions import ClientError
from fastapi import APIRouter, HTTPException, Query
from starlette.responses import Response

from backend import cache, db, key_layout, r2
from backend.api_common import _iso, main_file_sql, unsplit_cache_sql

router = APIRouter()


@router.get("/sessions/{session_id}/transcript")
def get_transcript(session_id: str) -> Response:
    """Stream the session's resolved main jsonl from R2 via 20-min idle LRU."""
    with db.viz_conn() as c:
        row = c.execute(main_file_sql("f.file_key, f.r2_etag", "%s"),
                        (session_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "session not found")
    file_key, etag = row
    # Keyed by the object, not the validator alone: a
    # file:// mirror derives the etag from size+mtime, so two
    # transcripts of equal size and mtime share one etag.
    key = cache.transcript_key(file_key, etag)
    body = cache.transcript_cache.get(key)
    if body is None:
        body = r2.get_object(file_key)
        cache.transcript_cache.put(key, body)
    return Response(
        content=body,
        media_type="application/x-ndjson",
        headers={"ETag": etag, "Cache-Control": "no-cache"},
    )


@router.get("/sessions/{session_id}/sidecar")
def get_sidecar(
    session_id: str,
    path: str = Query(..., min_length=1),
) -> Response:
    """Path-validated sidecar fetch from R2 under the session's prefix."""
    with db.viz_conn() as c:
        row = c.execute(main_file_sql("f.file_key", "%s"),
                        (session_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "session not found")
    file_key = row[0]
    bucket, object_key = r2.split_key(file_key)
    session_prefix = f"{bucket}/{key_layout.session_dir(object_key, session_id)}"
    components = path.split("/")
    if (path.startswith("/") or ".." in components or "." in components
            or "\x00" in path):
        # NUL blows up open() with an embedded-null ValueError and a `.`
        # component makes the key a directory (file mode) or a key no S3
        # object can have — neither reaches the fetch below.
        raise HTTPException(400, f"bad path: {path!r}")
    full_key = session_prefix + path
    # Data files may be stored xz-compressed (`<name>.xz`); try the plain key
    # first, then the compressed one. r2.get_object inflates `.xz` transparently,
    # so the response body is the original bytes either way and the media type
    # still keys off the un-suffixed `path`.
    body = None
    for candidate in (full_key, full_key + ".xz"):
        try:
            body = r2.get_object(candidate)
            break
        except (FileNotFoundError, ClientError, lzma.LZMAError):
            # A candidate that is simply NOT THERE (file-mode ENOENT, S3
            # NoSuchKey) or unreadable-as-stored (corrupt .xz) falls
            # through to the next candidate. Anything else — the
            # unconfigured-bucket ValueError above all — is a real error
            # and must surface, not masquerade as a missing sidecar.
            continue
    if body is None:
        raise HTTPException(404, "sidecar not found")
    media = "text/plain"
    if path.endswith(".jsonl"):
        media = "application/x-ndjson"
    elif path.endswith(".json"):
        media = "application/json"
    return Response(content=body, media_type=media)


def _models_dict(models_raw) -> dict:
    models = {}
    if models_raw:
        for entry in models_raw:
            try:
                models[entry["model"]] = int(entry["count"])
            except (KeyError, TypeError, ValueError):
                continue
    return models


def _aggregate_session_row(row) -> dict:
    (
        session_id, project_id, first_at, last_at, dur_s, req_count,
        input_t, output_t, c5, c1h, unsplit, cr, cost, models_raw,
    ) = row
    return {
        "session_id": session_id,
        "project_id": project_id,
        "first_event_at": _iso(first_at),
        "last_event_at": _iso(last_at),
        "duration_s": int(dur_s or 0),
        "request_count": int(req_count or 0),
        "input_tokens": int(input_t or 0),
        "output_tokens": int(output_t or 0),
        "cache_create_5m_tokens": int(c5 or 0),
        "cache_create_1h_tokens": int(c1h or 0),
        "cache_create_unsplit_tokens": int(unsplit or 0),
        "cache_read_tokens": int(cr or 0),
        "cost_usd": float(cost or 0),
        "models": _models_dict(models_raw),
        "limit_hits": 0,
    }


def _per_session_sql(scope: str) -> str:
    """List and detail aggregate (``scope`` filters ``f``): main and
    subagent files by session_id, so subagent usage rolls into the parent.
    Ingest resolves cross-file uuid dedup into is_canonical
    (SV-CANONICAL-FLAG; NULL uuids canonical): no per-request sort."""
    return f"""
    per_session AS (
      SELECT f.session_id,
             min(f.project_id) AS project_id,
             min(r.ts) AS first_event_at,
             max(r.ts) AS last_event_at,
             EXTRACT(EPOCH FROM (max(r.ts) - min(r.ts)))::bigint AS duration_s,
             COUNT(*) AS request_count,
             SUM(r.fresh_tokens)         AS input_tokens,
             SUM(r.output_tokens)        AS output_tokens,
             SUM(r.eph5_tokens)          AS cache_create_5m_tokens,
             SUM(r.eph1h_tokens)         AS cache_create_1h_tokens,
             SUM({unsplit_cache_sql('r')}) AS cache_create_unsplit_tokens,
             SUM(r.cache_read_tokens)    AS cache_read_tokens,
             SUM(rp.cost_usd)            AS cost_usd,
             (SELECT json_agg(json_build_object('model', model, 'count', c))
              FROM (
                SELECT dm2.value AS model, COUNT(*) AS c
                FROM records r2
                JOIN files f2 ON f2.file_id = r2.file_id
                JOIN dim_model dm2 ON dm2.id = r2.model_id
                WHERE f2.session_id = f.session_id AND dm2.value <> ''
                  AND r2.is_canonical
                GROUP BY dm2.value
              ) sub) AS models_raw
      FROM records r
      JOIN records_price rp ON rp.file_id = r.file_id AND rp.line_num = r.line_num
      JOIN files f ON f.file_id = r.file_id
      WHERE r.is_canonical {scope}
      GROUP BY f.session_id
    )
    """


def _encode_cursor(item: dict) -> str:
    """The list position of `item`, in characters a query string carries unescaped."""
    position = f"{item['first_event_at'] or ''} {item['session_id']}"
    return base64.urlsafe_b64encode(position.encode()).decode()


def _decode_cursor(cursor: str) -> tuple[datetime | None, str]:
    """(first_event_at, session_id) of the last row served; ValueError if malformed."""
    stamp, _, session_id = base64.urlsafe_b64decode(cursor).decode().partition(" ")
    if not session_id or "\x00" in session_id:
        raise ValueError("no usable session id")
    return datetime.fromisoformat(stamp) if stamp else None, session_id


@router.get("/sessions")
def list_sessions(
    project: str | None = Query(None),
    limit: int = Query(50, ge=1, le=500),
    cursor: str | None = Query(None),
) -> dict:
    """Paginated sessions with records-table aggregates.

    The order is first_event_at descending, sessions without one last, then
    session_id. next_cursor is an opaque token for the last row's place in
    it, usable in a URL as it is: pass it as cursor for the next page. models
    comes from a sub-aggregation. limit_hits is 0 because rate-limit hits are
    not tracked per session."""
    proj_filter = ""
    args: list[Any] = []
    if project:
        proj_filter = "AND f.project_id = %s"
        args.append(project)

    cursor_clause = ""
    if cursor:
        try:
            after_ts, after_id = _decode_cursor(cursor)
        except ValueError:
            raise HTTPException(400, f"bad cursor: {cursor!r}") from None
        if after_ts is None:
            cursor_clause = "WHERE first_event_at IS NULL AND session_id > %s"
            args.append(after_id)
        else:
            cursor_clause = ("WHERE first_event_at < %s OR first_event_at IS NULL"
                             " OR (first_event_at = %s AND session_id > %s)")
            args += [after_ts, after_ts, after_id]

    sql = f"""
    WITH {_per_session_sql(proj_filter)}
    SELECT * FROM per_session
    {cursor_clause}
    ORDER BY first_event_at DESC NULLS LAST, session_id
    LIMIT %s
    """

    with db.viz_conn() as c:
        rows = c.execute(db.sql_text(sql), args + [limit + 1]).fetchall()

    items = [_aggregate_session_row(r) for r in rows[:limit]]
    next_cursor = _encode_cursor(items[-1]) if len(rows) > limit else None
    return {"items": items, "next_cursor": next_cursor}


def _ctx_trace(timestamps: list[datetime | None], inputs: list[int]) -> list:
    return [{"t": int(ts.timestamp()), "ctx": int(value)}
            for ts, value in zip(timestamps, inputs, strict=True) if ts is not None]


@router.get("/sessions/{session_id}")
def session_detail(session_id: str) -> dict:
    """The list's totals and burn, with the resolved main file's r2_key
    and ctx_trace ({t: epoch seconds, ctx} points)."""
    with db.viz_conn() as c:
        main = c.execute(
            main_file_sql("f.project_id, f.file_key, f.ctx_ts, f.ctx_input", "%s"),
            (session_id,)).fetchone()
        if main is None:
            raise HTTPException(404, "session not found")
        row = c.execute(db.sql_text(
            f"WITH {_per_session_sql('AND f.session_id = %s')} SELECT * FROM per_session"),
            (session_id,)).fetchone()

    base = _aggregate_session_row(row or (session_id, main[0], *[None] * 12))
    write_tokens = (base["input_tokens"] + base["cache_create_5m_tokens"]
                    + base["cache_create_1h_tokens"] + base["cache_create_unsplit_tokens"])
    models = base["models"]
    burn = {
        "tps": float(write_tokens) / max(base["duration_s"], 1),
        "model": min(models, key=lambda m: (-models[m], m), default=""),
        "hit_5h_limit": False,
    }

    return {
        **base,
        # Public form: the bucket segment never leaves the server
        # (SV-FILES-RECORDS).
        "r2_key": r2.public_key(main[1]),
        "ctx_trace": _ctx_trace(main[2], main[3]),
        "burn": burn,
    }
