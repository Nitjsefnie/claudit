"""The reparse-floor guard: which formats a diff reaches, and what a bump owes them."""
from __future__ import annotations

import re
import subprocess

import pytest

from tests import ci_script

scope = ci_script.load_ci_script("reparse_scope")
ALL = frozenset(scope.FORMAT_ROOTS)
LANES = ALL - {"claude"}
VERSION, COMMON = scope.VERSION_PATH, "backend/parse_common.py"
TREE = {
    "backend/constants.py": 'PRICING_VERSION = "1"\nLIMIT = 3\n',
    COMMON: '"""Doc."""\nfrom backend.constants import LIMIT\nlog = None\nif log:\n    LIMIT = 1\n'
            'def cost(): return LIMIT\ndef settle(): return 1\ndef spare(): return 1\n',
    "backend/bash_churn.py": "import claudit_shell\ndef _python_scan(): return 1\n",
    "backend/tables.py": "KINDS = [1]\ndef __getattr__(name): return KINDS\n",
    "backend/parse_codex.py": "from backend import parse_common\nimport claudit_shell\nRECORDS = {1}\n"
                              "def parse():\n    # why\n    claudit_shell.churn()\n    return parse_common.settle()\n",
    "backend/lazy.py": "import sys\nHERE = sys.modules[__name__]\nONE = 1\ndef bare(): return globals()['ONE']\n"
                       "def own(): return HERE.ONE\n",
    "backend/parse_kimi.py": "from typing import TYPE_CHECKING\nfrom backend import lazy, parse_common\n"
                             "if TYPE_CHECKING:\n    from backend.tables import KINDS\n"
                             "class State:\n    def end(self): return parse_common.settle()\n"
                             "def _wire(): return 1\ndef parse_kimi_code(): return State().end()\n"
                             "def parse_legacy(st: KINDS):\n    from backend import tables\n"
                             "    return State().end(), _wire(), tables.LAZY, lazy.own()\n",
    "backend/parse_lanes.py": "from backend import parse_codex, parse_kimi\nLANES = [parse_codex.parse, "
                              "parse_kimi.parse_kimi_code, parse_kimi.parse_legacy]\n"
                              "def sniff_format(): return parse_codex.RECORDS\ndef to_claudit(): return 1\n",
    "backend/parse.py": "from backend import lazy\nfrom backend.parse_common import cost\n"
                        "from backend.parse_lanes import LANES, sniff_format, to_claudit\n"
                        'def _rows():\n    """Doc."""\n    return cost()\ndef _parse_claude(): return _rows(), lazy.bare()\n'
                        "def parse_file(): return sniff_format(), _parse_claude, LANES, to_claudit()\n",
    "backend/agent_sidecar.py": "def apply_agent_sidecar(): return 1\n",
    "backend/ingest_fetch.py": "from backend.agent_sidecar import apply_agent_sidecar\n"
                               "def fetch_and_parse(): return apply_agent_sidecar()\n",
    "backend/ingest_walk.py": "def _track_walked_project(): return 1\n", "backend/r2.py": "def maybe_inflate(): return 1\n",
    # A whole parser module, read for the price stamp alone.
    "backend/rate_fingerprint.py": "from backend import parse\ndef pair_fingerprint(): return [parse]\n",
    "backend/ingest_persist.py": "from backend import constants, parse, rate_fingerprint\ndef _persist(): return "
                                 "constants.PRICING_VERSION, parse.cost, rate_fingerprint.pair_fingerprint()\n",
    "backend/schema.sql": "-- why\nCREATE TABLE t (a int);\n", "native/src/sh_codex.c": "1\n", "native/src/sh_walk.c": "1\n",
    "backend/ingest_rollup_state.py": "def _roles(): return 1\ndef resolve_teammate_agent_types(): return _roles()\n",
    "backend/ingest_model_adoption.py": "from backend.ingest_rate_state import RateRow, reprice_adopted\n"
                                        "_ADOPT = 1\ndef adopt_original_models(): return _ADOPT, RateRow, reprice_adopted\n",
    "backend/ingest_rate_state.py": "from backend import parse\nclass RateRow: held = parse\n"
                                    "def _price(): return 1\ndef reprice_adopted(): return parse, _price()\n",
}


def _edited(path, old, new, tree=None):
    assert old in (tree := tree or TREE)[path]
    return tree | {path: tree[path].replace(old, new)}


@pytest.mark.parametrize("path, old, new, formats", [
    (COMMON, "settle(): return 1", "settle(): return 2", LANES), (COMMON, "LIMIT = 1", "LIMIT = 2", ALL),
    (COMMON, "def spare(): return 1\n", "", ()), ("backend/constants.py", "= 3", "= 4", ALL),
    ("backend/constants.py", '"1"', '"2"', ()), ("backend/parse.py", "return cost()", "return cost(), 1", {"claude"}),
    ("backend/parse.py", '"""Doc."""', '"""Other."""', ()), ("backend/r2.py", "return 1", "return 2", ALL),
    ("backend/parse.py", "import cost", "import settle as cost", ALL),
    ("backend/parse.py", "sniff_format()", "sniff_format(1)", ALL), ("backend/parse_codex.py", "# why", "# other", ()),
    ("backend/parse_codex.py", "RECORDS = {1}", "RECORDS = {2}", ALL), ("backend/bash_churn.py", "return 1", "return 2", {"codex"}),
    ("backend/parse_kimi.py", "_wire(): return 1", "_wire(): return 2", {"legacy"}),
    ("backend/parse_kimi.py", "import KINDS", "import KINDS, OTHER", ()),
    ("backend/tables.py", "[1]", "[2]", {"legacy"}), ("backend/lazy.py", "ONE = 1", "ONE = 2", {"claude", "legacy"}),
    ("backend/parse_lanes.py", "to_claudit(): return 1", "to_claudit(): return 2", LANES),
    ("backend/parse_lanes.py", "sniff_format(): return", "sniff_format(): return 1,", ALL),
    ("backend/ingest_persist.py", "return constants", "return 1, constants", ALL),
    ("backend/ingest_fetch.py", "return apply", "return 1, apply", ALL),
    ("backend/agent_sidecar.py", "return 1", "return 2", ALL), ("backend/ingest_walk.py", "return 1", "return 2", ALL),
    ("backend/schema.sql", "a int", "a bigint", ALL),
    ("backend/schema.sql", "-- why", "-- other", ()), ("native/src/sh_codex.c", "1", "2", {"codex"}),
    ("native/src/sh_walk.c", "1", "2", ALL), ("backend/ingest_rollup_state.py", "return 1", "return 2", {"claude"}),
    ("backend/ingest_model_adoption.py", "_ADOPT = 1", "_ADOPT = 2", {"codex"}),
    ("backend/ingest_rate_state.py", "return 1", "return 2", ()),
])
def test_a_change_reaches_the_formats_that_run_through_it(path, old, new, formats):
    head = _edited(path, old, new)
    for before, after in ((TREE, head), (head, TREE)):
        assert {fmt for fmt, names in scope.reach(before, after).items() if names} == set(formats)


def _at(version, floors=None, tree=None, entries=()):
    text = f'PARSER_VERSION = "{version}"\n' + (f"REPARSE_FLOORS = {dict(zip(scope.FORMAT_ROOTS, floors))}\n" if floors else "")
    history = "".join(re.sub(r"^(\d+)", r"- **\1**", each) + "\n" for each in entries or [f"{version} (#{version})"])
    return (tree or TREE) | {VERSION: text, scope.HISTORY_PATH: history}


LANE_CHANGE = _edited(COMMON, "settle(): return 1", "settle(): return 2")
CLAUDE_CHANGE = _edited("backend/parse.py", "return cost()", "return cost(), 1")
SEVEN = _at(7, (7, 5, 5, 5))


def _bumped(*entries):
    return _at(8, (8, 5, 5, 5), CLAUDE_CHANGE, entries)


UNNAMED, MOVED = ([f"{scope.HISTORY_PATH}: {each}"] for each in ("the last entry, and the only one for 8, must be", "PARSER_VERSION stays 7"))


@pytest.mark.parametrize("base, head, pr, refused", [
    # Floors in the order claude, codex, kimi-code, legacy.
    (SEVEN, _at(8, (8, 5, 5, 5), CLAUDE_CHANGE), None, []), (_at(7), _at(8, (8, 7, 7, 7), CLAUDE_CHANGE), None, []),
    (SEVEN, _at(9, (7, 8, 9, 9), LANE_CHANGE), None, []),
    (SEVEN, _at(8, (7, 8, 5, 8), LANE_CHANGE), None,
     ["kimi-code: floor 5 is not above the base version 7, but the diff reaches it through backend.parse_common.settle"]),
    # Rebased past another bump to 8: a lane floor kept at the branch's old version is stale.
    (_at(8, (8, 5, 5, 5)), _at(9, (8, 8, 9, 9), LANE_CHANGE), None, ["codex: floor 8 is not above"]),
    (SEVEN, _at(8, (7, 5, 5, 5)), None, ["no floor is at the new PARSER_VERSION 8"]),
    (SEVEN, _at(8, (9, 8, 4, 5)), None, ["claude: floor 9 is above PARSER_VERSION 8", "kimi-code: floor goes down: 5 -> 4"]),
    (SEVEN, _at(7, (7, 5, 5, 5), LANE_CHANGE), None, []), (SEVEN, _at(7, (7, 7, 5, 5)), None, ["codex: floor 5 -> 7, but PARSER_VERSION stays 7"]),
    (SEVEN, _at(6, (6, 5, 5, 5)), None, ["PARSER_VERSION goes down: 7 -> 6"]),
    # A root the base lacks is an added definition.
    (_at(7, None, _edited("backend/parse.py", "_parse_claude", "_claude")), _at(8, (7, 8, 8, 8)), None,
     ["claude: floor 7 is not above"]),
    # The history's last entry is the bump's and names its pull request.
    (SEVEN, _bumped("7 (#7)", "8 (#5)"), "5", []), (SEVEN, _bumped("7 (#7)", "8 (#5)"), "", []),
    (SEVEN, _bumped("7 (#7)", "8 (#5)", "9 (#6)") | {VERSION: _at(9, (9, 5, 5, 5))[VERSION]}, "6", []),
    (SEVEN, _bumped("7 (#7)"), None, UNNAMED), (SEVEN, _bumped("8 (#5)", "7 (#7)"), None, UNNAMED),
    (SEVEN, _bumped("7 (#7)", "8"), None, UNNAMED), (SEVEN, _bumped("7 (#7)", "8 (#5)"), "6", UNNAMED),
    (SEVEN, _at(7, (7, 5, 5, 5), entries=("7 (#7)", "7 (#9)")), None, MOVED),
    (SEVEN, _at(7, (7, 5, 5, 5), entries=("7 (#9)",)), None, MOVED),
    (SEVEN, _at(7, (7, 5, 5, 5), entries=("7 (#7)", "8 (#9)")), None, MOVED),
    (SEVEN, _bumped("7 (#7)", "8 (#5)", "8 (#6)"), "6", UNNAMED),
])
def test_a_bump_moves_every_reached_floor(base, head, pr, refused):
    found = scope.refusals(base, head, pr)
    assert len(found) == len(refused)
    assert all(line.startswith(start) for line, start in zip(found, refused))


@pytest.mark.parametrize("edit, error", [
    (("backend/parse.py", "_parse_claude", "_claude"), "backend.parse._parse_claude"),
    (("backend/parse.py", "backend.parse_common", "backend.gone"), "backend.gone"), ((COMMON, "def cost", "def def"), COMMON),
    ((COMMON, "from backend.constants import LIMIT", "from backend.constants import *"), "backend.parse_common"),
    ((COMMON, "return LIMIT", "import importlib; importlib.import_module(LIMIT)"), "backend.parse_common.cost"),
])
def test_what_the_graph_cannot_follow_is_an_error_naming_it(edit, error):
    with pytest.raises(ValueError, match=error):
        scope.refusals(_at(7), _at(8, (8, 8, 8, 8), _edited(*edit)))
    with pytest.raises(ValueError, match="REPARSE_FLOORS names"):
        scope.refusals(_at(7), _at(8))


def test_the_guard_reads_both_revisions_with_git(tmp_path, monkeypatch, capsys):
    def git(*args, check=True):
        return subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=CI", "-c", "user.email=ci@example.invalid",
                               *args], check=check, timeout=30, capture_output=True, text=True)

    def commit(tag, files):
        for path, text in files.items():
            (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / path).write_text(text, encoding="utf-8")
        for args in (("add", "."), ("commit", "-qm", tag), ("tag", tag)):
            git(*args)

    git("init", "-q")
    commit("base", _at(7))
    commit("stale", _at(8, (8, 8, 7, 8), LANE_CHANGE))
    commit("moved", _at(8, (7, 8, 8, 8), LANE_CHANGE))
    monkeypatch.setattr(scope, "ROOT", tmp_path)
    assert scope.main(["--base-rev", "base"]) == 0
    assert scope.main(["--base-rev", "base", "--head-rev", "stale"]) == 1
    assert "refused: kimi-code: floor 7" in capsys.readouterr().err
    assert scope.main(["--base-rev", "absent"]) == 1
    assert "refused: absent: " in capsys.readouterr().err
    # Two bumps to one number, each accepted alone, do not merge.
    for number in ("1", "2"):
        git("checkout", "-q", "base")
        commit(f"pr{number}", _at(8, (7, 8, 8, 8), LANE_CHANGE, ("7 (#7)", f"8 (#{number})")))
        assert scope.main(["--base-rev", "base", "--head-rev", f"pr{number}", "--pr", number]) == 0
    assert scope.main(["--base-rev", "base", "--head-rev", "pr1", "--pr", "2"]) == 1
    assert (merge := git("merge", "pr1", check=False)).returncode and f"Merge conflict in {scope.HISTORY_PATH}" in merge.stdout


def test_the_real_graph_resolves_and_keeps_the_parsers_apart():
    root = scope.ROOT
    tree = {path.relative_to(root).as_posix(): path.read_text(encoding="utf-8")
            for path in (root / "backend").glob("*.py")}
    edited = _edited("backend/tool_errors.py", "def _pg_text(", "def _pg_text(_extra=0, *", tree)
    edited = _edited("backend/ingest_rollup_state.py", "def _teammate_roles_sql(", "def _teammate_roles_sql(_x=0, *, ", edited)
    edited = _edited("backend/ingest_model_adoption.py", '_FULL_ADOPT = f"""', '_FULL_ADOPT = f"""x', edited)
    shapes = {fmt: fmt.upper().replace("-", "_") for fmt in ALL}
    for shape in shapes.values():
        opening = f"\n{shape}: Shape = {{"
        edited = _edited("backend/line_decoders.py", opening, f"{opening}'extra': False, ", edited)
    expected = {fmt: {"backend.tool_errors._pg_text", f"backend.line_decoders.{shape}"} for fmt, shape in shapes.items()}
    expected["claude"].add("backend.ingest_rollup_state._teammate_roles_sql")
    expected["codex"].add("backend.ingest_model_adoption._FULL_ADOPT")
    assert scope.reach(tree, edited) == expected
    graph = scope._Tree(tree)  # pylint: disable=protected-access
    for fmt, roots in scope.FORMAT_ROOTS.items():
        others = set().union(*(scope.FORMAT_ROOTS[other] for other in ALL - {fmt})) - roots
        assert not graph.closure(roots, scope.REPRICED) & others
