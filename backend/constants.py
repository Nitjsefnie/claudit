"""Shared constants. Imports no backend module, so any may import it."""
from __future__ import annotations

from pathlib import Path

# The bucket widths whose percentiles are stored. Not 300, of the 24h view: a row per 5
# minutes of all history would serve one day.
LATENCY_BUCKETS = (3600, 21600, 43200, 86400)
# Above this many days a range is drawn in weeks, so that no answer outgrows the
# charts. Their percentiles are stored once the history is nearly that long.
WEEK_S = 604800
MAX_DAYS = 1000

# By fresh + cache_creation + cache_read; the last bucket is open-ended. Equal widths, since
# logarithmic ones would leave a few broad bars where most is spent. The edges are in stored
# rows, as LATENCY_BUCKETS are: a change needs a rollup rebuild, no reparse.
CTX_BUCKET_WIDTH = 50_000
CTX_BUCKET_MAX = 1_000_000

# A larger context is a cumulative counter, no request: this is twice the largest published
# window. Such a row stays out of the ctx_turns trace only, whose axis it would stretch until
# every other line is flat; it is still stored and priced.
MAX_PLAUSIBLE_CTX = 2 * CTX_BUCKET_MAX


def ctx_bucket(ctx_tokens: int) -> int:
    """The bucket's lower edge. ingest.rebuild_ctx_cost_rollup() has the same in SQL."""
    if ctx_tokens >= CTX_BUCKET_MAX:
        return CTX_BUCKET_MAX
    if ctx_tokens <= 0:
        return 0
    return (ctx_tokens // CTX_BUCKET_WIDTH) * CTX_BUCKET_WIDTH


def _read_version() -> str:
    """The root VERSION file's line; "unknown" in a deploy without it, so that /health answers."""
    try:
        text = (Path(__file__).resolve().parent.parent / "VERSION").read_text(
            encoding="utf-8"
        )
    except OSError:
        return "unknown"
    return text.strip() or "unknown"


VERSION = _read_version()


# Version of the rate data and of the flags stored with a price. A bump prices the stored
# rows again: cost, long_context, meter factors and web-search cost at the row's rate, with
# request_fee_usd back to NULL. It fetches nothing; PARSER_VERSION is for the parser.
PRICING_VERSION = "2348"

# Bump when a rollup's SQL changes meaning: it forces one complete rebuild, no reparse.
DERIVED_STATE_VERSION = "15"

# Bump when ingest._fetch_marker reads a project.json differently: a lane_markers row of
# another version is fetched again.
MARKER_READER_VERSION = "1"

# The role of a file that records none; the fallback type of a dispatch.
DEFAULT_AGENT_TYPE = "general-purpose"

#: How Cost by Agent Type names a main file that records no role.
MAIN_SESSION_TYPE = "main session"

INTERRUPT_MARKER = "[Request interrupted by user"

# The service's stop budget, in seconds. systemd kills the process at TimeoutStopSec, and
# all of this must fit before it:
#
#     graceful  ->  render reap  ->  bounded ingest wait  ->  row close + tail
#
# A term that takes more than its share leaves the ingest_runs row open. The numbers follow
# examples/claudit.service, and tests/test_shutdown_budget.py holds the two together.
SHUTDOWN_GRACEFUL_S = 5.0
SHUTDOWN_STOP_BUDGET_S = 10.0
SHUTDOWN_TEARDOWN_S = SHUTDOWN_STOP_BUDGET_S - SHUTDOWN_GRACEFUL_S
# For the fallback's UPDATE of one row and the tail.
SHUTDOWN_MARGIN_S = 1.5
# For ALL children together: a bound for each would multiply. SIGKILL ends them at once; this
# is for a wedged one, which the service's stop kills anyway.
SHUTDOWN_RENDER_REAP_S = 1.5
# What is left for the run to unwind; past it the fallback closes its row as aborted.
SHUTDOWN_RUN_WAIT_S = (SHUTDOWN_TEARDOWN_S - SHUTDOWN_MARGIN_S
                       - SHUTDOWN_RENDER_REAP_S)

INGEST_JOB = "ingest"
INGEST_INTERVAL_S = 3600
