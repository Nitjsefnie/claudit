"""scripts/ci/action_workflows.py wraps each composite action in a workflow for actionlint."""
from __future__ import annotations

import pytest
import yaml

from tests.ci_script import CI, load_ci_script

wrap = load_ci_script("action_workflows").wrap
STEP = {"id": "image", "if": "inputs.path != ''", "shell": "bash", "env": {"A": "${{ inputs.path }}"}, "run": "set -e\necho tag=x >> \"$GITHUB_OUTPUT\"\n"}
ACTION = {"inputs": {"run-id": {"default": "${{ github.run_id }}"}, "path": {}},
          "outputs": {"tag": {"value": "${{ steps.image.outputs.tag }}"}}, "runs": {"using": "composite", "steps": [STEP]}}


def _action(root, name: str, action: dict) -> None:
    (root / ".github" / "actions" / name).mkdir(parents=True)
    (root / ".github" / "actions" / name / "action.yml").write_text(yaml.safe_dump(action), encoding="utf-8")


def test_wrapped_action_keeps_steps_inputs_outputs_and_defaults(tmp_path):
    _action(tmp_path, "demo", ACTION)
    [path] = wrap(tmp_path, tmp_path / "out")
    assert path == tmp_path / "out" / "demo.yml"
    workflow = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    assert sorted(workflow["on"]["workflow_dispatch"]["inputs"]) == ["path", "run-id"]
    job = workflow["jobs"]["action"]
    assert job["outputs"] == {"tag": "${{ steps.image.outputs.tag }}"}
    assert job["steps"][0]["env"] == {"DEFAULT_0": "${{ github.run_id }}"}
    assert job["steps"][1:] == [STEP]


@pytest.mark.parametrize("actions", [{}, {"node": {"runs": {"using": "node24", "main": "a.js"}}}])
def test_nothing_to_wrap_fails(tmp_path, actions):
    for name, action in actions.items():
        _action(tmp_path, name, action)
    with pytest.raises(SystemExit) as stop:
        wrap(tmp_path, tmp_path / "out")
    assert stop.value.code


def test_every_action_of_this_tree_is_wrapped(tmp_path):
    root = CI.parents[1]
    assert [path.stem for path in wrap(root, tmp_path)] == sorted(path.parent.name for path in root.glob(".github/actions/*/action.yml"))
