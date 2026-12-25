#!/usr/bin/env python3
"""Refresh src/pricing.json's OpenRouter provider rates (SV-RATE-REFRESH).

Each run rewrites log-backed histories from the complete listed-pricing
log through detection, overlays sampled search/context history and merges
identical dated states. First-seen rows keep the HISTORY_FLOOR import.
Unjoined hosts stay append-only at detection with alternation. Repriced
history or an append bumps backend/constants.py's PRICING_VERSION by one
(reprice, not reparse) and moves provider_rates_fetched. Quiet runs write
nothing; annotation/grouping-only drift stays untouched with a notice.
Hand corrections also require a human commit and bump.

Only the account's data-region endpoints count (tag_region). Weekly
pricing.overrides become the entry's schedule. The top-level price is its
default only outside every window; inside one it is that window's price.
Endpoint selection (resolution shapes, automatic rules) lives in
refresh_selection.py and refresh_selection_rules.py; tag/region
normalisation and whole-week schedule coverage in refresh_prices.py.
These refuse the host or model they concern, which appends nothing:
- multiple in-region prices unresolved by a pin or the maintained automatic
  rules in refresh_selection_rules.py;
- a malformed resolution or active cheapest twins whose identities differ
  beyond a recorded ignore, or whose price order ties or flips;
- a price or override kind this script does not model, or a response
  shape it does not recognise. Web-search rates are sampled separately
  from the token price log and stored as a per-search rate. A
  `min_prompt_tokens` band, the modelled override exception, yields
  its meter factors, never a window or row rate; a key without
  vendor_host takes the band set its selected hosts share as its meter;
- a host seen for the first time while the fetch falls inside one of its
  schedule's windows, unless its schedule covers the whole week: then no
  record is priced by the entry default and it starts as the listed top-level
  price; otherwise that price is a window price and the next fetch outside
  every window starts the row;
- an empty endpoint list naming no model id, or none in the region;
  naming any id, or a 404 for a cataloged id, is unserved: a notice,
  rows kept; every model unserved is refused. A model gone from
  /api/v1/models is a delisting: skipped, row kept. A readable catalog
  overrides recorded delistings; an unreadable one uses them.

Refusals keep rows untouched and exit 1; other moves publish before exiting
1. A model the fetch deadline cut is deferred: rows kept, a stderr line, no
notice; red only if no endpoints read finished. An entry with no
vendor_host has no first-party anchor, so a host it cannot price is a
notice, its row as stored; with no row, records through it resolve as if
no host were named. provider_rates_fetched keeps the later of its stored
instant and detection, so it never falls below a retained cutover. Sampled
timing collisions keep their notice. The manual backfill uses the same
history rewrite core.

The same run tracks the first-party vendor table (refresh_vendor_rates,
SV-VENDOR-RATES): an untracked catalog id under openrouter.vendor.prefixes
joins openrouter.models as {"id", "vendor_host"}, or {"id"} with no
first-party endpoint, with no rates: the next hourly provider pass prices
it. One report, one PRICING_VERSION bump, one commit.

pricing_notices.json beside the pricing document holds the last committing
run's full rendered notice set, suppressed lines included so none alternates
back, plus an unread model's or host's recorded lines, which the report
renders; a held line is omitted, a new or changed one shows. Missing,
unreadable or malformed files suppress nothing.

The vanished-host set and sampled classifications stay out of commit
messages; stdout keeps both blocks. A committing run records those, an
unread model's recorded ones, an unread host's sampled one and skipped
delisted ids in the same file.

    python3 scripts/ci/refresh_provider_rates.py [--dry-run] [--commit-msg FILE]
"""
from __future__ import annotations

import http.client
import json
import sys
import urllib.error
from dataclasses import dataclass, field, replace
from functools import partial
from itertools import combinations
from typing import Callable
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))
# pylint: disable=wrong-import-position
sys.path.insert(0, str(Path(__file__).resolve().parent))
import refresh_logrun  # noqa: E402
import refresh_meters  # noqa: E402
import refresh_pricelog  # noqa: E402
from refresh_pricelog import (FetchEndpoints as Fetch, FetchLog, FetchModels)  # noqa: E402
from refresh_common import (bump_pricing_version,  # noqa: E402
                            detection_stamp, sources as _sources)
from refresh_report import (arguments as _arguments,  # noqa: E402
                            commit_message, notice_lines, notice_raws, renamed,
                            report, sampled_state, vanished_state,
                            vendor_report, UNSERVED_NOTICE)
from refresh_prices import RefreshError  # noqa: E402
from refresh_selection import Listing, listed_rows  # noqa: E402
from refresh_selection_rules import Unserved, empty_on_404  # noqa: E402
import refresh_vendor_rates  # noqa: E402
from refresh_provider_history import FUTURE_DATED, Move, _append, _occurrences  # noqa: E402
from refresh_provider_history_logged import _append_logged  # noqa: E402
from backend import pricing  # noqa: E402
from backend.pricing_document import (  # noqa: E402
    effective_rates, expand_pricing_doc, serialize_pricing_doc)

PRICING_JSON = REPO_ROOT / "src" / "pricing.json"
CONSTANTS_PY = REPO_ROOT / "backend" / "constants.py"
RATE_FIELDS = pricing.RATE_FIELDS
_DEADLINE = refresh_pricelog.refresh_fetch_deadline.FetchDeadlineError
_POOL = refresh_pricelog.refresh_prefetch


def _scales_alike(listing: Listing) -> bool:
    """Whether every window is the default times one factor per window,
    which keeps the read-time fold's Token Breakdown split exact
    (SV-RATE-DATA)."""
    for window in listing.schedule or []:
        pairs = [(Decimal(repr(listing.rates[f])), Decimal(repr(window["rates"][f])))
                 for f in RATE_FIELDS]
        if all(base == 0 for base, _ in pairs):
            if any(rate != 0 for _, rate in pairs):
                return False
        elif any(b1 * r2 != b2 * r1 for (b1, r1), (b2, r2) in combinations(pairs, 2)):
            return False
    return True


class Deferred(RefreshError):
    pass


def _fetch(fetch: Fetch, model: str, source: object) -> object:
    if not isinstance(source, dict) or not isinstance(source.get("id"), str):
        raise RefreshError(f"{model}: openrouter entry needs an 'id'")
    try:
        return fetch(source["id"])
    except (urllib.error.URLError, http.client.HTTPException, OSError,
            ValueError) as exc:
        failure = Deferred if isinstance(exc, _DEADLINE) else RefreshError
        raise failure(f"{model}: fetching {source['id']} failed: {exc}") from exc


@dataclass
class Result:
    doc: dict
    moves: list[Move]
    vanished: list[tuple[str, str]]
    refusals: list[str]
    notices: list[str]
    sampled: dict[str, dict[str, str]]
    delisted: set[str] = field(default_factory=set)
    deferred: list[str] = field(default_factory=list)
    fetched: int = 0
    unread: list[str] = field(default_factory=list)
    unread_hosts: list[tuple[str, str]] = field(default_factory=list)
    meters: list[tuple[str, tuple]] = field(default_factory=list)


@dataclass
class ModelResult:
    moves: list[Move]
    vanished: list[tuple[str, str]]
    refusals: list[str]
    notices: list[str]
    sampled: dict[str, str]
    deferred: list[str] = field(default_factory=list)
    fetched: bool = True
    read: bool = True
    refused_hosts: list[str] = field(default_factory=list)
    meters: list[tuple[str, tuple]] = field(default_factory=list)


@dataclass(frozen=True)
class RefreshContext:
    doc: dict
    fetch: Fetch
    region: str | None
    stamp: str
    at: datetime


@dataclass
class ListedModel:
    payload: object
    rows: dict[str, Listing]
    refused: dict[str, str]
    notices: list[str]
    untracked: dict[str, str]
    meters: list = field(default_factory=list)


def _same_rates(left: dict, right: dict) -> bool:
    left_rates, right_rates = effective_rates(left), effective_rates(right)
    return all(round(float(left_rates[field]), 10) == round(float(right_rates[field]), 10)
               for field in RATE_FIELDS)


def _listed_model(context: RefreshContext, model: str, source: dict, payload: object,
                  hosts: dict, notices: list[str]) -> ListedModel:
    rows, refused, notices, untracked = listed_rows(
        model, payload, context.region, source.get("resolve", {}),
        {host: effective_rates(_occurrences(history, f"{model} via {host}")[-1])
         for host, history in hosts.items()}, context.at, notices, "vendor_host" not in source)
    return ListedModel(payload, rows, refused, notices, untracked,
                       refresh_meters.provider_meter(context.doc, model, source, rows, untracked))


def _delisted(source: dict, catalog: set[str] | None,
              known_delisted: frozenset[str]) -> bool:
    model_id = source.get("id")
    return isinstance(model_id, str) and (
        model_id not in catalog if catalog is not None else model_id in known_delisted)


def _refresh_model(context: RefreshContext, model: str, source: dict,
                   read: refresh_pricelog.LogRead, fetched: Callable[[], object]) -> ModelResult:
    """Refresh one model, keeping refusals local to it; an entry with no
    vendor_host turns host refusals into notices (module docstring)."""
    hosts = context.doc["providers"].setdefault(model, {})
    notices: list[str] = []
    try:
        payload = fetched()
    except Deferred as exc:
        return ModelResult([], [], [], [], {}, [str(exc)], fetched=False, read=False)
    except RefreshError as exc:
        return ModelResult([], [], [str(exc)], [], {}, fetched=False, read=False)
    try:
        listed = _listed_model(context, model, source, payload, hosts, notices)
    except Unserved:
        return ModelResult([], [], [], [
            f"{model} ({source['id']}): {UNSERVED_NOTICE}; rows kept, not refreshed"], {})
    except RefreshError as exc:
        return ModelResult([], [], [str(exc)], notices, {}, read=False)
    deferred_notices: list[str] = []
    logged = refresh_logrun.classify_log_rows(
        model, listed.payload, listed.rows, hosts, read, context.region,
        source.get("resolve", {}),
        partial(_append_logged, deferred_notices=deferred_notices),
        _same_rates, context.at)
    moves = logged.moves + _append(
        model, hosts, logged.sampled_rows, context.stamp, context.at, listed.notices)
    notices = listed.notices + list(listed.untracked.values()) + logged.notices
    notices += deferred_notices
    notices += [f"non-uniform schedule: Token Breakdown split is approximate "
                f"for {model} via {move.host}"
                for move in moves if not _scales_alike(move.new)]
    vanished = [(model, host) for host in hosts
                if host not in listed.rows and host not in listed.refused
                and host not in listed.untracked]
    refused = list(listed.refused.values())
    if "vendor_host" not in source:
        notices += [f"{message}; the host was left untouched" for message in refused]
        refused = []
    return ModelResult(moves, vanished, refused + logged.refusals, notices, logged.sampled,
                       refused_hosts=[*listed.refused, *listed.untracked], meters=listed.meters)


def refresh(doc: dict, fetch: Fetch, stamp: str,
            fetch_models: FetchModels | None = None,
            fetch_log: FetchLog | None = None,
            known_delisted: frozenset[str] = frozenset()) -> Result:
    """Rewrite log-backed histories and sample the rest."""
    try:
        pricing.load_tables(doc)
    except ValueError as exc:
        raise RefreshError(f"the source file would not load: {exc}") from exc
    source_doc = expand_pricing_doc(doc)
    tracked, region = _sources(source_doc)
    logs, catalog = refresh_pricelog.read_logs(tracked, fetch_models, fetch_log)
    context = RefreshContext(
        source_doc, fetch if catalog is None else empty_on_404(fetch), region, stamp,
        datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc))
    result = _refresh_models(context, tracked, logs, catalog, known_delisted)
    # The loaders' own rules, run on what would be written, including the
    # stored fetch stamp bounding every retained entry.
    try:
        pricing.load_tables(result.doc)
    except ValueError as exc:
        raise RefreshError(f"the refreshed file would not load: {exc}") from exc
    return result


def _refresh_models(context: RefreshContext, tracked: dict,
                    logs: dict, catalog: set[str] | None,
                    known_delisted: frozenset[str]) -> Result:
    result = Result(context.doc, [], [], [], [], {})
    live = [model for model, source in tracked.items() if not _delisted(source, catalog, known_delisted)]
    payloads = _POOL.prefetch(lambda model: _fetch(context.fetch, model, tracked[model]),
                              _POOL.rotated(live, context.stamp))
    for model, source in tracked.items():
        # Fetch every non-delisted model even after one is refused.
        if _delisted(source, catalog, known_delisted):
            result.delisted.add(source["id"])
            reason = (" (catalog unreadable; last recorded as delisted)"
                      if catalog is None else "")
            result.notices.append(
                f"{model} ({source['id']}): delisted from OpenRouter's catalog; "
                f"row kept, not fetched{reason}")
            continue
        outcome = _refresh_model(context, model, source, logs[model], payloads[model])
        result.moves += outcome.moves
        result.meters += outcome.meters
        result.vanished += outcome.vanished
        result.refusals += outcome.refusals
        result.notices += outcome.notices
        result.sampled[model] = outcome.sampled
        result.deferred += outcome.deferred
        result.fetched += outcome.fetched
        result.unread += [] if outcome.read else [model]
        result.unread_hosts += [(model, host) for host in outcome.refused_hosts]
    if len(live) > 1 and sum(UNSERVED_NOTICE in line for line in result.notices) == len(live):
        result.refusals.append("every listed model reads as unserved; read as a broken endpoints fetch")
    if result.moves:
        result.doc["provider_rates_fetched"] = max(
            result.doc["provider_rates_fetched"], context.stamp,
            key=datetime.fromisoformat)
    return result


def _refusals(result: Result, outcome) -> list[str]:
    """Both passes' refusals."""
    return result.refusals + (outcome.refusals if outcome is not None else [])


def _moved(result: Result, outcome) -> bool:
    """Either pass moved, a provider meter included."""
    return bool(result.moves or result.meters or (outcome is not None and outcome.moves))


def _deferred(result: Result, outcome) -> list[str]:
    """Both passes' reads the deadline cut."""
    return result.deferred + (outcome.deferred if outcome is not None else [])


def _notices_path(pricing_path: Path) -> Path:
    """The last committing run's state, beside its pricing document."""
    return pricing_path.with_name("pricing_notices.json")


def _recorded(pricing_path: Path) -> dict:
    try:
        state = json.loads(_notices_path(pricing_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def _published_values(pricing_path: Path, key: str) -> frozenset[str]:
    """Read string entries from a list in the last committing run's state."""
    carried = _recorded(pricing_path).get(key)
    if not isinstance(carried, list):
        return frozenset()
    return frozenset(line for line in carried if isinstance(line, str))


def _kept(recorded: dict, key: str, kind: type, unread: list[str]) -> dict:
    """Unread models' `key` entries, in written shape."""
    table = recorded.get(key)
    table = table if isinstance(table, dict) else {}
    return {model: entry for model in unread if isinstance(entry := table.get(model, ()), kind)
            and all(isinstance(v, str) for v in (entry.values() if isinstance(entry, dict) else entry))}


def _naming(raws: list[str], names: list[str], tails: tuple[str, ...] = (" via ", " (", ": ")) -> list[str]:
    return [raw for raw in raws if any(f" {name}{tail}" in f" {raw}" for name in names for tail in tails)]


def _write_state(pricing_path: Path, result: Result, outcome) -> None:
    """Record notices, delisted ids and standing vanished/sampled state."""
    recorded, renames = _recorded(pricing_path), outcome.renames if outcome is not None else {}
    sampled, vanished = ({renames.get(model, model): entry for model, entry in _kept(recorded, key, kind, result.unread).items()}
                         for key, kind in (("sampled", dict), ("vanished", list)))
    hosts = _kept(recorded, "sampled", dict, [model for model, _ in result.unread_hosts])
    for model, host in result.unread_hosts:
        if host in hosts.get(model, {}):
            result.sampled.setdefault(renames.get(model, model), {})[host] = hosts[model][host]
    _notices_path(pricing_path).write_text(
        json.dumps({"delisted": sorted(result.delisted),
                    "notices": sorted(set(_carried_notices(result, outcome))),
                    "sampled": sampled_state({**result.sampled, **sampled}),
                    "vanished": vanished_state(result.vanished + [
                        (model, host) for model, hosts in vanished.items() for host in hosts])},
                   indent=2, sort_keys=True)
        + "\n", encoding="utf-8", newline="\n")


def _carry(result: Result, outcome, recorded: list[str]) -> None:
    tails, left = (": ", "; ", " ("), "; the host was left untouched"
    hosts = [[f"{model} via {host}"] for model, host in result.unread_hosts]
    restated = [any(raw.endswith(left) for raw in _naming(result.notices, name, tails)) for name in hosts]
    result.notices += _naming(recorded, result.unread) + [
        raw for name, fresh in zip(hosts, restated) for raw in _naming(recorded, name, tails) if not (fresh and raw.endswith(left)) or raw.endswith(FUTURE_DATED)]
    if outcome is not None:
        prefixes = result.doc["openrouter"].get("vendor", {}).get("prefixes", [])
        outcome.notices += [raw for raw in recorded if (name := raw.partition(": ")[0]) in outcome.unread or not outcome.walked
                            and " " not in name and name.partition("/")[0] in prefixes]


def _carried_notices(result: Result, outcome) -> list[str]:
    """Every notice line this run carries, shown and suppressed alike."""
    lines = notice_lines(result.notices)
    return lines + (notice_lines(outcome.notices) if outcome is not None else [])


def _report_body(stamp: str, result: Result, outcome, previous,
                 *, standing: bool = True) -> str:
    """The provider report, with the vendor section appended when it has
    a line to show; ``previous`` drops a notice line already published,
    ``standing=False`` drops the vanished/sampled blocks for the commit body."""
    body = report(stamp, result, result.doc["openrouter"]["models"], previous,
                  standing=standing)
    vendor = vendor_report(stamp, outcome, previous, idle=None) if outcome is not None else ""
    return f"{body}\n\n{vendor}" if vendor else body


def main(argv: list[str] | None = None, *, fetch: Fetch = refresh_pricelog.fetch_endpoints,
         fetch_models: FetchModels = refresh_pricelog.fetch_models,
         fetch_log: FetchLog = refresh_pricelog.fetch_listed_pricing,
         now: datetime | None = None, pricing_path: Path = PRICING_JSON,
         constants_path: Path = CONSTANTS_PY,
         vendor: Callable | None = refresh_vendor_rates.vendor_pass) -> int:
    args = _arguments(argv)
    stamp = detection_stamp(now or datetime.now(timezone.utc))
    try:
        result = refresh(json.loads(pricing_path.read_text(encoding="utf-8")), fetch, stamp,
                         fetch_models, fetch_log, _published_values(pricing_path, "delisted"))
        # The vendor pass runs on the provider pass's own document, after its
        # loader validation; it validates the would-be file again itself.
        outcome = (vendor(result.doc, fetch_models, fetch)
                   if vendor is not None else None)
        if outcome is not None:
            result.moves = [replace(move, model=outcome.renames.get(move.model, move.model))
                            for move in result.moves]
            result.vanished = [(outcome.renames.get(model, model), host)
                               for model, host in result.vanished]
            result.meters = [(outcome.renames.get(model, model), bands) for model, bands in result.meters]
            result.sampled = {outcome.renames.get(model, model): hosts
                              for model, hosts in result.sampled.items()}
        constants = constants_path.read_text(encoding="utf-8")
        if _moved(result, outcome):
            constants = bump_pricing_version(constants)
    except RefreshError as exc:
        refresh_pricelog.refresh_fetch_deadline.report_deadline("refresh_provider_rates")
        print(f"refresh_provider_rates: {exc}", file=sys.stderr)
        refresh_pricelog.refresh_fetch_deadline.report_budget("refresh_provider_rates")
        return 1
    # Read before this run rewrites it.
    previous = _published_values(pricing_path, "notices")
    _carry(result, outcome, notice_raws(sorted(previous)))
    if outcome is not None and outcome.renames:  # _carry matches the old keys
        result.notices = renamed(result.notices, outcome.renames)
        previous |= set(notice_lines(renamed(notice_raws(sorted(previous)), outcome.renames)))
    print(_report_body(stamp, result, outcome, previous))
    if _moved(result, outcome) and not args.dry_run:
        pricing_path.write_text(serialize_pricing_doc(result.doc),
                                encoding="utf-8", newline="\n")
        constants_path.write_text(constants, encoding="utf-8", newline="\n")
        _write_state(pricing_path, result, outcome)
        if args.commit_msg:
            args.commit_msg.write_text(
                commit_message(result,
                               _report_body(stamp, result, outcome, previous,
                                            standing=False),
                               outcome), encoding="utf-8",
                newline="\n")
    refresh_pricelog.refresh_fetch_deadline.report_deadline("refresh_provider_rates")
    sys.stderr.writelines(
        f"refresh_provider_rates: {line}\n" for line in _refusals(result, outcome)
        + [f"{d}; deferred to the next run" for d in _deferred(result, outcome)])
    refresh_pricelog.refresh_fetch_deadline.report_budget("refresh_provider_rates",
                                                          len(_deferred(result, outcome)))
    return int(bool(_refusals(result, outcome))
               or (bool(_deferred(result, outcome)) and not result.fetched))


if __name__ == "__main__":
    pricing.bind_tables()
    sys.exit(main())
