#!/usr/bin/env python3
"""Endpoint selection for the OpenRouter provider-rate refresh (SV-RATE-REFRESH).

Each host becomes one row via the data-region filter, its explicit
openrouter.models.<model>.resolve pin, or refresh_selection_rules.py's rules.
Refuse malformed pins, twins differing beyond a recorded ignore, tied/flipped
price orders, price-keyed resolutions, and multi-price shapes no rule fits.
A refused host appends nothing; refresh_provider_rates.py owns appending.

    {"tag": ...} takes that tag's endpoints regardless of region. Multiple
    prices of one quantization invoke same-quantization's cheapest choice
    within the tag. {"select": "cheapest"} requires identical tag,
    quantization and limits; order by cache read, input, then output.
    Combined pins narrow by tag first. "ignore": [fields] records a human
    decision that identity differences are listing artifacts of one offering;
    'cheapest' compares the remaining fields.

    Stale tags select unpinned. Region filtering precedes the
    automatic rules: listed service tiers, namespace/quantization bases, quantization-sharing tier
    extensions, quantization price twins, and finally
    a unique group at the stored token rates. Every automatic choice reports
    its rule as rule-resolved.
"""
from __future__ import annotations

import json
import math
import sys
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
# pylint: disable=wrong-import-position
from refresh_prices import (RefreshError, Untracked,  # noqa: E402
                            as_listed, covers_week, entry_schedule,
                            in_a_window, price_bands, rates_of, unknown_suffixes,
                            unmodelled_price_key)
from refresh_selection_rules import (active_pin, bare_namespace, listed_endpoints,  # noqa: E402
                                     price_groups, price_order, same_quantization,
                                     select_region, standard_endpoint,
                                     standard_groups, stored_price_continuity,
                                     tier_variant_base, unique_quantization)

# What tells two of one host's endpoints apart when the price does not.
_IDENTITY = ("tag", "quantization", "context_length", "max_completion_tokens",
             "max_prompt_tokens")
# The identity fields a recorded ignore may name; never the tag, which a
# tag pin already narrows and whose mixing would pool different offerings.
_IGNORABLE = _IDENTITY[1:]


@dataclass(frozen=True)
class Listing:
    tag: str
    identity: dict
    rates: dict
    schedule: list | None
    discount: Decimal
    bands: tuple = ()
    service_tier: str | None = None

    @property
    def price(self) -> str:
        return json.dumps([self.rates, self.schedule, self.bands], sort_keys=True)


def _listing(endpoint: object, where: str, at: datetime,
             kept: dict | None, banded: bool = False) -> Listing:
    """Endpoint at fetch instant `at`; prices include promotional discounts,
    which are kept only as notes.

    A scheduled host's top-level price is the window active at `at`, not a
    stable default. So inside a window the row's own default, `kept`, stays
    the default, and a price a window does not name is that default's. Only
    a fetch outside every window reads the default from the listing. A host
    with no row yet is refused inside a window unless its schedule covers
    every instant of the week: then no record is priced by the entry default,
    so that default starts as the listed top-level price. Starting with a
    window's price would misprice every outside-window record. The trigger
    is per endpoint, before the region filter: an out-of-region endpoint of
    a first-seen host, one the account is never billed by, carrying a
    schedule and fetched inside its window can refuse the whole host.
    `banded` reads long-context bands; a weekly schedule beside one leaves
    the host untracked."""
    if not (isinstance(endpoint, dict) and isinstance(endpoint.get("tag"), str)
            and isinstance(endpoint.get("pricing"), dict)):
        raise RefreshError(f"{where}: unrecognised endpoint shape")
    price = endpoint["pricing"]
    key = unmodelled_price_key(price)
    if key is not None:
        raise RefreshError(f"{where}: pricing {key} {price[key]!r} is not modelled")
    discount = price.get("discount", 0)
    if (not isinstance(discount, (int, float)) or isinstance(discount, bool)
            or discount >= 1
            or (isinstance(discount, float) and not math.isfinite(discount))):
        raise RefreshError(f"{where}: discount {discount!r} is not a fraction")
    identity = {k: endpoint.get(k) for k in _IDENTITY}
    if (not isinstance(identity['context_length'], int)
            or isinstance(identity['context_length'], bool)
            or not 0 < identity['context_length'] <= 9007199254740991):
        raise RefreshError(f"{where}: context_length is not a positive integer")
    rates, schedule = rates_of(price, where), entry_schedule(price, where)
    bands = price_bands(price, where) if banded else ()
    if schedule and bands:
        raise Untracked(f"{where}: a weekly schedule with a long-context band is not modelled")
    if schedule and in_a_window(schedule, at):
        if kept is None and not covers_week(schedule):
            raise RefreshError(
                f"{where}: first seen inside one of its windows: the listed "
                "top-level price is the active window's, not a default; the "
                "next fetch outside every window starts the row")
        if kept is not None:
            # The top-level token price inside an active schedule is that
            # window's, while web_search remains a separate listing rate.
            search = rates.get("web_search")
            rates = dict(kept)
            if search:
                rates["web_search"] = search
            schedule = entry_schedule(
                {**as_listed(kept), "overrides": price["overrides"]},
                where)
    return Listing(endpoint["tag"], identity, rates, schedule,
                   Decimal(str(discount)), bands, endpoint.get("service_tier"))


def listed_rows(model: str, payload: object, region: str | None, resolutions: dict,
                stored: dict[str, dict], at: datetime, notices: list[str] | None = None, banded: bool = False
                ) -> tuple[dict[str, Listing], dict[str, str], list[str],
                           dict[str, str]]:
    """Return listings, refusals, notices and deliberately untracked hosts.
    A supplied notices list retains findings even if the model refuses.

    Endpoints are grouped by host before any is read, so a malformed one
    refuses its own host only (`banded` reads long-context bands, a schedule
    beside one leaves its host untracked). The data-region filter admits endpoints with
    no recognized region suffix and endpoints naming the configured region
    (`None` represents `global`); other regions are filtered unless the file
    pins that host to a tag. Endpoints at one price are one row; several
    prices left over need an explicit resolution or an automatic rule;
    otherwise that host is refused. `stored` is each host's current rates,
    used for price-order guards, the last-resort continuity rule, and the
    default a scheduled host fetched inside a window keeps; `at` is the fetch instant.
    """
    rows, refused, untracked = {}, {}, {}
    notices = [] if notices is None else notices
    for host, endpoints in _by_host(model, payload).items():
        try:
            chosen = _host_row(
                f"{model} via {host}", endpoints, region,
                resolutions.get(host), stored.get(host), at, notices, banded)
        except Untracked as exc:
            untracked[host] = f"{exc}; the host was left untouched"
            continue
        except RefreshError as exc:
            refused[host] = str(exc)
            continue
        if chosen is not None:
            rows[host] = chosen
    if not rows and not refused and not untracked:
        raise RefreshError(f"{model}: no endpoint in the data region")
    return rows, refused, notices, untracked


def _by_host(model: str, payload: object) -> dict[str, list[tuple[int, object]]]:
    by_host: dict[str, list[tuple[int, object]]] = {}
    for i, endpoint in enumerate(listed_endpoints(model, payload)):
        host = endpoint.get("provider_name") if isinstance(endpoint, dict) else None
        if not isinstance(host, str):
            raise RefreshError(f"{model} endpoint {i}: names no provider")
        by_host.setdefault(host, []).append((i, endpoint))
    return by_host


def _host_row(where: str, endpoints: list[tuple[int, object]],
              region: str | None,
              pin: object, stored: dict | None,
              at: datetime, notices: list[str], banded: bool) -> Listing | None:
    """One host's listing; notices survive a subsequent price refusal."""
    listed = [_listing(e, f"{where} (endpoint {i})", at, stored, banded)
              for i, e in endpoints]
    pin, stale = active_pin(where, _override(where, pin) or None, [e.tag for e in listed])
    notice_index = len(notices)
    if stale:
        notices.append(stale)
    chosen, notice = _host_price(where, listed, region, pin, stored)
    if stale and chosen is not None:
        notices[notice_index] += ("; rule-resolved past a stale pin; "
                                  f"{notice or 'one price remained; no rule was needed'}")
    elif notice:
        notices.append(notice)
    notices.extend(f"{where}: tag {tag!r} names neither a known region nor a quantization"
                   for tag in sorted({e.tag for e in listed if unknown_suffixes(e.tag)}))
    if (chosen is not None and stored is None and chosen.schedule
            and in_a_window(chosen.schedule, at)):
        notices.append(
            f"{where}: first seen inside one of its windows, whose schedule covers the "
            "whole week: no record is ever priced by the entry default, so the default "
            "starts as the listed top-level price")
    return chosen


def _host_price(where: str, listed: list[Listing], region: str | None, pin: object,
                stored: dict | None) -> tuple[Listing | None, str | None]:
    """A host's one listing (None when it lists nothing the account can
    use), and the notice a rule-resolved choice or a twin switch earns."""
    pin, _ = active_pin(where, _override(where, pin) or None, [e.tag for e in listed])
    override = pin or {}
    chosen = notice = None
    if override.get("tag") is not None:
        listed = [e for e in listed if e.tag == override["tag"]]
    else:
        selected = select_region(where, listed, region, pin)
        listed, chosen, notice = selected.listings, selected.chosen, selected.notice
    return _finish_host_price(where, listed, override, pin, stored, chosen, notice)


def selected_endpoint_indices(host: str, endpoints: list[dict], region: str | None,
                              pin: object, stored: dict | None, at: datetime) -> list[int]:
    """All endpoints at the selected price, retaining interchangeable aliases."""
    listed = [_listing(endpoint, f"{host} endpoint {i}", at, stored)
              for i, endpoint in enumerate(endpoints)]
    chosen, _ = _host_price(host, listed, region, pin, stored)
    if chosen is None:
        return []
    pin, _ = active_pin(host, _override(host, pin) or None, [e.tag for e in listed])
    override = pin or {}
    eligible = ([e for e in listed if e.tag == override["tag"]]
                if override.get("tag") is not None
                else select_region(host, listed, region, pin).listings)
    return [i for i, endpoint in enumerate(listed)
            if endpoint in eligible and endpoint.price == chosen.price]


def _finish_host_price(
        where: str, listed: list[Listing], override: dict, pin: object,
        stored: dict | None, chosen: Listing | None,
        notice: str | None) -> tuple[Listing | None, str | None]:
    """Resolve remaining prices after explicit tag and maintained region policy."""
    groups = price_groups(listed)
    prices = [group[0] for group in groups]
    if len(prices) > 1 and override.get("select") == "cheapest":
        return _cheapest(where, prices, stored, override.get("ignore") or [])
    if notice:
        return chosen, notice
    if len(prices) > 1 and override.get("tag") is not None:
        twins = same_quantization(where, groups, stored)
        if twins is not None:
            chosen, notice = twins
            if notice:
                notice = notice.replace(
                    "rule-resolved (same quantization)",
                    "rule-resolved (same quantization, within the pinned tag "
                    f"{override['tag']!r})", 1)
            return chosen, notice
    if len(prices) > 1 and pin is None:
        automatic = _automatic_price_rule(where, groups, stored)
        if automatic is not None:
            return automatic
    if len(prices) > 1:
        tags = ", ".join(sorted({e.tag or "(untagged)" for e in listed}))
        raise RefreshError(f"{where}: {len(listed)} endpoints ({tags}) at "
                           f"{len(prices)} different prices; resolve it in "
                           "openrouter.models.<model>.resolve")
    return (prices[0] if prices else None), None


def _automatic_price_rule(
        where: str, groups: list[list[Listing]], stored: dict | None
        ) -> tuple[Listing, str | None] | None:
    """Apply the target's mechanical rules in their maintained order."""
    standard = standard_endpoint(where, groups)
    if standard is not None:
        return standard
    groups = standard_groups(groups)
    for rule in (bare_namespace, unique_quantization, tier_variant_base):
        resolved = rule(where, groups)
        if resolved is not None:
            return resolved
    for stored_rule in (same_quantization, stored_price_continuity):
        resolved = stored_rule(where, groups, stored)
        if resolved is not None:
            return resolved
    return None


def _override(where: str, pin: object) -> dict:
    """A per-host resolution: {"tag": ...} takes that endpoint whatever its
    region; {"select": "cheapest"} takes the cheaper of otherwise identical
    endpoints; "ignore": [fields] refines a 'cheapest' by leaving the named
    identity fields out of the comparison. Any key carries a "why". Never a
    price: a pin on a price stops matching the moment that price moves."""
    if pin is None:
        return {}
    refuse = (f"{where}: a resolution is keyed on 'tag', 'select': 'cheapest', "
              f"or a 'cheapest' with a recorded 'ignore' (with a 'why'), "
              f"never a price: {pin!r}")
    if not isinstance(pin, dict):
        raise RefreshError(refuse)
    keys = set(pin) - {"why"}
    if not keys or not keys <= {"tag", "select", "ignore"} or not _pin_ok(pin, keys):
        raise RefreshError(refuse)
    return pin


def _pin_ok(pin: dict, keys: set[str]) -> bool:
    """The pin's grammar: tag a string; select exactly 'cheapest'; ignore a
    non-empty list of non-tag identity fields, refining a 'cheapest'."""
    if "tag" in keys and not isinstance(pin.get("tag"), str):
        return False
    if "select" in keys and pin.get("select") != "cheapest":
        return False
    if "ignore" in keys:
        ignore = pin.get("ignore")
        return (pin.get("select") == "cheapest"
                and isinstance(ignore, list) and bool(ignore)
                and all(isinstance(field, str) for field in ignore)
                and set(ignore) <= set(_IGNORABLE))
    return True


def _cheapest(where: str, prices: list[Listing],
              stored: dict | None, ignore: list[str]) -> tuple[Listing, str | None]:
    """The cheaper of endpoints that differ in nothing but price.

    The price is the only identity such twins have, so the endpoint the
    row tracks is the one still listed at the row's price; the price-order
    rules that guard it (a tie and a flip refuse, a rise is reported) live
    in refresh_selection_rules.price_order, which the automatic
    same-quantization rule shares.

    An ignore narrows what identity compares: only a recorded human decision
    may declare differing fields a listing artifact, and the comparison
    keeps every field it was not given.
    """
    keys = [key for key in _IDENTITY if key not in ignore]
    if len({tuple(e.identity.get(key) for key in keys) for e in prices}) > 1:
        raise RefreshError(f"{where}: 'cheapest' applies only to endpoints identical "
                           "in tag, quantization and limits; these differ")
    return price_order(where, prices, stored)
