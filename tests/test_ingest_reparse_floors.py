"""A parser-version bump reparses only the formats whose floor it raised."""
from __future__ import annotations

import typing

import pytest

from test_collection_ingest import FIX, _config, _mirror_fixture, _put, _rows, _run
from test_ingest import _fresh_db_fixture
from backend import db, parse_lanes, parser_version
from tests.version_bump import bump

__all__ = ["_fresh_db_fixture", "_mirror_fixture"]

_SOURCES = {
    "claude": ("proj/sess/sess.jsonl", "unsplit_cache.jsonl"),
    "codex": ("sessions/proj/codex/wire.jsonl", "codex_min.jsonl"),
    "kimi-code": ("sessions/proj/code/wire.jsonl", "kimi_code_min.jsonl"),
    "legacy": ("sessions/proj/legacy/wire.jsonl", "kimi_legacy_min.jsonl"),
}


@pytest.fixture(name="keys")
def _keys_fixture(fresh_db, mirror):
    keys = {fmt: _put(mirror, key, (FIX / name).read_bytes()) for fmt, (key, name) in _SOURCES.items()}
    _run()
    return keys


def _snapshot(key: str) -> list:
    return [_rows(table, key) for table in ("files", "records", "tool_uses")]


def _version(key: str) -> str:
    return _rows("files", key)[0]["parser_version"]


def _set(assignment: typing.LiteralString, *values) -> None:
    with db.viz_conn() as conn:
        conn.execute("UPDATE files SET " + assignment, values)
        conn.commit()


def test_every_format_has_a_floor():
    labels = typing.get_type_hints(parse_lanes.sniff_format)["return"]
    assert set(parser_version.REPARSE_FLOORS) == set(typing.get_args(labels))


def test_the_row_records_the_format_it_was_parsed_as(keys):
    assert {fmt: _rows("files", key)[0]["transcript_format"] for fmt, key in keys.items()} == dict(zip(keys, keys))


@pytest.mark.parametrize("raised", [("claude",), ("codex",), ("kimi-code",), ("legacy",), ("codex", "legacy"), ()],
                         ids=["claude", "codex", "kimi-code", "legacy", "two", "all"])
def test_only_the_formats_with_a_raised_floor_reparse(keys, monkeypatch, raised):
    before = {fmt: _snapshot(key) for fmt, key in keys.items()}
    stored = parser_version.PARSER_VERSION
    version = bump(monkeypatch, *raised)
    result = _run()
    moved = raised or tuple(keys)
    assert (result["reparsed"], result["newer"]) == (len(moved), 0)
    for fmt, key in keys.items():
        assert _version(key) == (version if fmt in moved else stored)
        if fmt not in moved:
            assert _snapshot(key) == before[fmt]


def test_a_floor_raised_by_an_earlier_bump_still_applies(keys, monkeypatch):
    stored = parser_version.PARSER_VERSION
    bump(monkeypatch, "claude")
    version = bump(monkeypatch, "codex")
    assert _run()["reparsed"] == 2
    assert [_version(key) for key in keys.values()] == [version, version, stored, stored]
    assert _run()["reparsed"] == 0


@pytest.mark.parametrize("fmt", [None, "unheard-of"])
def test_a_row_without_a_known_format_reparses_at_the_current_version(keys, fmt):
    _set("transcript_format = %s", fmt)
    assert _run()["reparsed"] == len(keys)
    assert _run()["reparsed"] == 0


def test_a_changed_object_or_policy_reparses_above_the_floor(keys, mirror, monkeypatch):
    key, name = _SOURCES["codex"]
    _put(mirror, key, (FIX / name).read_bytes() + b"\n")
    assert _run()["reparsed"] == 1
    _config(monkeypatch, "turn_context")
    assert _run()["reparsed"] == len(keys)


@pytest.mark.parametrize("fmt", [None, "claude", "unheard-of"])
def test_a_newer_row_is_skipped_whatever_its_format(keys, monkeypatch, fmt):
    _set("transcript_format = %s, parser_version = %s", fmt, str(int(parser_version.PARSER_VERSION) + 1))
    _config(monkeypatch, "turn_context")
    result = _run()
    assert (result["reparsed"], result["newer"]) == (0, len(keys))
