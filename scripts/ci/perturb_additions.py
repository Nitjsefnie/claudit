"""The rows a pricing refresh adds, for the perturbed tree (SV-TEST-DATA).

Each Claude family gains a newer minor and major version, each priced model a host.
"""
from __future__ import annotations

import random
from itertools import count

from backend.model_names import _VERSIONED_KEY
from backend.pricing_document import RATE_FIELDS, effective_rates

VENDOR_HOST = "Anthropic"
CONTEXT_LENGTH = 1_000_000
# Multiples of the fresh rate.
SPREAD = {"create_5m": (1.1, 1.5), "create_1h": (1.6, 2.4), "read": (0.02, 0.5), "output": (2.0, 8.0)}


def add_rows(doc: dict, seed: int, stamp: str) -> tuple[int, int]:
    """Add both to a decoded document; the counts of hosts and versions."""
    taken = {tuple(effective_rates(entry).values())
             for hosts in (doc["models"], *doc["providers"].values())
             for history in hosts.values() for entry in history}
    new_hosts = _new_hosts(doc, seed)
    versions = _newer_versions(doc)
    for key, model_id in versions.items():
        doc["openrouter"]["models"][key] = {
            "context_length": CONTEXT_LENGTH, "id": model_id, "vendor_host": VENDOR_HOST}
    for model, host in [*new_hosts, *((key, VENDOR_HOST) for key in versions)]:
        rng = random.Random(f"{seed}:{model}:rates")
        doc["providers"].setdefault(model, {})[host] = [{
            "from": stamp, **_rates(rng, taken), "web_search": round(rng.uniform(0.001, 0.05), 6),
            "context_length": doc["openrouter"]["models"][model].get("context_length", CONTEXT_LENGTH)}]
    return len(new_hosts), len(versions)


def _new_hosts(doc: dict, seed: int) -> list[tuple[str, str]]:
    """One host per model: one other models use, else a made-up one."""
    used = sorted({host for hosts in doc["providers"].values() for host in hosts})
    pairs = []
    for model in doc["openrouter"]["models"]:
        if hosts := doc["providers"].get(model):
            free = [host for host in used if host not in hosts]
            if not free:
                names = (f"Perturbed Host {n}" for n in count(1))
                free = [next(name for name in names if name not in hosts)]
            pairs.append((model, random.Random(f"{seed}:{model}:host").choice(free)))
    return pairs


def _newer_versions(doc: dict) -> dict[str, str]:
    """Tracked key -> catalog id of each version above a family's newest."""
    newest: dict[str, tuple[int, ...]] = {}
    for key in doc["openrouter"]["models"]:
        if match := _VERSIONED_KEY.match(key):
            version = tuple(int(part) for part in match[2].split("-"))
            newest[match[1]] = max(version, newest.get(match[1], ()))
    return {f"claude-{family}-{'-'.join(parts)}": f"anthropic/claude-{family}-{'.'.join(parts)}"
            for family, (major, *rest) in newest.items()
            for parts in ([str(major), str(rest[0] + 1 if rest else 1)], [str(major + 1)])}


def _rates(rng: random.Random, taken: set[tuple]) -> dict:
    """Five drawn rates whose vector no row has yet."""
    while True:
        fresh = round(rng.uniform(0.05, 30), 6)
        rates = {"fresh": fresh, **{field: round(fresh * rng.uniform(*spread), 6) for field, spread in SPREAD.items()}}
        vector = tuple(rates[field] for field in RATE_FIELDS)
        if vector not in taken:
            taken.add(vector)
            return rates
