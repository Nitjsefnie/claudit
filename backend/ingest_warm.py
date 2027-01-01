"""Warm default response-cache views after ingest or restart.

Keep warming outside ingest's size-gate ceiling; ingest re-exports
warm_common and WARM_RANGES for callers and test patch seams."""
from __future__ import annotations

import logging

from backend.env_config import getenv
from backend import api, cache, db, flags
from backend.api_flag_gate import endpoint_enabled
from backend.api_ctx_growth import context_growth_traces
from backend.api_context_impact import context_impact
from backend.api_dashboard import dashboard
from backend.api_errors import api_errors
from backend.api_web_metrics import web_metrics_readout

log = logging.getLogger("claudit.ingest")

WARM_RANGES = tuple(cache.opened_ranges)
WARM_DAYS = 14


def _lately_opened() -> list[str]:
    """The presets a request named in the last WARM_DAYS days.

    A preset without a row counts as opened now: a new deployment warms all."""
    opened = [rng for rng, named in cache.opened_ranges.items() if named]
    with db.viz_conn() as c:
        c.execute("INSERT INTO opened_range AS o (rng) SELECT unnest(%s::text[]) "
                  "ON CONFLICT (rng) DO UPDATE SET opened_at = now() WHERE o.rng = ANY(%s)",
                  (list(WARM_RANGES), opened))
        lately = {rng for (rng,) in c.execute(
            "SELECT rng FROM opened_range WHERE opened_at > now() - make_interval(days => %s)",
            (WARM_DAYS,)).fetchall()}
        c.commit()
    cache.opened_ranges.update(dict.fromkeys(opened, False))
    return [rng for rng in WARM_RANGES if rng in lately]


def warm_common() -> None:
    """Warm default response-cache views at startup and after each ingest.

    Ingest rewrites leave database buffers cold; restart also empties the
    response cache. Warming keeps the first visitor from paying both.

    Warm only unfiltered defaults: endpoint × range × project × model is
    too large to precompute and would evict itself. Use the background
    pool so ingest returns immediately. Tests disable CLAUDIT_WARM_CACHE
    to prevent queries outliving the database fixture and racing teardown."""
    if getenv("CLAUDIT_WARM_CACHE", "1").lower() in ("0", "false", "no"):
        return

    # /api/models has no range: warm its one key per ingest to avoid a
    # GROUP BY on every page open.
    if endpoint_enabled("/api/models", flags.CONFIG):
        cache.warm(api.list_models)
    targets = (
        ("/api/dashboard", dashboard),
        ("/api/context-growth/traces", context_growth_traces),
        ("/api/activity-heatmap", api.activity_heatmap),
        ("/api/tool-usage", api.tool_usage),
        ("/api/tool-error-rate", api.tool_error_rate),
        ("/api/reply-latency", api.reply_latency),
        ("/api/web-metrics", web_metrics_readout),
        ("/api/projects", api.list_projects),
        ("/api/context-impact", context_impact),
        ("/api/api-errors", api_errors),
    )
    ranges = _lately_opened()
    for rng in ranges:
        for path, target in targets:
            if endpoint_enabled(path, flags.CONFIG):
                # The Overview's own request: its Burn Rate panel draws the costliest sessions.
                cache.warm(target, rng=rng, **({"sort": "cost"} if target is dashboard else {}))
    log.info("warm_common: queued %d range(s)", len(ranges))
