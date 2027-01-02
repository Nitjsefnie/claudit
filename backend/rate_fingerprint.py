"""Fingerprint of what prices a (model, provider) pair.

Equal fingerprints mean equal prices for the same stored inputs. It covers the rate
data and the source of every module that loads, resolves, assembles, meters or stores
a price; what is parsed belongs to PARSER_VERSION. Clear the stored fingerprint after
editing stored inputs by hand (SV-REPRICE). Pricing attributes are read at call time,
so a patched table moves both the price and the hash.
"""
from __future__ import annotations

import hashlib
import inspect
import json
from datetime import datetime

from backend import (long_context, meter_tables, model_names, pricing,
                     pricing_document, pricing_load, pricing_rows)
from backend.pricing_load import RATE_FIELDS

# Bump when the digest's structure changes.
_STRUCTURE_VERSION = 10

# The rest would import in a cycle: hashed_modules adds them.
_LOGIC_MODULES = (pricing, pricing_load, model_names, meter_tables,
                  long_context, pricing_document, pricing_rows)

# Filled at the first use, once every module is imported.
_LOGIC_CACHE: list[str] = []


def hashed_modules() -> tuple:
    """The modules of _LOGIC_MODULES and those that would import in a cycle."""
    # pylint: disable=import-outside-toplevel,cyclic-import
    from backend import (ingest_persist, ingest_rate_state, ingest_reprice, ingest_rows,
                         parse, parse_codex, parse_common, parse_projection)
    return (*_LOGIC_MODULES, parse, parse_common, parse_codex, parse_projection,
            ingest_reprice, ingest_rate_state, ingest_persist, ingest_rows)


def _logic() -> str:
    if not _LOGIC_CACHE:
        _LOGIC_CACHE.append(hashlib.sha256("".join(
            inspect.getsource(m) for m in hashed_modules()
        ).encode("utf-8")).hexdigest())
    return _LOGIC_CACHE[0]


# By (raw model, provider). The tables never change at runtime; a test that patches
# them calls clear_fingerprint_cache().
_FP_CACHE: dict[tuple[str, str | None], str] = {}


def clear_fingerprint_cache() -> None:
    """Also pricing's own memos: none may outlive the patch it was computed under."""
    pricing.clear_tier_fallbacks()
    pricing.clear_meter_keys()
    _FP_CACHE.clear()


def _rates(rates: dict | None) -> list[float] | None:
    return (None if rates is None else
            [rates[f] for f in RATE_FIELDS]
            + [rates.get("web_search", 0.0)])


def _windows(windows: pricing_load.Windows | None) -> list[list]:
    return [[end.isoformat(), _rates(rates)] for end, rates in windows or []]


def _schedule(
        schedule: list[pricing_load.ScheduleWindow] | None) -> list[list] | None:
    if schedule is None:
        return None
    return [[sorted(days) if days is not None else None, start, end,
             _rates(rates)] for days, start, end, rates in schedule]


def _model_doc(norm: str) -> dict:
    """How a request without a provider row resolves."""
    # The private resolvers are this module's interface: it mirrors resolve().
    key = pricing._match_key(norm)  # pylint: disable=protected-access
    if key is None:
        return {"key": None, "list": None, "windows": []}
    windows = pricing.DATED_RATES.get(key)
    return {
        "key": key,
        "list": _rates(pricing.MODEL_RATES.get(key)),
        "windows": _windows(windows),
    }


def _tier(norm: str) -> list | None:
    """The first family fallback that matches, for an id that matches no table key."""
    if pricing._match_key(norm) is not None:  # pylint: disable=protected-access
        return None
    for index, (pattern, rates) in enumerate(
            pricing._tier_fallbacks()):  # pylint: disable=protected-access
        if pattern.search(norm):
            return [index, _rates(rates)]
    return None


def _provider_doc(norm: str, provider: str) -> dict:
    """How a request with a provider row resolves."""
    fold = pricing._provider_key(norm, provider)  # pylint: disable=protected-access
    schedules: dict = {}
    list_rates = None
    windows: list[tuple[datetime, dict]] = []
    if fold is not None:
        schedules = pricing.PROVIDER_SCHEDULES.get(fold, {})
        list_rates = pricing.PROVIDER_RATES.get(fold)
        windows = pricing.PROVIDER_DATED_RATES.get(fold, [])
    return {
        "fold": None if fold is None else [fold[0], fold[1]],
        "list": _rates(list_rates),
        "windows": [
            [end.isoformat(), _rates(rates), _schedule(schedules.get(index))]
            for index, (end, rates) in enumerate(windows)
        ],
        # resolve() takes the newest entry's schedule once every dated window has ended;
        # the windows above cannot hold it.
        "tail": _schedule(schedules.get(len(windows))),
    }


def _vendor_doc(norm: str) -> dict:
    """The tracked row a bare id matches. Its schedule is left out: the bare path ignores it."""
    tracked = pricing._vendor_match(norm)  # pylint: disable=protected-access
    if tracked not in pricing.VENDOR_HOSTS:
        return {"key": None, "list": None, "windows": []}
    row = (tracked, pricing.VENDOR_HOSTS[tracked])
    return {
        "key": [tracked, row[1]],
        "list": _rates(pricing.PROVIDER_RATES.get(row)),
        "windows": _windows(pricing.PROVIDER_DATED_RATES.get(row)),
    }


def _document(model: str, provider: str | None) -> dict:
    """Exactly what resolve() reads for this pair."""
    norm = pricing._normalise(model)  # pylint: disable=protected-access
    doc: dict = {
        "v": _STRUCTURE_VERSION,
        "logic": _logic(),
        "norm": norm,
        "free": pricing._is_free(model, norm),  # pylint: disable=protected-access
        # The reprice pass derives the meter again from these, so an edit of any band
        # moves every pair.
        "metered": sorted(pricing.LONG_CONTEXT_MODELS),
        "meter_entries": sorted(pricing.LONG_CONTEXT_METERS.items()),
    }
    if doc["free"]:
        # zero, without a table
        return doc
    # In resolve()'s order: a free id is never folded, a tracked prefix is, before every
    # lookup.
    norm = pricing._fold_vendor_prefix(norm)  # pylint: disable=protected-access
    doc["resolution_norm"] = norm
    # Also the fallback of a named provider without an applicable row.
    doc["vendor"] = _vendor_doc(norm)
    if provider:
        doc["provider"] = _provider_doc(norm, provider)
        doc["service_tier"] = pricing.SERVICE_TIERS.get(provider)
    doc["model"] = _model_doc(norm)
    doc["tier"] = _tier(norm)
    doc["default"] = _rates(pricing.DEFAULT_RATES)
    return doc


def pair_fingerprint(model: str, provider: str | None) -> str:
    cache_key = (model, provider)
    try:
        return _FP_CACHE[cache_key]
    except KeyError:
        pass
    digest = hashlib.sha256(json.dumps(
        _document(model, provider), sort_keys=True,
        separators=(",", ":")).encode("utf-8")).hexdigest()
    _FP_CACHE[cache_key] = digest
    return digest
