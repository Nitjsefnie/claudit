"""long_context_meters writes: the vendor pass owns a vendor_host key's meter,
the provider pass a tracked key's without one (SV-VENDOR-RATES)."""
from __future__ import annotations

from refresh_prices_rates import CACHE_FACTORS
from backend import pricing


def meter_key(entry: str | dict) -> str:
    return entry if isinstance(entry, str) else next(iter(entry))


def _band_text(band: dict) -> str:
    parts = [f"threshold {band['threshold']}", f"input x{band['input_mult']:g}", f"output x{band['output_mult']:g}"]
    # Rate-field order (5m write, 1h write, read); CACHE_FACTORS lists read first.
    parts += [f"{label} x{band[name]:g}" for _, _, label, name in (*CACHE_FACTORS[1:], CACHE_FACTORS[0]) if name in band]
    return "[" + ", ".join(parts) + "]"


def band_text(bands) -> str:
    return " ".join(map(_band_text, bands)) or "no band"


def _entry(key: str, band: dict) -> str | dict:
    factors = {field: band[field] for field, default in (
        ("input_mult", pricing.LONG_CONTEXT_INPUT_MULT),
        ("output_mult", pricing.LONG_CONTEXT_OUTPUT_MULT)) if band[field] != default}
    factors.update({name: band[name] for _, _, _, name in CACHE_FACTORS if name in band})
    return {key: factors} if factors else key


def fold_meter(groups: list, key: str, bands) -> bool:
    """Make `key`'s memberships exactly one per band, deleting emptied groups."""
    wanted = {band["threshold"]: _entry(key, band) for band in bands}
    stored = {group["threshold"]: entry for group in groups
              for entry in group["models"] if meter_key(entry) == key}
    if stored == wanted:
        return False
    rebuilt = {group["threshold"]: [entry for entry in group["models"] if meter_key(entry) != key]
               for group in groups}
    for threshold, entry in wanted.items():
        rebuilt.setdefault(threshold, []).append(entry)
    groups[:] = [{"threshold": threshold, "models": sorted(models, key=meter_key)}
                 for threshold, models in sorted(rebuilt.items()) if models]
    return True


def provider_meter(doc: dict, model: str, source: dict, rows: dict, untracked: dict) -> list:
    """Fold the band set all selected hosts share; differing sets untrack every host."""
    if "vendor_host" in source:
        return []
    sets = {host: listing.bands for host, listing in rows.items()}
    first = next(iter(sets.values()), None)
    if not all(bands == first for bands in sets.values()):
        text = "; ".join(f"{host}: {band_text(bands)}" for host, bands in sorted(sets.items()))
        untracked.update({host: f"{model} via {host}: hosts list different long-context band "
                                f"sets ({text}); the host was left untouched" for host in rows})
        rows.clear()
        return []
    changed = first is not None and fold_meter(doc.setdefault("long_context_meters", []), model, first)
    return [(model, first)] if changed else []
