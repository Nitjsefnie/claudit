#!/usr/bin/env python3
"""Write each composite action as a workflow for actionlint, which reads none; never run."""
from __future__ import annotations

import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


class _Dumper(yaml.SafeDumper):
    pass


# Block style keeps a finding's position readable.
_Dumper.add_representer(str, lambda dumper, text: dumper.represent_scalar(
    "tag:yaml.org,2002:str", text, style="|" if "\n" in text else None))


def _workflow(action: dict) -> dict:
    inputs = action.get("inputs") or {}
    # actionlint allows no context in a dispatch input's default; a step's env takes it.
    defaults = [spec["default"] for spec in inputs.values() if "default" in spec]
    steps = [{"run": ":", "env": {f"DEFAULT_{n}": value for n, value in enumerate(defaults)}}] if defaults else []
    job = {"runs-on": "ubuntu-latest", "steps": steps + action["runs"]["steps"]}
    if outputs := action.get("outputs"):
        job["outputs"] = {name: spec["value"] for name, spec in outputs.items()}
    return {"on": {"workflow_dispatch": {"inputs": {name: {"type": "string"} for name in inputs}}},
            "jobs": {"action": job}}


def wrap(root: Path, out: Path) -> list[Path]:
    directories = sorted(path for path in (root / ".github" / "actions").glob("*") if path.is_dir())
    if not directories:
        raise SystemExit(f"no composite action under {root / '.github' / 'actions'}")
    out.mkdir(parents=True, exist_ok=True)
    written = []
    for directory in directories:
        action = yaml.safe_load((directory / "action.yml").read_text(encoding="utf-8"))
        if action["runs"]["using"] != "composite":
            raise SystemExit(f"{directory.name}: not a composite action, so its code would go unchecked")
        written.append(out / f"{directory.name}.yml")
        written[-1].write_text(yaml.dump(_workflow(action), Dumper=_Dumper, sort_keys=False, width=10**6),
                               encoding="utf-8")
    return written


if __name__ == "__main__":
    wrap(ROOT, Path(sys.argv[1]))
