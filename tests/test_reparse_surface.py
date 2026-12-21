"""The parse-surface gate: the corpus must walk every path the pass can reach.

The reparse bench measures one pass over `fixtures/r2_mini`, and that
mirror carries one wire per lane format plus a lane sidecar, so a
regression in any Codex or Kimi parse path, the lane key layout or the
lane role mapping can move a number. `scripts/ci/reparse_surface.py` names
the reachable surface by AST and fails when the corpus leaves any of it
unexercised.

Nothing here pins a measured number — the counts are machine- and
corpus-dependent by nature. What is pinned is the gate's SHAPE: the walk's
roots and its module boundary, the deny-by-default allowlist, the
fail-closed refusals, and the claim, asserted directly, that the
committed corpus exercises all four formats `sniff_format` recognizes.
"""
from __future__ import annotations

import ast
import functools
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
BENCH_DIR = REPO_ROOT / "scripts" / "ci"


def _load(name: str):
    """Import a scripts/ci module by path.

    scripts/ci is not a package, so this is the same by-path dance the
    sibling CI-script tests use; the directory goes on sys.path first so
    the module's own importlib imports of its siblings resolve.
    """
    if str(BENCH_DIR) not in sys.path:
        sys.path.insert(0, str(BENCH_DIR))
    spec = importlib.util.spec_from_file_location(name, BENCH_DIR / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


walk = _load("reparse_ast")
surface = _load("reparse_surface")
bench = _load("reparse_bench")


def test_the_walk_starts_at_the_callables_the_pass_is_made_of():
    # reparse_phases' partition names the first three, C calls the last; if
    # they moved, the gate would measure another pass than it prices.
    assert set(walk.ROOTS) == {
        ("parse", "parse_file"),
        ("parse_lanes", "sniff_format"),
        ("agent_sidecar", "apply_agent_sidecar"),
        ("bash_churn", "_python_scan"),
    }
    reached = walk.reachable_surface()
    for root in walk.ROOTS:
        assert ".".join(root) in reached, f"the walk lost its root {root}"


def test_the_walk_reaches_every_lane_parser_and_the_lane_adapter():
    # A Claude-only corpus could exercise none of these; the walk insists
    # that the corpus does.
    reached = walk.reachable_surface()
    for name in ("parse_codex.parse",
                 "parse_kimi.parse_kimi_code",
                 "parse_kimi.parse_legacy",
                 "parse_lanes.to_claudit",
                 "parse_lanes.lane_agent_type",
                 "key_layout.in_lane_tree"):
        assert name in reached, f"the walk never reaches {name}"


def test_the_walk_stops_at_the_module_boundary():
    # The surface is one reviewable list, not the whole backend: a helper
    # the pass calls but that is not a parse path stays out of the gate.
    # pricing is the deliberate exclusion (see the module's docstring).
    reached = walk.reachable_surface()
    modules = set(reached.values())
    assert "pricing" not in modules
    assert modules <= set(walk.PARSE_SURFACE_MODULES)


def test_every_reached_function_exists_in_its_module():
    # A reachability claim about a name the module does not define is a
    # walk bug, and it would read as an unexercised function forever.
    reached = walk.reachable_surface()
    facts = walk._facts(REPO_ROOT)  # pylint: disable=protected-access
    for dotted in reached:
        module, _, qualname = dotted.partition('.')
        assert qualname in facts[module].functions, dotted


def _stub_tree(root: Path, **sources: str) -> Path:
    """A backend/ carrying every surface module, a one-function stub
    unless `sources` names its text.

    Enough for the walk to read: the refusals below are about the tree
    being incomplete, not about what a stub parses.
    """
    backend = root / "backend"
    backend.mkdir()
    sources = {"parse_lanes": "def sniff_format(blob):\n    return 'claude'\n",
               "agent_sidecar": "def apply_agent_sidecar(parsed, sidecar, key):\n    return parsed\n",
               "bash_churn": "def _python_scan(src):\n    return src\n", **sources}
    for name in walk.PARSE_SURFACE_MODULES:
        (backend / f"{name}.py").write_text(sources.get(name, "def _stub():\n    return 1\n"), encoding='utf-8')
    return backend


def test_the_walk_refuses_when_a_root_is_gone(tmp_path):
    # Fail closed: a root that is not there means the walk cannot say what
    # the pass can reach, and a short list is a silent pass.
    _stub_tree(tmp_path, parse="def other():\n    return 1\n")
    with pytest.raises(ValueError, match='no root'):
        walk.reachable_surface(tmp_path)


def test_the_walk_refuses_a_call_it_cannot_resolve(tmp_path):
    # A bare callee the module never binds is a name the walk knows
    # nothing about. Dropping it silently would make the surface an
    # under-approximation that reads exactly like a covered one.
    _stub_tree(tmp_path, parse="def parse_file(file_key, blob):\n    return mystery(file_key)\n")
    with pytest.raises(ValueError, match='unbound callee'):
        walk.reachable_surface(tmp_path)


def test_the_walk_refuses_a_call_of_a_calls_result(tmp_path):
    # `node.func` holds a Call as well as a Name: a factory's result called
    # back is a callee the walk would otherwise drop without noticing.
    _stub_tree(tmp_path, parse="def _factory():\n    return _stub\n\n"
                               "def parse_file(file_key, blob):\n    return _factory()(file_key)\n")
    with pytest.raises(ValueError, match='call of a call'):
        walk.reachable_surface(tmp_path)


def test_the_walk_refuses_a_missing_surface_module(tmp_path):
    backend = _stub_tree(tmp_path)
    (backend / "parse_lanes.py").unlink()
    with pytest.raises(ValueError, match='missing'):
        walk.reachable_surface(tmp_path)


def test_a_class_reached_from_another_module_expands_into_its_methods(tmp_path):
    # The class-expansion must read the methods off the callee's OWN
    # module. Reading them off the module whose function made the call
    # expands it to nothing, and a same-module class cannot tell the two
    # readings apart — which is why this builds one in a DIFFERENT module,
    # reached only from `parse`.
    _stub_tree(tmp_path, parse="from backend.key_layout import InLaneTree\n\n"
                               "def parse_file(file_key, blob):\n"
                               "    return InLaneTree().helper()\n",
               key_layout="class InLaneTree:\n"
                          "    def __init__(self):\n        self.x = 1\n"
                          "    def helper(self):\n        return self.other()\n"
                          "    def other(self):\n        return 2\n"
                          "    def never_called(self):\n        return 3\n")
    reached = walk.reachable_surface(tmp_path)
    assert "key_layout.InLaneTree" not in reached, (
        "a class has no code object and could never be exercised")
    for method in ("helper", "other", "never_called"):
        assert f"key_layout.InLaneTree.{method}" in reached, (
            f"a reached class must reach its own method {method}, including "
            "one only reachable through self")


def test_a_class_is_reached_in_all_its_methods_but_is_not_itself_a_finding():
    # `_LineWalk` is instantiated by the pass, so every method is a path
    # the corpus has to have walked; the class itself has no code object
    # and could never be exercised.
    reached = walk.reachable_surface()
    assert "parse._LineWalk" not in reached
    assert "parse._LineWalk.handle_assistant_line" in reached
    assert "parse._LineWalk._record_tool_uses" in reached


def test_a_lookup_of_a_container_held_on_a_module_resolves(tmp_path):
    # `mod.TABLE[fmt](...)` is the same grammar as the bare-name form the
    # walk already reads; a Subscript arm that only accepts a Name base
    # drops it silently.
    _stub_tree(tmp_path, key_layout="def classify(key):\n    return 1\n\n"
                                    "def never_called(key):\n    return 2\n\n"
                                    "TABLE = {'a': classify}\n",
               parse="from backend import key_layout\n\n"
                     "def parse_file(file_key, blob):\n"
                     "    return key_layout.TABLE['a'](file_key)\n")
    reached = walk.reachable_surface(tmp_path)
    assert "key_layout.classify" in reached, (
        "a module-attribute lookup of a container must resolve to the "
        "functions the container holds")


def test_a_container_built_inside_a_function_is_read(tmp_path):
    # Over-approximating on purpose: two functions may each build a table
    # under one name, and adding both is the safe direction for a coverage
    # gate. Dropping one is not.
    _stub_tree(tmp_path, key_layout="def hidden(key):\n    return 1\n\n"
                                    "def build(fmt):\n"
                                    "    TABLES = {'a': hidden}\n"
                                    "    return TABLES[fmt](1)\n",
               parse="from backend import key_layout\n\n"
                     "def parse_file(file_key, blob):\n"
                     "    return key_layout.build('a')\n")
    assert "key_layout.hidden" in walk.reachable_surface(tmp_path)


def test_the_walk_refuses_a_call_through_a_parameter(tmp_path):
    # `callback(payload)`: the target is whatever the caller passed. A
    # same-named binding elsewhere in the module would otherwise let it
    # read as resolved, and the call would be dropped in silence.
    _stub_tree(tmp_path, parse="def parse_file(file_key, blob):\n"
                               "    return _run(handler)\n\n"
                               "def _run(handler):\n    return handler(1)\n")
    with pytest.raises(ValueError, match='callee is a parameter'):
        walk.reachable_surface(tmp_path)


def test_the_walk_refuses_a_lookup_it_cannot_name(tmp_path):
    # `f()['k']()` and friends: a subscript whose base is neither a Name
    # nor an Attribute is a callee the walk knows nothing about.
    _stub_tree(tmp_path, parse="def _make():\n    return {}\n\n"
                               "def parse_file(file_key, blob):\n"
                               "    return _make()['k'](file_key)\n")
    with pytest.raises(ValueError, match='subscript of'):
        walk.reachable_surface(tmp_path)


def test_a_nested_def_is_not_a_finding_of_its_own():
    # A nested helper runs or does not with the function it is written
    # inside, so listing it would be a finding no corpus can satisfy.
    tree = ast.parse("def outer():\n    def inner():\n        return 1\n"
                     "    return inner\n")
    assert walk._defines(tree) == {"outer"}  # pylint: disable=protected-access


def test_a_decorated_function_is_found_by_its_code_object():
    # functools leaves a wrapper with no `__code__` of its own, so the
    # table would miss it and the gate would report a path the corpus
    # demonstrably walks.
    from backend import bash_churn  # pylint: disable=import-outside-toplevel

    # pylint: disable=protected-access
    assert walk._code_of(bash_churn._python_scan) is bash_churn._python_scan.__wrapped__.__code__
    assert walk._code_of(functools.cached_property(_load)) is _load.__code__
    assert walk._code_of(bash_churn.count_lines) is bash_churn.count_lines.__code__


def test_the_code_object_table_covers_the_whole_reachable_surface():
    reached = walk.reachable_surface()
    assert set(walk.code_objects(reached).values()) == set(reached)


def test_an_allowlist_entry_without_a_reason_is_refused(tmp_path):
    # Deny by default: an excuse with no stated reason is the hole the
    # file exists to close, and it must not load.
    path = tmp_path / "allowlist.json"
    path.write_text(json.dumps({"parse.parse_file": "   "}), encoding='utf-8')
    with pytest.raises(ValueError, match='carries no reason'):
        surface.allowlist_entries(path)


def test_a_missing_allowlist_is_refused(tmp_path):
    with pytest.raises(ValueError, match='missing'):
        surface.allowlist_entries(tmp_path / "absent.json")


def test_an_allowlisted_name_excuses_only_itself():
    # The cheaper reading a future refactor reaches for is a prefix or a
    # substring match: `name.startswith(entry)` would excuse
    # `parse_common.iter_lines_raw` for nothing.
    # The entry names ONE function, and its near misses stay reported.
    reached = {"parse_common.iter_lines": "parse_common", "parse_common.iter_lines_raw": "parse_common"}
    allowed = {"parse_common.iter_lines": "one dead branch"}
    assert surface.unexercised(reached, set(reached), allowed) == []
    # The corpus walked the allowlisted one and not its sibling: under a
    # prefix or substring match the sibling would be excused for nothing,
    # and this is the assertion that dies.
    assert surface.unexercised(reached, {'parse_common.iter_lines'}, allowed) == ['parse_common.iter_lines_raw']


def test_an_allowlist_entry_for_a_function_that_is_gone_is_reported():
    # A deleted or renamed function must delete its excuse in the same
    # change: an entry nothing reads is a rule that outlived its subject.
    stale = surface.stale_allowlist({"parse.parse_file": "parse"}, {"parse.gone_away": "deleted"})
    assert stale == ["parse.gone_away"]


def test_the_committed_allowlist_excuses_nothing_the_corpus_could_walk():
    # Every entry has to be a function the walk still reaches, or the gate
    # would be carrying an excuse for a function it never checks.
    allowed = surface.allowlist_entries()
    reached = walk.reachable_surface()
    assert surface.stale_allowlist(reached, allowed) == []
    # deleted the gate's one excuse with the dead branch it excused
    # (parse._tool_access's Bash arm, which its only caller can never take):
    # the gate runs at full strictness, and an entry may return only with a
    # reachable function no fixture can walk.
    assert allowed == {}


def _sniff(blob: bytes) -> str:
    # pylint: disable-next=import-outside-toplevel
    from backend.parse_lanes import sniff_format
    return sniff_format(blob)


def test_the_committed_corpus_exercises_every_format_the_sniff_names():
    # Asserted directly: the fixtures exercise all reparse paths, and
    # sniff_format recognizes these four.
    formats = {_sniff(entry.blob) for entry in bench.corpus()}
    assert formats == {"claude", "codex", "kimi-code", "legacy"}


def _corpus():
    return surface.corpus(bench.corpus(), bench.Entry)


def test_the_surface_corpus_keeps_the_mirror_and_adds_the_samples():
    # Not a re-glob of `corpus()`'s own two directories — that cannot
    # fail. What can: the union DROPS a mirror entry, repeats a key, or
    # stops being larger than the mirror (which is what makes the samples
    # worth walking at all).
    mirror = [entry.key for entry in bench.corpus()]
    keys = [entry.key for entry in _corpus()]
    assert len(keys) == len(set(keys)), "a corpus key is listed twice"
    assert set(mirror) <= set(keys), "a mirror transcript was dropped"
    samples = set(keys) - set(mirror)
    assert len(samples) > len(mirror), (
        "the samples no longer add to the corpus: the union has collapsed "
        "onto the mirror, so the gate is measuring only what the bench "
        "already measures")
    assert "parser/kimi_code_min.jsonl" in samples, (
        "a known lane sample is absent from the corpus")


def test_the_gate_refuses_when_the_mirror_loses_a_format():
    # The union answers "do the committed fixtures walk every parse path?".
    # This is the narrower question the bench's NUMBER depends on, and it
    # has to be a claim of the gate's own: the samples carry all four
    # formats, so a mirror that loses one leaves the union green.
    mirror = bench.corpus()
    assert surface.mirror_gap(mirror) == [], surface.mirror_gap(mirror)
    claude_only = [entry for entry in mirror if "/sessions/" not in entry.key]
    assert surface.mirror_gap(claude_only) == ["codex", "kimi-code", "legacy"]


def test_a_report_naming_an_absent_format_never_reads_as_a_pass():
    text = surface.report([], '', ["codex", "legacy"])
    assert "no longer carries" in text
    assert "every reachable function was exercised" not in text


def test_the_surface_corpus_reads_nothing_but_committed_bytes():
    for entry in _corpus():
        assert entry.blob, f"{entry.key} read no bytes"


def test_the_gate_passes_on_the_committed_corpus():
    """The gate as a PROCESS, which is how it always runs.

    A fresh interpreter is not ceremony: several surface functions sit
    behind an ``lru_cache``, so a process that had already parsed the
    corpus once would see the cached path and report a function the corpus
    does in fact walk as unexercised.
    """
    done = subprocess.run(
        [sys.executable, "-c", "from tests import bounded_pricing; import runpy, sys; runpy.run_path(sys.argv[1], run_name='__main__')",
         str(BENCH_DIR / "reparse_surface.py")],
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=300, check=False)
    assert done.returncode == 0, done.stderr
    assert 'every reachable function was exercised' in done.stderr


def test_the_gate_fails_when_a_reachable_path_is_not_walked():
    # Would this fail if the fix regressed? Yes: drop one executed
    # function from the set the gate diffs and the gate must name it.
    reached = walk.reachable_surface()
    allowed = surface.allowlist_entries()
    dropped = 'parse.parse_file'
    executed = {name for name in reached if name != dropped}
    assert surface.unexercised(reached, executed, allowed) == [dropped]


def test_the_gate_is_fail_closed_on_an_unmeasurable_surface(tmp_path):
    missing, note = surface.gap([], bench.run_pass, root=tmp_path)
    assert missing is None
    assert 'missing' in note


def test_the_report_names_an_unexercised_function_and_the_two_way_out():
    text = surface.report(['parse.parse_file'], '')
    assert 'parse.parse_file' in text
    assert 'reparse_surface_allowlist.json' in text
    assert 'every reachable function was exercised' in surface.report([])


def test_a_not_measured_report_never_reads_as_a_pass():
    text = surface.report(None, 'this interpreter has no sys.monitoring')
    assert 'NOT MEASURED' in text
    assert 'every reachable function was exercised' not in text


@pytest.mark.parametrize('code', [0, 3])
def test_the_bench_gates_on_the_surface_beside_its_measurement(monkeypatch, tmp_path, code):
    # The measured number and the surface are one verdict, so the bench's
    # own run carries the gate — as a child, so the caches above cannot
    # decide the answer.
    assert bench.SURFACE_GATE == BENCH_DIR / 'reparse_surface.py'
    stub = tmp_path / 'gate.py'
    stub.write_text(f'raise SystemExit({code})\n', encoding='utf-8', newline='\n')
    monkeypatch.setattr(bench, 'SURFACE_GATE', stub)
    assert bench.check_surface() == code


def test_extracted_helpers_have_reachable_code_objects():
    """Moving helpers must keep their real definitions visible to the walker."""
    reached = walk.reachable_surface()
    objects = set(walk.code_objects(reached).values())
    for name in ('parse_tool_rows._tool_use_row',
                 'parse_tool_rows._resolve_tool_errors',
                 'codex_tool_rows._codex_tool_call',
                 'codex_tool_rows._codex_tool_result',
                 'kimi_tool_rows._legacy_tool_call',
                 'kimi_tool_rows._kimi_dispatch_args',
                 'parse_collection.mask_collected_fields'):
        assert name in reached
        assert name in objects


def test_surface_scenarios_cover_on_each_off_and_all_off():
    """Every registry group gets an independent scenario, without changing the bench."""
    from backend.flag_registry import COLLECTION_SPECS  # pylint: disable=import-outside-toplevel
    scenarios = surface.collection_scenarios()
    disabled = [p.disabled for p in scenarios]
    keys = {s.key for s in COLLECTION_SPECS}
    assert len(scenarios) == len(keys) + 2
    assert disabled == [frozenset()] + [frozenset({s.key}) for s in COLLECTION_SPECS] + [frozenset(keys)]


def test_surface_scenario_uses_instrumented_module_reference(monkeypatch):
    """Capturing parse_file before instrumentation would hide all scenario calls."""
    from backend import parse  # pylint: disable=import-outside-toplevel
    from backend.flags import ALL_COLLECTIONS_ON  # pylint: disable=import-outside-toplevel
    entries = _corpus()[:1]
    assert surface.run_collection_pass(entries, ALL_COLLECTIONS_ON) > 0

    def instrumented(*_args, **kwargs):
        assert kwargs['collection'] is ALL_COLLECTIONS_ON
        raise RuntimeError('instrumented parser reached')
    monkeypatch.setattr(parse, 'parse_file', instrumented)
    with pytest.raises(RuntimeError, match='instrumented parser reached'):
        surface.run_collection_pass(entries, ALL_COLLECTIONS_ON)
