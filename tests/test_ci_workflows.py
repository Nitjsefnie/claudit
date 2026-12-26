"""Keep coupled CodeQL actions compatible and CI-tool pins discoverable.
Use decoded YAML to reject comment decoys, but inspect pin comments as text. Dependabot groups atomic action updates; manifests expose tool pins to audit."""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

import pytest
import yaml

from tests.workflow_checks import dockerfile_from_reference, exec_step, references

REPO_ROOT = Path(__file__).resolve().parents[1]

CODEQL_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "codeql.yml"
DEPENDABOT = REPO_ROOT / ".github" / "dependabot.yml"
WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"
ZIZMOR_MANIFEST = REPO_ROOT / "requirements-zizmor.txt"
POSIX = pytest.mark.skipif(sys.platform == "win32", reason="the step runs under POSIX Bash here")

# a pip requirement carrying a version spec — the inline-pin shape
# Dependabot can never see. Single-char comparison operators need a
# digit/letter after them so a `> audit.out` redirect never matches.
_REQ_OPERATOR = re.compile(r"[A-Za-z0-9_.\[\]-]+\s*(==|~=|!=|<=|>=|<(?=[0-9A-Za-z])|>(?=[0-9A-Za-z]))")


def _run_blocks(path: Path) -> list[str]:
    """Every step's `run:` string in one workflow, YAML-decoded."""
    doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    runs = [(step or {}).get("run") for job in (doc.get("jobs") or {}).values() for step in (job or {}).get("steps") or []]
    return [run for run in runs if isinstance(run, str)]


def _pip_install_segments(run: str) -> list[str]:
    """Each `pip install` command's argument segment, continuations joined."""
    segments: list[str] = []
    lines = run.splitlines()
    for i, line in enumerate(lines):
        if not re.search(r"\bpip3?\s+install\b", line):
            continue
        segment = line
        j = i
        while segment.rstrip().endswith("\\") and j + 1 < len(lines):
            j += 1
            segment = segment.rstrip().removesuffix("\\") + " " + lines[j]
        segments.append(segment)
    return segments


# `uses: github/codeql-action/<step>@<sha>  # vX.Y.Z` — text-only, by
# necessity: a YAML parse drops comments.
_PIN_COMMENT = re.compile(r"uses:\s*github/codeql-action/(?P<step>\S+)@(?P<sha>[0-9a-f]{40})\s+#\s*(?P<comment>\S+)")


def _codeql_action_uses() -> list[tuple[str, str]]:
    """Yield (step, uses-ref) for every codeql-action step of codeql.yml."""
    doc = yaml.safe_load(CODEQL_WORKFLOW.read_text(encoding="utf-8")) or {}
    uses: list[tuple[str, str]] = []
    for job in (doc.get("jobs") or {}).values():
        for step in (job or {}).get("steps") or []:
            action, _, sha = ((step or {}).get("uses") or "").partition("@")
            if action.rstrip("/") in ("github/codeql-action/init", "github/codeql-action/analyze"):
                uses.append((action.rstrip("/").rsplit("/", 1)[1], sha))
    return uses


def test_codeql_action_pins_share_one_sha() -> None:
    uses = _codeql_action_uses()
    steps = {step for step, _ in uses}
    # the oracle must be live: a refactor that renames the steps or the
    # workflow must not silence this file into a vacuous pass
    assert {"init", "analyze"} <= steps, f"missing pins: {sorted(steps)}"
    shas = {sha for _, sha in uses}
    assert len(shas) == 1, f"codeql-action pins disagree — init and analyze must run the same version or every CodeQL run fails at SARIF processing: {sorted(shas)}"
    assert all(sha for _, sha in uses), "a codeql-action pin carries no SHA"


def test_codeql_action_pin_comments_are_immutable_release_tags() -> None:
    text = CODEQL_WORKFLOW.read_text(encoding="utf-8")
    comments = {match["step"]: match["comment"] for match in _PIN_COMMENT.finditer(text)}
    # the oracle must be live: exactly the two coupled steps' comments
    assert set(comments) == {"init", "analyze"}, f"expected the init and analyze pin comments, found {sorted(comments)}"
    # a floating major tag (# v4) decays when upstream re-points it, so each
    # comment must name a release tag of the immutable vX.Y.Z SHAPE. The
    # shape is the convention this gate enforces; a release's actual
    # immutability (its `immutable` flag) is verified reviewer-side, never
    # by a name pattern.
    bad = {c for c in comments.values() if not re.fullmatch(r"v\d+\.\d+\.\d+", c)}
    assert not bad, f"pin comments are not vX.Y.Z release tags: {sorted(bad)}"
    assert len(set(comments.values())) == 1, f"pin comments disagree across steps: {sorted(comments.values())}"


def test_dependabot_groups_action_updates_into_one_pr() -> None:
    doc = yaml.safe_load(DEPENDABOT.read_text(encoding="utf-8")) or {}
    entries = [entry for entry in doc.get("updates") or [] if (entry or {}).get("package-ecosystem") == "github-actions"]
    assert len(entries) == 1, f"expected exactly one github-actions update entry, found {len(entries)}"
    # Every directory holding a `uses:` pin needs a lane: "/" reads only the workflows.
    homes = {"/"} | {"/" + p.parent.relative_to(REPO_ROOT).as_posix() for p in (REPO_ROOT / ".github").rglob("action.y*ml")}
    watched = entries[0].get("directories") or [entries[0].get("directory")]
    unwatched = [h for h in sorted(homes) if not any(PurePosixPath(h).full_match(d) for d in watched)]
    assert not unwatched, f"no github-actions directory {watched} watches {unwatched}"
    groups = entries[0].get("groups") or {}
    assert groups, ("the github-actions entry must group its updates — ungrouped, Dependabot files one half-bump PR per codeql-action pin")
    versions = [group for group in groups.values() if isinstance(group, dict)
                and group.get("applies-to", "version-updates") == "version-updates" and "*" in (group.get("patterns") or [])]
    assert versions, 'the entry needs a version-updates group, the default kind, with a catch-all "*" pattern: a security-updates-only or narrowed group never bundles the weekly bump'


def test_every_group_has_a_security_updates_twin() -> None:
    """Dependabot groups default to version updates, excluding security updates.
    Security and version groups must match in every key except applies-to, including patterns, exclude-patterns, update-types and dependency-type.
    Otherwise a CodeQL update can split init and analyze across versions."""
    doc = yaml.safe_load(DEPENDABOT.read_text(encoding="utf-8")) or {}
    unpaired = []
    for entry in doc.get("updates") or []:
        groups = {name: group for name, group in ((entry or {}).get("groups") or {}).items() if isinstance(group, dict)}
        shape = {name: {k: v for k, v in group.items() if k != "applies-to"} for name, group in groups.items()}
        kind = {name: group.get("applies-to", "version-updates") for name, group in groups.items()}
        opposite = {"version-updates": "security-updates", "security-updates": "version-updates"}
        for name in groups:
            if not any(n != name and kind[n] == opposite[kind[name]] and shape[n] == shape[name] for n in groups):
                unpaired.append((entry.get("package-ecosystem"), name, kind[name], sorted(shape[name])))
    assert not unpaired, ("a group has no twin of the opposite applies-to kind carrying an identical rule, so that kind's bumps arrive unbundled or bundled "
                          "differently: " + repr(unpaired))


_SUBJECT_TYPE = {"pip": "build", "npm": "build", "github-actions": "ci", "docker": "ci"}


def test_dependabot_subjects_carry_a_conventional_type_and_scope() -> None:
    doc = yaml.safe_load(DEPENDABOT.read_text(encoding="utf-8")) or {}
    entries = doc["updates"]
    assert {entry["package-ecosystem"] for entry in entries} == set(_SUBJECT_TYPE)
    for entry in entries:
        assert entry.get("commit-message") == {"prefix": _SUBJECT_TYPE[entry["package-ecosystem"]], "include": "scope"}, entry["package-ecosystem"]


# A step that runs an image instead of an action: `uses: docker://image`.
_DOCKER_REF = "docker://"


def _workflow_files() -> list[Path]:
    """Every workflow file. GitHub reads `.yml` AND `.yaml`."""
    return sorted(set(WORKFLOWS_DIR.glob("*.yml")) | set(WORKFLOWS_DIR.glob("*.yaml")))


def _job_container_images(job: dict) -> list[tuple[str, str]]:
    """(label, image) for mapping or string job containers; both shapes run images."""
    container = job.get("container")
    image = container.get("image") if isinstance(container, dict) else container if isinstance(container, str) else None
    return [("container", image)] if image else []


def _service_images() -> list[tuple[str, str]]:
    """Enumerate decoded service, job-container and docker:// step images.
    Cover both job-container shapes so shorthand cannot bypass the sweep."""
    found: list[tuple[str, str]] = []
    for path in _workflow_files():
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for job_name, job in (doc.get("jobs") or {}).items():
            job = job or {}
            where = f"{path.name}:jobs.{job_name}"
            found.extend((f"{where}.{label}", image) for label, image in _job_container_images(job))
            found.extend((f"{where}.services.{name}", svc["image"]) for name, svc in (job.get("services") or {}).items() if (svc or {}).get("image"))
            uses = [(step or {}).get("uses") or "" for step in job.get("steps") or []]
            found.extend((f"{where}.steps[{i}]", ref[len(_DOCKER_REF):]) for i, ref in enumerate(uses) if isinstance(ref, str) and ref.startswith(_DOCKER_REF))
    return found


POSTGRES_PRIMARY = "mirror.gcr.io/library/postgres:"


def test_every_postgres_job_uses_the_cached_action() -> None:
    """A service/container bypass would pull before the cache can restore."""
    postgres = [(where, image) for where, image in _service_images() if "postgres" in image]
    assert not postgres, postgres
    docs = [(path.name, yaml.safe_load(path.read_text(encoding="utf-8")) or {}) for path in _workflow_files()]
    callers = [name for name, doc in docs for job in (doc.get("jobs") or {}).values() for step in job.get("steps", []) if step.get("uses") == "$/.github/actions/postgres"]
    assert sorted(callers) == sorted(["tests.yml", "tests.yml", "test-data.yml", "test-data-explore.yml", "smoke.yml", "refresh-pricing.yml"]), callers


def test_postgres_action_uses_the_gcr_mirror_primary() -> None:
    """The pinned primary reference is the Google mirror; public ECR falls back."""
    reference = dockerfile_from_reference(REPO_ROOT / "compose/postgres/Dockerfile")
    assert reference.startswith(POSTGRES_PRIMARY)


def _dependabot_docker_files() -> list[Path]:
    """The files each docker entry directory hands Dependabot's fetchers, no subdirectory: its own Dockerfile-named and undotted YAML files.
    https://github.com/dependabot/dependabot-core/blob/b6ba589ca30383994116ac28643e89a5012f81f6/docker/lib/dependabot/shared/shared_file_fetcher.rb#L18-L120"""
    doc = yaml.safe_load(DEPENDABOT.read_text(encoding="utf-8")) or {}
    found: set[Path] = set()
    for entry in (e for e in doc["updates"] if e["package-ecosystem"] == "docker"):
        for pattern in entry.get("directories") or [entry.get("directory")]:
            dirs = [d for d in REPO_ROOT.glob(pattern.strip("/")) if d.is_dir()] if pattern.strip("/") else [REPO_ROOT]
            files = [f for d in dirs for f in d.iterdir() if f.is_file()]
            dockerfiles = [f for f in files if re.search("(?i)dockerfile|containerfile", f.name)]
            yamls = [f for f in files if _YAML_NAME.search(f.name)]
            assert dockerfiles or any(_fetched_docs(f) is not None for f in yamls), f"Dependabot finds no Dockerfile, manifest or values in {pattern}"
            found.update(dockerfiles, yamls)
    return sorted(found)


_YAML_NAME = re.compile(r"(?i)^[^.].*\.ya?ml$")
_POD = "apiVersion: v1\nkind: Pod\nspec:\n  containers:\n  - image: "
# A public ECR image with the tag or digest without which Dependabot looks nothing up; unanchored at the end, as its IMAGE_SPEC is.
_PUBLIC_ECR = re.compile(r"(?am)^(?i:public\.ecr\.aws)(?::\d+)?(?:/[a-z\d]+(?:(?:[._]|__|-+)[a-z\d]+)*)+(?::\w|@sha256:[0-9a-f]{64})")


class _AnyTagLoader(yaml.SafeLoader):
    def construct_object(self, node: yaml.Node, deep: bool = False) -> object:
        if node.tag not in self.yaml_constructors:  # Psych resolves unknown tags implicitly (!x '' is null); !str, = and << are text.
            node.tag = self.DEFAULT_SCALAR_TAG if isinstance(node, yaml.ScalarNode) and (node.tag == "!str" or node.value in ("=", "<<")) else self.resolve(type(node), node.value, (True, False))
        return super().construct_object(node, deep)


def _fetched_docs(path: Path) -> list[object] | None:
    """The documents of a YAML file Dependabot fetches (Helm values by name, or a Kubernetes first resource), else None."""
    docs = [doc for doc in yaml.load_all(path.read_text(encoding="utf-8"), Loader=_AnyTagLoader) if doc is not None]
    helm = re.search(r"(?i)values[-\w.]*\.ya?ml$", path.name)
    return docs if helm or docs and isinstance(docs[0], dict) and {"apiVersion", "kind"} <= set(docs[0]) else None


def _yaml_images(node: object) -> list[str]:
    """Every `image:` at any depth: a string, or what Dependabot's `parse_helm` makes of a mapping."""
    if not isinstance(node, dict):
        return [ref for item in node for ref in _yaml_images(item)] if isinstance(node, list) else []
    image = node.get("image")
    if isinstance(image, dict):
        repo, tag = image.get("repository"), image.get("tag", image.get("version"))
        skipped = not isinstance(repo, str) or tag is None or tag is False or not re.search(r"(?am)^\w", str(tag)) or "{{" in str(tag)
        image = None if skipped else "/".join(str(part) for part in (image.get("registry"), repo) if part is not None and part is not False) + ":" + re.sub(r"(?ams)\A.*?^(?=\w)", "", str(tag))
    return ([image] if image and isinstance(image, str) else []) + _yaml_images(list(node.values()))


def _image_refs(path: Path) -> list[str]:
    """A Dockerfile's FROM references (`$` for none), or the images of a YAML file Dependabot fetches."""
    if _YAML_NAME.search(path.name):
        return _yaml_images(_fetched_docs(path) or [])
    return [next((word for word in words[1:] if not word.startswith("--")), "$")
            for words in map(str.split, path.read_text(encoding="utf-8").splitlines()) if words and words[0].upper() == "FROM"]


def _public_ecr_refs(files: list[Path]) -> tuple[int, list[tuple[Path, str]]]:
    """(references read, those refused: in YAML a public ECR lookup; in a Dockerfile public ECR, or unjudgeable for a `$` or `\\` in it)."""
    refs = [(path, ref) for path in files for ref in _image_refs(path)]
    return len(refs), [(path, ref) for path, ref in refs if (
        _PUBLIC_ECR.search(ref) if _YAML_NAME.search(path.name)
        else "$" in ref or "\\" in ref or ref.split("/")[0].split(":")[0].lower() == "public.ecr.aws")]


def test_no_dependabot_owned_image_names_public_ecr() -> None:
    """Public ECR answers Dependabot's anonymous manifest HEAD with an unretried 429."""
    read, refused = _public_ecr_refs(_dependabot_docker_files())
    assert read and not refused, refused


@pytest.mark.parametrize("name,text,read,refused", [
    ("Dockerfile", "FROM public.ecr.aws/docker/library/python:3\n", 1, ["public.ecr.aws/docker/library/python:3"]),
    ("Dockerfile", "from --platform=linux/amd64 Public.ECR.aws:443/a/b AS base\n", 1, ["Public.ECR.aws:443/a/b"]),
    ("Dockerfile", "FROM mirror.gcr.io/library/python:3 AS a\nFROM public.ecr.aws/b/c\n", 2, ["public.ecr.aws/b/c"]),
    ("Dockerfile", "ARG BASE\nFROM ${BASE}\nFROM \\\n  mirror.gcr.io/d/e\nFROM\n", 3, ["${BASE}", "\\", "$"]),
    ("Dockerfile", "FROM public.ecr.aws.example/f\nFROM mirror.gcr.io/public.ecr.aws/g\n", 2, []),
    ("pod.yaml", f"{_POD}public.ecr.aws/h:1\n  - image: mirror.gcr.io/i:1\n", 2, ["public.ecr.aws/h:1"]),
    ("pods.YML", f"\ufeff---\n{_POD}mirror.gcr.io/j:1\n---\nimage: public.ecr.aws/k:1\n", 2, ["public.ecr.aws/k:1"]),
    ("values-prod.yaml", "a:\n  image: {registry: public.ecr.aws, repository: l/m, tag: 1}\nimage: {repository: n, tag: 1}\n", 2, ["public.ecr.aws/l/m:1"]),
    ("compose.yaml", "services:\n  db:\n    image: public.ecr.aws/o:1\n    ports: !reset []\n", 0, []),
    ("tag.yaml", f"{_POD}!override public.ecr.aws/p:1\n  a: !reset []\n  b: !x {{c: 1}}\n  d: [=, <<, !str []]\n  e: {{f: =, g: <<, h: !str {{}}}}\n", 1, ["public.ecr.aws/p:1"]),
    ("skip.yaml", f"{_POD}public.ecr.aws/q\n  - image: public.ecr.aws/q:${{X}}\n  - image: ${{R}}/a:1\n  - image: public.ecr.aws/${{X}}:1\n  - image: {{repository: 'public.ecr.aws/a:1', tag: ''}}\n  - image: {{registry: public.ecr.aws, repository: 'public.ecr.aws:443/a', tag: ''}}\n", 4, []),
    ("near.yaml", f"{_POD}Public.ECR.aws:443/a/b:1.${{X}}\n  - image: public.ecr.aws/r@sha256:{'0' * 64}\n", 2, ["Public.ECR.aws:443/a/b:1.${X}", f"public.ecr.aws/r@sha256:{'0' * 64}"]),
    ("values.yaml", "".join(f"- image: {{repository: public.ecr.aws/s, {fields}}}\n" for fields in (
        "tag: ''", "tag: '{{ .V }}'", "tag: '1{{ .V }}'", "tag: null, version: 1", "tag: false", "digest: d", "tag: 0", "version: 2",
        "registry: '', tag: 3", "registry: null, tag: 4", "registry: false, tag: 5", "registry: 0, tag: 6", "registry: !x '', tag: 7", "registry: !x null, tag: 8", "registry: !x false, tag: 9", "tag: !str null", 'tag: "-\\nfoo"')),
     11, [f"public.ecr.aws/s:{tag}" for tag in (0, 2, 4, 5, 7, 8, 9, "null", "foo")]),
])
def test_public_ecr_guard_reports_each_image_it_refuses(tmp_path: Path, name: str, text: str, read: int, refused: list[str]) -> None:
    (tmp_path / name).write_text(text, encoding="utf-8")
    assert _public_ecr_refs([tmp_path / name]) == (read, [(tmp_path / name, ref) for ref in refused])


def test_a_dependabot_docker_directory_needs_a_file_it_fetches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(globals(), "REPO_ROOT", tmp_path)
    monkeypatch.setitem(globals(), "DEPENDABOT", tmp_path / "bot.yml")
    (tmp_path / "bot.yml").write_text("updates: [{package-ecosystem: docker, directory: /d}]", encoding="utf-8")
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / "compose.yaml").write_text("services: !reset {}\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="Dependabot finds no"):
        _dependabot_docker_files()
    for name, text in (("pod.yaml", f"{_POD}i\n"), ("values.yaml", "")):
        (tmp_path / "d" / name).write_text(text, encoding="utf-8")
        assert tmp_path / "d" / name in _dependabot_docker_files()
        (tmp_path / "d" / name).unlink()


def test_codeql_matrix_analyses_the_workflows() -> None:
    """Analyze actions, Python and JavaScript without a compiled-language build.
    Workflows hold deploy-key and base-secret paths; dropping actions loses CodeQL dataflow scanning that actionlint/zizmor cannot replace. Require
    init languages/build-mode and analyze category to consume the matrix: hard-coded languages: python must fail despite a valid include list."""
    doc = yaml.safe_load(CODEQL_WORKFLOW.read_text(encoding="utf-8")) or {}
    job = (doc.get("jobs") or {}).get("analyze") or {}
    matrix = job.get("strategy")
    entries = ((matrix or {}).get("matrix") or {}).get("include") or []
    languages = [entry.get("language") for entry in entries]
    assert "actions" in languages, f"the CodeQL matrix no longer analyses the workflow files: {languages}"
    assert {"python", "javascript-typescript"} <= set(languages), f"the CodeQL matrix lost a shipped language: {languages}"
    assert all(entry.get("build-mode") == "none" for entry in entries), f"a matrix entry carries a build mode CodeQL would try to run; {entries}"

    # the oracle must be live: a rename or a dropped step must not
    # silence the plumbing assertions into a vacuous pass
    steps = [step for step in (job.get("steps") or []) if isinstance(step, dict)]
    init = [s for s in steps if (s.get("uses") or "").partition("@")[0].rstrip("/") == "github/codeql-action/init"]
    analyze = [s for s in steps if (s.get("uses") or "").partition("@")[0].rstrip("/") == "github/codeql-action/analyze"]
    assert len(init) == 1 and len(analyze) == 1, f"expected one init and one analyze step, found {len(init)} and {len(analyze)}"
    with_ = init[0].get("with") or {}
    category = (analyze[0].get("with") or {}).get("category")
    for value, key in ((with_.get("languages"), "language"), (with_.get("build-mode"), "build-mode"), (category, "language")):
        refs = references(value or "", "matrix")
        assert (key,) in refs, f"missing matrix.{key} reference: {value!r}"
        assert all(len(ref) == 1 and all(ref[0] in entry for entry in entries) for ref in refs), (value, entries)


def test_workflow_pip_installs_never_pin_inline() -> None:
    """Install CI tools from manifests so Dependabot can discover their pins.
    An unversioned --upgrade pip is exempt because it carries no version operator."""
    offenders = [f"{path.name}: {segment.strip()}" for path in _workflow_files() for run in _run_blocks(path)
                 for segment in _pip_install_segments(run) if _REQ_OPERATOR.search(segment)]
    assert not offenders, f"a workflow pins a package inline in a run: block, where Dependabot's pip ecosystem can never see it — move it into a requirements manifest at the repo root: {offenders!r}"


def test_zizmor_manifest_is_hash_pinned_and_require_hashes_installed() -> None:
    """Verify the CI linter's manifest hashes during installation.
    actionlint precedes other gates; a version pin cannot verify downloaded bytes. --require-hashes must consume a fully hashed manifest."""
    logical = map(str.strip, ZIZMOR_MANIFEST.read_text(encoding="utf-8").replace("\\\n", " ").splitlines())
    requirements = [line for line in logical if line and not line.startswith("#")]
    assert requirements, f"{ZIZMOR_MANIFEST.name} names no requirement"
    unpinned = [entry for entry in requirements if not re.match(r"^[A-Za-z0-9_.\[\]-]+==\S+", entry) or "--hash=sha256:" not in entry]
    assert not unpinned, f"a requirement in the zizmor manifest lacks a == pin with a hash, so --require-hashes would reject the install — every line needs the name==version and at least one --hash=sha256: {unpinned!r}"
    installs = [segment for run in _run_blocks(WORKFLOWS_DIR / "actionlint.yml") for segment in _pip_install_segments(run) if "requirements-zizmor.txt" in segment]
    assert installs and all("--require-hashes" in segment and re.search(r"(^|\s)-r\s", segment) for segment in installs), f"the zizmor manifest install does not use --require-hashes -r: {installs!r}"


@POSIX
@pytest.mark.parametrize("status,calls", [(0, "--no-progress ."), (1, "--no-progress . 15 --no-progress . 30 --no-progress ."), (13, "--no-progress .")])
def test_zizmor_step_retries_only_an_audit_error(status: int, calls: str) -> None:
    step = next(step for step in _workflow_jobs("actionlint.yml")["actionlint"]["steps"] if step.get("name") == "zizmor")
    stubs = f'zizmor() {{ echo "$*" >&2; return {status}; }}\nsleep() {{ echo "$1" >&2; }}\n'
    done = subprocess.run(["bash", "-e", "-c", stubs + step["run"]], capture_output=True, text=True, timeout=60, check=False)
    assert (done.returncode, done.stderr.split()) == (status, calls.split())


def test_actionlint_pin_parses_self_repository_uses() -> None:
    """Require an actionlint fork build that parses $/ self-repository refs.
    Stock/older builds reject them despite inline ignores; 1.7.12-queue.2 introduced support. Accept later queue builds and refuse unknown shapes."""
    version = _workflow_jobs("actionlint.yml")["actionlint"]["env"]["CLAUDIT_ACTIONLINT_VERSION"]
    queue = re.fullmatch(r"1\.7\.12-queue\.(\d+)", version)
    assert queue and int(queue.group(1)) >= 2, (
        f"the actionlint pin does not parse the `$/` self-repository uses: refs (fork build 1.7.12-queue.2 was the first that did, upstream rhysd/actionlint#732) — the migrated refs break the gate on a stock or older build: {version}")


def test_self_repository_uses_use_the_dollar_slash_form() -> None:
    """Self-repository uses references take $/ with no suppression.
    The pinned actionlint supports that form and zizmor accepts it directly. Scope the check to .github/workflows, the surface the audit scans."""
    offenders = [f"{path.name}:{lineno}: workspace-relative" for path in _workflow_files()
                 for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1) if re.match(r"^\s*uses:\s+\./", line)]
    assert not offenders, (
        f"a workspace-relative local uses: reference remains — migrate it to GitHub's $/ self-repository form (the pinned actionlint parses it since 1.7.12-queue.2, see #605): {offenders!r}")


def _workflow_jobs(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS_DIR / name).read_text(encoding="utf-8"))["jobs"]


class TestRefreshPricingShards:
    def test_fetch_suite_stage_push_jobs(self) -> None:
        refresh_jobs = _workflow_jobs("refresh-pricing.yml")
        assert set(refresh_jobs) == {"refresh", "suite", "stage", "push", "verdict"}
        assert set(refresh_jobs["push"]["needs"]) == {"refresh", "stage"}
        assert refresh_jobs["verdict"]["needs"] == ["refresh", "stage", "push"]
        assert refresh_jobs["verdict"]["if"] == "${{ always() }}"

    def test_stage_waits_for_the_suite(self) -> None:
        stage = _workflow_jobs("refresh-pricing.yml")["stage"]
        assert set(stage["needs"]) == {"refresh", "suite"}
        assert stage["if"] == "needs.refresh.outputs.moved == 'true'"
        staging = next(step["run"] for step in stage["steps"] if step.get("name") == "Stage the tested data")
        download = next(step for step in stage["steps"] if step.get("name") == "Download the fetched data")
        upload = next(step for step in stage["steps"] if step.get("name") == "Upload the tested data")
        assert {line for line in staging.splitlines() if line.startswith("cp ")} == {
            f'cp "{download["with"]["path"]}/{filename}" "{upload["with"]["path"]}/{filename}"'
            for filename in ["pricing.json", "constants.py", "pricing_notices.json", "commit-msg.txt", "base.txt"]}

    def test_suite_runs_four_shards_only_when_data_moved(self) -> None:
        suite = _workflow_jobs("refresh-pricing.yml")["suite"]
        assert suite["needs"] == "refresh"
        assert suite["if"] == "needs.refresh.outputs.moved == 'true'"
        assert suite["strategy"] == {"fail-fast": False, "matrix": {"shard": [1, 2, 3, 4]}}
        steps = suite["steps"]
        run = next(step["run"] for step in steps if step.get("name") == "Run tests")
        assert "python -m pytest $(python3 scripts/ci/pytest_shards.py --shard ${{ matrix.shard }} --of 4) -q --tb=short -ra" in run
        assert "--cov" not in run

    def test_fetch_and_suite_interpreters_match_the_explorer(self) -> None:
        refresh_jobs = _workflow_jobs("refresh-pricing.yml")
        explorer = yaml.safe_load((WORKFLOWS_DIR / "test-data-explore.yml").read_text(encoding="utf-8"))["jobs"]
        versions = []
        for jobs, required in [(refresh_jobs, ["refresh", "suite"]), (explorer, ["perturbed-suite-explore"])]:
            setups = {name: [step for step in job["steps"] if "python-version" in step.get("with", {})] for name, job in jobs.items()}
            assert all(setups[name] for name in required)
            versions.extend(step["with"]["python-version"] for steps in setups.values() for step in steps)
        assert versions[0] and len(set(versions)) == 1
        steps = refresh_jobs["refresh"]["steps"]
        fetch = next(i for i, step in enumerate(steps) if step.get("id") == "fetch")
        assert all(i < fetch for i, step in enumerate(steps) if "python-version" in step.get("with", {}))

    def test_suite_overlays_all_fetched_data(self) -> None:
        steps = _workflow_jobs("refresh-pricing.yml")["suite"]["steps"]
        download = next(step for step in steps if step.get("name") == "Download the fetched data")
        overlay = next(step["run"] for step in steps if step.get("name") == "Overlay the fetched data")
        assert {line for line in overlay.splitlines() if line.startswith("cp ")} == {
            f'cp "{download["with"]["path"]}/{filename}" {target}'
            for filename, target in [("pricing.json", "src/pricing.json"), ("constants.py", "backend/constants.py"),
                                     ("pricing_notices.json", "src/pricing_notices.json")]}

    def test_postgres_lives_in_suite_only(self) -> None:
        refresh_jobs = _workflow_jobs("refresh-pricing.yml")
        for workflow, suite in [("refresh-pricing.yml", "python -m pytest $(python3 scripts/ci/pytest_shards.py"), ("test-data-explore.yml", "scripts/ci/perturbed_leg_bench.py")]:
            jobs = yaml.safe_load((WORKFLOWS_DIR / workflow).read_text(encoding="utf-8"))["jobs"]
            consumers = 0
            for job in jobs.values():
                steps = job["steps"]
                tests = [i for i, step in enumerate(steps) if suite in step.get("run", "")]
                if tests:
                    consumers += 1
                    starts = [i for i, step in enumerate(steps) if step.get("name") == "Start cached Postgres"]
                    assert len(starts) == 1 and starts[0] < min(tests)
                    assert "uses" in steps[starts[0]] and "if" not in steps[starts[0]]
            assert consumers
        assert not any(step.get("name") == "Start cached Postgres" for step in refresh_jobs["refresh"]["steps"])

    def test_artifact_names_connect_producers_to_consumers(self) -> None:
        refresh_jobs = _workflow_jobs("refresh-pricing.yml")

        def named(job: str, name: str) -> dict:
            return next(step for step in refresh_jobs[job]["steps"] if step.get("name") == name)

        raw = named("refresh", "Upload the fetched data")
        staging = named("refresh", "Stage the fetched data")["run"]
        outputs = {line.rsplit('"', 2)[1].replace("$RUNNER_TEMP", "${{ runner.temp }}")
                   for line in staging.splitlines() if line.startswith(("cp ", "git rev-parse HEAD > "))}
        assert outputs == {f'{raw["with"]["path"]}/{filename}' for filename in ["pricing.json", "constants.py", "pricing_notices.json", "commit-msg.txt", "base.txt"]}
        for job in ["suite", "stage"]:
            download = named(job, "Download the fetched data")
            assert "uses" in download and "run" not in download
            assert raw["with"]["name"] == download["with"]["name"]
        tested = named("stage", "Upload the tested data")
        assert tested["with"]["name"] == named("push", "Download the tested data")["with"]["name"]

    def test_fetch_and_moved_commands_are_preserved(self) -> None:
        refresh_jobs = _workflow_jobs("refresh-pricing.yml")
        steps = {step.get("id"): step for step in refresh_jobs["refresh"]["steps"]}
        fetch = steps["fetch"]["run"]
        assert refresh_jobs["refresh"]["outputs"] == {"moved": "${{ steps.moved.outputs.moved }}", "fetch_rc": "${{ steps.fetch.outputs.rc }}"}
        for job in ["suite", "stage", "push"]:
            assert refresh_jobs[job]["if"] == "needs.refresh.outputs.moved == 'true'"
        verdict, = refresh_jobs["verdict"]["steps"]
        assert verdict["env"]["CLAUDIT_FETCH_RC"] == "${{ needs.refresh.outputs.fetch_rc }}"
        assert "python3 scripts/ci/refresh_provider_rates.py" in fetch
        fetch_lines = [line.strip() for line in fetch.splitlines()]
        tee_line = '2>&1 > "$RUNNER_TEMP/report.txt" | tee "$RUNNER_TEMP/refused.txt" >&2'
        assert fetch_lines[fetch_lines.index(tee_line) + 1] == 'rc=${PIPESTATUS[0]}'
        assert 'echo "rc=$rc" >> "$GITHUB_OUTPUT"' in fetch
        moved = steps["moved"]["run"]
        assert "git diff --quiet -- src/pricing.json backend/constants.py" in moved
        for value in ["true", "false"]:
            assert f'echo "moved={value}" >> "$GITHUB_OUTPUT"' in moved

    def test_push_steps_and_script_are_preserved(self) -> None:
        steps = _workflow_jobs("refresh-pricing.yml")["push"]["steps"]
        assert [step["name"] for step in steps] == ["Write a copy of scripts/ci/retry.sh", "Download the tested data", "Push the tested tree to master"]
        run = steps[2]["run"]
        assert 'if [ -z "${CLAUDIT_MASTER_PUSH_DEPLOY_KEY:-}" ]; then' in run
        assert 'fetched="$("$RUNNER_TEMP/retry.sh" git ls-remote "$remote" refs/heads/master | cut -f1)"' in run
        assert 'if [ "$fetched" != "$base" ]; then' in run
        assert 'push origin HEAD:master' in run


SEED_BASE = 1_700_000_000


class TestPerturbedSuiteExploreShards:
    def test_seeds_job_exposes_one_wall_clock_draw_to_all_cells(self) -> None:
        jobs = _workflow_jobs("test-data-explore.yml")
        job, seeds = jobs["perturbed-suite-explore"], jobs["seeds"]
        assert job["needs"] == "seeds"
        assert seeds["runs-on"] == "ubuntu-latest"
        assert seeds["outputs"] == {"seed-base": "${{ steps.draw.outputs.seed_base }}"}
        assert seeds["steps"] == [{"id": "draw", "run": 'echo "seed_base=$(date +%s)" >> "$GITHUB_OUTPUT"'}]

    def test_three_seeds_run_four_shards_without_cancellation(self) -> None:
        job = _workflow_jobs("test-data-explore.yml")["perturbed-suite-explore"]
        assert job["strategy"] == {"fail-fast": False, "matrix": {"seed-index": [1, 2, 3], "shard": [1, 2, 3, 4]}}
        assert job["name"] == ("perturbed suite (explorer) seed ${{ matrix.seed-index }} shard ${{ matrix.shard }}")

    def test_step_bound_shell_and_env_are_read_from_the_parsed_step(self) -> None:
        job = _workflow_jobs("test-data-explore.yml")["perturbed-suite-explore"]
        step = next(step for step in job["steps"] if step.get("name") == "Perturb and test, per wall-clock seed")
        bound = step.get("timeout-minutes")
        # The job outlasts its test step, so a stalled suite ends at the step's bound.
        assert isinstance(bound, (int, float)) and 0 < bound < job["timeout-minutes"], bound
        assert step.get("shell") == "bash"
        env = step.get("env") or {}
        assert {"CLAUDIT_SEED_BASE", "CLAUDIT_DEBUG_NODE_STALL"} <= set(env), env
        assert env["CLAUDIT_SEED_BASE"] == "${{ needs.seeds.outputs.seed-base }}"

    @staticmethod
    def _cell(tmp_path: Path, index: int, shard: int, status: int = 0):
        job = _workflow_jobs("test-data-explore.yml")["perturbed-suite-explore"]
        step = next(step for step in job["steps"] if step.get("name") == "Perturb and test, per wall-clock seed")
        assert step["env"]["CLAUDIT_SEED_BASE"] == "${{ needs.seeds.outputs.seed-base }}"
        return exec_step(step, tmp_path, {"seed-index": str(index), "shard": str(shard)}, {
            "CLAUDIT_SEED_BASE": str(SEED_BASE),
            "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md")}, status)

    @POSIX
    def test_cell_perturbs_one_wall_clock_seed_and_runs_its_shard(self, tmp_path: Path) -> None:
        job = _workflow_jobs("test-data-explore.yml")["perturbed-suite-explore"]
        matrix = job["strategy"]["matrix"]
        step = next(step for step in job["steps"] if step.get("name") == "Perturb and test, per wall-clock seed")
        assert step["timeout-minutes"] == 15
        for index in matrix["seed-index"]:
            for shard in matrix["shard"]:
                code, execed, argv, _ = self._cell(tmp_path, index, shard)
                assert (code, execed) == (0, True)
                # The draw plus the seed-index: one seed per index, the same for each shard.
                assert argv == ["scripts/ci/perturbed_leg_bench.py", "--seed", str(SEED_BASE + index), "--shard", str(shard),
                                "--of", str(len(matrix["shard"])), "--summary", str(tmp_path / "summary.md")]

    @POSIX
    def test_cell_reports_seed_and_shard_and_fails_nonzero(self, tmp_path: Path) -> None:
        code, execed, argv, stdout = self._cell(tmp_path, 2, 3, status=7)
        # The bench's exit is the step's own.
        assert (code, execed) == (7, True)
        assert argv[-2:] == ["--summary", str(tmp_path / "summary.md")]
        assert stdout == f"::notice::perturbed-suite seed={SEED_BASE + 2} shard=3\n"

    def test_pip_cache_save_requires_first_shard(self) -> None:
        job = _workflow_jobs("test-data-explore.yml")["perturbed-suite-explore"]
        save = next(step for step in job["steps"] if step.get("name") == "Save the pip cache")
        assert "&& matrix.shard == 1" in save["if"]
