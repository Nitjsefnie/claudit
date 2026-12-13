"""The JS/CI toolchain pins are a manifest Dependabot can see.

package.json and package-lock.json install through npm ci under one npm Dependabot entry, and ESLint's flat config (ESLint 10 reads no eslintrc) carries the rule, parser and globals settings the gates need:

- every tool version is an EXACT pin, the manifest is private and carries no runtime `dependencies`;
- exactly ONE npm entry owns the manifest (tests/test_dependabot_coverage.py does the same for pip);
- no workflow pins an npm package inline;
- the flat config carries the gate's five rules, its environment, parser options and cross-file globals; the `globals` entry ties the browser set to the manifest, so a bump that moves the set arrives as a manifest diff;
- the JS coverage gate folds V8 captures with the AST converter and reads one decimal off `total.lines.pct`.

`npm ci` is not exercised here: this file must pass with no `node_modules`.
"""
from __future__ import annotations

import json
import re
import shlex
from pathlib import Path

import yaml

from tests.test_workflow_fetch_retry import _kinds

REPO_ROOT = Path(__file__).resolve().parents[1]
PACKAGE_JSON = REPO_ROOT / "package.json"
PACKAGE_LOCK = REPO_ROOT / "package-lock.json"
FLAT_CONFIG = REPO_ROOT / "eslint.config.mjs"
DEPENDABOT = REPO_ROOT / ".github" / "dependabot.yml"
WORKFLOWS = REPO_ROOT / ".github" / "workflows"

# The NAMES are the pin; the VERSIONS are data Dependabot bumps. The shape stays frozen: every version an exact `\d+.\d+.\d+`, and the tool SET changes only in a reviewed diff.
EXPECTED_DEV_TOOLS = (
    "playwright",
    "eslint",
    "eslint-plugin-react",
    "globals",
)

# The gate's rule set; `caughtErrors` is "none" because ESLint 9's default "all" would flag every deliberate `catch (e)`.
EXPECTED_RULES = {
    "no-undef": "error",
    "no-unused-vars": ["error", {"caughtErrors": "none"}],
    "react/jsx-no-undef": ["error", {"allowGlobals": True}],
    "react/jsx-uses-vars": "error",
    "react/jsx-uses-react": "error",
}

EXPECTED_CROSS_FILE_GLOBALS = 95

# `.jsx` is not a default flat-config lint target; unlisted, the gate's own `src/**/*.jsx` argument matches nothing and eslint exits 2.
EXPECTED_LINT_GLOBS = ["**/*.js", "**/*.jsx"]

# An inline `<pkg>@<version>` on any npm command (`install`, `i`, `ci`, `add`, `npx`) is invisible to every update mechanism; bodies are joined across backslash-continuations first.
_INLINE_NPM_PIN = re.compile(r"(?:\bnpm\s+(?:install|i|ci|add)\b|\bnpx\b)[^\n]*@\d")
_LINE_CONTINUATION = re.compile(r"\\\s*\n")


def _run_bodies(doc: dict) -> list[str]:
    """Every `run:` body, continuation-joined, the way the shell reads it."""
    return [_LINE_CONTINUATION.sub(" ", run) for run in _step_runs(doc)]


def _package() -> dict:
    return json.loads(PACKAGE_JSON.read_text(encoding="utf-8"))


def _workflow(name: str) -> dict:
    doc = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    return doc or {}


def _step_runs(doc: dict) -> list[str]:
    runs: list[str] = []
    jobs = list((doc.get("jobs") or {}).values())
    if (doc.get("runs") or {}).get("using") == "composite":
        jobs.append(doc["runs"])
    for job in jobs:
        for step in (job or {}).get("steps") or []:
            run = (step or {}).get("run")
            if run:
                runs.append(run)
    return runs


def _flat_rules() -> dict:
    """The `rules: {…}` block of the flat config, read from the source (node is no prerequisite here): each line is `'name': value,`, JSON once the quotes are doubled."""
    text = FLAT_CONFIG.read_text(encoding="utf-8")
    block = re.search(r"^\s{4}rules: \{(.*?)^\s{4}\},", text, re.S | re.M)
    assert block, f"{FLAT_CONFIG.name}: no `rules: {{…}}` block at four-space indent; the rule set could not be read"
    rules: dict = {}
    for line in block.group(1).splitlines():
        entry = re.match(r"^\s*'([^']+)':\s*(.+?),?\s*$", line)
        if not entry:
            continue
        name, value = entry.groups()
        rules[name] = json.loads(value.replace("'", '"'))
    return rules


_EXACT_VERSION = re.compile(r"\d+\.\d+\.\d+")


def test_ci_tools_are_pinned_to_exact_versions() -> None:
    """Exact version shapes, never the versions themselves: no range, tilde or caret may permit a new version at install time."""
    dev = _package().get("devDependencies") or {}
    assert set(dev) == set(EXPECTED_DEV_TOOLS), f"package.json devDependencies no longer name exactly the pinned toolchain: {sorted(dev)} (expected {sorted(EXPECTED_DEV_TOOLS)})"
    offenders = {name: version for name, version in dev.items() if not _EXACT_VERSION.fullmatch(version)}
    assert not offenders, f"devDependencies left the exact-pin shape: {offenders!r}"


def test_manifest_is_private_and_carries_no_runtime_dependencies() -> None:
    """The manifest is for CI tools only: the frontend has no npm dependency (CONTRIBUTING.md)."""
    package = _package()
    assert package.get("private") is True, "package.json is not private"
    assert "dependencies" not in package, "package.json grew runtime dependencies; the frontend's React is vendored"


def test_peer_override_pins_the_react_plugin_to_our_eslint() -> None:
    """The plugin's peer range stops at eslint ^9.7; without the `$eslint` override `npm ci` fails with ERESOLVE and BOTH js gates go red."""
    overrides = _package().get("overrides") or {}
    assert (overrides.get("eslint-plugin-react") or {}).get("eslint") == "$eslint", "package.json lost the eslint-plugin-react peer override"


def test_the_lockfile_is_committed_and_matches_the_manifest() -> None:
    """`npm ci` installs the lockfile: a missing one, or one out of step with the manifest, makes it refuse."""
    assert PACKAGE_LOCK.is_file(), f"{PACKAGE_LOCK.name} is not committed"
    lock = json.loads(PACKAGE_LOCK.read_text(encoding="utf-8"))
    assert lock.get("lockfileVersion") >= 3, "package-lock.json is not a modern lockfile"
    root = (lock.get("packages") or {}).get("") or {}
    assert root.get("devDependencies") == _package()["devDependencies"], "package-lock.json's root devDependencies differ from package.json's"
    # npm installs the resolved node entries, not the root block Dependabot edits; a root and node that disagree make `npm ci` refuse.
    for name, version in _package()["devDependencies"].items():
        node = (lock.get("packages") or {}).get(f"node_modules/{name}") or {}
        assert node.get("version") == version, (
            f"package-lock.json resolves {name} to {node.get('version')!r}, "
            f"not the pinned {version!r}; npm ci installs the resolved node, "
            "not the root block's pin")


def test_exactly_one_npm_entry_owns_the_manifest() -> None:
    """One updater entry per manifest; a second npm entry would open each update twice."""
    doc = yaml.safe_load(DEPENDABOT.read_text(encoding="utf-8")) or {}
    npm_entries = [entry for entry in (doc.get("updates") or [])
                   if entry.get("package-ecosystem") == "npm"]
    assert len(npm_entries) == 1, f"expected exactly one npm update entry, found {len(npm_entries)}: {[e.get('directory') for e in npm_entries]}"
    directory = str(npm_entries[0].get("directory") or "").strip("/")
    assert directory == "", f"the npm entry watches {directory!r}, which holds no package.json; the manifest is at the repository root"


def test_no_workflow_pins_an_npm_package_inline() -> None:
    """The inline pin, in every workflow of both extensions."""
    offenders = []
    paths = sorted(WORKFLOWS.glob("*.yml")) + sorted(WORKFLOWS.glob("*.yaml"))
    assert paths, "no workflow found; the scan would pass on an empty tree"
    for path in paths:
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for run in _run_bodies(doc):
            for match in _INLINE_NPM_PIN.finditer(run):
                offenders.append(f"{path.name}: {match.group(0).strip()}")
    assert not offenders, "a workflow installs an npm package with an inline @version, which no update mechanism can see (issue #361): " + "; ".join(offenders)


def test_both_js_gates_install_from_the_lockfile() -> None:
    """`npm ci` as a command (the fetch guard's reader names each command's fetch, so a comment or `echo` is none): `npm install` can rewrite the tree under a pinned manifest."""
    for name in ("eslint.yml", "tests.yml"):
        assert "npm ci" in [kind for run in _run_bodies(_workflow(name)) for kind in _kinds(run)], f"{name} has no `npm ci` command; install from package-lock.json"


def test_the_gate_step_runs_the_manifest_lint_script() -> None:
    steps = [run for run in _step_runs(_workflow("eslint.yml")) if "npx --no-install eslint" in run]
    assert len(steps) == 1, f"eslint.yml has {len(steps)} steps running `npx --no-install eslint`, not one"
    step, = steps
    script = _package()["scripts"]["lint"]
    assert shlex.split(step) == ["npx", "--no-install", *shlex.split(script)], f"eslint.yml lints with {step.strip()!r} while `npm run lint` is {script!r}"


def test_flat_config_keeps_the_eslintrc_rule_set() -> None:
    """The same five rules and options as `.eslintrc.json`, as far as a line regex over the first `rules:` block sees (a spread or second config object escapes it; the eslint gate is the backstop)."""
    rules = _flat_rules()
    assert rules == EXPECTED_RULES, f"the flat config's rule set drifted: {rules!r} (expected {EXPECTED_RULES!r})"


def test_flat_config_still_supplies_the_browser_environment() -> None:
    """no-undef needs globals.browser; pinning the package in EXPECTED_DEV_TOOLS makes any change to that set a manifest diff."""
    text = FLAT_CONFIG.read_text(encoding="utf-8")
    assert "...globals.browser" in text, f"{FLAT_CONFIG.name} no longer spreads globals.browser into languageOptions.globals"
    assert "globals" in EXPECTED_DEV_TOOLS, "the globals pin is gone, so the browser environment is whatever npm resolves"


def test_flat_config_keeps_the_parser_options() -> None:
    """`sourceType`, `ecmaVersion` and JSX parsing are all load-bearing: flat config defaults to `module`, JSX parsing is off unless set, and `ecmaVersion` supplies the ES built-ins."""
    text = FLAT_CONFIG.read_text(encoding="utf-8")
    for pattern, what in (
        (r"ecmaVersion:\s*2024", "ecmaVersion 2024 (the ES built-ins)"),
        (r"sourceType:\s*'script'", "sourceType 'script' (src/ are classic scripts)"),
        (r"ecmaFeatures:\s*\{\s*jsx:\s*true\s*\}", "ecmaFeatures.jsx (every panel is .jsx)"),
    ):
        assert re.search(pattern, text), f"{FLAT_CONFIG.name} no longer sets {what}"


def _declared_cross_file_globals() -> set[str]:
    text = FLAT_CONFIG.read_text(encoding="utf-8")
    block = re.search(r"const CROSS_FILE_GLOBALS = \{(.*?)^\};", text, re.S | re.M)
    assert block, f"{FLAT_CONFIG.name}: no CROSS_FILE_GLOBALS block"
    return set(re.findall(r"^\s*'?([A-Za-z_$][\w$]*)'?:", block.group(1), re.M))


def _names_the_tree_defines() -> set[str]:
    """Every top-level name `src/` or `public/index.html` defines: classic scripts, so a top-level declaration or a `window.` assignment is a global; React and ReactDOM load from /vendor/."""
    defined: set[str] = set()
    sources = list((REPO_ROOT / "src").rglob("*.js")) \
        + list((REPO_ROOT / "src").rglob("*.jsx")) \
        + [REPO_ROOT / "public" / "index.html"]
    for path in sources:
        text = path.read_text(encoding="utf-8")
        defined |= set(re.findall(r"^function ([A-Za-z_$][\w$]*)", text, re.M))
        defined |= set(re.findall(r"^(?:const|let|var)\s+([A-Za-z_$][\w$]*)", text, re.M))
        defined |= set(re.findall(r"window\.([A-Za-z_$][\w$]*)\s*=", text))
    return defined | {"React", "ReactDOM"}


def test_flat_config_keeps_the_cross_file_globals() -> None:
    """No declared name is one the tree stopped defining, and the list is exactly EXPECTED_CROSS_FILE_GLOBALS long, so any added or dropped name is a reviewed diff (the `no-undef` gate catches a missing one)."""
    declared = _declared_cross_file_globals()
    stale = sorted(declared - _names_the_tree_defines())
    assert not stale, f"CROSS_FILE_GLOBALS declares names nothing in src/ or public/index.html defines any more: {stale}"
    assert len(declared) == EXPECTED_CROSS_FILE_GLOBALS, f"CROSS_FILE_GLOBALS holds {len(declared)} names, not {EXPECTED_CROSS_FILE_GLOBALS}"


def test_flat_config_lints_js_and_jsx() -> None:
    """Flat config lints only .js/.cjs/.mjs by default; every panel is .jsx."""
    text = FLAT_CONFIG.read_text(encoding="utf-8")
    match = re.search(r"^\s{4}files: \[(.*?)\],", text, re.M)
    assert match, f"{FLAT_CONFIG.name}: no `files: [...]` entry"
    globs = re.findall(r"'([^']+)'", match.group(1))
    assert globs == EXPECTED_LINT_GLOBS, f"the files glob is {globs!r}, not {EXPECTED_LINT_GLOBS!r}"


NODE_STALL_STEPS = (("tests.yml", "test", "Run tests"),
                    ("tests.yml", "test-portable", "Run tests"),
                    ("test-data.yml", "perturbed-suite", "Perturb and test"),
                    ("test-data-explore.yml", "perturbed-suite-explore",
                     "Perturb and test, per wall-clock seed"))


def test_the_listed_node_backed_ci_steps_record_where_node_stalled() -> None:
    steps = {}
    for name, job, step_name in NODE_STALL_STEPS:
        steps[f"{name}/{job}"], = (step for step in _workflow(name)["jobs"][job]["steps"]
                                   if step.get("name") == step_name)
    unset = [label for label, step in steps.items()
             if (step.get("env") or {}).get("CLAUDIT_DEBUG_NODE_STALL") != "1"]
    assert not unset, f"CLAUDIT_DEBUG_NODE_STALL is not '1' on {unset}"
