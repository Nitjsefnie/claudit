"""Resolve per-record USD rates from src/pricing.json (SV-RATE-DATA).

Free, stealth and local ids are zero, and exact. Then a row of the serving
provider wins, then the longest model key, where a snapshot or bracket suffix
matches and another version never does (it would inherit another generation's
price), then an estimated Claude tier, then an estimated default. A dated rate
goes by the request's own time. A cache write without a TTL bills at the 1h rate
(SV-COST-SPLIT). Bump PRICING_VERSION when a change reprices stored rows.
"""
from __future__ import annotations

import re
import sys
import threading
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any, NamedTuple

from backend.long_context import (  # noqa: F401  (re-export)  # pylint: disable=unused-import
    LONG_CONTEXT_INPUT_MULT, LONG_CONTEXT_OUTPUT_MULT, LONG_CONTEXT_THRESHOLD)
from backend.resolution import Resolution  # noqa: F401  (re-export)  # pylint: disable=unused-import
from backend.model_names import (  # noqa: F401  (re-export)  # pylint: disable=unused-import
    _PERMASLUG_DATE,
    _SNAPSHOT_SUFFIX,
    _VARIANT_SUFFIX,
    _VERSIONED_KEY,
    _is_free,
    _normalise,
    _variant_folded,
)
from backend.pricing_load import (
    PRICING_JSON,
    RATE_FIELDS,
    _DAYS,
    Windows,
    RateTables,
    ScheduleWindow,
    deployed_tables,
    load_tables,
)
from backend.pricing_load import (  # noqa: F401  (re-export)  # pylint: disable=unused-import
    _INSTANT,
    _hhmm,
    _history,
    _instant,
    _schedule,
)

__all__ = [  # the lazily bound rate tables, their loader and types (SV-RATE-DATA)
    "DATED_RATES", "DEFAULT_RATES", "LONG_CONTEXT_MODELS",
    "LONG_CONTEXT_METERS",
    "MODEL_RATES", "PROVIDER_DATED_RATES",
    "PROVIDER_RATES", "PROVIDER_RATES_FETCHED",
    "PROVIDER_CONTEXT_LENGTHS", "TRACKED_MODELS",
    "PROVIDER_SCHEDULES",
    "PRICING_JSON", "RATE_EPOCHS", "RATE_FIELDS",
    "SERVICE_TIERS",
    "VENDOR_BARE", "VENDOR_PREFIXES", "VENDOR_HOSTS",
    "Windows", "RateTables", "ScheduleWindow", "load_tables",
]

UTC = timezone.utc

# A bare global read never reaches __getattr__, so reads go through the module.
_PRICING = sys.modules[__name__]
_BIND_LOCK = threading.Lock()

# Declared for type checkers, unbound until read.
DATED_RATES: dict[str, Windows]
DEFAULT_RATES: dict
LONG_CONTEXT_METERS: dict[str, list[dict]]
LONG_CONTEXT_MODELS: frozenset[str]
MODEL_RATES: dict[str, dict]
PROVIDER_CONTEXT_LENGTHS: dict[tuple[str, str], int]
PROVIDER_DATED_RATES: dict[tuple[str, str], Windows]
PROVIDER_RATES: dict[tuple[str, str], dict]
PROVIDER_RATES_FETCHED: datetime
PROVIDER_SCHEDULES: dict[tuple[str, str], dict[int, list[ScheduleWindow]]]
RATE_EPOCHS: list[datetime]
SERVICE_TIERS: dict[str, dict[str, float]]
TRACKED_MODELS: dict[str, dict]
VENDOR_BARE: dict[str, str]
VENDOR_HOSTS: dict[str, str]
VENDOR_PREFIXES: list[str]


def __getattr__(name: str) -> Any:
    """Bind a rate table on its first read, loading once whichever threads race."""
    if name not in RateTables.__annotations__:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    with _BIND_LOCK:
        return globals().setdefault(name, deployed_tables()[name])


def bind_tables() -> None:
    """Bind every table now: a start refuses a bad document, forks share one load."""
    for name in RateTables.__annotations__:
        getattr(_PRICING, name)


FREE_RATES = dict.fromkeys(RATE_FIELDS, 0.00)


def _vendor_row(key: str) -> tuple[str, str] | None:
    """The (tracked key, vendor host) row a bare key's rates live at.
    
    None without a tracked vendor row, or while it has no provider row yet (a model
    just added by the tracker).
    """
    tracked = _PRICING.VENDOR_BARE.get(key)
    if tracked not in _PRICING.VENDOR_HOSTS:
        return None
    row = (tracked, _PRICING.VENDOR_HOSTS[tracked])
    return row if row in _PRICING.PROVIDER_RATES else None


def _list_rates(key: str) -> dict:
    """The models table's row, else the tracked vendor row."""
    if key in _PRICING.MODEL_RATES:
        return _PRICING.MODEL_RATES[key]
    row = _vendor_row(key)
    if row is None:
        raise KeyError(key)
    return _PRICING.PROVIDER_RATES[row]


def _key_windows(key: str) -> Windows | None:
    """The models table's row, else the tracked vendor row's."""
    if key in _PRICING.MODEL_RATES:
        return _PRICING.DATED_RATES.get(key)
    row = _vendor_row(key)
    return _PRICING.PROVIDER_DATED_RATES.get(row) if row else None


def _latest(*families: str) -> dict | None:
    """List rates of the families' highest version, models table and vendor keys together.
    
    None when no member has a row: then there is no fallback, instead of a refusal
    of every resolve (the bench's document, a test's patched tables).
    """
    versions = [
        (tuple(int(p) for p in m.group(2).split("-")), key)
        for key in {**_PRICING.MODEL_RATES, **_PRICING.VENDOR_BARE}
        if (m := _VERSIONED_KEY.match(key)) and m.group(1) in families
        and (key in _PRICING.MODEL_RATES or _vendor_row(key) is not None)
    ]
    if not versions:
        return None
    return _list_rates(max(versions, key=lambda v: v[0])[1])


# For unknown Claude models: the tier's newest list price. Derived on first use,
# since a document without a family must still load.
_TIER_FALLBACKS: tuple[tuple[re.Pattern, dict], ...] | None = None


def _tier_fallbacks() -> tuple[tuple[re.Pattern, dict], ...]:
    global _TIER_FALLBACKS
    if _TIER_FALLBACKS is None:
        _TIER_FALLBACKS = tuple(
            (pattern, rates) for pattern, rates in (
                (re.compile(r"fable|mythos"), _latest("fable", "mythos")),
                (re.compile(r"opus"), _latest("opus")),
                (re.compile(r"sonnet"), _latest("sonnet")),
                (re.compile(r"haiku"), _latest("haiku")),
            )
            if rates is not None)
    return _TIER_FALLBACKS


def clear_tier_fallbacks() -> None:
    """For tests that patch the tables, through rate_fingerprint.clear_fingerprint_cache()."""
    global _TIER_FALLBACKS
    _TIER_FALLBACKS = None


_MATCH_KEY_CACHE: dict[str, str | None] = {}


def _match_key(norm: str) -> str | None:
    """Longest model key; a snapshot suffix matches, another version does not. Memoized: repricing asks for each row."""
    try:
        return _MATCH_KEY_CACHE[norm]
    except KeyError:
        pass
    best = None
    for key in _PRICING.MODEL_RATES:
        if not norm.startswith(key) or (best and len(key) <= len(best)):
            continue
        rest = norm[len(key):]
        if rest == "" or rest[0] in "[@" or _SNAPSHOT_SUFFIX.match(rest):
            best = key
    _MATCH_KEY_CACHE[norm] = best
    return best


_VENDOR_MATCH_CACHE: dict[str, str | None] = {}


def _vendor_match(norm: str) -> str | None:
    """The tracked key named by a bare form, using the models table's suffix rules."""
    try:
        return _VENDOR_MATCH_CACHE[norm]
    except KeyError:
        pass
    best_form: str | None = None
    best_key: str | None = None
    for form, tracked in _PRICING.VENDOR_BARE.items():
        if best_key and len(form) <= len(best_form or ""):
            continue
        if not norm.startswith(form):
            continue
        rest = norm[len(form):]
        if rest == "" or rest[0] in "[@" or _SNAPSHOT_SUFFIX.match(rest):
            best_form, best_key = form, tracked
    _VENDOR_MATCH_CACHE[norm] = best_key
    return best_key


def _fold_vendor_prefix(norm: str) -> str:
    """Fold a tracked namespace prefix only when its remainder is a bare form."""
    prefix, separator, bare = norm.partition("/")
    if not separator:
        return norm
    if prefix in _PRICING.VENDOR_PREFIXES and _vendor_match(bare) is not None:
        return bare
    return norm


def _in_window(windows: list | None, ts: datetime | None,
               list_rates: dict) -> dict:
    if not windows or ts is None:
        return list_rates
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    for end_exclusive, rates in windows:
        if ts < end_exclusive:
            return rates
    return list_rates


def _scheduled(schedule: list[ScheduleWindow], ts: datetime) -> dict | None:
    """The first window `ts` falls in (by UTC weekday and HHMM), or None."""
    ts = (ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts).astimezone(UTC)
    day, hhmm = _DAYS[ts.weekday()], ts.hour * 100 + ts.minute
    for days, start, end, rates in schedule:
        if days is not None and day not in days:
            continue
        if (start is None or end is None or (start <= hhmm < end if start < end
                                             else hhmm >= start or hhmm < end)):
            return rates
    return None


def _provider_rates(pkey: tuple[str, str], ts: datetime | None) -> tuple[dict, bool]:
    """A provider row's rates at `ts`, and whether a schedule set them."""
    windows = _PRICING.PROVIDER_DATED_RATES.get(pkey)
    rates = _in_window(windows, ts, _PRICING.PROVIDER_RATES[pkey])
    if ts is None:
        return rates, False
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    entry = sum(1 for end, _ in windows or [] if end <= ts)
    schedule = _PRICING.PROVIDER_SCHEDULES.get(pkey, {}).get(entry)
    if schedule is None:
        return rates, False
    return {**rates, **(_scheduled(schedule, ts) or {})}, True


def _dated(key: str, ts: datetime | None) -> dict:
    return _in_window(_PRICING.DATED_RATES.get(key), ts, _PRICING.MODEL_RATES[key])


def _tracked_spellings(norm: str) -> tuple[str, ...]:
    """The exact id, its permaslug slug and its variant-stripped form, as tracked keys."""
    return tuple(_PRICING.VENDOR_BARE.get(model, model) for model in (
        norm, _PERMASLUG_DATE.sub(r"-\1", norm), _variant_folded(norm)))


def _provider_key(norm: str, provider: str) -> tuple[str, str] | None:
    """The exact id first, so a row spelled with a variant suffix wins over the fold.
    
    No snapshot suffix is tolerated here: that reads a permaslug as the undated
    model, another row at another price.
    """
    for model in _tracked_spellings(norm):
        if (model, provider) in _PRICING.PROVIDER_RATES:
            return model, provider
    return None


def _at_tier(res: Resolution, factors: dict[str, float]) -> Resolution:
    """The model's rates at a service tier; unlisted, its standard ones as an estimate."""
    factor = factors.get(res.key or "")
    if factor is None:
        return res if res.estimated or res.rates is FREE_RATES else replace(res, kind="tier")
    return replace(res, rates={
        **res.rates, **{field: res.rates[field] * factor for field in RATE_FIELDS}})


def resolve(model: str | None, ts: datetime | None = None,
            provider: str | None = None) -> Resolution:
    """Resolve a model id to rates, with how sure the match is.
    
    `provider` is the serving host, or a request's service tier, which is a
    factor on the model's rates. Without a row for the pair the model alone decides.
    """
    if provider and provider in _PRICING.SERVICE_TIERS:
        return _at_tier(resolve(model, ts), _PRICING.SERVICE_TIERS[provider])
    norm = _normalise(model)
    if _is_free(model, norm):
        return Resolution(FREE_RATES, "exact", norm)
    if "/" in norm:
        norm = _fold_vendor_prefix(norm)
    pkey = _provider_key(norm, provider) if provider else None
    if pkey is not None:
        rates, scheduled = _provider_rates(pkey, ts)
        return Resolution(rates, "exact", pkey[0], scheduled)
    key = _match_key(norm)
    if key is not None:
        return Resolution(_dated(key, ts), "exact", key)
    vkey = _vendor_match(norm)
    if vkey in _PRICING.VENDOR_HOSTS:
        row = (vkey, _PRICING.VENDOR_HOSTS[vkey])
        if row in _PRICING.PROVIDER_RATES:
            rates = _in_window(_PRICING.PROVIDER_DATED_RATES.get(row), ts,
                               _PRICING.PROVIDER_RATES[row])
            return Resolution(rates, "exact", vkey, False)
    tier = next((rates for pattern, rates in _tier_fallbacks() if pattern.search(norm)), None)
    return Resolution(_PRICING.DEFAULT_RATES, "default") if tier is None else Resolution(tier, "tier")


_METER_KEY_CACHE: dict[str | None, str] = {}


def _meter_key(model: str | None) -> str:
    """The key resolve() prices an id at, else the normalised id."""
    try:
        return _METER_KEY_CACHE[model]
    except KeyError:
        pass
    norm = _fold_vendor_prefix(_normalise(model))
    key = next((spelling for spelling in _tracked_spellings(norm)
                if spelling in _PRICING.MODEL_RATES or spelling in _PRICING.TRACKED_MODELS),
               None) or _match_key(norm) or _vendor_match(norm) or norm
    _METER_KEY_CACHE[model] = key
    return key


def clear_meter_keys() -> None:
    """Forget the keys found in the tables; see clear_tier_fallbacks."""
    _METER_KEY_CACHE.clear()


def is_long_context_model(model: str) -> bool:
    """Whether pricing.json's long_context_meters lists the key an id is priced at."""
    return _meter_key(model) in _PRICING.LONG_CONTEXT_MODELS


_NO_BANDS: tuple[dict, ...] = ({},)


def long_context_threshold(model: str | None) -> int:
    """The lowest band's threshold."""
    return _PRICING.LONG_CONTEXT_METERS.get(_meter_key(model), _NO_BANDS)[0].get(
        "threshold", LONG_CONTEXT_THRESHOLD)


class LongContextFactors(NamedTuple):
    """A band's factor for each cost term compute_cost prices."""
    fresh: float
    create_5m: float
    create_1h: float
    read: float
    output: float


def _long_context_band(model: str | None, window: int) -> dict:
    """The highest band the window exceeds, else the lowest."""
    bands = _PRICING.LONG_CONTEXT_METERS.get(_meter_key(model), _NO_BANDS)
    band = bands[0]
    for higher in bands[1:]:
        if window <= higher["threshold"]:
            break
        band = higher
    return band


def long_context_factors(model: str | None, window: int) -> LongContextFactors:
    """That band's factors; a cache component defaults to its input factor."""
    band = _long_context_band(model, window)
    fresh = band.get("input_mult", LONG_CONTEXT_INPUT_MULT)
    return LongContextFactors(
        fresh, band.get("create_5m_mult", fresh), band.get("create_1h_mult", fresh),
        band.get("read_mult", fresh), band.get("output_mult", LONG_CONTEXT_OUTPUT_MULT))


def long_context_components(
        model: str | None, window: int) -> tuple[float | None, float | None, float | None]:
    """That band's own 5m write, 1h write and read factors, None if omitted."""
    band = _long_context_band(model, window)
    return (band.get("create_5m_mult"), band.get("create_1h_mult"),
            band.get("read_mult"))


def meter_flag(model: str | None, window: int) -> bool | None:
    """Is a request over the model's lowest threshold? None for a model without a meter.
    
    Decided in the parse, so that repricing derives only what a reparse stores.
    Codex applies its threshold to every model itself.
    """
    if _meter_key(model) not in _PRICING.LONG_CONTEXT_MODELS:
        return None
    return window > long_context_threshold(model)


def rate_for(model: str | None, ts: datetime | None = None,
             provider: str | None = None) -> dict:
    """Without ts: the list price."""
    return resolve(model, ts, provider).rates


@dataclass(frozen=True)
class CostAdjustments:
    """Optional whole-request cost adjustments beyond the token tally."""
    long_context: bool = False
    web_search_requests: int | None = None
    meter_window: int | None = None


def compute_cost(
    model: str | None,
    *,
    fresh: int,
    output: int,
    eph5: int,
    eph1h: int,
    unsplit_create: int,
    read: int,
    ts: datetime | None = None,
    res: "Resolution | None" = None,
    adjustments: CostAdjustments = CostAdjustments(),
) -> float:
    """USD cost of one request.
    
    unsplit_create is max(0, cache_creation - eph5 - eph1h) and bills at 1h: main
    sessions mostly use 1h, subagents 5m (SV-COST-SPLIT). `adjustments` carries the
    meter flag, its band's window (else these tokens) and the web searches. Hot paths
    pass `res`.
    """
    if res is None:
        res = resolve(model, ts)
    r = res.rates
    factors = (long_context_factors(model, (
        fresh + eph5 + eph1h + unsplit_create + read
        if adjustments.meter_window is None else adjustments.meter_window))
        if adjustments.long_context else LongContextFactors(1.0, 1.0, 1.0, 1.0, 1.0))
    return (
        fresh * r["fresh"] * factors.fresh / 1_000_000
        + eph5 * r["create_5m"] * factors.create_5m / 1_000_000
        + (eph1h + unsplit_create) * r["create_1h"] * factors.create_1h / 1_000_000
        + read * r["read"] * factors.read / 1_000_000
        + output * r["output"] * factors.output / 1_000_000
        + (adjustments.web_search_requests or 0) * r.get("web_search", 0.0)
    )
