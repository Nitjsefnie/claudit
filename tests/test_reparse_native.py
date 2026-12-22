"""The native reparse record: its measurement, gate, ratchet, loader and direction guard."""
from __future__ import annotations

import json
import subprocess
from decimal import Decimal
from pathlib import Path

import pytest

from tests.ci_script import CI, load_ci_script
from tests.thresholds_history import stub_history

thresholds = load_ci_script("thresholds")
native = load_ci_script("reparse_native")
guard = load_ci_script("thresholds_guard")
SEEDED = {"measured": Decimal("31.3"), "floor": Decimal("32.8")}
RAISED = {"measured": Decimal("31.4"), "floor": Decimal("32.9")}
REACHED = {"sh_a.c": 60_000, "sh_b.c": 44_000, "shell.h": 1_000, "stdio.h": 90_000}


def _files(tmp_path, record, total: str | None = "31.3", name="t.json"):
    data = {"schema_version": 1} | ({native.FAMILY: record} if record else {})
    thresholds.write(tmp_path / name, data)
    (tmp_path / "m.json").write_text(json.dumps({"total": total, "note": "no gcov"}))
    return [str(tmp_path / "m.json"), "--thresholds", str(tmp_path / name)]


@pytest.mark.parametrize(("record", "total", "code"), [
    (None, None, 1), (SEEDED, None, 1), (None, "99.0", 0), (SEEDED, "32.8", 0), (SEEDED, "32.9", 1)])
def test_check_fails_closed_and_over_the_floor(tmp_path, capsys, record, total, code):
    assert native.main(["--check", *_files(tmp_path, record, total)]) == code
    assert ("native/src/sh_*.c" in capsys.readouterr().err) == (total == "32.9")
    assert native.main(["--check", str(tmp_path / "absent.json"), "--thresholds", str(tmp_path / "t.json")]) == 1


@pytest.mark.parametrize(("record", "total", "after"), [
    (None, "31.3", SEEDED), (SEEDED, "29.8", SEEDED), (SEEDED, "40.0", SEEDED),
    (SEEDED, "29.7", {"measured": Decimal("29.7"), "floor": Decimal("31.2")})])
def test_tighten_seeds_an_absent_record_and_only_lowers_past_the_gap(tmp_path, record, total, after):
    assert native.main(["--tighten", *_files(tmp_path, record, total)]) == 0
    assert thresholds.load(tmp_path / "t.json")[native.FAMILY] == after
    assert native.main(["--tighten", *_files(tmp_path, record, None)]) == 1
    with pytest.raises(ValueError, match="calibration gap"):
        thresholds.normalise({"schema_version": 1, native.FAMILY: {"measured": Decimal("1.0"), "floor": Decimal("2.0")}})


@pytest.mark.parametrize(("base", "head", "message", "code"), [
    (SEEDED, RAISED, "fix: a", 1), (SEEDED, RAISED, "feat(parse): a", 0), (RAISED, SEEDED, "fix: a", 0), (None, SEEDED, "fix: a", 0),
    (SEEDED, None, "feat: a", 1), (SEEDED, None, "ci: a\n\nThresholds-Removed: reparse_native=definition", 0)])
def test_guard_refuses_an_unfeatured_raise_or_an_undeclared_removal(tmp_path, monkeypatch, capsys, base, head, message, code):
    _files(tmp_path, base, name="base.json")
    _files(tmp_path, head, name="head.json")
    stub_history(monkeypatch, guard, CI.parents[1], message, None)
    args = ["--base", str(tmp_path / "base.json"), "--head", str(tmp_path / "head.json"), "--base-rev", "base"]
    assert guard.main(args) == code
    err = capsys.readouterr().err
    assert ("native/src/sh_*.c" in err) == (code == 1 and head is RAISED)
    assert "trimming its own tests" not in err


@pytest.mark.parametrize(("per_pass", "gcov", "total", "note"), [
    (REACHED, "gcov", "3.5", ""), (REACHED, None, None, "gcov is not installed"),
    (REACHED | {"sh_b.c": 0}, "gcov", None, "the workload reaches no line of sh_b.c")])
def test_write_counts_only_the_lines_a_parse_pass_adds(tmp_path, monkeypatch, per_pass, gcov, total, note):
    def child(command, **_):
        # Counts add up in a .gcda file across processes, as gcc's do.
        files = [{"file": f"src/{name}", "lines": [{"count": 700}, {"count": count * int(command[4])}]}
                 for name, count in per_pass.items()]
        with (tmp_path / "sh_a.gcda").open("a", encoding="utf-8") as counts:
            counts.write(json.dumps({"files": files}) + "\n")

    (tmp_path / "src").mkdir()
    for name in ("sh_a.c", "sh_b.c"):
        (tmp_path / "src" / name).touch()
    monkeypatch.setattr(native, "build", lambda *_: (tmp_path, tmp_path))
    monkeypatch.setattr(native, "_run", child)
    monkeypatch.setattr(native.shutil, "which", lambda _: gcov)
    monkeypatch.setattr(native.subprocess, "run", lambda command, **_: subprocess.CompletedProcess(command, 0, Path(command[-1]).read_text(encoding="utf-8")))
    code = native.main(["--write", str(tmp_path / "m.json"), "--native", str(tmp_path)])
    written = json.loads((tmp_path / "m.json").read_text(encoding="utf-8"))
    assert (code, written["total"], written["note"]) == (int(total is None), total, note)
