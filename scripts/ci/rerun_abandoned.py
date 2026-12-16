#!/usr/bin/env python3
"""Re-run the failed jobs of a ci gate run whose only failures never got a runner or lost it.

A hosted-runner shortage ends a job `cancelled` with no runner and no steps; a
runner that stops reporting leaves a step unfinished until the job's time limit
cancels it. The aggregate folds either red. rerun-abandoned.yml runs this on
failed and cancelled runs.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

AGGREGATE_JOB = 'aggregate'
FOLD_STEP = 'Fold the leg results into one verdict'
MAX_ATTEMPTS = 3
TIME_LIMIT = 'The job has exceeded the maximum execution time'
RETRY = str(Path(__file__).with_name('retry.sh'))
BOUND = ('timeout', '-k', '5', '60')


def abandoned(job):
    return job.get('conclusion') == 'cancelled' and not job.get('runner_name') and not job.get('steps')


def lost_shaped(job):
    return (job.get('conclusion') == 'cancelled' and bool(job.get('runner_name'))
            and any(step.get('status') != 'completed' for step in job.get('steps') or []))


def lost(job, notes):
    return lost_shaped(job) and any(note.startswith(TIME_LIMIT) for note in notes.get(job.get('id'), ()))


def _fold_alone_failed(aggregate):
    steps = aggregate.get('steps') or []
    failed = [step for step in steps if step.get('conclusion') == 'failure']
    return (len(failed) == 1 and failed[0].get('name') == FOLD_STEP
            and all(step.get('conclusion') == 'success' for step in steps if step['number'] < failed[0]['number']))


def decide(run, jobs, newest, notes):
    """(re-run?, why) for a run, its latest attempt's jobs, whether it is the newest,
    and the annotation messages of each lost-shaped job by job id."""
    attempt, lost_jobs = run.get('run_attempt'), [job for job in jobs if lost(job, notes)]
    stranded = [job for job in jobs if abandoned(job)] + lost_jobs
    others = sorted(job.get('name', '') for job in jobs if job.get('name') != AGGREGATE_JOB
                    and job.get('conclusion') not in ('success', 'skipped') and not abandoned(job) and not lost(job, notes))
    aggregate = next((job for job in jobs if job.get('name') == AGGREGATE_JOB), {})
    refusals = (
        (run.get('conclusion') not in ('failure', 'cancelled'),
         f"the run concluded {run.get('conclusion')}, not failure or cancelled"),
        (run.get('conclusion') == 'cancelled' and not lost_jobs, 'the run was cancelled and no job lost its runner'),
        (attempt >= MAX_ATTEMPTS, f'attempt {attempt} is not below the cap of {MAX_ATTEMPTS}'),
        (any(job.get('run_attempt') != attempt for job in jobs), f'the jobs read are not attempt {attempt}, the latest'),
        # A PR run's group cancels the newer run; on a push, the per-ref leg groups
        # keep one pending run, so its legs can displace the newer run's queued legs.
        (not newest, 'a newer ci gate run exists for this branch and event'),
        (not stranded, 'no job was cancelled before it got a runner or after losing it'),
        (bool(others), 'jobs failed after getting a runner: ' + ', '.join(others)),
        (not _fold_alone_failed(aggregate), f'the aggregate failed somewhere other than "{FOLD_STEP}" alone'),
    )
    return next(((False, reason) for refused, reason in refusals if refused),
                (True, f'{len(stranded)} jobs never got a runner or lost it; re-running the failed jobs'))


def _values(text):
    """Every JSON document in `text`: `--paginate` prints one per page."""
    decoder, index, values = json.JSONDecoder(), 0, []
    while index < len(text.rstrip()):
        value, index = decoder.raw_decode(text, index)
        values.append(value)
        while index < len(text) and text[index].isspace():
            index += 1
    return values


def _read(path, paginate=False):
    command = [RETRY, *BOUND, 'gh', 'api', *(['--paginate'] if paginate else []),
               '-H', 'Cache-Control: no-cache', path]
    return _values(subprocess.run(command, stdout=subprocess.PIPE, text=True, check=True).stdout)


def main(environ):
    repo, run_id, attempt = environ['CLAUDIT_REPO'], environ['CLAUDIT_RUN_ID'], environ['CLAUDIT_RUN_ATTEMPT']
    run = _read(f'repos/{repo}/actions/runs/{run_id}')[0]
    jobs = [job for page in _read(f'repos/{repo}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100',
                                  paginate=True) for job in page['jobs']]
    notes = {job['id']: [note['message'] for page in _read(f"repos/{repo}/check-runs/{job['id']}/annotations?per_page=100", paginate=True)
                         for note in page] for job in jobs if lost_shaped(job)}
    runs = _read(f"repos/{repo}/actions/workflows/{run['workflow_id']}/runs?branch={quote(run['head_branch'], safe='')}"
                 f"&event={quote(run['event'], safe='')}&per_page=10")[0]['workflow_runs']
    decision, reason = decide(run, jobs, max((other['id'] for other in runs), default=None) == run['id'], notes)
    print(reason)
    if decision:
        subprocess.run([*BOUND, 'gh', 'run', 'rerun', run_id, '--failed', '--repo', repo], check=True)
    return 0


if __name__ == '__main__':
    sys.exit(main(os.environ))
