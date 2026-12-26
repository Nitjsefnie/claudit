"""The first snapshot of a rollout that goes on from another one, told by that one's own total."""
from __future__ import annotations

import json
import lzma

import pytest

from backend import ingest_fetch, parse

BASE, MIDDLE, OWN = "base-1", "middle-1", "own-1"
_OUTPUT = ("response_item", {"type": "reasoning"})
_RECORD = ("token_usage_record", {"response_id": "r", "usage": {"input_tokens": 70, "output_tokens": 7, "total_tokens": 77}})


def _usage(total: int) -> dict[str, int]:
    return {"input_tokens": total * 9 // 10, "output_tokens": total // 10, "total_tokens": total}


def _count(total: int, last: int) -> tuple[str, dict]:
    return "event_msg", {"type": "token_count", "info": {"total_token_usage": _usage(total), "last_token_usage": _usage(last)}}


def _rollout(thread: str, *steps: tuple[str, dict], base: dict | None = None, version: str = "0.0.0") -> bytes:
    rows = [("session_meta", {"session_id": thread, "id": thread, "cli_version": version} | ({"history_base": base} if base else {})),
            ("event_msg", {"type": "task_started"}), ("turn_context", {"model": "gpt-5.6-sol"}), *steps]
    start = base["end_ordinal_exclusive"] if base else 0
    return b"".join(json.dumps({"ordinal": n, "type": kind, "payload": payload}).encode() + b"\n"
                    for n, (kind, payload) in enumerate(rows, start))


def _position(thread: str, history: bytes) -> dict:
    return {"thread_id": thread, "end_byte_offset": len(history),
            "end_ordinal_exclusive": json.loads(history.splitlines()[-1])["ordinal"] + 1}


# The base answered requests of 1000 and 2000, the history ends there, and the base went on with one of 500.
_HISTORY = _rollout(BASE, _count(1000, 1000), _count(3000, 2000), _OUTPUT)
_LATER = json.dumps({"ordinal": 6, "type": _count(3500, 500)[0], "payload": _count(3500, 500)[1]}).encode() + b"\n"
_FROM_BASE = _position(BASE, _HISTORY)
_CORRUPT = b"not xz"
# A request that exceeds the context window raises the total alone, and the next one adds to that.
_WINDOW_FULL = "event_msg", {"type": "token_count", "info": {"total_token_usage": {"total_tokens": 8000}, "last_token_usage": {"total_tokens": 5000}}}
_AFTER_IT = "event_msg", {"type": "token_count", "info": {"total_token_usage": _usage(1000) | {"total_tokens": 9000}, "last_token_usage": _usage(1000)}}
_UNCOUNTED = _rollout(MIDDLE, _OUTPUT, base=_FROM_BASE)
_NEXT = _count(4000, 1000)


@pytest.fixture(name="booked")
def _booked_fixture(monkeypatch, tmp_path):
    """Store the rollouts, then give what each books, as totals, and what reading the last one fetched."""
    monkeypatch.setenv("CLAUDIT_R2_ENDPOINT", tmp_path.as_uri() + "/")
    monkeypatch.setenv("CLAUDIT_R2_BUCKET", "mini")

    def booked(stored: dict[str, bytes]) -> tuple[list[list[int]], list[str]]:
        for home, blob in stored.items():
            path = tmp_path / "mini/sessions/p" / home / "wire.jsonl.xz"
            path.parent.mkdir(parents=True)
            path.write_bytes(blob if blob == _CORRUPT else lzma.compress(blob))
        totals, fetched = [], []
        for home in (home for home, blob in stored.items() if blob != _CORRUPT):
            fetched.clear()
            parsed = ingest_fetch.fetch_and_parse(
                f"mini/sessions/p/{home}/wire.jsonl.xz", None,
                lambda key: [fetched.append(key), ingest_fetch.fetch_with_retry(key)][1], parse.parse_file)
            totals.append([r["ctx_input"] + r["output_tokens"] for r in parsed["records"]])
            assert len(parsed["ctx_turns"]) == bool(parsed["records"])
        return totals, [key.split("/p/")[1] for key in fetched]
    return booked


@pytest.mark.parametrize("version", ["0.0.0", "0.152.1", "0.170.0"])
@pytest.mark.parametrize("steps,expected", [
    ([_OUTPUT, _count(3000, 2000), _NEXT], [1000]),
    ([_OUTPUT, _count(3700, 2000), _NEXT], [700, 300]),
    ([_count(3700, 0), _NEXT], [700, 300]),
    ([_count(3700, 700), _NEXT], [700, 300]),
    ([_count(900, 900), _count(1900, 1000)], [900, 1000]),
    ([_count(900, 0), _count(1900, 1000)], [900, 1000]),
    ([_count(3100, 3100), _NEXT], [3100, 900]),
    ([_WINDOW_FULL, _AFTER_IT], [1000]),
], ids=["refused", "incomplete", "incomplete-without-a-last-usage", "answered", "restarted", "restarted-incomplete",
        "restarted-above-the-base", "window-exceeded"])
def test_the_first_snapshot_books_what_the_bases_total_leaves(booked, version, steps, expected):
    totals, _ = booked({BASE: _HISTORY + _LATER, OWN: _rollout(OWN, *steps, base=_FROM_BASE, version=version)})
    assert totals == [[1000, 2000, 500], expected]


@pytest.mark.parametrize("history,stored,expected", [
    (_UNCOUNTED, {BASE: _HISTORY, MIDDLE: _UNCOUNTED}, [1000]),
    (_UNCOUNTED, {MIDDLE: _UNCOUNTED}, [2000, 1000]),
    (_rollout(MIDDLE), {MIDDLE: _rollout(MIDDLE)}, [3000, 1000]),
    (_UNCOUNTED, {}, [2000, 1000]),
    (_UNCOUNTED, {MIDDLE: _CORRUPT}, [2000, 1000]),
    (_UNCOUNTED, {MIDDLE: _HISTORY}, [2000, 1000]),
], ids=["based-itself", "its-own-base-missing", "counts-nothing", "missing", "corrupt", "of-another-length"])
def test_a_base_without_a_total_hands_on_to_its_own_base(booked, history, stored, expected):
    own = _rollout(OWN, _OUTPUT, _count(3000, 2000), _NEXT, base=_position(MIDDLE, history))
    totals, _ = booked(stored | {OWN: own})
    assert totals[-1] == expected


def test_a_request_refused_after_a_base_of_one_request_books_nothing(booked):
    base = _rollout(BASE, _count(1000, 1000), _OUTPUT)
    totals, _ = booked({BASE: base, OWN: _rollout(OWN, _OUTPUT, _count(1000, 1000), base=_position(BASE, base))})
    assert totals == [[1000], []]


def test_a_subagents_base_is_read_beside_it(booked):
    totals, _ = booked({f"s/subagents/{BASE}": _HISTORY, f"s/subagents/{OWN}": _rollout(OWN, _OUTPUT, _count(3000, 2000), base=_FROM_BASE)})
    assert totals[-1] == []


@pytest.mark.parametrize("rollout,expected", [
    (_rollout(OWN, _OUTPUT, _count(3000, 2000), base=_position(OWN, _HISTORY)), [2000]),
    (_rollout(OWN, _RECORD, _count(3077, 2000), base=_FROM_BASE), [77]),
    (_rollout(OWN, _count(3000, 2000)), [2000]),
    (_rollout(OWN, _OUTPUT, _count(3000, 2000), base=_FROM_BASE | {"thread_id": "../p/base-1"}), [2000]),
], ids=["itself", "usage-recorded", "no-base", "a-path-for-a-thread"])
def test_only_a_base_that_is_needed_and_another_rollout_is_fetched(booked, rollout, expected):
    totals, fetched = booked({BASE: _HISTORY, OWN: rollout})
    assert totals[-1] == expected and fetched == [f"{OWN}/wire.jsonl.xz"]


def test_a_base_that_cannot_be_fetched_now_fails_the_file():
    own = _rollout(OWN, _OUTPUT, _count(3000, 2000), base=_FROM_BASE)

    def fetch(key: str) -> bytes:
        if OWN in key:
            return own
        raise OSError("reset")

    with pytest.raises(OSError, match="reset"):
        ingest_fetch.fetch_and_parse(f"mini/sessions/p/{OWN}/wire.jsonl", None, fetch)
