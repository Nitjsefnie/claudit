"""The reparse bench's CI wiring, pinned.

The bench is a gate, and a gate nothing pins is a gate a later PR can
delete without a red build. Every assertion here is about the SHAPE --
which event runs it, what it measures, what it gates, and who may write the
recorded numbers -- because those are the things a refactor moves and
none of them is the bench's arithmetic, which `test_reparse_bench.py` owns.

"""
from __future__ import annotations

import os
import re
import shlex
import subprocess
from pathlib import Path

import pytest
import yaml

from tests.workflow_checks import output_references

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "tests.yml"
ACTION = ROOT / ".github" / "actions" / "reparse-bench" / "action.yml"

GATE_STEP = "Reparse CPU gate"
RATCHET_STEP = "Ratchet the thresholds"


@pytest.fixture(name="workflow")
def _workflow_fixture() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


JOB = "reparse-gate"


def _steps(workflow: dict, job: str = JOB) -> list[dict]:
    return workflow["jobs"][job]["steps"]


def _step(workflow: dict, name: str, job: str = JOB) -> dict:
    for step in _steps(workflow, job):
        if step.get("name") == name:
            return step
    raise AssertionError(f"no step named {name!r} in job {job!r}")


def test_the_gate_runs_on_every_event_not_only_on_master(workflow):
    """A gate that only runs on master gates nothing on a pull request."""
    step = _step(workflow, GATE_STEP)
    condition = step.get("if", "")
    assert "github.event_name" not in condition, (
        "the gate is conditioned on the event, so a pull request skips it")
    assert "github.ref" not in condition, (
        "the gate is conditioned on the ref, so a branch push skips it")
    assert workflow["jobs"][JOB]["if"] == "${{ !cancelled() }}"
    assert "if" not in step


def test_the_gate_is_not_continue_on_error(workflow):
    """`continue-on-error: true` is a gate that reports success while failing."""
    step = _step(workflow, GATE_STEP)
    assert not step.get("continue-on-error"), (
        "the gate step swallows its own failure")


def test_the_gate_step_is_identified_so_the_ratchet_can_require_it(workflow):
    """Keep the gate step identifiable in the measurement job."""
    assert _step(workflow, GATE_STEP).get("id") == "reparse"


def test_only_a_master_push_may_tighten_the_reparse_bytecodes(workflow):
    """A pull request runs untrusted code and must not write the recorded data.

    Success dependencies prevent tightening from failed measurements;
    the event and ref checks limit recording to master pushes.
    """
    condition = workflow["jobs"]["ratchet"]["if"]
    for required in ("needs.test.result == 'success'",
                     "needs.reparse-gate.result == 'success'",
                     "github.event_name == 'push'",
                     "github.ref == 'refs/heads/master'"):
        assert required in condition, f"the ratchet no longer requires {required!r}"


def test_the_ratchet_actually_runs_the_reparse_ratchet(workflow):
    """The condition can be perfect while the command is gone."""
    body = _step(workflow, RATCHET_STEP, "ratchet").get("run", "")
    assert "scripts/ci/reparse_ratchet.py" in body, "the ratchet step no longer runs the reparse ratchet"
    assert "--measured-file" in body, "the reparse ratchet has no measurement file to tighten from"
    assert "scripts/ci/reparse_native.py --tighten reparse-native.json" in body


def _action_steps() -> list[dict]:
    return yaml.safe_load(ACTION.read_text(encoding="utf-8"))["runs"]["steps"]


@pytest.mark.parametrize(("script", "measurement"), [
    ("reparse_native.py", "reparse-native.json"), ("reparse_bench.py", '"$CLAUDIT_MEASUREMENT"')])
def test_each_check_measures_once_and_gates_that_same_file(script, measurement):
    """A gate reading another path gates nothing on a fresh runner; a gate with more than its check can absorb the failure."""
    measure, gate = [step["run"] for step in _action_steps() if script in step.get("run", "")]
    assert "set -euo pipefail" in measure and measure.count(script) == 1
    assert measure.rstrip().endswith('} >> "$GITHUB_STEP_SUMMARY"'), "the measurement is no longer reported"
    assert f"scripts/ci/{script} --write {measurement}" in measure
    assert gate.strip() == f"python3 scripts/ci/{script} --check {measurement}"


def test_every_bench_step_binds_MEASUREMENT_to_the_measurement_input():
    """The shared NAME must also be BOUND to the one input, or the gate reads a file nobody wrote."""
    bound = [step.get("env", {}).get("CLAUDIT_MEASUREMENT") for step in _action_steps()
             if "$CLAUDIT_MEASUREMENT" in step.get("run", "")]
    assert bound == ["${{ inputs.measurement }}"] * 2


def test_no_step_after_the_first_measurement_is_skipped_by_a_failure():
    """measure -> upload -> gate, the upload and both verdicts reached whatever failed before them."""
    steps = _action_steps()
    write, upload, check = ([i for i, step in enumerate(steps) if mark in step.get("run", step.get("uses", ""))]
                            for mark in ("--write", "$/.github/actions/artifact-upload", "--check"))
    assert (len(write), len(upload), len(check)) == (2, 1, 2)
    assert max(write) < upload[0] < min(check)
    assert all(step.get("if") == "${{ !cancelled() }}" for step in steps[write[0] + 1:])
    assert not any("continue-on-error" in step for step in steps)


def test_the_native_measurement_runs_in_the_acquired_image_without_a_pull():
    steps = _action_steps()
    cached, = [i for i, step in enumerate(steps) if step.get("uses") == "$/.github/actions/cached-image"]
    for name in ("ref", "fallback-ref", "tag", "key"):
        assert output_references(steps[cached]["with"][name], steps)
    measure = steps[cached + 1]
    args = shlex.split(measure["run"][measure["run"].index("docker run "):].partition("} >>")[0])
    assert args[args.index("--pull") + 1] == "never"
    assert args[-4:-1] == ["$CLAUDIT_REPARSE_IMAGE", "bash", "-c"] and "reparse_native.py --write" in args[-1]
    assert measure["env"] == {"CLAUDIT_REPARSE_IMAGE": steps[cached]["with"]["tag"]}


@pytest.mark.skipif(os.name == "nt", reason="the step runs under ubuntu-latest's bash")
@pytest.mark.parametrize(("dockerfile", "passes"), [
    ("# FROM here\nFROM {0}\n", True), ("FROM {0}\nFROM {0}\n", False), ("FROM {0}0\n", False),
    ("FROM mirror.gcr.io/library/python:0.1\n", False), ("FROM other.{0}\n", False), ("RUN true\n", False)])
def test_the_image_step_takes_one_digest_pinned_reference(tmp_path, dockerfile, passes):
    digest = "ab" * 32
    reference = f"library/python:0.1-synthetic@sha256:{digest}"
    (tmp_path / "Dockerfile").write_text(dockerfile.format(f"mirror.gcr.io/{reference}"), encoding="utf-8")
    env = os.environ | {"GITHUB_ACTION_PATH": str(tmp_path), "GITHUB_OUTPUT": str(tmp_path / "out"),
                        "RUNNER_OS": "Linux", "RUNNER_ARCH": "X64"}
    run = subprocess.run(["bash", "-c", _action_steps()[0]["run"]], env=env, capture_output=True, text=True, check=False)
    assert (run.returncode == 0, run.stdout.startswith("::error::")) == (passes, not passes), run.stdout + run.stderr
    written = (tmp_path / "out").read_text(encoding="utf-8").splitlines() if passes else []
    assert written == ([f"ref=mirror.gcr.io/{reference}", f"fallback=public.ecr.aws/docker/{reference}",
                        f"tag=claudit-reparse:{digest}", f"key=reparse-Linux-X64-{digest}"] if passes else [])


def test_the_measurement_default_is_the_file_the_ratchet_reads(workflow):
    """The input's default and the ratchet's `--measured-file` literal must agree, or it tightens on no file."""
    gate = _step(workflow, GATE_STEP)
    assert "measurement" not in (gate.get("with") or {}), "the caller overrides the input this test pins"
    default = yaml.safe_load(ACTION.read_text(encoding="utf-8"))["inputs"]["measurement"]["default"]
    found = re.search(r"reparse_ratchet\.py\s+--measured-file\s+(\S+)", _step(workflow, RATCHET_STEP, "ratchet").get("run", ""))
    assert found, "the ratchet step no longer names its measurement file"
    assert default == found.group(1), f"the input's default {default!r} is not the ratchet's file {found.group(1)!r}"


def test_ratchet_downloads_the_reparse_measurement_at_the_repo_root(workflow):
    download, = [step for step in _steps(workflow, "ratchet")
                 if step.get("with", {}).get("name") == "reparse-measurement"]
    assert "run-id" not in download["with"]
    assert workflow["jobs"]["ratchet"]["needs"] == ["test", "reparse-gate", "suite-bench"]
