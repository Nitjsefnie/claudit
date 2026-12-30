"""Validate grouped long-context meters and fold them to each model's bands;
validate the service tiers' factors.

A key in several threshold groups has one band per group, ascending, with
that entry's optional factors."""
from __future__ import annotations

import math

# A cache factor defaults to its band's input factor.
METER_FACTORS = ("input_mult", "output_mult", "create_5m_mult",
                 "create_1h_mult", "read_mult")


def _long_context_meters(doc: dict) -> dict[str, list[dict]]:
    """Validate grouped meter data and fold it to key -> ascending bands."""
    groups = _meter_groups(doc)
    models = doc["models"]
    tracked = (doc.get("openrouter") or {}).get("models") or {}
    folded: dict[str, list[dict]] = {}
    thresholds: set[int] = set()
    for index, group in enumerate(groups):
        where = f"long_context_meters[{index}]"
        threshold, entries = _meter_group(group, where, thresholds)
        in_group: set[str] = set()
        for entry in entries:
            key, factors = _meter_entry(entry, where)
            _validate_meter_key(key, in_group, models, tracked)
            in_group.add(key)
            folded.setdefault(key, []).append(_meter(key, threshold, factors))
    return {key: sorted(bands, key=lambda band: band["threshold"])
            for key, bands in folded.items()}


def _meter_groups(doc: dict) -> list:
    """Read the grouped meter field and reject the separate membership-list shape."""
    if "long_context_models" in doc:
        raise ValueError(
            "pricing.json: long_context_models is removed; use long_context_meters")
    if "long_context_meters" not in doc:
        raise ValueError("pricing.json: long_context_meters is missing")
    groups = doc["long_context_meters"]
    if not isinstance(groups, list):
        raise ValueError("long_context_meters: not a list of groups")
    return groups


def _meter_group(group: object, where: str,
                 thresholds: set[int]) -> tuple[int, list]:
    """Validate one threshold group and return its threshold and entries."""
    if not isinstance(group, dict):
        raise ValueError(f"{where}: group is not an object")
    unknown = set(group) - {"threshold", "models"}
    if unknown:
        raise ValueError(f"{where}: unknown field {sorted(unknown)[0]!r}")
    if "threshold" not in group:
        raise ValueError(f"{where}: no positive integer threshold")
    raw_threshold = group["threshold"]
    try:
        integral = (not isinstance(raw_threshold, bool)
                    and isinstance(raw_threshold, (int, float))
                    and math.isfinite(float(raw_threshold))
                    and float(raw_threshold).is_integer()
                    and raw_threshold > 0)
    except (OverflowError, ValueError):
        integral = False
    if not integral:
        raise ValueError(f"{where}: no positive integer threshold")
    threshold = int(raw_threshold)
    if threshold in thresholds:
        raise ValueError(f"long_context_meters: duplicate threshold {threshold}")
    thresholds.add(threshold)

    entries = group.get("models")
    if not isinstance(entries, list) or not entries:
        raise ValueError(f"{where}: models is empty or not a list")
    return threshold, entries


def _meter_entry(entry: object, where: str) -> tuple[str, dict]:
    """Read a bare model key or its one-key multiplier object."""
    if isinstance(entry, str):
        key, factors = entry, {}
    elif isinstance(entry, dict) and len(entry) == 1:
        key, factors = next(iter(entry.items()))
        if not isinstance(key, str) or not key:
            raise ValueError(f"{where}: models entries need non-empty model keys")
        if not isinstance(factors, dict):
            raise ValueError(
                f"long_context_meters: {key!r} multipliers are not an object")
        unknown = set(factors) - set(METER_FACTORS)
        if unknown:
            raise ValueError(
                f"long_context_meters: {key!r} unknown field "
                f"{sorted(unknown)[0]!r}")
    else:
        raise ValueError(
            f"{where}: each model is a key or a one-key multiplier object")
    if not key:
        raise ValueError(f"{where}: models entries need non-empty model keys")
    return key, factors


def _validate_meter_key(key: str, in_group: set[str], models: dict,
                        tracked: dict) -> None:
    """Reject a key twice in one group and keys absent from either rate table."""
    if key in in_group:
        raise ValueError(
            f"long_context_meters: {key!r} appears more than once in a group")
    if key not in models and key not in tracked:
        raise ValueError(
            f"long_context_meters: {key!r} names no models-table or tracked key")


def _meter(key: str, threshold: int, factors: dict) -> dict:
    """Build one band after checking any non-default multipliers."""
    meter: dict[str, int | float] = {"threshold": threshold}
    for field in METER_FACTORS:
        if field not in factors:
            continue
        multiplier = factors[field]
        if (not isinstance(multiplier, (int, float))
                or isinstance(multiplier, bool)):
            raise ValueError(
                f"long_context_meters: {key!r} has invalid {field}; "
                "expected a positive finite number")
        try:
            finite = math.isfinite(float(multiplier))
        except (OverflowError, ValueError):
            finite = False
        if not finite or multiplier <= 0:
            raise ValueError(
                f"long_context_meters: {key!r} has invalid {field}; "
                "expected a positive finite number")
        meter[field] = multiplier
    return meter


def service_tiers(doc: dict) -> dict[str, dict[str, float]]:
    """Each service tier's factor per model key; a tier may list none."""
    tiers = doc.get("service_tiers", {})
    if not isinstance(tiers, dict) or not all(isinstance(t, dict) for t in tiers.values()):
        raise ValueError("pricing.json: service_tiers is not an object of objects")
    for tier, factors in tiers.items():
        for key, factor in factors.items():
            if key not in doc["models"] and key not in doc["openrouter"]["models"]:
                raise ValueError(
                    f"service_tiers: {tier}: {key!r} names no models-table or tracked key")
            if (not isinstance(factor, (int, float)) or isinstance(factor, bool)
                    or not math.isfinite(factor) or factor <= 0):
                raise ValueError(
                    f"service_tiers: {tier}: {key!r} is not a positive finite number")
    return tiers
