"""Push-event classification: the verified base.

ci-gate's classifier narrows a documentation-only push by reading the
push's changed paths, and on master it reads them since the newest
commit whose gate run passed — not since the push's own `before`,
which a cancelled or failed predecessor run left unverified. The
scenarios here arrange the runs list, the candidate runs' jobs and the
compare read through a stubbed `run` callable keyed on argv, and pin
the walk's contract: a completed run whose conclusion is `success`
with at least one leg executed is the base; a failed or timed-out run
is skipped like a cancelled one, and anything unreadable
over-runs to the full gate set, never fewer legs.

The classifier's pattern set and its pull-request reads live in
test_ci_gate_modules.py, beside the aggregate fold.
"""
from __future__ import annotations

import pytest

from scripts.ci import classify_changes as classify

# The SHAs the scenarios arrange newest-first in the runs list: BASE_SHA is
# the last commit whose gate legs executed, INTERVENING_SHA is the push's
# `before`, and PUSH_SHA is the push itself.
BASE_SHA = "a" * 40
INTERVENING_SHA = "e" * 40
PUSH_SHA = "b" * 40
PUSH = {"name": "push", "repository": "o/r", "before": INTERVENING_SHA, "sha": PUSH_SHA}

GREEN_JOBS = "classify success\naggregate success\ntests success\n"
DOCS_ONLY_JOBS = ("classify success\naggregate success\n"
                  "tests skipped\nlint skipped\n")
NO_LEG_JOBS = "classify success\naggregate success\n"
FAILS = OSError("gh failed")
UNREAD = AssertionError("no further read should happen")


def _url(argv):
    """The single repos/… URL of a stubbed gh api call."""
    return next(arg for arg in argv if arg.startswith("repos/"))


def _gh(runs, jobs=None, compare=UNREAD):
    """A stubbed gh and the calls made to it: `runs` are the lines of the
    runs list, `jobs` maps a run id to its jobs."""
    calls = []

    def run(argv):
        calls.append(argv)
        url = _url(argv)
        if "actions/workflows/ci-gate.yml/runs" in url:
            answer = runs if isinstance(runs, Exception) else "".join(f"{line}\n" for line in runs)
        else:
            answer = (jobs or {}).get(url.split("/")[-2], UNREAD) if "/jobs" in url else compare
        if isinstance(answer, Exception):
            raise answer
        return answer

    return run, calls


@pytest.mark.parametrize("runs, jobs, compare, docs_only", [
    # The next push cancelled a code push's run, and that push is docs-only:
    # its own before...sha would skip every leg over code no leg ran on.
    ([f"{PUSH_SHA} in_progress - 31", f"{INTERVENING_SHA} completed cancelled 30", f"{BASE_SHA} completed success 29"],
     {"29": GREEN_JOBS}, "AGENTS.md\n.github/workflows/tests.yml\n", False),
    ([f"{PUSH_SHA} in_progress - 33", f"{INTERVENING_SHA} completed success 32", f"{BASE_SHA} completed success 29"],
     {"32": DOCS_ONLY_JOBS, "29": GREEN_JOBS}, "docs/guide.md\n", True),
    # Legs that executed and failed are evidence the code ran, not that it
    # passed, so the conclusion alone disqualifies the run.
    ([f"{PUSH_SHA} in_progress - 36", f"{INTERVENING_SHA} completed failure 30", f"{BASE_SHA} completed success 29"],
     {"30": GREEN_JOBS, "29": GREEN_JOBS}, "backend/app.py\nREADME.md\n", False),
    ([f"{PUSH_SHA} in_progress - 37", f"{INTERVENING_SHA} completed timed_out 31", f"{BASE_SHA} completed success 29"],
     {"31": GREEN_JOBS, "29": GREEN_JOBS}, "backend/app.py\nREADME.md\n", False),
    ([f"{PUSH_SHA} queued - 35", f"{INTERVENING_SHA} in_progress - 34", f"{BASE_SHA} completed success 29"],
     {"29": GREEN_JOBS}, "NOTICE\n", True),
], ids=["cancelled", "legs all skipped", "failed", "timed out", "not completed"])
def test_push_classifies_since_the_last_run_whose_legs_passed(runs, jobs, compare, docs_only):
    run, calls = _gh(runs, jobs, compare)
    result = classify.classify(PUSH, run)
    assert result[0] is docs_only
    assert ("outside documentation" in result[-1]) is not docs_only
    # Every job of a run is read, not a first page, and only a successful run's.
    read = [run_id for run_id in jobs if f"completed success {run_id}" in "\n".join(runs)]
    assert [(call[2], _url(call), call[call.index("-H") + 1]) for call in calls[1:-1]] == [
        ("--paginate", f"repos/o/r/actions/runs/{run_id}/jobs?per_page=100", "Cache-Control: no-cache") for run_id in read]
    assert calls[-1] == ["gh", "api", "-H", "Cache-Control: no-cache",
                         f"repos/o/r/compare/{BASE_SHA}...{PUSH_SHA}", "--jq",
                         ".files[] | .filename, (.previous_filename // empty)"]


@pytest.mark.parametrize("runs, jobs, compare", [
    ([f"{PUSH_SHA} in_progress - 40", f"{INTERVENING_SHA} completed failure 39", f"{BASE_SHA} completed cancelled 38"],
     {"39": GREEN_JOBS, "38": GREEN_JOBS}, "README.md\n"),
    ([f"{PUSH_SHA} in_progress - 41", f"{INTERVENING_SHA} completed cancelled 40", f"{BASE_SHA} completed cancelled 39"],
     {}, UNREAD),
    ([], {}, UNREAD),
    ([f"{INTERVENING_SHA} completed success 50", f"{BASE_SHA} completed success 49"],
     {"50": NO_LEG_JOBS, "49": NO_LEG_JOBS}, "README.md\n"),
    # A dispatch re-run of this push's own commit: the compare is empty.
    ([f"{PUSH_SHA} completed success 70"], {"70": GREEN_JOBS}, ""),
    # A line the jq shape cannot produce: the API's shape moved.
    (["not-a-sha completed success 80"], {"80": GREEN_JOBS}, "README.md\n"),
    (FAILS, {}, "README.md\n"),
    ([f"{INTERVENING_SHA} completed success 60", f"{BASE_SHA} completed success 59"],
     {"60": FAILS, "59": GREEN_JOBS}, "README.md\n"),
    ([f"{INTERVENING_SHA} completed success 61"], {"61": GREEN_JOBS}, FAILS),
], ids=["none successful", "all cancelled", "no runs", "jobs name no leg", "base is this push",
        "unreadable line", "runs unread", "jobs unread", "compare unread"])
def test_push_without_a_verified_base_or_a_readable_compare_over_runs(runs, jobs, compare):
    run, _calls = _gh(runs, jobs, compare)
    assert classify.changed_paths(PUSH, run) is None
    result = classify.classify(PUSH, run)
    assert result[0] is False
    assert "full gate set" in result[-1]
