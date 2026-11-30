#!/usr/bin/env python3
"""Track the first-party vendor table from OpenRouter's catalog (SV-VENDOR-RATES).

Runs inside refresh_provider_rates.main(): one report, bump and commit.
`openrouter.vendor.prefixes` configures namespaces, shared with loaders and
bare-id resolution. Only catalog entries declaring exactly `["text"]` in
`architecture.output_modalities` reach selection and auto-add.

Namespace rekeys follow SV-VENDOR-RATES.

A catalog id under a listed prefix whose derived key is not yet tracked is
ADDED to openrouter.models as ``{"id": <catalog id>, "vendor_host":
<providerName of the selected endpoint>}``. With no first-party endpoint
it is added as ``{"id": <catalog id>}`` unless that id is already tracked
or the key is a models-table key: no second key. The pass WRITES NO RATES:
the NEXT run's provider pass carries its rows, so a new model prices
nothing for one run by design. An already-tracked key keeps its id and
vendor_host. Its listing controls the grouped meter membership, threshold,
per-model factors, and model-wide context_length when vendor endpoints agree.

The vendor's own endpoint is selected refusing rather than guessing:

- the BARE namespace tag is preferred over service tiers and quantizations;
- no pin or bare tag: the provider path's unique-quantization rule takes
  the one quantization endpoint beside only service tiers, and reports it;
- otherwise every vendor-prefix endpoint must agree on one price —
  Moonshot lists ``moonshotai/mxfp4`` (one endpoint), Z.ai mostly
  ``z-ai/fp8`` — and two prices refuse; a {"tag": ...} pin recorded in
  openrouter.vendor.resolve.<derived key> (with a why) takes that endpoint
  and narrows first;
- no vendor-prefix endpoint at all: the model, served only by third-party
  hosts, is tracked without vendor_host; a tracked entry stands untouched.

Unmodelled first-party data refuses its model, left untouched.
Unreadable catalogs, unserved models and unpriced routers are notices; a
read the fetch deadline cut is deferred to the next run. Stale tags report
and select unpinned; malformed pins, ambiguous prices and broken endpoint
fetches refuse:

- a pricing key outside PRICED at a nonzero price, or a web_search value
  that is not a finite non-negative USD-per-search decimal string;
- a weekly schedule combined with a long-context band: a window price
  cannot establish the meter's factors;
- a long-context band with multiple bands, a threshold that is not positive,
  missing input/output prices, an unsupported band kind, or UTC fields.
  A min_prompt_tokens band yields its factors from the listing, folds its
  threshold/factors into the matching long_context_meters group, and
  contributes no rates.

Vendor-tracked meter membership, thresholds and factors follow the listing;
non-vendor keys stand untouched. Bands add members with tracked entries,
absent bands remove them, and threshold moves create/delete groups as needed.
These moves bump the version: reprice re-derives records_price.long_context,
and meter entries move its rate fingerprint. Quiet runs write nothing.

    python3 scripts/ci/refresh_vendor_rates.py [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))
# pylint: disable=wrong-import-position
sys.path.insert(0, str(Path(__file__).resolve().parent))
from refresh_prices import (MIN_PROMPT_TOKENS as _MIN_PROMPT,  # noqa: E402
                            PRICED, TOKEN_PRICED, RefreshError, Untracked,
                            entry_schedule, is_zero, metered_band, rates_of)
from refresh_report import UNSERVED_NOTICE, vendor_report  # noqa: E402
from refresh_selection import Listing  # noqa: E402
from refresh_selection_rules import (Unserved, active_pin, listed_endpoints,  # noqa: E402
                                     price_groups, unique_quantization)
from refresh_vendor_keys import rekey, validate  # noqa: E402
import refresh_pricelog  # noqa: E402
from backend import pricing  # noqa: E402
from backend.pricing_document import expand_pricing_doc  # noqa: E402

PRICING_JSON = REPO_ROOT / "src" / "pricing.json"
_DEADLINE = refresh_pricelog.refresh_fetch_deadline.FetchDeadlineError


@dataclass
class VendorMove:
    """One tracked-table move: a rekey, a new entry (an auto-add), a membership
    fold, or a meter write — the pass writes no rates."""
    id: str
    key: str
    added: bool = False
    membership: str = ""  # "+" joined a group, "-" left, "" untouched
    meter: dict | None = None  # full effective meter when the move changes it
    context_length: int | None = None
    rekeyed: str = ""  # previous key when the move strips a tracked prefix


@dataclass
class VendorOutcome:
    moves: list[VendorMove] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)
    refusals: list[str] = field(default_factory=list)
    renames: dict[str, str] = field(default_factory=dict)
    deferred: list[str] = field(default_factory=list)
    fetched: int = 0
    unread: list[str] = field(default_factory=list)
    walked: bool = True


def derive_key(catalog_id: str) -> str:
    """The tracked-table key a catalog id derives: the slug, dot-folded —
    ``openai/gpt-5.5`` → ``gpt-5-5``, the same normalisation resolve()
    applies to a transcript naming the bare first-party id (the dots are
    the vendor's spelling). Prefix parity is a bare-id claim: a transcript
    spelling the vendor prefix is OpenRouter provider-row traffic, priced
    by that table by design."""
    return catalog_id.partition("/")[2].replace(".", "-").lower()


def catalog_ids(catalog: object, doc: dict, notices: list[str]) -> list[str]:
    """The sorted vendor-prefixed ids that declare exactly text output.

    The prefix list is config — ``openrouter.vendor.prefixes`` — which the
    loaders validate; a malformed one here refuses the would-be file.
    Router entries with no price of their own are skipped with a notice
    before fetching endpoints.
    """
    prefixes = ((doc.get("openrouter") or {}).get("vendor") or {}).get("prefixes")
    if not isinstance(prefixes, list) or not all(isinstance(p, str) for p in prefixes):
        raise RefreshError(
            "openrouter.vendor.prefixes is not a list of namespace strings")
    data = catalog.get("data") if isinstance(catalog, dict) else None
    if not isinstance(data, list):
        raise RefreshError("models response has no data list")
    ids = []
    for item in data:
        if not (isinstance(item, dict) and isinstance(item.get("id"), str)
                and ":" not in item["id"]
                and item["id"].partition("/")[0] in prefixes
                and isinstance(item.get("architecture"), dict)
                and item["architecture"].get("output_modalities") == ["text"]):
            continue
        price = item.get("pricing")
        if (item["architecture"].get("tokenizer") == "Router"
                and isinstance(price, dict)
                and price.get("prompt") == "-1" and price.get("completion") == "-1"):
            notices.append(f"{item['id']}: a router with no price of its own; skipped")
            continue
        ids.append(item["id"])
    return sorted(ids)


def _split_overrides(price: dict, where: str) -> tuple[list, list]:
    """A price's overrides as (band overrides, weekly windows). An unknown
    kind, or a band mixed with utc fields, refuses the vendor listing."""
    overrides = price.get("overrides")
    if overrides in (None, []):
        return [], []
    if not isinstance(overrides, list) or not all(isinstance(o, dict) for o in overrides):
        raise RefreshError(f"{where}: pricing.overrides is not a list of windows")
    bands, weekly = [], []
    for override in overrides:
        if _MIN_PROMPT in override:
            if set(override) & {"utc_days", "utc_start", "utc_end"}:
                raise Untracked(f"{where}: a band and utc fields on one "
                                "override is not modelled")
            bands.append(override)
            continue
        unknown = set(override) - {
            "utc_days", "utc_start", "utc_end", *TOKEN_PRICED}
        if unknown:
            raise Untracked(f"{where}: override kind not modelled: {sorted(unknown)}")
        weekly.append(override)
    return bands, weekly


def _listing(model_id: str, endpoint: object
             ) -> tuple[dict, dict | None, str]:
    """One endpoint as (five rates, meter entry or None, provider_name).
    The rates only distinguish two same-namespace endpoints; they are
    never written. An unmodelled shape refuses the add or fold."""
    if not (isinstance(endpoint, dict) and isinstance(endpoint.get("tag"), str)
            and isinstance(endpoint.get("pricing"), dict)):
        raise RefreshError(f"{model_id}: unrecognised endpoint shape")
    provider = endpoint.get("provider_name")
    if not (isinstance(provider, str) and provider):
        raise RefreshError(f"{model_id}: endpoint names no provider")
    where = f"{model_id} via {endpoint['tag']!r}"
    price = endpoint["pricing"]
    for key, value in price.items():
        if (key not in (*PRICED, "discount", "overrides")
                and not is_zero(value)):
            raise Untracked(f"{where}: pricing {key} {value!r} is not modelled")
    discount = price.get("discount", 0)
    if (not isinstance(discount, (int, float)) or isinstance(discount, bool)
            or discount >= 1
            or (isinstance(discount, float) and not math.isfinite(discount))):
        raise RefreshError(f"{where}: discount {discount!r} is not a fraction")
    rates = rates_of(price, where)
    bands, weekly = _split_overrides(price, where)
    if weekly and bands:
        raise Untracked(f"{where}: a weekly schedule with a long-context "
                        "band is not modelled")
    meter = metered_band(price, where, bands)
    return rates, meter, provider


def _choose(model_id: str, endpoints: list, pin: object, notices: list[str]
            ) -> tuple[dict, dict | None, str] | None:
    """The vendor's own endpoint's listing, refusing an ambiguous one.
    None means the vendor lists no first-party endpoint."""
    ns = model_id.partition("/")[0]
    mine = [e for e in endpoints
            if isinstance(e, dict) and isinstance(e.get("tag"), str)
            and e["tag"].partition("/")[0] == ns]
    if not mine:
        return None
    stale = None
    fallback = "one price remained; no rule was needed"
    if pin is not None:
        if (not isinstance(pin, dict) or not isinstance(pin.get("tag"), str)
                or not set(pin) <= {"tag", "why"} or "tag" not in pin):
            raise RefreshError(f"{model_id}: the resolve pin is a dict of a "
                               f"'tag' string and an optional 'why': {pin!r}")
        pin, stale = active_pin(model_id, pin, [e["tag"] for e in mine])
    notice_index = len(notices)
    if stale:
        notices.append(stale)
    if pin is not None:
        mine = [e for e in mine if e["tag"] == pin["tag"]]
    else:
        bare = [e for e in mine if e["tag"] == ns]
        fallback = (f"the bare-tag rule took the bare vendor endpoint {ns!r}"
                    if bare and len(bare) < len(mine) else fallback)
        mine = bare or mine
    listings = [_listing(model_id, e) for e in mine]
    if pin is None and not any(e["tag"] == ns for e in mine):
        resolved = _quantization_choice(model_id, mine, listings)
        if resolved is not None:
            if stale:
                notices[notice_index] += f"; rule-resolved past a stale pin; {resolved[1]}"
            else:
                notices.append(resolved[1])
            return listings[resolved[0]]
    distinct = {json.dumps(listing, sort_keys=True) for listing in listings}
    if len(distinct) > 1:
        tags = ", ".join(sorted({e["tag"] for e in mine}))
        raise RefreshError(
            f"{model_id}: the vendor lists {len(mine)} endpoints ({tags}) at "
            f"{len(distinct)} prices; record a pin in openrouter.vendor.resolve"
            f".{derive_key(model_id)}")
    if stale:
        notices[notice_index] += ("; rule-resolved past a stale pin; "
                                  f"selected {mine[0]['tag']!r}; {fallback}")
    return listings[0]


def _quantization_choice(model_id: str, mine: list, listings: list
                         ) -> tuple[int, str] | None:
    """Adapt vendor listings to the shared rule; schedule refusals fall back."""
    try:
        listed = [Listing(
            e["tag"], {key: e.get(key) for key in (
                "tag", "quantization", "context_length",
                "max_completion_tokens", "max_prompt_tokens")},
            listing[0], entry_schedule(e["pricing"], f"{model_id} via {e['tag']!r}"),
            Decimal(str(e["pricing"].get("discount", 0))))
            for e, listing in zip(mine, listings)]
    except RefreshError:
        return None
    resolved = unique_quantization(model_id, price_groups(listed))
    return (listed.index(resolved[0]), resolved[1]) if resolved is not None else None


def _select(model_id: str, fetch_endpoints, doc: dict, key: str,
            outcome: VendorOutcome):
    """The chosen listing, () with no first-party endpoint, or None when
    the pass moves on: the findings land in outcome."""
    try:
        payload = fetch_endpoints(model_id)
    except Exception as exc:  # a deadline cut defers; any other broken fetch refuses
        (outcome.deferred if isinstance(exc, _DEADLINE) else outcome.refusals).append(
            f"{model_id}: fetching its endpoints failed: {str(exc) or type(exc).__name__}")
        outcome.unread.append(model_id)
        return None
    outcome.fetched += 1
    try:
        endpoints = listed_endpoints(model_id, model_id, payload)
        selected = _choose(
            model_id, endpoints,
            ((doc.get("openrouter") or {}).get("vendor") or {}).get(
                "resolve", {}).get(key), outcome.notices)
        if selected is None:
            return ()
        contexts = [endpoint.get("context_length") for endpoint in endpoints
                    if isinstance(endpoint, dict) and isinstance(endpoint.get("tag"), str)
                    and endpoint["tag"].partition("/")[0] == model_id.partition("/")[0]]
        if any(not isinstance(value, int) or isinstance(value, bool)
               or not 0 < value <= 9007199254740991
               for value in contexts):
            raise RefreshError(f"{model_id}: context_length is not a positive integer")
        if len(set(contexts)) != 1:
            outcome.notices.append(f"{model_id}: vendor endpoints disagree on "
                                   "context_length; tracked entry left untouched")
            return None
        return (*selected, contexts[0])
    except Unserved:
        outcome.notices.append(f"{model_id}: {UNSERVED_NOTICE}; skipped")
    except Untracked as exc:
        outcome.refusals.append(str(exc))
    except RefreshError as exc:
        outcome.refusals.append(str(exc))
    return None


def _meter_model_key(entry: str | dict) -> str:
    """The model key in a grouped meter's string or multiplier shape."""
    return entry if isinstance(entry, str) else next(iter(entry))


def _meter_location(groups: list, key: str):
    """The group and member entry that currently carry `key`, if any."""
    for group in groups:
        for index, entry in enumerate(group["models"]):
            if _meter_model_key(entry) == key:
                return group, index, entry
    return None


def _fold_meter(groups: list, key: str, meter: dict | None) -> bool:
    """Add, move, or drop a model in the threshold groups.

    Global factors stay omitted from pricing.json; a group whose last model
    leaves is removed.
    """
    old = _meter_location(groups, key)
    if meter is None:
        if old is None:
            return False
        group, index, _entry = old
        del group["models"][index]
        if not group["models"]:
            groups.remove(group)
        return True

    threshold = meter["threshold"]
    factors = {}
    for multiplier_field, default in (
            ("input_mult", pricing.LONG_CONTEXT_INPUT_MULT),
            ("output_mult", pricing.LONG_CONTEXT_OUTPUT_MULT)):
        if meter[multiplier_field] != default:
            factors[multiplier_field] = meter[multiplier_field]
    entry = {key: factors} if factors else key
    if old is not None:
        old_group, old_index, old_entry = old
        if old_group["threshold"] == threshold:
            if old_entry == entry:
                return False
            old_group["models"][old_index] = entry
            return True
        del old_group["models"][old_index]
        if not old_group["models"]:
            groups.remove(old_group)

    group = next((item for item in groups
                  if item["threshold"] == threshold), None)
    if group is None:
        group = {"threshold": threshold, "models": []}
        groups.append(group)
    group["models"].append(entry)
    group["models"].sort(key=_meter_model_key)
    return True


def _one_model(doc: dict, groups: list, model_id: str,
               fetch_endpoints, outcome: VendorOutcome) -> None:
    """One catalog id's selection, auto-add or fold; findings land in
    outcome. An unmodelled listing refuses the run. A tracked key is never
    re-added, and its id/vendor_host stand untouched."""
    key = derive_key(model_id)
    selected = _select(model_id, fetch_endpoints, doc, key, outcome)
    if selected is None:
        return
    # setdefault, never `or {}`: an empty tracked table is falsy, and a
    # fresh dict here would drop the auto-add's write on the floor.
    tracked = (doc.get("openrouter") or {}).setdefault("models", {})
    if not selected:
        if not (key in tracked or key in doc.get("models", {})
                or any(entry.get("id") == model_id for entry in tracked.values())):
            tracked[key] = {"id": model_id}
            outcome.moves.append(VendorMove(model_id, key, added=True))
        return
    meter, context_length = selected[1], selected[3]
    metered = meter is not None
    was_metered = _meter_location(groups, key) is not None
    if key in tracked:
        context_changed = tracked[key].get("context_length") != context_length
        if context_changed:
            tracked[key]["context_length"] = context_length
        meter_changed = _fold_meter(groups, key, meter)
        membership = ("+" if metered and not was_metered else
                      "-" if not metered and was_metered else "")
        if membership or meter_changed or context_changed:
            outcome.moves.append(VendorMove(model_id, key,
                                            membership=membership, meter=meter,
                                            context_length=(context_length
                                                            if context_changed else None)))
        return
    tracked[key] = {"id": model_id, "vendor_host": selected[2],
                    "context_length": context_length}
    membership = ("+" if metered and not was_metered else
                  "-" if not metered and was_metered else "")
    _fold_meter(groups, key, meter)
    outcome.moves.append(VendorMove(model_id, key, added=True,
                                    membership=membership, meter=meter))


def _rekey(doc: dict, outcome: VendorOutcome) -> None:
    """Plan all namespace moves before mutating; refuse any colliding keys."""
    changes = rekey(doc)
    outcome.renames.update(changes)
    for key, bare in changes.items():
        outcome.moves.append(VendorMove(
            doc["openrouter"]["models"].get(bare, {}).get("id", key), bare, rekeyed=key))


def vendor_pass(doc: dict, fetch_models, fetch_endpoints) -> VendorOutcome:
    """One vendor pass over `doc` (mutated in place: tracked entries and
    grouped long_context_meters), returning the moves and what a human must
    read. An Untracked first-party shape refuses the run.
    An unreadable catalog, an unserved model and an unpriced router
    produce notices."""
    outcome = VendorOutcome()
    _rekey(doc, outcome)
    try:
        ids = catalog_ids(fetch_models(), doc, outcome.notices)
    except Exception as exc:  # an unreadable catalog skips the catalog walk
        if isinstance(exc, _DEADLINE):
            outcome.deferred.append(f"vendor catalog walk: {exc}")
            outcome.walked = False
        else:
            outcome.notices.append(
                f"vendor catalog walk skipped: the catalog is unreadable "
                f"({str(exc) or type(exc).__name__})")
        ids = []
    meters: list = doc.setdefault("long_context_meters", [])
    for model_id in ids:
        _one_model(doc, meters, model_id, fetch_endpoints, outcome)
    meters.sort(key=lambda group: group["threshold"])
    for group in meters:
        group["models"].sort(key=_meter_model_key)
    # The loaders' rules run on what would be written, including the model
    # rows and grouped meter entries.
    try:
        pricing.load_tables(doc)
    except ValueError as exc:
        raise RefreshError(f"the refreshed file would not load: {exc}") from exc
    return outcome


def main(argv: list[str] | None = None) -> int:
    """Standalone dry-run: report what a run would move; write nothing."""
    parser = argparse.ArgumentParser(
        description="Report tracked-table vendor moves (dry-run).")
    parser.add_argument("--dry-run", action="store_true",
                        help="report what would move; write nothing (the "
                             "standalone entry never writes)")
    args = parser.parse_args(argv)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        raw = json.loads(PRICING_JSON.read_text(encoding="utf-8"))
        validate(raw)
        doc = expand_pricing_doc(raw)
        vendor = vendor_pass(doc, refresh_pricelog.fetch_models,
                             refresh_pricelog.fetch_endpoints)
        print(vendor_report(stamp, vendor))
    except RefreshError as exc:
        print(f"refresh_vendor_rates: {exc}", file=sys.stderr)
        return 1
    sys.stderr.writelines(f"refresh_vendor_rates: {line}\n" for line in vendor.refusals
                          + [f"{d}; deferred to the next run" for d in vendor.deferred])
    _ = args  # the standalone entry never writes, dry-run or not
    return int(bool(vendor.refusals) or (bool(vendor.deferred) and not vendor.fetched))


if __name__ == "__main__":
    pricing.bind_tables()
    sys.exit(main())
