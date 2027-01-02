"""FastAPI entrypoint for claudit."""
from __future__ import annotations

import asyncio
import logging
import mimetypes
import re
import secrets
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from apscheduler.schedulers.background import BackgroundScheduler
from claudit_json import OPT_NON_STR_KEYS, dumps
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware
from starlette.requests import Request
from starlette.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    Response,
)
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Receive, Scope, Send

from backend import db, env_config

_REPO_ROOT = Path(__file__).resolve().parent.parent
# Before the imports below: some modules read settings while they are imported.
db.load_dotenv(str(_REPO_ROOT / ".env"))

# pylint: disable=wrong-import-position
from backend import api, agent_types, api_export, constants, events, ingest, limits, login, pricing, r2, session  # noqa: E402
from backend import branding, buckets, flags  # noqa: E402
from backend.feature_payloads import features_script  # noqa: E402
from backend.ingest_progress import health  # noqa: E402
from backend.source_files import MinifiedStaticFiles  # noqa: E402
from backend.source_asset_identity import source_transform_identity  # noqa: E402
# pylint: enable=wrong-import-position

log = logging.getLogger("claudit.app")

_PUBLIC = _REPO_ROOT / "public"
_SRC = _REPO_ROOT / "src"
_VENDOR = _PUBLIC / "vendor"
# nosniff refuses a script under the type some hosts' MIME registries give it.
mimetypes.add_type("text/javascript", ".js")


def validate_bucket_config() -> None:
    """r2.buckets() raises on an invalid name. Without this the server would run, and each
    transcript request for that bucket end in a 500.
    """
    r2.buckets()


@asynccontextmanager
async def lifespan(fastapi_app: FastAPI):
    env_config.warn_deprecated_env(log)
    pricing.bind_tables()
    db.apply_schema()
    db.schema_check()
    validate_bucket_config()
    # SIGKILL skips the reap at teardown. Only old files: another process may be rendering.
    api_export.sweep_stale_exports()
    events.set_loop(asyncio.get_running_loop())

    sched = BackgroundScheduler(daemon=True, timezone="UTC",
                                job_defaults={"misfire_grace_time": None})
    sched.add_job(
        lambda: ingest.run_ingest(trigger="cron"),
        "cron", minute=15, id=constants.INGEST_JOB,
    )
    # On the scheduler's thread, so that the server answers at once.
    sched.add_job(
        lambda: ingest.run_ingest(trigger="startup"),
        next_run_time=datetime.now(timezone.utc),
    )
    if env_config.getenv("CLAUDIT_LIMITS_FILE"):
        sched.add_job(limits.collect, "interval", seconds=limits.READ_INTERVAL_S, coalesce=True,
                      next_run_time=datetime.now(timezone.utc))
    # A reparse can take hours.
    ingest.warm_common()
    sched.start()
    fastapi_app.state.scheduler = sched

    with events.shutdown_signals():
        yield

    # First, so that the run unwinds during the reap below. It closes its row as aborted and
    # skips the rebuild, which the next successful run does.
    ingest.request_shutdown()
    # Inside one long statement a run reaches no bounded step.
    db.cancel_viz_queries()
    # Here, since an export task's own cleanup can lose the race to SIGTERM. One deadline for
    # all children keeps the ingest wait's share, and right after the two calls above no
    # failure elsewhere can skip it.
    await api_export.reap_live_renders(constants.SHUTDOWN_RENDER_REAP_S)
    # A server that runs only the lifespan must wake its streams too.
    events.signal_shutdown()
    sched.shutdown(wait=False)
    # Revoked only after a successful wait: a run still going would complete instead of abort.
    if ingest.wait_for_run(constants.SHUTDOWN_RUN_WAIT_S):
        ingest.clear_shutdown()
    else:
        # The wait ends before systemd's SIGKILL, so this still closes the row of a run that
        # outlasted it.
        ingest.close_open_run()
        log.warning(
            "ingest still running after the shutdown wait; its row is closed "
            "as aborted and the run is left to the stop")
    events.clear_loop()


class _JSONBytesResponse(JSONResponse):
    # The stdlib encoder is slow on large answers. Keys may be ints.
    def render(self, content: object) -> bytes:
        return dumps(content, option=OPT_NON_STR_KEYS)


app = FastAPI(
    title=branding.brand_name(),
    docs_url=None,
    redoc_url=None,
    lifespan=lifespan,
    default_response_class=_JSONBytesResponse,
)


class _SelectiveGZip(GZipMiddleware):
    """GZip everything except the SSE stream.

    GZipMiddleware compresses a stream of unknown size too: `/api/events` would sit in its
    buffer, against the `no-transform` it sends.
    """

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http" and scope.get("path") == "/api/events":
            await self.app(scope, receive, send)
            return
        await super().__call__(scope, receive, send)


# Both HTML pages get this, each answer with a fresh nonce.
# - script-src: the loader copies the nonce of each text/babel tag to its compiled inline
#   script, so neither 'unsafe-inline' nor 'unsafe-eval' is needed. Hashes cannot replace
#   it: the compiled text varies by file and Babel version.
# - style-src: Google Fonts, and the sign-in page's <style> by nonce. React sets styles
#   through CSSOM, which CSP does not govern.
_CSP_TEMPLATE = (
    "default-src 'none'; "
    "script-src 'self' 'nonce-{nonce}'; "
    "style-src 'self' https://fonts.googleapis.com 'nonce-{nonce}'; "
    "font-src https://fonts.gstatic.com; "
    "connect-src 'self'; "
    "img-src 'self'; "
    "base-uri 'none'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)


class _SecurityHeaders:
    """CSP and X-Frame-Options on text/html of any status, nosniff on every answer.

    A header an endpoint set itself stays. It must wrap the auth middleware, whose own 302
    passes no inner layer. The sign-in page takes its style's nonce from
    ``scope.state.csp_nonce``.
    """

    def __init__(self, asgi_app: ASGIApp) -> None:
        self.app = asgi_app

    async def __call__(self, scope: Scope, receive: Receive,
                       send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        nonce = secrets.token_urlsafe(16)
        scope.setdefault("state", {})["csp_nonce"] = nonce
        await self.app(scope, receive, self._wrap_send(nonce, send))

    def _wrap_send(self, nonce: str, send: Send) -> Send:
        async def wrapped_send(message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                ctype = headers.get("content-type", "")
                if ctype.split(";")[0].strip().lower() == "text/html":
                    if not headers.get("content-security-policy"):
                        headers["content-security-policy"] = (
                            _CSP_TEMPLATE.format(nonce=nonce))
                    if not headers.get("x-frame-options"):
                        headers["x-frame-options"] = "DENY"
                if not headers.get("x-content-type-options"):
                    headers["x-content-type-options"] = "nosniff"
            await send(message)
        return wrapped_send


# Small answers gain nothing. Level 6 costs the event loop much less than the default 9 for
# nearly the same size.
app.add_middleware(_SelectiveGZip, minimum_size=1024, compresslevel=6)
app.middleware("http")(session.auth_middleware)
# Last, so outermost (_SecurityHeaders).
app.add_middleware(_SecurityHeaders)
app.include_router(login.router)
app.include_router(api.router)

# Threads of its own: /health answers while the routes' threads all wait.
_HEALTH_THREADS = ThreadPoolExecutor(4, thread_name_prefix="health")


@app.get("/health")
async def health_route() -> Response:
    return await asyncio.get_running_loop().run_in_executor(
        _HEALTH_THREADS, health)


@app.post("/admin/ingest")
# Synchronous, so that FastAPI runs the blocking ingest on a thread.
def admin_ingest() -> dict:
    return ingest.run_ingest(trigger="manual")


@app.get("/")
async def root_index(request: Request) -> Response:
    html = (_PUBLIC / "index.html").read_text(encoding="utf-8")
    # '/' sends the page's /api/* requests to this origin. IS_GUEST and IS_OPERATOR come along
    # so that the first render already hides what the reader may not see.
    is_guest = bool(getattr(request.state, "is_guest", False))
    is_operator = bool(getattr(request.state, "is_operator", False))
    # script_json escapes </ for the script; title and meta are escaped as HTML below.
    brand_js = (f"window.BRAND = {branding.script_json(branding.brand())}; "
                f"window.TIME_ZONE = {branding.script_json(buckets.ZONE.key)};")
    html = html.replace(
        "<script>window.BACKEND_URL = window.BACKEND_URL || '';</script>",
        f"<script>window.BACKEND_URL = '/'; window.IS_GUEST = "
        f"{str(is_guest).lower()}; window.IS_OPERATOR = "
        f"{str(is_operator).lower()}; {brand_js} {agent_types.fold_js()}{features_script(flags.CONFIG)}</script>",
    )
    html = branding.brand_page(html)
    # The file's mtime in its URL makes caches fetch a changed file.
    html = html.replace(
        'href="/app.css"',
        f'href="/app.css?v={int((_PUBLIC / "app.css").stat().st_mtime)}"',
    )
    # Vendor scripts too, so that new bytes meet their new SRI pin.
    asset_root = _PUBLIC.parent

    def _bust_asset(m: re.Match) -> str:
        path = m.group(1)
        try:
            asset = (_VENDOR / path.removeprefix("/vendor/")
                     if path.startswith("/vendor/") else asset_root / path.lstrip("/"))
            v = int(asset.stat().st_mtime)
        except OSError:
            return m.group(0)
        transformed = path.startswith("/src/") and asset.suffix in {".js", ".jsx"}
        identity = f"&amp;transform={source_transform_identity()}" if transformed else ""
        return m.group(0).replace(path, f"{path}?v={v}{identity}")

    html = re.sub(r'(?:src|data-pricing|data-babel)="(/(?:src|vendor)/[^"?]+)"', _bust_asset, html)
    # On the final HTML: the loader hands each tag's nonce on.
    nonce = getattr(request.state, "csp_nonce", None)
    if nonce:
        html = _nonce_script_elements(html, nonce)
    return HTMLResponse(html)


# An element's content ends at the first closing tag. \b excludes `scriptx`. Browsers accept
# attributes on a closing tag (/, foo="1"): missing one would leave the next element
# without a nonce.
_SCRIPT_OPEN_RE = re.compile(r"<script\b", re.IGNORECASE)
_SCRIPT_CLOSE_RE = re.compile(r"</script\b[^>]*>", re.IGNORECASE)


def _nonce_script_elements(html: str, nonce: str) -> str:
    """Put ``nonce`` on every script ELEMENT's open tag, and only there.

    A plain ``replace`` would also hit the text `<script` inside a script, which a brand
    value can hold: the attribute's quotes would end the JS string and stop every page.
    Nothing else changes, tag case and an unclosed tail included.
    """
    out: list[str] = []
    pos = 0
    while True:
        open_match = _SCRIPT_OPEN_RE.search(html, pos)
        if open_match is None:
            break
        out.append(html[pos:open_match.start()])
        out.append(f'{open_match.group(0)} nonce="{nonce}"')
        pos = open_match.end()
        # An element that is never closed runs to the end, which the append below emits.
        close_match = _SCRIPT_CLOSE_RE.search(html, pos)
        if close_match is None:
            break
        out.append(html[pos:close_match.start()])
        pos = close_match.start()
    out.append(html[pos:])
    return "".join(out)


@app.get("/app.css")
async def root_css() -> Response:
    return FileResponse(
        str(_PUBLIC / "app.css"),
        media_type="text/css",
        headers={"Cache-Control": "no-cache, must-revalidate"},
    )


@app.get("/favicon.ico")
async def root_favicon() -> Response:
    """The tab icon: public (a browser fetches it before any sign-in);
    img-src 'self' admits the same-origin fetch, and no data: URI can
    stand in for it."""
    return FileResponse(
        str(_PUBLIC / "favicon.ico"),
        media_type="image/x-icon",
        headers={"Cache-Control": "no-cache, must-revalidate"},
    )


# The auth middleware gates both: neither is in _AUTH_PUBLIC_PATHS.
app.mount("/src", MinifiedStaticFiles(directory=str(_SRC)), name="src")
app.mount("/vendor", StaticFiles(directory=str(_VENDOR)), name="vendor")
