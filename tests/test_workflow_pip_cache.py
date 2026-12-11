"""Workflow shape: the pip cache restores on any event, saves from master.

`cache: pip` saves the cross-run cache in a post-job step, after the job
ran the tree under test, so on a pull_request event untrusted code writes
the cache a later master push installs from. Pinned here: no setup-python
step owns the cache, restore runs on every event, and save runs only on
a default-branch push, right after the job's install, so it saves the
fresh cache.
"""
from __future__ import annotations

import json
import math
import posixpath
import re
import runpy
import shlex
import subprocess
from pathlib import Path, PurePosixPath
from typing import Callable, Iterator

import yaml
import pytest

from tests import git_meta

ROOT = Path(__file__).resolve().parents[1]
BACKEND_REQUIREMENTS = "backend/requirements.txt"
NATIVE_BUILD = "scripts/ci/build_native.sh"
OPERATORS = {"&&", "||", ";", "|", "&", ";;", "|&"}
BEFORE, AFTER = {"&&", ";", "\n"}, {";", "\n"}  # bash -e stops on a failure only as the last command of an && list
HASHED_FLAGS = ("--require-hashes", "--only-binary=:all:", "--no-binary=PyYAML")
PIP_INSTALL = re.compile(r"(?:RUN )?(?:scripts/ci/retry\.sh )?(?:python3? -m )?pip (?:install|wheel) ")
RUNNER_TEMP = re.compile(r"\$RUNNER_TEMP(?!\w)|\$\{RUNNER_TEMP\}")


def _jobs() -> Iterator[tuple[str, str, list]]:
    """Yield (workflow, job, steps) for every job of every workflow."""
    workflows = ROOT / ".github" / "workflows"
    for path in sorted(workflows.glob("*.yml")) + sorted(workflows.glob("*.yaml")):
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for job_id, job in (doc.get("jobs") or {}).items():
            yield path.name, job_id, (job or {}).get("steps") or []


def _steps() -> Iterator[tuple[str, str, dict]]:
    """Yield (workflow, job, step) over every step of every workflow."""
    for workflow, job_id, steps in _jobs():
        for step in steps:
            yield workflow, job_id, step


def _action(step: dict) -> str:
    """Return the action name a `uses:` names, without its ref."""
    return (step.get("uses") or "").split("@", 1)[0]


def test_no_setup_python_step_owns_the_cache():
    for workflow, job, step in _steps():
        if _action(step) != "actions/setup-python":
            continue
        with_ = step.get("with") or {}
        assert "cache" not in with_, (workflow, job, step.get("with"))


def test_every_cache_save_is_gated_to_a_master_push():
    for workflow, job, step in _steps():
        if _action(step) != "actions/cache/save":
            continue
        gate = step.get("if") or ""
        assert "github.event_name == 'push'" in gate, (workflow, job, gate)
        assert "github.ref == 'refs/heads/master'" in gate, (workflow, job, gate)


def test_every_cache_restore_runs_on_every_event():
    for workflow, job, step in _steps():
        if _action(step) != "actions/cache/restore":
            continue
        assert "if" not in step, (workflow, job, step.get("if"))


def test_every_cache_save_directly_follows_the_dependency_install():
    for workflow, job, steps in _jobs():
        for index, step in enumerate(steps):
            if _action(step) != "actions/cache/save":
                continue
            predecessor = steps[index - 1] if index else {}
            assert "pip install" in (predecessor.get("run") or ""), (workflow, job, index)


def _github_number(value: str | int | float | bool | None) -> float:
    # Fail closed beyond JSON decimals, trimmed-empty zero, and plain ASCII
    # nonnumber words: actions/runner ExpressionUtility.ParseNumber (called by
    # EvaluationResult.CoerceTypes) also accepts hex, octal and infinity forms.
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return 0.0
        if re.fullmatch(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?", value):
            return float(value)
        assert (re.fullmatch(r"[A-Za-z]+", value)
                and value.casefold() not in {"infinity", "nan"}), (
                    "unmodelled Actions numeric conversion", value)
        return math.nan
    if value is None:
        return 0.0
    return float(value)


def _github_equal(value: object, literal: str | int) -> bool:
    assert value is None or isinstance(value, (str, int, float, bool)), value
    if isinstance(value, float):
        assert math.isfinite(value), value
    if isinstance(value, str) and isinstance(literal, str):
        return value.casefold() == literal.casefold()
    return _github_number(value) == _github_number(literal)


def _assert_one_writer(matrix: dict, gate: str) -> None:
    assert isinstance(matrix, dict) and matrix, matrix
    assert not {"include", "exclude"}.intersection(matrix), matrix
    terms = [term.strip() for term in gate.split("&&")]
    assert terms[:2] == ["github.event_name == 'push'", "github.ref == 'refs/heads/master'"], gate
    pinned = {}
    for term in terms[2:]:
        match = re.fullmatch(r"matrix\.([\w-]+) == (?:'([^']*)'|(\d+))", term)
        assert match, gate
        axis, quoted, numeric = match.groups()
        assert axis not in pinned, gate
        pinned[axis] = quoted if quoted is not None else int(numeric)
    assert pinned.keys() == matrix.keys(), gate
    admitted_jobs = 1
    for axis, literal in pinned.items():
        assert isinstance(matrix[axis], list), matrix
        admitted_jobs *= sum(_github_equal(value, literal) for value in matrix[axis])
    assert admitted_jobs == 1, (gate, admitted_jobs)


def _planned(doc: dict, matrix: dict) -> dict:
    """The matrix with each test-ratchet plan axis expanded to the shards it outputs."""
    expanded = dict(matrix)
    for axis, value in matrix.items():
        match = re.fullmatch(r"\$\{\{ fromJSON\(needs\.plan\.outputs\.([\w-]+)\)\.shard \}\}", str(value))
        if match:
            plan = doc["jobs"]["plan"]
            output = re.fullmatch(r"\$\{\{ steps\.([\w-]+)\.outputs\.matrix \}\}", plan["outputs"][match.group(1)])
            assert output, plan["outputs"]
            shards, = [int(step["with"]["shards"]) for step in plan["steps"] if step.get("id") == output.group(1)]
            expanded[axis] = [f"{index}/{shards}" for index in range(1, shards + 1)]
    return expanded


def test_a_matrix_job_saving_under_a_shared_key_saves_from_one_value():
    # A matrix runs the job once per value. When the save's key varies by
    # a matrix value (tests.yml keys its python-version matrix that way)
    # each job writes its own key and all may save. When the key does NOT
    # vary — the perturbed leg's three seed jobs share one pip key — N
    # jobs save under it, the losers fail on a key that already exists,
    # and the leg goes red on a cache race, never on a test. So that case
    # is pinned to one matrix job across all axes.
    for workflow, job_id, steps in _jobs():
        for step in steps:
            if _action(step) != "actions/cache/save":
                continue
            doc = yaml.safe_load((ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8")) or {}
            strategy = (doc["jobs"][job_id] or {}).get("strategy") or {}
            if "matrix" not in strategy:
                continue
            key = (step.get("with") or {}).get("key") or ""
            if "matrix." in key:
                continue
            # Schedule/dispatch-only workflows cannot enter the master-push save gate.
            events = doc.get("on", doc.get(True, {}))
            if not any(event in events for event in ("push", "workflow_call")):
                continue
            _assert_one_writer(_planned(doc, strategy["matrix"]), step.get("if") or "")


def test_restore_and_save_steps_share_their_cache_key():
    # One key per job, spelled identically in both steps: save stores under
    # exactly the key restore looks up. Whitespace is normalised so a
    # folded-scalar spelling cannot split the pair.
    for workflow, job, steps in _jobs():
        restore_keys = set()
        save_keys = set()
        for step in steps:
            key = " ".join(((step.get("with") or {}).get("key") or "").split())
            if _action(step) == "actions/cache/restore":
                restore_keys.add(key)
            if _action(step) == "actions/cache/save":
                save_keys.add(key)
        if not restore_keys and not save_keys:
            continue
        restore_only = {"reparse-gate", "pytest-thresholds", "ratchet", "baselines"}
        if workflow == "tests.yml" and job in restore_only:
            assert len(restore_keys) == 1 and not save_keys, (workflow, job)
        else:
            assert restore_keys == save_keys, (workflow, job)


@pytest.mark.parametrize("job_id, first", [("test", "1/4"), ("test-portable", "1/2")])
def test_only_one_pytest_shard_saves_the_shared_pip_cache(job_id, first):
    steps = next(steps for workflow, job, steps in _jobs() if (workflow, job) == ("tests.yml", job_id))
    save, = [step for step in steps if _action(step) == "actions/cache/save"]
    assert save["if"] == (
        "github.event_name == 'push' && github.ref == 'refs/heads/master' "
        f"&& matrix.shard == '{first}'")


def test_types_installs_and_caches_the_full_import_toolchain():
    steps = next(steps for workflow, job, steps in _jobs() if (workflow, job) == ("types.yml", "pyright"))
    install, = [step for step in steps if step.get("name") == "Install dependencies"]
    commands = install["run"].split("&&")
    dev, = [c for c in commands if "-r requirements-dev.txt" in c]
    assert "--require-hashes" in dev and any("-r backend/requirements.txt" in c for c in commands), (
        "runtime deps too, so pyright resolves third-party imports")
    assert "--upgrade" not in install["run"]
    caches = [step for step in steps if _action(step) in ("actions/cache/restore", "actions/cache/save")]
    assert len(caches) == 2


def _shell_commands(script: str, keep: Callable[[str], object]) -> list[tuple[str, list[str]]]:
    """(the operator before it, its words) for each command on the lines `keep` selects, comments dropped."""
    commands: list[tuple[str, list[str]]] = []
    for line in filter(keep, script.replace("\\\n", "").splitlines()):
        lexer = shlex.shlex(line, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        commands.append(("\n", []))
        for token in lexer:
            if token in OPERATORS:
                commands.append((token, []))
            else:
                commands[-1][1].append(token)
    return commands


def _commands(script: str, links: object = None) -> list[list[str]]:
    """Each pip install's words, then any operator that lets a later command run after it failed."""
    found = _shell_commands(script, PIP_INSTALL.search)
    after = [operator for operator, _ in found[1:]] + ["\n"]
    commands = [[RUNNER_TEMP.sub("${{ runner.temp }}", word) for word in words]
                + [operator] * (operator == "||") + [after[index]] * (after[index] not in {"&&", "\n"})
                for index, (operator, words) in enumerate(found) if PIP_INSTALL.match(" ".join(words))]
    return commands if links is None else [[f"PIP_FIND_LINKS={links}", *words] for words in commands]


def _expressions_spaced(text: str) -> str:
    # Trims each `${{ }}` body as the runner does, with no regex (CodeQL py/redos).
    head, _, rest = text.partition("${{")
    body, closed, tail = rest.partition("}}")
    if not closed:
        return text
    return f"{head}${{{{ {body.strip()} }}}}{_expressions_spaced(tail)}"


def _step_links(step: dict) -> object:
    env = step.get("env")
    links = env.get("PIP_FIND_LINKS") if isinstance(env, dict) else None
    return _expressions_spaced(links) if isinstance(links, str) else links


def _install_sites() -> dict[str, list[tuple[bool, list[list[str]]]]]:
    sites = {
        f"{workflow}:{job}": [("if" in step or bool(step.get("continue-on-error")),
                               _commands(step["run"], _step_links(step)))
                              for step in steps if "run" in step]
        for workflow, job, steps in _jobs()}
    stages = re.split(r"(?im)^[ \t]*FROM\b", (ROOT / "Dockerfile").read_text(encoding="utf-8"))
    for number, stage in enumerate(stages):
        sites[f"Dockerfile:{number}" if number else "Dockerfile"] = [(False, _commands(stage))]
    return sites


def _installs_backend(words: list[str]) -> bool:
    return any(posixpath.normpath(re.sub(r"^(?:--requirement=|-r)", "", word)) == BACKEND_REQUIREMENTS for word in words)


def _is_hashed_pyyaml(words: list[str]) -> bool:
    return ("install" in words and all(flag in words for flag in HASHED_FLAGS)
            and "requirements-pyyaml.txt" in words and not OPERATORS & set(words))


def _backend_sites(sites: dict[str, list[tuple[bool, list[list[str]]]]]) -> list[str]:
    return [site for site, steps in sites.items() if any(_installs_backend(words) for _, installs in steps for words in installs)]


def _lacks_hashed_pyyaml(installs: list[list[str]], first: int) -> bool:
    return not any(_is_hashed_pyyaml(before) for before in installs[:first])


def _sites_without_hashed_pyyaml_first(sites: dict[str, list[tuple[bool, list[list[str]]]]]) -> list[str]:
    violations = []
    for site in _backend_sites(sites):
        earlier: list[list[str]] = []
        for skippable, installs in sites[site]:
            first = next((index for index, words in enumerate(installs) if _installs_backend(words)), None)
            if first is not None and _lacks_hashed_pyyaml(earlier + installs, len(earlier) + first):
                violations.append(site)
                break
            if not skippable:
                earlier += installs
    return violations


def test_every_backend_requirements_install_follows_the_hashed_pyyaml_install():
    sites = _install_sites()
    assert not _sites_without_hashed_pyyaml_first(sites)


def _builds_after_the_backend(script: str) -> bool | None:
    """None when the script installs no backend; else whether a later command runs the native build, its failure fatal."""
    commands = _shell_commands(script, lambda line: "requirements.txt" in line or NATIVE_BUILD in line)
    first = next((index for index, (_, words) in enumerate(commands)
                  if PIP_INSTALL.match(" ".join(words)) and _installs_backend(words)), None)
    after = [operator for operator, _ in commands[1:]] + ["\n"]
    return None if first is None else any(
        [word for word in words if not re.match(r"\w+=", word)][:1] == [NATIVE_BUILD] and operator in BEFORE and after[index] in AFTER
        for index, (operator, words) in enumerate(commands) if index > first)


def test_every_backend_install_builds_the_extension_and_keys_its_cache_on_the_build_manifest():
    # The backend imports claudit_json, which no requirements file carries.
    built = {}
    for workflow, job, steps in _jobs():
        verdicts = [verdict for step in steps if (verdict := _builds_after_the_backend(step.get("run") or "")) is not None]
        if verdicts:
            built[f"{workflow}:{job}"] = all(verdicts)
            keys = [(step.get("with") or {}).get("key") or "" for step in steps if _action(step).startswith("actions/cache/")]
            assert all("'requirements-build.txt'" in key for key in keys if "hashFiles(" in key), (workflow, job)
    assert {"tests.yml:test-portable", "tests.yml:codec", "types.yml:pyright"} <= set(built), built
    assert all(built.values()), sorted(site for site, ok in built.items() if not ok)


def test_only_the_job_measuring_c_coverage_builds_the_extension_for_gcov():
    # test-ratchet's c input reads the CLAUDIT_NATIVE_COVERAGE=1 build's gcov data; every other job tests the plain build.
    jobs = {}
    for path in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
        jobs.update({f"{path.name}:{job}": body for job, body in yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"].items()})
    measured = {site for site, job in jobs.items() for step in job.get("steps") or []
                if _action(step).endswith("/test-ratchet/run") and "c" in (step.get("with") or {})}
    switched = {site for site, job in jobs.items() if "CLAUDIT_NATIVE_COVERAGE" in json.dumps(job)}
    builds = [words for step in jobs["tests.yml:test"]["steps"]
              for _, words in _shell_commands(step.get("run") or "", lambda line: NATIVE_BUILD in line) if NATIVE_BUILD in words]
    assert measured == switched == {"tests.yml:test"}, (measured, switched)
    assert builds == [["CLAUDIT_NATIVE_COVERAGE=1", NATIVE_BUILD]], builds
    git_meta.require_own_git_metadata(ROOT)  # the c patterns match every tracked source and header the build compiles
    run = next(step["with"] for step in jobs["tests.yml:test"]["steps"] if _action(step).endswith("/test-ratchet/run"))
    sources = subprocess.run(["git", "ls-files", "native/src"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
    assert sources and all(any(PurePosixPath(path).full_match(glob) for glob in run["c"].split("\n")) for path in sources), run
    assert run["c-profiles"] == "native/build", run


def test_only_the_coverage_switch_set_to_1_instruments_the_build():
    flags = runpy.run_path(str(ROOT / "native" / "setup.py"))["coverage_flags"]
    switch = [{}, {"CLAUDIT_NATIVE_COVERAGE": "0"}, {"CLAUDIT_NATIVE_COVERAGE": "1"}]
    assert [flags(environ) for environ in switch] == [([], []), ([], []), (["--coverage", "-O0"], ["--coverage"])]


def test_every_script_a_windows_cell_runs_is_checked_out_with_lf_endings():
    # Git for Windows checks text out as CRLF by default, which breaks a bash script's shebang.
    git_meta.require_own_git_metadata(ROOT)
    docs = [yaml.safe_load(path.read_text(encoding="utf-8")) for path in sorted((ROOT / ".github" / "workflows").glob("*.yml"))]
    scripts = sorted({script for doc in docs for job in (doc.get("jobs") or {}).values()
                      if "windows" in json.dumps([job.get("runs-on"), (job.get("strategy") or {}).get("matrix")])
                      for step in job.get("steps") or [] for script in re.findall(r"[\w./-]+\.sh\b", step.get("run") or "")})
    attributes = subprocess.run(["git", "check-attr", "eol", "--", *scripts], cwd=ROOT, capture_output=True, text=True, check=True)
    assert {"scripts/ci/retry.sh", NATIVE_BUILD} <= set(scripts), scripts
    assert attributes.stdout.splitlines() == [f"{script}: eol: lf" for script in scripts], attributes.stdout
