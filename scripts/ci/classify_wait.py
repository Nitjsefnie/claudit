"""Hold a pricing commit until a run ends whose green verdict spares it the full legs."""
from __future__ import annotations

import time
from collections.abc import Callable

LIMIT_S = 40 * 60  # below the job's timeout-minutes
POLL_S = 30

Runs = list[tuple[str, str, str, str]]  # newest first


def _runs_to_await(sha: str, runs: Runs, only_pricing_since: Callable[[str], bool]) -> set[str]:
    own = [index for index, entry in enumerate(runs) if entry[0] == sha]
    awaited: set[str] = set()
    for head, status, conclusion, run_id in runs[own[-1] + 1:] if own else []:
        if status == 'completed' and conclusion != 'success':
            continue
        if not only_pricing_since(head):
            break
        if status == 'completed':
            return set()
        awaited.add(run_id)
    return awaited


def for_base(sha: str, read_runs: Callable[[], Runs | None],
             only_pricing_since: Callable[[str], bool]) -> None:
    """Return once one passes, none is left or time is up."""
    deadline = time.monotonic() + LIMIT_S
    awaited = _runs_to_await(sha, read_runs() or [], only_pricing_since)
    if awaited:
        print(f'waiting for the verdict of run {", ".join(sorted(awaited))}', flush=True)
    while awaited and time.monotonic() < deadline:
        time.sleep(POLL_S)
        ended = {run_id: conclusion for _, status, conclusion, run_id in read_runs() or []
                 if status == 'completed' and run_id in awaited}
        if 'success' in ended.values():
            return
        awaited -= ended.keys()
