from datetime import datetime, timedelta, timezone
from pathlib import Path

import json
import re

import pytest

from backend import parse, pricing
from backend.codex_fork import head_scan
from backend.parse_codex import _codex_model


FIX = Path(__file__).resolve().parents[1] / "fixtures" / "codex"
KIMI_FIX = Path(__file__).resolve().parents[1] / "fixtures" / "parser"


def _parse_file_norefusal(file_key: str, blob: bytes):
    """parse_file minus the model-declaration refusal: the token-math tests parse
    the no-model fork fixture, which the entry point refuses."""
    fmt = parse.sniff_format(blob)
    return parse.to_claudit(parse.LANE_PARSERS[fmt](file_key, blob), fmt)


def _parse(name):
    return _parse_file_norefusal(f"codex/{name}", (FIX / name).read_bytes())


def _billed_input(rec):
    """The three input buckets a record splits its prompt into."""
    return rec["fresh_tokens"] + rec["cache_creation_tokens"] + rec["cache_read_tokens"]


# Format detection


@pytest.mark.parametrize("name,expected", [
    ("rollout_web_search.jsonl", [1, None]),
    ("rollout_web_search_end.jsonl", [2, 1, None]),
    ("rollout_model_switch.jsonl", [None, None, None, None, None]),
], ids=["search-call-once-per-reply", "standalone-search-end", "no-search-calls"])
def test_codex_search_count_per_reply(name, expected):
    out = _parse(name)
    assert [record["web_search_requests"] for record in out["records"]] == expected


def test_codex_compaction_request_is_booked_from_its_token_usage_record():
    recs = _parse("rollout_compaction_usage.jsonl")["records"]
    assert [(r["uuid"], r["fresh_tokens"], r["output_tokens"]) for r in recs] == [
        ("t-1:301000", 300_000, 1_000), ("t-1:resp-2", 310_000, 4_000)]
    for rec in recs:
        metered = _billed_input(rec) > pricing.long_context_threshold("gpt-5.6-luna")
        assert rec["long_context"] is metered and rec["generation_s"] is None
        assert rec["cost_usd"] == pytest.approx(round(pricing.compute_cost(
            "gpt-5.6-luna", fresh=rec["fresh_tokens"], output=rec["output_tokens"], eph5=0, eph1h=0,
            unsplit_create=0, read=0, ts=rec["ts"], adjustments=pricing.CostAdjustments(long_context=metered)), 6), rel=1e-9)
    assert parse.sniff_format(b'{"type":"token_usage_record","payload":{}}\n') == "codex"
    gap = _parse("rollout_compaction_gap.jsonl")["records"]
    assert [(r["uuid"], r["fresh_tokens"], r["output_tokens"], r["web_search_requests"], r["text_chars"]) for r in gap] == [
        ("t-2:1100", 1000, 100, None, 0), ("t-2:resp-2", 2000, 50, None, 0), ("t-2:4160", 3000, 60, 1, 5)]
    lat = _parse("rollout_compaction_latency.jsonl")["records"]
    assert [(r["uuid"], r["reply_latency_s"]) for r in lat] == [("t-3:resp-c", None), ("t-3:1100", pytest.approx(31.9))]


def test_a_search_on_a_non_advancing_snapshot_books_a_record_unless_it_has_no_id():
    blob = (FIX / "rollout_web_search_fold.jsonl").read_bytes()
    (rec,) = _parse_file_norefusal("codex/fold.jsonl", blob)["records"]
    assert (rec["uuid"], rec["line_num"], rec["fresh_tokens"], rec["web_search_requests"]) == ("t-1:101000", 5, 100_000, 2)
    assert rec["cost_usd"] == pytest.approx(round(pricing.compute_cost(
        "gpt-5.6-luna", fresh=100_000, output=1_000, eph5=0, eph1h=0, unsplit_create=0, read=0, ts=rec["ts"],
        adjustments=pricing.CostAdjustments(long_context=rec["long_context"], web_search_requests=2)), 6), rel=1e-9)
    lines = blob.splitlines(keepends=True)
    lines[5] = lines[5].replace(b'"web_search_call",', b'"web_search_call","id":"ws_2",')
    out = _parse_file_norefusal("codex/named.jsonl", b"".join(lines))
    assert [(r["uuid"], r["line_num"], r["web_search_requests"], r["reply_latency_s"], r["ctx_input"]) for r in out["records"]] == [
        ("t-1:101000", 5, 1, pytest.approx(2.9), 100_000), ("t-1:101000:ws_2", 6, 1, None, 0)]
    assert sum(r["cost_usd"] for r in out["records"]) == pytest.approx(rec["cost_usd"])
    assert [turn["line"] for turn in out["ctx_turns"]] == [5]
    # No request booked before them: the snapshot books the one without an id itself.
    alone = b"".join([*lines[:4], b"\n", *lines[5:]]).replace(b'"last_token_usage":{"input', b'"_":{"input')
    assert [(r["uuid"], r["line_num"], r["fresh_tokens"], r["web_search_requests"]) for r in _parse_file_norefusal("codex/a.jsonl", alone)["records"]] == [
        ("t-1:101000", 7, 0, 1), ("t-1:101000:ws_2", 6, 0, 1)]


THREAD = "00000000-0000-4000-8000-00000000000"  # and a digit: the root 1, its fork 5, that one's fork 7


def test_a_forks_own_search_books_apart_from_the_replayed_request():
    out = _parse("rollout_web_search_fork.jsonl")
    assert [(r["line_num"], r["uuid"], r["web_search_requests"], r["is_replay"], r["ctx_input"], r["text_chars"])
            for r in out["records"]] == [
        (4, f"{THREAD}1:100500", None, True, 100_000, 5), (5, f"{THREAD}1:110920", 1, True, 9_800, 5),
        (9, f"{THREAD}5:110920:exec-f1", 1, False, 0, 0),
        (11, f"{THREAD}5:110920:exec-f2", 1, False, 0, 0),
        (13, f"{THREAD}5:215540", None, False, 104_000, 0)]
    fee = out["records"][2]
    assert fee["output_tokens"] == 0 and fee["cost_usd"] == round(pricing.compute_cost(
        fee["model"], fresh=0, output=0, eph5=0, eph1h=0, unsplit_create=0, read=0, ts=fee["ts"],
        adjustments=pricing.CostAdjustments(web_search_requests=1)), 6)
    assert [turn["line"] for turn in out["ctx_turns"]] == [13]  # the fee is no reply and no context


_EXEC_F1 = b'"event_msg","payload":{"type":"web_search_end","call_id":"exec-f1"'
_COMPACTION_THEN_F1 = b'"token_usage_record","payload":{"response_id":"2","usage":{"input_tokens":5}}}\n{"type":"compacted"}\n{"type":' + _EXEC_F1
_NEW_TURN = b'}}\n{"type":"event_msg","payload":{"type":"task_started"}}\n{"type":'
_F0_A_TURN_THEN_F1 = _EXEC_F1.replace(b"f1", b"f0") + _NEW_TURN + _EXEC_F1


def snapshot(total: tuple[int, ...], last: tuple[int, ...]) -> bytes:
    """A token_count line; a usage is its input, cached input (None: left out) and output, then its total if that is not their sum."""
    usages = [{"input_tokens": fresh, "cached_input_tokens": cached, "output_tokens": out, "total_tokens": sum(rest) or fresh + out}
              for fresh, cached, out, *rest in (total, last)]
    info = dict(zip(("total_token_usage", "last_token_usage"), ({k: n for k, n in usage.items() if n is not None} for usage in usages)))
    return json.dumps({"type": "event_msg", "payload": {"type": "token_count", "info": info}}).encode() + b"\n"


_A, _B, _CACHED, _HIGHER, _NONE = (9000, 100, 90), (7000, 50, 70), (7000, 4000, 70), (12_000, 800, 120), (0, 0, 0)
_HIGHER_RECORDED = b'{"type":"token_usage_record","payload":{"usage":{"input_tokens":12000,"cached_input_tokens":800,"output_tokens":120,"total_tokens":12120}}}\n'
RESTART_VARIANTS = pytest.mark.parametrize("snapshots,booked", [
    ([(_A, _A), (_B, _B)], {"9090": _A, "7070": _B}),
    ([(_A, _A), (_CACHED, _CACHED)], {"9090": _A, "7070": _CACHED}),
    ([(_A, _A), (_HIGHER, _HIGHER)], {"9090": _A, "12120": _HIGHER}),
    ([(_A, _A), (_B, _B), (_B, _B), (_B, _NONE)], {"9090": _A, "7070": _B}),
    ([(_A, _A), (_B, _B), ((8000, 950, 80), (1000, 900, 10))], {"9090": _A, "7070": _B, "8080": (1000, 900, 10)}),
    ([(_A, _A), (_B, (1000, 900, 10))], {"9090": _A}),
    ([(_A, _A), ((0, 0, 0, 8000),) * 2, ((1000, 900, 10, 9010), (1000, 900, 10))], {"9090": _A, "9010": (1000, 900, 10)}),
    ([(_A, _A), ((0, 0, 0, 200_000), (0, 0, 0, 190_910)), ((1000, 900, 10, 201_010), (1000, 900, 10))], {"9090": _A, "201010": (1000, 900, 10)}),
    ([(_NONE, (0, 0, 0, 5000)), (_A, _A)], {"9090": _A}),
    ([(_A, _A), (_B, _NONE), ((8000, 950, 80), (1000, 900, 10))], {"9090": _A, "7070": _B, "8080": (1000, 900, 10)}),
    ([(_A, _A), _HIGHER_RECORDED, (_HIGHER, _NONE)], {"9090": _A, "12120": _HIGHER}),
    ([(_A, _A), ((10_000, 1000, 100), _NONE)], {"9090": _A, "10100": (1000, 900, 10)}),
    ([(_A, _A), ((7000, 0, 70), (7000, None, 70))], {"9090": _A, "7070": (7000, 0, 70)}),
], ids=["below", "below-but-for-the-cached", "above", "repeated", "went-on", "not-its-own-usage", "window-full", "window-above-the-total",
        "context-estimate-first", "incomplete", "incomplete-above", "incomplete-without-a-restart", "zero-field-left-out"])


def restarted_rollout(snapshots) -> bytes:
    return b'{"type":"session_meta","payload":{"session_id":"t","id":"t"}}\n' + b"".join(
        step if isinstance(step, bytes) else snapshot(*step) for step in snapshots)


@RESTART_VARIANTS
def test_a_request_at_which_the_counter_starts_again_is_booked_whole(snapshots, booked):
    out = _parse_file_norefusal("codex/r.jsonl", restarted_rollout(snapshots))
    assert [(r["uuid"], (_billed_input(r), r["cache_read_tokens"], r["output_tokens"])) for r in out["records"]] == [
        (f"t:{total}", usage) for total, usage in booked.items()]


def fork_search_rollout(dropped: tuple[int, ...] = (), first_search: bytes = _EXEC_F1) -> bytes:
    lines = (FIX / "rollout_web_search_fork.jsonl").read_bytes().splitlines(keepends=True)
    lines[8] = lines[8].replace(_EXEC_F1, first_search)
    return b"".join(line for at, line in enumerate(lines) if at not in dropped)


SECOND_FORK = (FIX / "rollout_web_search_recorded_fork.jsonl").read_bytes()
USER_FORK = SECOND_FORK.replace(b'0001","id"', b'0007","id"', 1)  # a session of its own
_FORK, _SECOND = fork_search_rollout().splitlines(keepends=True), SECOND_FORK.splitlines(keepends=True)
# The fork whose first request advances the counter, to 213540, and that one's fork.
ADVANCING_FORK = b"".join([*_FORK[:9], _SECOND[24]])
PENDING_SECOND_FORK = b"".join(_SECOND[:16] + _SECOND[20:])  # the middle fork's search waits for its next request
ADVANCING_SECOND_FORK = b"".join([*_SECOND[:16], _SECOND[24], *_SECOND[19:24], _FORK[12]])


def undated(rollout: bytes) -> bytes:
    """With the first thread's and its fork's turns as Codex up to 0.118 wrote them."""
    return rollout.replace(b',"started_at":1781434801', b"").replace(b',"started_at":1796119207', b"")


def _undated_lineage(*turn: bytes) -> list[bytes]:
    """The root, its fork's fork and the fork, whose turn up to there is given, as Codex up to 0.118 wrote them.

    A copied line gets a new timestamp, and a field without a value can appear in it."""
    fork, message = [*_SECOND[1:12], *turn], b'"payload":{"type":"agent_message",'
    copied = [line.replace(message, message + b'"_":null,') for line in fork]
    return [re.sub(rb',"started_at":\d+', b"", b"".join(lines)) for lines in (
        [line.replace(b"2026-12-01T10:02", b"2026-06-14T11:00", 1) for line in [*_SECOND[2:12], _SECOND[16]]],
        [_SECOND[0], *copied, *_SECOND[20:24], _FORK[12]],
        [line.replace(b"2026-12-01T10:02", b"2026-12-01T10:01", 1) for line in [*fork, _SECOND[24]]])]


UNDATED_LINEAGE = _undated_lineage(*_SECOND[12:16])  # the fork's search waits for its next request
UNDATED_WITHOUT_ID = _undated_lineage(
    *_SECOND[12:15], _SECOND[15].replace(_EXEC_F1, b'"response_item","payload":{"type":"web_search_call"'), *_SECOND[16:20])

# The fork, and its parent's lines, when the parent's counter started again after its two requests.
RESTART = snapshot((7000, 0, 70), (7000, 0, 70))
RESTARTED_FORK = b"".join([*_FORK[:5], RESTART, *_FORK[6:8], snapshot((8000, 0, 80), (1000, 0, 10))])
OWN_SEARCHES = {"5:110920:exec-f1": 1, "5:110920:exec-f2": 1}
UNDATED_SEARCHES = {"1:110920:exec-f1": 1, "1:110920:exec-f2": 1}
FORK_SEARCH_VARIANTS = pytest.mark.parametrize("fork,expected", [
    (fork_search_rollout(), {"1:100500": None, "1:110920": 1} | OWN_SEARCHES | {"5:215540": None}),
    (fork_search_rollout((), b'"response_item","payload":{"type":"web_search_call"'),
     {"1:100500": None, "1:110920": 1, f"5:110920:{THREAD}5:9": 1, "5:110920:exec-f2": 1, "5:215540": None}),
    (fork_search_rollout((), b'"response_item","payload":{"type":"web_search_call"').replace(b'"id"', b'"_"', 1),
     {"1:100500": None, "1:110920": 1, "1:110920::9": 1, "1:110920:exec-f2": 1, "1:215540": None}),
    (fork_search_rollout((3, 4)), OWN_SEARCHES | {"5:215540": None}),
    (fork_search_rollout((3, 4, 8, 10)), {"5:215540": None}),
    (fork_search_rollout((9, 11)), {"1:100500": None, "1:110920": 1, "5:215540": 2}),
    (fork_search_rollout((3, 4, 9, 11)), {"5:215540": 2}),
    (fork_search_rollout((9, 11), _COMPACTION_THEN_F1), {"1:100500": None, "1:110920": 1, "5:2": None, "5:215540": 2}),
    (fork_search_rollout((), _F0_A_TURN_THEN_F1),
     {"1:100500": None, "1:110920": 1, "5:110920:exec-f0": 1} | OWN_SEARCHES | {"5:215540": None}),
    (SECOND_FORK, {"1:100500": None, "1:110920": 1} | OWN_SEARCHES | {"7:213540": None}),
    (USER_FORK, {"1:100500": None, "1:110920": 1} | OWN_SEARCHES | {"7:213540": None}),
    (b"".join(_SECOND[:20]), {"1:100500": None, "1:110920": 1} | OWN_SEARCHES),
    (ADVANCING_SECOND_FORK, {"1:100500": None, "1:110920": 1, "5:213540": 1, "7:215540": None}),
    (SECOND_FORK.replace(_EXEC_F1, _F0_A_TURN_THEN_F1.replace(b'"task_started"', b'"task_started","started_at":1796119208')),
     {"1:100500": None, "1:110920": 1, "5:110920:exec-f0": 1} | OWN_SEARCHES | {"7:213540": None}),
    (undated(ADVANCING_FORK), {"1:100500": None, "1:110920": 1, "1:213540": 1}),
    (undated(ADVANCING_SECOND_FORK), {"1:100500": None, "1:110920": 1, "1:213540": 1, "7:215540": None}),
    (undated(fork_search_rollout()), {"1:100500": None, "1:110920": 1} | UNDATED_SEARCHES | {"1:215540": None}),
    (undated(SECOND_FORK), {"1:100500": None, "1:110920": 1} | UNDATED_SEARCHES | {"7:213540": None}),
    (b"".join(_SECOND[:12] + _SECOND[20:]), {"1:100500": None, "1:110920": 1, "7:213540": None}),
    (RESTARTED_FORK, {"1:100500": None, "1:110920": None, "1:7070": None, "5:8080": None}),
], ids=["repeated-snapshot", "search-without-an-id", "nor-a-thread-id", "repeated-snapshot-no-request-replayed", "no-own-search-no-request-replayed",
        "advancing-snapshot", "advancing-snapshot-no-request-replayed", "compaction-before-it", "own-earlier-turn", "fork-of-the-fork",
        "own-session", "own-turn-not-begun", "advancing-middle-fork", "middle-forks-earlier-turn", "undated-advancing", "fork-of-undated-advancing", "undated", "fork-of-undated", "middle-fork-without-a-turn",
        "restarted"])


@FORK_SEARCH_VARIANTS
def test_a_forks_records_count_its_own_searches_apart_from_the_parents(fork, expected):
    records = _parse_file_norefusal("codex/f.jsonl", fork)["records"]
    assert [(r["uuid"], r["web_search_requests"]) for r in records] == [(THREAD + k, n) for k, n in expected.items()]
    own = json.loads(fork.splitlines()[0])["payload"].get("id")
    assert own is None or b"started_at" not in fork or all(r["is_replay"] is not r["uuid"].startswith(own) for r in records)
    assert all((r["ctx_input"] == 0) is (r["uuid"].count(":") > 1) for r in records)


def test_a_rollout_without_a_session_meta_header_is_still_detected():
    """The patch fixtures model a window out of the middle of a rollout —
    no session_meta, no turn_context. Detection has to work off the record
    types themselves, because a resumed session's tail looks like this."""
    out = _parse("rollout_patch_linked.jsonl")
    assert out["tool_uses"]
    assert out["records"]


# Trap 1 — a fork inherits its parent's cumulative counter
# fixtures/codex/rollout_fork_prefix.jsonl is a forked thread: its
# session_meta carries forked_from_id and agent_path. Its first token_count
# (line 5) reports
#   total_token_usage.total_tokens = 40,100,500
#   last_token_usage.total_tokens  =      100,500
# so 40,000,000 of that total was run up by the PARENT before this file
# existed. Only the 100,500 belongs to this file's first request.


FORK_FIRST_REQUEST = {          # line 5's last_token_usage, verbatim
    "input_tokens": 100_000,
    "cached_input_tokens": 98_000,
    "output_tokens": 500,
}
FORK_INHERITED_TOTAL = 40_000_000
FORK_FINAL_CUMULATIVE = 42_458_400   # line 46's total_token_usage
FORK_SUM_INPUT = 2_450_000           # sum of the 18 real input deltas
FORK_SUM_CACHED = 2_400_000
FORK_SUM_OUTPUT = 8_400
FORK_SUM_FRESH = 50_000              # = input - cached, no cache writes here


def test_a_forks_inherited_total_never_becomes_a_billed_record():
    """The first record is the request that produced the first snapshot,
    not the snapshot. Charging the snapshot would bill this file for
    40M tokens of its parent's work."""
    out = _parse("rollout_fork_prefix.jsonl")
    first = out["records"][0]
    assert first["line_num"] == 5
    assert _billed_input(first) == FORK_FIRST_REQUEST["input_tokens"]
    assert first["output_tokens"] == FORK_FIRST_REQUEST["output_tokens"]
    assert _billed_input(first) < FORK_INHERITED_TOTAL / 100
    # Nor is any later record larger than a context window.
    assert all(0 < _billed_input(rec) < 1_000_000 for rec in out["records"])


# Trap 2 — duplicate token_count events
# The fork fixture holds 20 token_count events. Line 35 (the one a
# compaction emits, with last_token_usage zeroed) and line 44 both repeat
# the previous cumulative snapshot: no request happened between them.


def test_duplicate_token_count_events_do_not_double_count():
    out = _parse("rollout_fork_prefix.jsonl")
    assert len(out["records"]) == 18, "20 token_count events, 2 of them repeats"
    booked = {r["line_num"] for r in out["records"]}
    assert 35 not in booked
    assert 44 not in booked
    # The totals are those of the non-repeated events alone.
    assert sum(_billed_input(r) for r in out["records"]) == FORK_SUM_INPUT
    assert sum(r["output_tokens"] for r in out["records"]) == FORK_SUM_OUTPUT


REVERTED = (FIX / "rollout_reverted_limit.jsonl").read_bytes()
_USER, _CONTEXT, _SETTINGS = (b'"response_item","payload":{"type":"message","role":"user"', b'"turn_context","payload":{', b'"event_msg","payload":{"type":"thread_settings_applied"')
_REASONING, _NO_OUTPUT, _NO_ERROR = b'"response_item","payload":{"type":"reasoning"', (b'"output_tokens":620', b'"output_tokens":0'), (b'"error":{', b'"_":{')
_RECORD = b'"token_usage_record","payload":{"response_id":"r","usage":{"input_tokens":7000,"output_tokens":70,"total_tokens":7070},'
_NEW_THREAD, _NO_LAST = (b'"history_base"', b'"_"'), (b'"last_token_usage":{', b'"last_token_usage":{"output_tokens":0},"_":{')
_FORKED_LATER = [(b'"history_base"', b'"forked_from_id":"x","_"'), (b'"timestamp":"2026-06-14T12:00:00', b'"timestamp":"2026-06-14T12:30:00')]
_LAST, _RECORDED, _NEXT = (7, 9_800, 620), (7, 7_000, 70), (12, 10_200, 500)
# version 1.0.0 writes a token_usage_record for each answered request, 0.152.1 none, and 0.0.0, a source build, may
FIRST_REQUEST_VARIANTS = pytest.mark.parametrize("version,edits,booked", [
    (b"1.0.0", [], [_NEXT]),
    (b"1.0.0", [(_CONTEXT, _REASONING + b",")], [_NEXT]),
    (b"1.0.0", [(_CONTEXT, _RECORD)], [_RECORDED, _NEXT]),
    (b"1.0.0", [(_CONTEXT, _RECORD), (_USER, b'"compacted","payload":{"_":""')], [(4, 7_000, 70), _NEXT]),
    (b"1.0.0", [_NEW_THREAD], [_LAST, _NEXT]),
    (b"1.0.0", [_NEW_THREAD, (_CONTEXT, _RECORD)], [_LAST, _NEXT]),
    (b"1.0.0", [_NEW_THREAD, _NO_LAST], [_NEXT]),
    (b"1.0.0", [_NEW_THREAD, _NO_LAST, (_CONTEXT, _RECORD)], [_RECORDED, _NEXT]),
    (b"1.0.0", [*_FORKED_LATER, _NO_LAST, (_CONTEXT, _RECORD)], [_RECORDED, _NEXT]),
    (b"1.0.0", [_NEW_THREAD, _NO_LAST, (_CONTEXT, _RECORD), (_USER, b'"compacted","payload":{"_":""')], [(4, 7_000, 70), _NEXT]),
    (b"0.0.0", [(_CONTEXT, _REASONING + b",")], [_LAST, _NEXT]),
    (b"0.152.1", [(b'"user"', b'"assistant"')], [_LAST, _NEXT]),
    (b"0.152.1", [(_SETTINGS, _REASONING)], [_NEXT]),
    (b"0.152.1", [_NO_OUTPUT], [_NEXT]),
    (b"0.152.1", [_NO_ERROR], [_LAST, _NEXT]),
    (b"0.152.1", [_NO_ERROR, _NO_OUTPUT], [_NEXT]),
], ids=["refused", "interrupted", "answered", "compacted", "new-thread", "new-thread-answered", "new-thread-inherits", "new-thread-incomplete",
        "replayed-incomplete", "new-thread-compacted", "source-build", "answered-before-0.153",
        "refused-after-an-interrupted-turn", "base-request-without-output", "answer-not-stored", "base-ends-in-a-compaction"])


def reverted_rollout(version: bytes, edits: list[tuple[bytes, bytes]]) -> bytes:
    rollout = REVERTED
    for old, new in [(b'"cli_version":"1.0.0"', b'"cli_version":"%s"' % version), *edits]:
        assert old in rollout
        rollout = rollout.replace(old, new, 1)
    return rollout


@FIRST_REQUEST_VARIANTS
def test_a_first_snapshot_books_only_a_request_of_its_own_rollout(version, edits, booked):
    """Otherwise it repeats the total the thread had before the revert."""
    out = _parse_file_norefusal("codex/reverted.jsonl", reverted_rollout(version, edits))
    assert [(r["line_num"], r["ctx_input"], r["output_tokens"]) for r in out["records"]] == booked
    assert [turn["line"] for turn in out["ctx_turns"]] == [r["line_num"] for r in out["records"] if not r["is_replay"]]
    assert out["records"][-1]["uuid"] == f"{THREAD}1:121620"


# Trap 3 — cached_input_tokens is a subset of input_tokens


def test_cached_tokens_are_subtracted_from_fresh_not_added_to_it():
    """Line 5's request reads 98,000 of its 100,000 input tokens from
    cache. Fresh input is the 2,000 that were not cached; adding the two
    instead would report 198,000."""
    out = _parse("rollout_fork_prefix.jsonl")
    first = out["records"][0]
    assert first["cache_read_tokens"] == FORK_FIRST_REQUEST["cached_input_tokens"]
    assert first["fresh_tokens"] == 2000 == FORK_FIRST_REQUEST["input_tokens"] - FORK_FIRST_REQUEST["cached_input_tokens"]


def test_the_three_input_buckets_partition_the_prompt():
    """fresh + cache_creation + cache_read is the WHOLE prompt, for every
    record — the invariant that makes ctx_input the context size."""
    out = _parse("rollout_fork_prefix.jsonl")
    for rec in out["records"]:
        assert _billed_input(rec) == rec["ctx_input"]
        assert rec["fresh_tokens"] >= 0
    assert sum(r["fresh_tokens"] for r in out["records"]) == FORK_SUM_FRESH
    assert sum(r["cache_read_tokens"] for r in out["records"]) == FORK_SUM_CACHED


# Trap 4 — model attribution comes from the preceding turn_context
# fixtures/codex/rollout_model_switch.jsonl is a window across a model
# switch: thread_settings_applied names gpt-5.6-sol through line 28 and
# gpt-5.6-terra from line 29, with token_count records on both sides. The
# token_count payloads themselves name no model at all.
SWITCH_LINE = 29


def test_token_count_payloads_carry_no_model_of_their_own():
    """The premise of the whole attribution rule, asserted against the
    fixture rather than taken on trust."""
    seen = 0
    for raw in (FIX / "rollout_model_switch.jsonl").read_bytes().splitlines():
        payload = json.loads(raw).get("payload") or {}
        if payload.get("type") != "token_count":
            continue
        seen += 1
        assert "model" not in payload
        assert "model" not in (payload.get("info") or {})
    assert seen == 5


def test_records_take_the_model_in_force_when_the_request_happened():
    out = _parse("rollout_model_switch.jsonl")
    assert len(out["records"]) == 5
    by_line = {r["line_num"]: r["model"] for r in out["records"]}
    before = {ln: m for ln, m in by_line.items() if ln < SWITCH_LINE}
    after = {ln: m for ln, m in by_line.items() if ln > SWITCH_LINE}
    assert before and after, (f"fixture must straddle the switch at line {SWITCH_LINE}")
    assert set(before.values()) == {"gpt-5.6-sol"}
    assert set(after.values()) == {"gpt-5.6-terra"}


def test_a_session_that_switches_model_is_priced_at_both_rates():
    """One label per session would bill the terra requests at sol's 2.5x
    rates, or the reverse."""
    out = _parse("rollout_model_switch.jsonl")
    for rec in out["records"]:
        expected = pricing.compute_cost(
            rec["model"], fresh=rec["fresh_tokens"], output=rec["output_tokens"], eph5=0, eph1h=0,
            unsplit_create=rec["cache_creation_tokens"], read=rec["cache_read_tokens"], ts=rec["ts"])
        assert rec["cost_usd"] == pytest.approx(round(expected, 6), rel=1e-9)


@pytest.mark.parametrize("name,columns,expected", [
    ("rollout_sole_model_prefix.jsonl", ("line_num", "model"), [
        (8, "gpt-5.6-sol"), (10, "gpt-5.6-sol"), (11, "gpt-5.6-sol"),
        (12, "gpt-5.6-sol"), (18, "gpt-5.6-sol"),
    ]),
    ("rollout_model_switch.jsonl", (), None),
    ("rollout_fork_model_switch.jsonl", ("line_num", "model", "uuid"), [
        (4, "gpt-5.6-sol", "00000000-0000-4000-8000-000000000001:100500"),
        (5, "gpt-5.6-sol", "00000000-0000-4000-8000-000000000001:110920"),
        (10, "gpt-5.6-sol", "00000000-0000-4000-8000-000000000001:215540"),
        (13, "gpt-5.6-terra", "00000000-0000-4000-8000-000000000001:316040"),
    ]),
], ids=["sole-late-declaration", "first-declaration-in-file-order", "multi-model-fork"])
def test_first_declaration_backfills_the_prefix(name, columns, expected):
    blob = (FIX / name).read_bytes()
    assert head_scan(blob) == "gpt-5.6-sol"
    if expected is not None:
        out = _parse(name)
        assert [tuple(r[column] for column in columns) for r in out["records"]] == expected


def test_a_file_declaring_no_model_is_refused_not_stored_as_unknown():
    """The fork fixture declares none. Nothing here derives the model in
    force, and a placeholder is refused: the parser invents no attribution
    the transcript does not carry, and ingest fails loudly on the file
    instead of storing `unknown` rows."""
    blob = (FIX / "rollout_fork_prefix.jsonl").read_bytes()
    assert head_scan(blob) is None
    with pytest.raises(ValueError, match="rollout_fork_prefix"):
        parse.parse_file("codex/rollout_fork_prefix.jsonl", blob)


@pytest.mark.parametrize("raw,expected", [
    ("gpt-5.6-sol", "gpt-5.6-sol"),
    ("gpt-5.6-terra", "gpt-5.6-terra"),
    ("gpt5.6-sol", "gpt-5.6-sol"),        # real: one turn_context spells it so
    ("GPT-5.6-Terra", "gpt-5.6-terra"),
    ("gpt-5.6-luna-preview", "gpt-5.6-luna-preview"),
    # Sol 6.1 survives verbatim and prices at its own row.
    ("gpt-6.1-sol", "gpt-6.1-sol"),
    ("gpt-6-astra", "gpt-6-astra"),
    ("GPT-6-Astra", "gpt-6-astra"),
    ("gpt-7-unreleased", "gpt-7-unreleased"),
    (None, None),
    ("", None),
    ("  ", None),
])
def test_model_ids_stay_as_recorded_after_spelling_normalisation(raw, expected):
    assert _codex_model(raw) == expected


def test_the_parser_never_labels_a_model_unknown():
    """`unknown` is a placeholder for a model
    that was never actually unknown, so no parser may emit it — a file
    that cannot attribute is refused instead. Pin it on every lane
    parser at their shared entry point."""
    # rollout_patch_linked.jsonl is in the sweep because it is the one
    # fixture that produces tool_uses rows — without it the tool_uses
    # half below never runs.
    for name in ("rollout_model_switch.jsonl", "rollout_fork_model_switch.jsonl",
                 "rollout_sole_model_prefix.jsonl", "rollout_patch_linked.jsonl"):
        out = _parse(name)
        for row in out["records"] + out["tool_uses"]:
            assert row["model"] != "unknown" and row["model"], name


def test_a_sol_6_1_rollout_keeps_its_recorded_model_and_prices_it():
    """Keep the declared gpt-6.1-sol id verbatim and resolve its own exact row.
    A shorter model id contained inside it must not capture attribution or price."""
    out = _parse("rollout_sol_6_1.jsonl")
    assert [r["model"] for r in out["records"]] == ["gpt-6.1-sol", "gpt-6.1-sol"]
    for rec in out["records"]:
        resolution = pricing.resolve(rec["model"], rec["ts"])
        assert resolution.kind == "exact" and not resolution.estimated
        assert resolution.key == "gpt-6-1-sol"
        assert rec["cost_usd"] == pytest.approx(round(pricing.compute_cost(
            rec["model"], fresh=rec["fresh_tokens"], output=rec["output_tokens"], eph5=0, eph1h=0,
            unsplit_create=rec["cache_creation_tokens"], read=rec["cache_read_tokens"], ts=rec["ts"]), 6), rel=1e-9)


# Token types — count what the format carries, invent nothing


def test_reasoning_tokens_are_carried_not_dropped():
    """Codex breaks its output down into reasoning and the rest; claudit
    stores the count as thinking_tokens (a subset of output_tokens)."""
    out = _parse("rollout_fork_prefix.jsonl")
    # Line 5's last_token_usage.reasoning_output_tokens, verbatim.
    assert out["records"][0]["thinking_tokens"] == 300


def test_a_kimi_wire_reports_a_truthful_zero_rather_than_an_invented_count():
    """The Kimi formats carry no reasoning breakdown. The column exists for
    them, and 0 is the true value — not a placeholder."""
    out = parse.parse_file("sessions/projA/sess-A/wire.jsonl", (KIMI_FIX / "kimi_code.jsonl").read_bytes())
    assert out["records"]
    assert all(r["thinking_tokens"] == 0 for r in out["records"])


def test_cache_write_tokens_are_billed_on_their_own_meter(monkeypatch):
    """No corpus record has a cache write; synthetic rows pin its meter.
    Cache writes bill at 1.25x fresh and use the 1h bucket."""
    assert all(r["cache_creation_tokens"] == 0 for r in _parse("rollout_fork_prefix.jsonl")["records"])
    model, cutover = "acme/cache-write-9", datetime(2030, 1, 1, tzinfo=timezone.utc)
    rates = dict(zip(pricing.RATE_FIELDS, (8, 10, 10, 0.8, 40)))
    old_rates = dict(zip(pricing.RATE_FIELDS, (4, 5, 5, 0.4, 20)))
    monkeypatch.setitem(pricing.MODEL_RATES, model, rates)
    monkeypatch.setitem(pricing.DATED_RATES, model, [(cutover, old_rates)])
    assert rates["create_1h"] == pytest.approx(rates["fresh"] * 1.25)
    assert rates["create_1h"] > rates["fresh"] > rates["read"]
    write_only = pricing.compute_cost(model, fresh=0, output=0, eph5=0, eph1h=0, unsplit_create=1_000_000, read=0)
    assert write_only == pytest.approx(rates["create_1h"], rel=1e-9)
    old = pricing.rate_for(model, cutover - timedelta(seconds=1))
    assert old["create_1h"] == pytest.approx(old["fresh"] * 1.25)


def _with_cache_write(name: str, written: int) -> bytes:
    """A fixture with cache_write_input_tokens set on its LAST
    token_count, and nothing else touched.

    Built here rather than baked into the fixture, because the fixtures
    mirror what the format actually emits and cache writes are 0 across
    all 30,249 token_count payloads measured on the reference corpus — a
    fixture carrying one would misrepresent the format. The field is real
    and billable all the same — declared and summed in
    codex-rs/protocol/src/protocol.rs — so the arithmetic needs a test
    that the corpus cannot supply.

    Only the cumulative counter is edited, exactly as the format would
    report it: the counter is monotonic, so a write shows up as the
    cumulative cache_write advancing while input_tokens keeps its own
    total. The subset invariant is preserved — the written tokens are taken
    OUT of the same prompt, never added on top.
    """
    lines = (FIX / name).read_bytes().splitlines()
    last_idx = None
    for i, raw in enumerate(lines):
        obj = json.loads(raw)
        if (obj.get("payload") or {}).get("type") == "token_count":
            last_idx = i
    assert last_idx is not None
    obj = json.loads(lines[last_idx])
    total = obj["payload"]["info"]["total_token_usage"]
    assert total["cache_write_input_tokens"] == 0
    total["cache_write_input_tokens"] = written
    lines[last_idx] = json.dumps(obj).encode()
    return b"\n".join(lines) + b"\n"


def _uncached_headroom(name: str) -> int:
    """Fresh input on the record the helper above edits.

    A cache write is taken OUT of the uncached part of that request, so a
    test may not write more than there is — past it the parser clamps fresh
    at zero, which is correct behaviour for impossible data but not what
    these tests are about.
    """
    return _parse(name)["records"][-1]["fresh_tokens"]


def test_cache_writes_come_out_of_fresh_input_not_on_top_of_it():
    """fresh = input - cached - written. Folding the written tokens into
    fresh underbills them (they cost 1.25x uncached input, not 1x);
    adding them on top double-counts the prompt."""
    written = _uncached_headroom("rollout_fork_prefix.jsonl") // 2
    assert written > 0
    blob = _with_cache_write("rollout_fork_prefix.jsonl", written)
    out = _parse_file_norefusal("codex/cache_write.jsonl", blob)
    rec = out["records"][-1]
    assert rec["cache_creation_tokens"] == written
    # The prompt is unchanged: the write came out of it, not on top.
    assert rec["ctx_input"] == _billed_input(rec)
    plain = _parse("rollout_fork_prefix.jsonl")["records"][-1]
    assert rec["ctx_input"] == plain["ctx_input"]
    assert rec["fresh_tokens"] == plain["fresh_tokens"] - written


# Return-shape contract — unchanged from the Kimi formats


RECORD_KEYS = {
    "file_key", "line_num", "uuid", "request_id", "ts", "model",
    "fresh_tokens", "cache_creation_tokens", "cache_read_tokens", "cache_write_tokens",
    "output_tokens", "thinking_tokens", "long_context", "cost_usd",
    "text_chars", "reply_latency_s", "ctx_input", "stop_reason", "effort",
    "generation_s", "output_tokens_per_s",
    "cli_version", "turn_flags", "turn_tool_results", "eph5_tokens",
    "eph1h_tokens", "web_search_requests", "is_replay", "provider",
}
TOOL_USE_KEYS = {
    "file_key", "line_num", "idx", "ts", "tool_name", "model", "tool_use_id",
    "is_error", "error_kind", "error_text", "lines_added", "lines_deleted",
    "agent_type", "agent_model", "dispatch_prompt_chars",
    "dispatch_brief_ref", "dispatch_name", "result_chars", "read_kind", "read_targets",
    "write_targets", "is_reread", "is_replay", "is_noop", "patch_ids",
}


def test_a_recorded_fork_replays_all_that_comes_before_its_own_turn():
    out = _parse("rollout_web_search_recorded_fork.jsonl")
    assert [(r["line_num"], r["uuid"], r["model"], r["is_replay"]) for r in out["records"]] == [
        (9, f"{THREAD}1:100500", "gpt-5.6-sol", True), (10, f"{THREAD}1:110920", "gpt-5.6-sol", True),
        (16, f"{THREAD}5:110920:exec-f1", "gpt-5.6-terra", True), (18, f"{THREAD}5:110920:exec-f2", "gpt-5.6-terra", True),
        (25, f"{THREAD}7:213540", "gpt-5.6-terra", False)]
    assert [(t["line_num"], t["is_replay"]) for t in out["tool_uses"]] == [(6, True), (23, False)]


def test_the_first_model_scan_passes_a_line_that_only_mentions_a_declaration():
    mention = b'{"type":"event_msg","payload":{"type":"agent_message","message":"turn_context","model":"x"}}\n'
    assert head_scan(mention + b'{"type":"turn_context","payload":{"model":"gpt-5.6-terra"}}\n') == "gpt-5.6-terra"
