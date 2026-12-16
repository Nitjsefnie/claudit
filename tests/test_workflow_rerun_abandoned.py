"""rerun-abandoned.yml re-runs a failed or cancelled ci gate run whose only failures are jobs that never got a
hosted runner (cancelled, no runner, no steps) or lost it (cancelled on a runner mid-step at the job's time limit).

Each table row differs from a real run's shape in one field. A lone non-abandoned job trips two clauses at once, so
the "beside one" rows isolate the every-other-failure clause. The entry point runs over a stand-in `gh` that answers
the raw API pages and refuses anything else.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.ci import rerun_abandoned as rerun
from tests.workflow_checks import WORKFLOWS, load_workflow

SCRIPT = Path(rerun.__file__)
GATE = load_workflow(WORKFLOWS / "ci-gate.yml")
LEG = {"name": "lint / pylint", "status": "completed", "conclusion": "success",
       "runner_name": "GitHub Actions 7", "steps": [{"number": 1, "name": "Set up job", "conclusion": "success"}]}
# The shape of the real failure: a macOS cell never got a runner.
ABANDONED = {"name": "tests / pytest (macos-latest, 3.14, shard 2)", "status": "completed",
             "conclusion": "cancelled", "runner_name": "", "steps": []}
# ci gate run 49451315996's smoke job: its runner stopped reporting mid-step until the time limit cancelled it.
LOST = {"id": 152225326333, "name": "smoke / smoke", "status": "completed", "conclusion": "cancelled",
        "runner_name": "GitHub Actions 1000244938", "steps": [  # 1-5 done, 6 (Install dependencies) running, the rest pending
            {"number": n, "status": status, "conclusion": "success" if status == "completed" else None}
            for n, status in zip((1, 2, 3, 4, 5, 6, 7, 8, 15, 16), ["completed"] * 5 + ["in_progress"] + ["pending"] * 4)]}
NOTES = {LOST["id"]: ["The job has exceeded the maximum execution time of 20m0s"], 2: ["The operation was canceled."]}


def _aggregate(failing=rerun.FOLD_STEP, **conclusions):
    """The aggregate job, its steps named as ci-gate.yml names them."""
    names = ["Set up job", *(step.get("name") or f"Run {step['uses']}" for step in GATE["jobs"]["aggregate"]["steps"]),
             "Complete job"]
    return {**LEG, "name": rerun.AGGREGATE_JOB, "conclusion": "failure", "steps": [
        {"number": number, "name": name, "conclusion": conclusions.get(name, "failure" if name == failing else "success")}
        for number, name in enumerate(names, 1)]}


def _jobs(*jobs, attempt=1, aggregate=None):
    return [{**job, "run_attempt": attempt}
            for job in (LEG, {**LEG, "conclusion": "skipped"}, *jobs, aggregate or _aggregate())]


FRESHNESS = GATE["jobs"]["aggregate"]["steps"][3]["name"]
RUN = {"id": 7, "conclusion": "failure", "run_attempt": 1, "head_branch": "fix/x", "event": "pull_request", "workflow_id": 42}
PUSH = {**RUN, "conclusion": "cancelled", "head_branch": "master", "event": "push"}
ROWS = {
    "the real failure": (RUN, _jobs(ABANDONED), True, True),
    "a second attempt": ({**RUN, "run_attempt": 2}, _jobs(ABANDONED, attempt=2), True, True),
    "a null runner name": (RUN, _jobs({**ABANDONED, "runner_name": None}), True, True),
    "the real runner loss": (PUSH, _jobs(LOST), True, True),
    "a runner loss in a failed run": (RUN, _jobs(LOST), True, True),
    "a cancelled run with no runner loss": ({**RUN, "conclusion": "cancelled"}, _jobs(ABANDONED), True, False),
    "a superseded runner loss": (PUSH, _jobs(LOST), False, False),
    "a lost job's steps all done": (PUSH, _jobs({**LOST, "steps": [{**s, "status": "completed"} for s in LOST["steps"]]}), True, False),
    "a lost job with no annotation": (PUSH, _jobs({**LOST, "id": 1}), True, False),
    "a lost job cancelled otherwise": (PUSH, _jobs({**LOST, "id": 2}), True, False),
    "a lost job with no runner": (PUSH, _jobs({**LOST, "runner_name": ""}), True, False),
    "the third attempt": ({**RUN, "run_attempt": 3}, _jobs(ABANDONED, attempt=3), True, False),
    "jobs of an older attempt": ({**RUN, "run_attempt": 2}, _jobs(ABANDONED), True, False),
    "a superseded run": (RUN, _jobs(ABANDONED), False, False),
    "no abandoned job": (RUN, _jobs(), True, False),
    "a job failed with no runner": (RUN, _jobs({**ABANDONED, "conclusion": "failure"}), True, False),
    "a job cancelled on a runner": (RUN, _jobs({**ABANDONED, "runner_name": "GitHub Actions 3"}), True, False),
    "a job cancelled after a step": (RUN, _jobs({**ABANDONED, "steps": LEG["steps"]}), True, False),
    "a leg failure beside one": (RUN, _jobs(ABANDONED, {**LEG, "conclusion": "failure"}), True, False),
    "a leg timeout beside one": (RUN, _jobs(ABANDONED, {**LEG, "conclusion": "timed_out"}), True, False),
    "a neutral leg beside one": (RUN, _jobs(ABANDONED, {**LEG, "conclusion": "neutral"}), True, False),
    "a runner-held cancel beside one": (RUN, _jobs(ABANDONED, {**ABANDONED, "runner_name": "GitHub Actions 3"}), True, False),
    "a stepped cancel beside one": (RUN, _jobs(ABANDONED, {**ABANDONED, "steps": LEG["steps"]}), True, False),
    "no aggregate job": (RUN, _jobs(ABANDONED)[:-1], True, False),
    "the freshness step failed": (RUN, _jobs(ABANDONED, aggregate=_aggregate(FRESHNESS)), True, False),
    "an earlier step skipped": (RUN, _jobs(ABANDONED, aggregate=_aggregate(**{FRESHNESS: "skipped"})), True, False),
    "a failure after the fold": (RUN, _jobs(ABANDONED, aggregate=_aggregate(**{"Complete job": "failure"})), True, False),
}


@pytest.mark.parametrize("run,jobs,newest,expected", ROWS.values(), ids=ROWS)
def test_only_runs_whose_failures_never_got_or_lost_a_runner_are_re_run(run, jobs, newest, expected):
    decision, reason = rerun.decide(run, jobs, newest, NOTES)
    assert (decision, bool(reason)) == (expected, True)


def test_the_trigger_and_the_fold_step_name_what_ci_gate_runs():
    workflow = load_workflow(WORKFLOWS / "rerun-abandoned.yml")
    assert workflow["on"] == {"workflow_run": {"workflows": [GATE["name"]], "types": ["completed"]}}
    aggregate = GATE["jobs"][rerun.AGGREGATE_JOB]  # the job id is its check name only while it has no `name:`
    assert aggregate["steps"][-1]["name"] == rerun.FOLD_STEP and "name" not in aggregate
    job, = workflow["jobs"].values()
    assert (workflow["permissions"], job["permissions"]) == ({}, {"actions": "write", "checks": "read", "contents": "read"})
    assert job["if"] == "github.event.workflow_run.conclusion == 'failure' || github.event.workflow_run.conclusion == 'cancelled'"
    assert workflow["concurrency"] == {"group": "rerun-abandoned-${{ github.event.workflow_run.id }}",
                                       "cancel-in-progress": "false"}
    _, step = job["steps"]
    assert step["run"] == "python3 scripts/ci/rerun_abandoned.py"
    assert step["env"] == {"GH_TOKEN": "${{ github.token }}", "CLAUDIT_REPO": "${{ github.repository }}",
                           "CLAUDIT_RUN_ID": "${{ github.event.workflow_run.id }}",
                           "CLAUDIT_RUN_ATTEMPT": "${{ github.event.workflow_run.run_attempt }}"}


# The stand-in `gh`: each read fails once (retry.sh must retry it) and is then
# answered with the raw API pages; the rerun exits as told; any other call exits 1.
STUB_GH = '''#!/usr/bin/env python3
import json, os, sys
args, state = sys.argv[1:], json.load(open(os.environ["CLAUDIT_STUB"]))
log = open(os.environ["CLAUDIT_STUB"] + ".log", "a")
if args[:2] == ["run", "rerun"]:
    repo = args[args.index("--repo") + 1] if "--repo" in args else args[args.index("-R") + 1]
    log.write(f"rerun {args[2]} {repo} {'--failed' in args} {os.environ.get('BOUND')}\\n")
    sys.exit(state["rerun_exit"])
url = next((arg for arg in args if arg.startswith("repos/")), "")
pages = state["urls"].get(url)
if args[0] != "api" or pages is None or "--jq" in args:
    sys.exit(f"stand-in gh: unmodelled call {args}")
if not os.path.exists(os.environ["CLAUDIT_STUB"] + url.replace("/", "_")):
    open(os.environ["CLAUDIT_STUB"] + url.replace("/", "_"), "w").close()
    sys.exit("stand-in gh: transient failure")
log.write(f"read {url} {os.environ.get('BOUND')}\\n")
print("".join(json.dumps(page) for page in (pages if "--paginate" in args else pages[:1])))
'''
TIMEOUT = '#!/bin/sh\n[ "$1" = -k ] && [ "$3" -gt 0 ] || exit 125\nshift 3\nBOUND=yes exec "$@"\n'
JOBS_URL = "repos/o/r/actions/runs/7/attempts/1/jobs?per_page=100"
RUNS_URL = "repos/o/r/actions/workflows/42/runs?branch=fix%2Fx&event=pull_request&per_page=10"
NOTES_URL = f"repos/o/r/check-runs/{LOST['id']}/annotations?per_page=100"


@pytest.mark.skipif(sys.platform.startswith("win"), reason="the stand-ins are POSIX executables")
@pytest.mark.parametrize("latest,newer,reran,refused,lost", [
    (1, 6, 1, 0, 0), (1, 8, 0, 0, 0), (2, 6, 0, 0, 0), (1, 6, 1, 4, 0), (1, 6, 1, 0, 1)])
def test_the_entry_point_reads_every_page_and_re_runs_only_on_yes(tmp_path, latest, newer, reran, refused, lost):
    jobs = _jobs(LOST if lost else ABANDONED)  # the triggering attempt 1's, the cancelled job on the second page
    urls = {"repos/o/r/actions/runs/7": [{**RUN, "run_attempt": latest, "conclusion": ("failure", "cancelled")[lost]}],
            JOBS_URL: [{"jobs": jobs[:2]}, {"jobs": jobs[2:]}], RUNS_URL: [{"workflow_runs": [{**RUN, "id": newer}, RUN]}],
            NOTES_URL: [[{"message": "Node.js 20 is deprecated"}], [{"message": NOTES[LOST["id"]][0]}]]}
    (tmp_path / "state").write_text(json.dumps({"urls": urls, "rerun_exit": refused}), encoding="utf-8")
    for name, body in (("gh", STUB_GH), ("timeout", TIMEOUT), ("sleep", "#!/bin/sh\n")):
        (tmp_path / name).write_text(body, encoding="utf-8")
        (tmp_path / name).chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "CLAUDIT_STUB": str(tmp_path / "state"),
           "CLAUDIT_REPO": "o/r", "CLAUDIT_RUN_ID": "7", "CLAUDIT_RUN_ATTEMPT": "1"}
    done = subprocess.run([sys.executable, str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60, check=False)
    assert (done.returncode != 0, "stand-in gh: transient failure" in done.stderr) == (bool(refused), True), done.stderr
    log = (tmp_path / "state.log").read_text(encoding="utf-8").splitlines()
    assert log == ["read repos/o/r/actions/runs/7 yes", f"read {JOBS_URL} yes", *[f"read {NOTES_URL} yes"] * lost,
                   f"read {RUNS_URL} yes", *["rerun 7 o/r True yes"] * reran]
