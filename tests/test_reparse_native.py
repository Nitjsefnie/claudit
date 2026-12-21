"""The native reparse record: its gate, ratchet, loader and direction guard."""
from __future__ import annotations

import json
from decimal import Decimal

import pytest

from tests.ci_script import load_ci_script

thresholds = load_ci_script("thresholds")
native = load_ci_script("reparse_native")
guard = load_ci_script("thresholds_guard")
SEEDED = {"measured": Decimal("31.3"), "floor": Decimal("32.8")}


def _files(tmp_path, record, total: str | None = "31.3", name="t.json"):
    data = {"schema_version": 1} | ({native.FAMILY: record} if record else {})
    thresholds.write(tmp_path / name, data)
    (tmp_path / "m.json").write_text(json.dumps({"total": total, "note": "no gcov"}))
    return [str(tmp_path / "m.json"), "--thresholds", str(tmp_path / name)]


@pytest.mark.parametrize(("record", "total", "code"), [
    (None, None, 1), (SEEDED, None, 1), (None, "99.0", 0), (SEEDED, "32.8", 0), (SEEDED, "32.9", 1)])
def test_check_fails_closed_and_over_the_floor(tmp_path, record, total, code):
    assert native.main(["--check", *_files(tmp_path, record, total)]) == code


@pytest.mark.parametrize(("record", "total", "after"), [
    (None, "31.3", SEEDED), (SEEDED, "29.8", SEEDED), (SEEDED, "40.0", SEEDED),
    (SEEDED, "29.7", {"measured": Decimal("29.7"), "floor": Decimal("31.2")})])
def test_tighten_seeds_an_absent_record_and_only_lowers_past_the_gap(tmp_path, record, total, after):
    assert native.main(["--tighten", *_files(tmp_path, record, total)]) == 0
    assert thresholds.load(tmp_path / "t.json")[native.FAMILY] == after
    assert native.main(["--tighten", *_files(tmp_path, record, None)]) == 1
    with pytest.raises(ValueError, match="calibration gap"):
        thresholds.normalise({"schema_version": 1, native.FAMILY: {"measured": Decimal("1.0"), "floor": Decimal("2.0")}})


@pytest.mark.parametrize(("base", "head", "code"), [
    (SEEDED, {"measured": Decimal("31.4"), "floor": Decimal("32.9")}, 1),
    (SEEDED, {"measured": Decimal("29.0"), "floor": Decimal("30.5")}, 0), (SEEDED, None, 1), (None, SEEDED, 0)])
def test_guard_refuses_a_raise_or_an_undeclared_removal(tmp_path, base, head, code):
    _files(tmp_path, base, name="base.json")
    _files(tmp_path, head, name="head.json")
    assert guard.main(["--base", str(tmp_path / "base.json"), "--head", str(tmp_path / "head.json")]) == code
