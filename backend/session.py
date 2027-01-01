"""Session tokens and FastAPI auth middleware.

The external auth DB is read-only; claudit's user_session holds each user's
secret, generation and credential fingerprint. Deleted users and
changed credentials revoke through a <=60-second auth cache; unbound rows are
invalid until login. Guest secrets are process-local and die on restart.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import secrets
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import TypeVar
from urllib.parse import urlparse

from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response

from backend import db
from backend.env_config import getenv
from backend.guest_login import guest_login_enabled


SESSION_COOKIE_NAME = "session"
SESSION_COOKIE_MAX_AGE = 7 * 24 * 3600

# Sentinel user_id reserved for unauthenticated guest sessions.
# Tokens with this user_id are signed with a process-local secret
# regenerated at startup, so guest cookies invalidate on restart.
GUEST_USER_ID = 0
_GUEST_SECRET = secrets.token_urlsafe(32)

_USER_CONFIG_CACHE: dict[int, tuple[float, dict | None]] = {}
_USER_CONFIG_CACHE_TTL_SECONDS = 60
_USER_CONFIG_CACHE_MAX_KEYS = 1024
_USER_CONFIG_LOCK = threading.Lock()

# Session queries wait for the database here, so that neither the event loop
# nor the threads that serve the routes wait with them.
_SESSION_THREADS = ThreadPoolExecutor(40, thread_name_prefix="session")

_Result = TypeVar("_Result")


async def in_session_thread(
    fn: Callable[..., _Result], *args: object
) -> _Result:
    return await asyncio.get_running_loop().run_in_executor(
        _SESSION_THREADS, fn, *args)


def set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        SESSION_COOKIE_NAME,
        token,
        httponly=True,
        secure=getenv("CLAUDIT_COOKIE_SECURE", "1") == "1",
        samesite="strict",
        max_age=SESSION_COOKIE_MAX_AGE,
        path="/",
    )


def parse_session_token(token: str):
    """Parse a five-part token into user_id, issued_at, nonce, sig, generation.

    Return None for any malformed token, including a four-part token."""
    parts = token.split(".")
    if len(parts) != 5:
        return None
    raw_uid, raw_ts, nonce, raw_gen, sig = parts
    try:
        user_id = int(raw_uid)
        issued_at = int(raw_ts)
        generation = int(raw_gen)
    except ValueError:
        return None
    if not nonce or not sig:
        return None
    return user_id, issued_at, nonce, sig, generation


def make_session_token(user_id: int, secret: str, generation: int = 0) -> str:
    """Sign f"{uid}.{issued_at}.{nonce}.{generation}" and return the
    five-part token."""
    issued_at = int(time.time())
    nonce = secrets.token_urlsafe(10)
    payload = f"{user_id}.{issued_at}.{nonce}.{generation}"
    sig = hmac.new(
        secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return f"{payload}.{sig}"


def verify_session_token(
    token: str, secret: str, generation: int | None = None
):
    """Return the user_id when the signature and age check out; when
    `generation` is not None, also that the token was minted at that
    (current) generation. None skips the check — the guest path, whose
    tokens answer to the process-local secret alone."""
    parsed = parse_session_token(token)
    if parsed is None:
        return None
    user_id, issued_at, nonce, sig, token_generation = parsed
    now = int(time.time())
    if issued_at > now + 60:
        return None
    if now - issued_at > SESSION_COOKIE_MAX_AGE:
        return None
    payload = f"{user_id}.{issued_at}.{nonce}.{token_generation}"
    expected = hmac.new(
        secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(
        expected.encode("utf-8"), sig.encode("utf-8")
    ):
        return None
    if generation is not None and token_generation != generation:
        return None
    return user_id


def get_or_create_session_row(
    user_id: int, cred_fp: str
) -> tuple[str, int]:
    """Return (secret, generation) for a real user, inserting a fresh
    secret at generation 0 on the user's first login. Re-login with the
    same fingerprint preserves the secret and generation; a changed or
    NULL fingerprint rotates the secret and bumps generation.

    The row lives in claudit's own DB (user_session, backend/schema.sql)
    — never in the shared auth DB.
    """
    with db.viz_conn() as c:
        row = c.execute(
            "INSERT INTO user_session (user_id, secret, cred_fp) "
            "VALUES (%s, %s, %s) "
            "ON CONFLICT (user_id) DO UPDATE "
            "SET secret = CASE "
            "WHEN user_session.cred_fp IS DISTINCT FROM EXCLUDED.cred_fp "
            "THEN EXCLUDED.secret ELSE user_session.secret END, "
            "generation = CASE "
            "WHEN user_session.cred_fp IS DISTINCT FROM EXCLUDED.cred_fp "
            "THEN user_session.generation + 1 "
            "ELSE user_session.generation END, "
            "cred_fp = EXCLUDED.cred_fp "
            "RETURNING secret, generation",
            (user_id, secrets.token_urlsafe(32), cred_fp),
        ).fetchone()
        c.commit()
    if row is None:
        raise RuntimeError(f"user_session row for {user_id} was not returned")
    return str(row[0]), int(row[1])


def load_session_row(
    user_id: int,
) -> tuple[str, int, str | None] | None:
    """(secret, generation, credential fingerprint) from claudit's DB;
    None when the user has never logged in."""
    with db.viz_conn() as c:
        row = c.execute(
            "SELECT secret, generation, cred_fp FROM user_session "
            "WHERE user_id = %s",
            (user_id,),
        ).fetchone()
    if row is None:
        return None
    cred_fp = str(row[2]) if row[2] is not None else None
    return str(row[0]), int(row[1]), cred_fp


def bump_session_generation(user_id: int) -> None:
    """Invalidate every session token a real user holds:
    verification requires the token's generation to equal the stored one,
    and this raises the stored one by one."""
    with db.viz_conn() as c:
        c.execute(
            "UPDATE user_session SET generation = generation + 1 "
            "WHERE user_id = %s",
            (user_id,),
        )
        c.commit()


def load_user_config(user_id: int) -> dict | None:
    """Fetch the auth DB's users table.config for one user. Returns None
    if no row. The one thing claudit still reads from the auth DB."""
    with db.auth_conn() as c:
        row = c.execute(
            "SELECT config FROM users WHERE user_id = %s",
            (user_id,),
        ).fetchone()
    return row[0] if row else None


# Key for the credential fingerprint's HMAC — a fixed domain separator,
# not a secret: the fingerprint is a change-detection tag over material
# that is already a PBKDF2 output.
_FP_KEY = b"claudit credential fingerprint v1"


def credential_fingerprint(config: dict) -> str:
    """HMAC-SHA256 tag binding a user_session row to the stored
    credential (its stored hash string and salt). Keyed because it is a
    MAC over already-hashed material for change detection — it never
    sees a password and must not be read as password hashing."""
    stored_hash = config.get("web_password_hash", "")
    stored_salt = config.get("web_password_salt", "")
    material = f"{stored_hash}\x00{stored_salt}".encode("utf-8")
    return hmac.new(_FP_KEY, material, hashlib.sha256).hexdigest()


def _prune_user_config_cache(now: float) -> None:
    """Drop expired entries above the cache cap, then evict oldest if
    active entries alone still exceed it."""
    if len(_USER_CONFIG_CACHE) <= _USER_CONFIG_CACHE_MAX_KEYS:
        return
    expired = [
        user_id for user_id, (expires_at, _config) in _USER_CONFIG_CACHE.items()
        if expires_at <= now
    ]
    for user_id in expired:
        del _USER_CONFIG_CACHE[user_id]
    while len(_USER_CONFIG_CACHE) > _USER_CONFIG_CACHE_MAX_KEYS:
        oldest = min(
            _USER_CONFIG_CACHE,
            key=lambda user_id: _USER_CONFIG_CACHE[user_id][0],
        )
        del _USER_CONFIG_CACHE[oldest]


def remember_user_config(user_id: int, config: dict | None) -> None:
    with _USER_CONFIG_LOCK:
        _store_user_config(user_id, config)


def _store_user_config(user_id: int, config: dict | None) -> None:
    now = time.time()
    cached_config = dict(config) if config is not None else None
    _USER_CONFIG_CACHE[user_id] = (
        now + _USER_CONFIG_CACHE_TTL_SECONDS, cached_config
    )
    _prune_user_config_cache(now)


def _cached_user_config(user_id: int) -> dict | None:
    cached = _USER_CONFIG_CACHE.get(user_id)
    if cached is not None and cached[0] > time.time():
        return cached[1]
    config = load_user_config(user_id)
    with _USER_CONFIG_LOCK:
        # A login that stored its config during this read holds the newer one.
        stored = _USER_CONFIG_CACHE.get(user_id)
        if stored is not None and stored is not cached:
            return stored[1]
        _store_user_config(user_id, config)
    return config


def make_guest_session_token() -> str:
    return make_session_token(GUEST_USER_ID, _GUEST_SECRET)


# The per-user capability key in the auth DB's `users.config`, and the only
# one the app reads. `CLAUDIT_ADMIN_TOKEN` cannot be it: that is a bearer header for
# /admin/*, which a browser session cannot present and which has no route to
# hand one out. This row is already read on every session resolution, and the
# auth DB is READ-ONLY here — an operator is granted upstream, never here.
OPERATOR_KEY = "web_operator"


def is_operator(user_id: int) -> bool:
    """Operator capability from the auth DB's users.config; default deny.

    Only JSON boolean true grants access: a string "false" is truthy in
    Python and must not grant rights. Deny GUEST_USER_ID before reading
    config: guest refusal must hold independently of auth-DB contents."""
    if user_id == GUEST_USER_ID:
        return False
    config = _cached_user_config(user_id)
    return config is not None and config.get(OPERATOR_KEY) is True


def resolve_session_user_id(token: str) -> int | None:
    parsed = parse_session_token(token)
    if parsed is None:
        return None
    user_id = parsed[0]
    if user_id == GUEST_USER_ID:
        # Guests have no user_session row, so there is no generation to
        # compare — the process-local secret is what kills the cookie.
        return verify_session_token(token, _GUEST_SECRET) if guest_login_enabled() else None
    row = load_session_row(user_id)
    if row is None:
        return None
    secret, generation, cred_fp = row
    verified_user_id = verify_session_token(token, secret, generation)
    if verified_user_id is None or cred_fp is None:
        return None
    config = _cached_user_config(user_id)
    if config is None or credential_fingerprint(config) != cred_fp:
        return None
    return verified_user_id


_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def check_origin(request: Request) -> bool:
    if request.method in _SAFE_METHODS:
        return True
    origin = request.headers.get("origin", "")
    referer = request.headers.get("referer", "")
    host = request.headers.get("host", "")
    if not host:
        return False
    try:
        if origin:
            return urlparse(origin).netloc == host
        if referer:
            return urlparse(referer).netloc == host
    except ValueError:
        return False
    return False


# /favicon.ico is public so the icon loads before any sign-in:
# the browser fetches it on the sign-in page too.
_AUTH_PUBLIC_PATHS = {
    "/health", "/login", "/logout", "/login/guest", "/favicon.ico",
}


def _admin_denied(request: Request) -> Response | None:
    token = request.headers.get("x-admin-token", "")
    expected = getenv("CLAUDIT_ADMIN_TOKEN", "")
    if not expected or not hmac.compare_digest(
        token.encode("utf-8"), expected.encode("utf-8")
    ):
        return JSONResponse(
            {"ok": False, "error": "Unauthorized"}, status_code=401
        )
    if not check_origin(request):
        return Response("Forbidden (cross-origin)", status_code=403)
    return None


def _unauthenticated(path: str, query: str = "") -> Response:
    if path.startswith("/api/"):
        return JSONResponse(
            {"ok": False, "error": "Unauthorized"}, status_code=401
        )
    view = f"?{query}" if path == "/" and query else ""
    return RedirectResponse(f"/login{view}", status_code=302)


def _guest_denied(request: Request) -> Response | None:
    """403s for the endpoints/filters a guest session must not use."""
    path = request.url.path
    # These leak project, file and account names.
    # /api/sessions* covers list, single detail, raw transcript, sidecar.
    # Context-growth-by-session is allowed — just numbers, needed for graphs.
    if (
        path in ("/api/projects", "/api/context-impact", "/api/project-course", "/api/limits")
        or path.startswith("/api/sessions")
        or path.startswith("/api/export")
    ):
        return JSONResponse(
            {"ok": False, "error": "Forbidden (guest)"}, status_code=403
        )
    # Block project= filtering on aggregate endpoints — guest sees
    # project-mixed data only.
    if path != "/" and request.query_params.get("project"):
        return JSONResponse(
            {"ok": False, "error": "Forbidden (guest cannot filter by project)"},
            status_code=403,
        )
    return None


def _needs_session_store(request: Request) -> bool:
    parsed = parse_session_token(request.cookies.get(SESSION_COOKIE_NAME, ""))
    return parsed is not None and parsed[0] != GUEST_USER_ID


def _session_denied(request: Request) -> Response | None:
    if not check_origin(request):
        return Response("Forbidden (cross-origin)", status_code=403)
    cookie = request.cookies.get(SESSION_COOKIE_NAME, "")
    user_id = resolve_session_user_id(cookie) if cookie else None
    if user_id is None:
        return _unauthenticated(request.url.path, request.url.query)
    request.state.user_id = user_id
    request.state.is_guest = user_id == GUEST_USER_ID
    # Resolved here, beside the other two, so every route reads the same
    # session off the same place. It reuses the config cache the
    # credential check above just populated, so a real user pays no extra
    # lookup and a guest never reaches the auth DB at all.
    request.state.is_operator = is_operator(user_id)
    # Gate per-session and per-project endpoints from guests, plus
    # disallow `project=` filters on aggregate endpoints so guests can
    # only see project-mixed data.
    if request.state.is_guest:
        return _guest_denied(request)
    return None


async def auth_middleware(request: Request, call_next):
    path = request.url.path
    if path in _AUTH_PUBLIC_PATHS:
        # Public paths still enforce same-origin on mutating methods, so a
        # cross-origin POST cannot reach /login or /login/guest either.
        if request.method not in _SAFE_METHODS and not check_origin(request):
            return Response("Forbidden (cross-origin)", status_code=403)
        return await call_next(request)
    if path.startswith("/admin/"):
        denied = _admin_denied(request)
    elif _needs_session_store(request):
        denied = await in_session_thread(_session_denied, request)
    else:
        denied = _session_denied(request)
    if denied is not None:
        return denied
    return await call_next(request)
