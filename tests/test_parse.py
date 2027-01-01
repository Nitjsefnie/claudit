# Fixture-driven parser tests live here 1:1 per testing convention; the module size is governed by the size-ratchet action, not pylint's flat module limit.
"""parse.py — per-file extraction.

Returns requestId max-merged records and per-turn ctx_turns.
Cross-file uuid dedup happens at query time; costs come from
pricing.MODEL_RATES.
"""
from pathlib import Path
from datetime import datetime, timezone

import pytest

from backend import parse, pricing


FIX = Path(__file__).resolve().parents[1] / "fixtures" / "parser"

# A synthetic model and row for the TTL-split tests (SV-TEST-DATA):
# priced only through the monkeypatched table, never a live row.
SPLIT_MODEL = "test-split-model"
SPLIT_RATES = {"fresh": 3.00, "create_5m": 3.75, "create_1h": 6.00, "read": 0.30, "output": 15.00}


def _read(name):
    return (FIX / name).read_bytes()


def test_single_turn_emits_one_record_one_turn(monkeypatch):
    monkeypatch.setitem(pricing.MODEL_RATES, SPLIT_MODEL, SPLIT_RATES)
    raw = _read("single_turn.jsonl").replace(b"claude-sonnet-4-5", SPLIT_MODEL.encode())
    out = parse.parse_file("k/sess-1/sess-1.jsonl", raw)
    assert len(out["records"]) == 1
    r = out["records"][0]
    assert r["uuid"] == "a1"
    assert r["request_id"] == "req-1"
    assert r["model"] == SPLIT_MODEL
    assert r["fresh_tokens"] == 100
    assert r["output_tokens"] == 200
    assert r["cost_usd"] == pytest.approx(100/1e6 * 3.00 + 200/1e6 * 15.00)
    assert len(out["ctx_turns"]) == 1
    t = out["ctx_turns"][0]
    assert t["idx"] == 1
    assert t["input"] == 100
    assert t["output"] == 200
    assert t["delta"] == 100   # first turn delta == input


def test_claude_server_search_count_belongs_to_the_usage_record():
    out = parse.parse_file("k/sess-search/sess-search.jsonl", _read("web_search.jsonl"))
    assert [record["web_search_requests"] for record in out["records"]] == [2, 4]


def test_streaming_within_file_max_merges_per_request_id():
    """Two records same requestId, output_tokens=50 then 200.
    Phase 1 keeps ONE record with max-merged usage."""
    out = parse.parse_file("k/sess-2/sess-2.jsonl", _read("streaming_merge.jsonl"))
    assert len(out["records"]) == 1
    assert out["records"][0]["output_tokens"] == 200
    assert out["records"][0]["fresh_tokens"] == 100


def test_unsplit_cache_charged_at_1h_rate(monkeypatch):
    # The TTL split is what this pins, not the meter (SV-TEST-DATA): the
    # fixture names a synthetic model priced from a synthetic row, so
    # neither a live rate move nor a live membership fold moves the
    # expectation.
    monkeypatch.setattr(pricing, "MODEL_RATES", {**pricing.MODEL_RATES, SPLIT_MODEL: SPLIT_RATES})
    out = parse.parse_file("k/sess-5/sess-5.jsonl", _read("unsplit_cache.jsonl"))
    r = out["records"][0]
    # cache_creation_tokens=1M, eph5=0, eph1h=0 → unsplit=1M → 1h bucket
    assert r["cache_creation_tokens"] == 1_000_000
    assert r["eph5_tokens"] == 0
    assert r["eph1h_tokens"] == 0
    assert r["cost_usd"] == pytest.approx(1_000_000 / 1e6 * SPLIT_RATES["create_1h"], rel=1e-9)


def test_malformed_cache_detail_is_billed_as_unsplit_creation(monkeypatch):
    monkeypatch.setattr(pricing, "MODEL_RATES", {**pricing.MODEL_RATES, SPLIT_MODEL: SPLIT_RATES})
    out = parse.parse_file("k/sess-malformed/sess-malformed.jsonl", _read("malformed_cache_detail.jsonl"))

    assert len(out["records"]) == 1
    record = out["records"][0]
    assert record["cache_creation_tokens"] == 1_000_000
    assert (record["eph5_tokens"], record["eph1h_tokens"]) == (0, 0)
    assert (record["fresh_tokens"], record["cache_read_tokens"], record["output_tokens"]) == (0, 0, 0)
    # The malformed list supplies no TTL split: 1M at the synthetic $6/1M.
    assert record["cost_usd"] == pytest.approx(6.0, rel=1e-9)
    assert record["ctx_input"] == 1_000_000


def test_cache_write_tokens_derives_the_neutral_write_per_record():
    """every record carries a provider-neutral cache-write
    count. An explicit-caching lane's reported write (create > 0) is
    trusted verbatim; otherwise the write is derived from the NEXT
    request's cache-read growth, capped by this record's fresh input;
    the last record of a file has no successor and counts 0."""
    out = parse.parse_file("k/sess-cw/sess-cw.jsonl", _read("cache_write_split.jsonl"))
    writes = [r["cache_write_tokens"] for r in out["records"]]
    # r1: next read 600 - 0 = 600, capped by fresh 1000 -> 600
    # r2: next read 700 - 600 = 100 -> 100
    # r3: next read 5000 - 700 = 4300, capped by fresh 40 -> 40
    # r4: next read 0 - 5000 -> 0 -> 0
    # r5: create 500 > 0 -> 500
    # r6: last record -> 0
    assert writes == [600, 100, 40, 0, 500, 0]


@pytest.mark.parametrize("key,name", [
    ("k/sess-cw/sess-cw.jsonl", "cache_write_split.jsonl"),
    ("sessions/p/s/wire.jsonl", "codex_min.jsonl"),
])
def test_cache_write_tokens_is_not_a_pricing_input(key, name):
    """the neutral column is NOT billed. cost_usd stays equal
    to compute_cost over the billed partition (fresh/create/read/output)
    alone, for the Claude path and lane paths alike."""
    out = parse.parse_file(key, _read(name))
    assert out["records"]
    for r in out["records"]:
        expected = pricing.compute_cost(
            r["model"],
            fresh=r["fresh_tokens"], output=r["output_tokens"],
            eph5=r["eph5_tokens"], eph1h=r["eph1h_tokens"],
            unsplit_create=max(0, r["cache_creation_tokens"]
                               - r["eph5_tokens"] - r["eph1h_tokens"]),
            read=r["cache_read_tokens"],
            ts=r["ts"],
        )
        assert r["cost_usd"] == pytest.approx(expected, abs=1e-6)


def test_ttl_split_charges_each_bucket(monkeypatch):
    monkeypatch.setattr(pricing, "MODEL_RATES", {**pricing.MODEL_RATES, SPLIT_MODEL: SPLIT_RATES})
    out = parse.parse_file("k/sess-6/sess-6.jsonl", _read("ttl_split.jsonl"))
    r = out["records"][0]
    # eph5=1M at the 5m rate + eph1h=1M at the 1h rate, each bucket
    # charged at its own table (SV-COST-SPLIT).
    assert r["eph5_tokens"] == 1_000_000
    assert r["eph1h_tokens"] == 1_000_000
    assert r["cost_usd"] == pytest.approx(1_000_000 / 1e6 * SPLIT_RATES["create_5m"] + 1_000_000 / 1e6 * SPLIT_RATES["create_1h"], rel=1e-9)


def test_ctx_turns_match_canonical_shape():
    """Each turn is {idx, ts, line, input, output, delta} where:
      input  = fresh + cache_creation + cache_read
      output = output_tokens
      delta  = this_input - previous_input
    (SV-PARSER-SPEC)."""
    out = parse.parse_file("k/sess-1/sess-1.jsonl", _read("single_turn.jsonl"))
    t = out["ctx_turns"][0]
    assert set(t.keys()) == {"idx", "ts", "line", "input", "output", "delta"}


def test_legacy_record_no_uuid_no_request_id():
    """Record with no uuid and no requestId still gets stored
    (Phase 1 dedup is by requestId, so empty requestId means each
    record stays distinct)."""
    blob = (
        b'{"type":"assistant","timestamp":"2026-05-07T10:00:01Z",'
        b'"message":{"role":"assistant","model":"claude-sonnet-4-5",'
        b'"content":[{"type":"text","text":"x"}],'
        b'"usage":{"input_tokens":10,"output_tokens":5,'
        b'"cache_creation_input_tokens":0,"cache_read_input_tokens":0}}}\n'
    )
    out = parse.parse_file("k/sess-x/sess-x.jsonl", blob)
    assert len(out["records"]) == 1
    assert out["records"][0]["uuid"] is None
    assert out["records"][0]["request_id"] == ""


def test_two_records_no_request_id_both_kept():
    """Without requestId the per-file Phase 1 merge can't dedup, so two
    records stay as two records."""
    blob = (
        b'{"type":"assistant","timestamp":"2026-05-07T10:00:01Z","uuid":"a",'
        b'"message":{"role":"assistant","model":"claude-sonnet-4-5",'
        b'"content":[{"type":"text","text":"x"}],'
        b'"usage":{"input_tokens":10,"output_tokens":5,'
        b'"cache_creation_input_tokens":0,"cache_read_input_tokens":0}}}\n'
        b'{"type":"assistant","timestamp":"2026-05-07T10:00:02Z","uuid":"b",'
        b'"message":{"role":"assistant","model":"claude-sonnet-4-5",'
        b'"content":[{"type":"text","text":"x"}],'
        b'"usage":{"input_tokens":10,"output_tokens":5,'
        b'"cache_creation_input_tokens":0,"cache_read_input_tokens":0}}}\n'
    )
    out = parse.parse_file("k/sess-x/sess-x.jsonl", blob)
    assert len(out["records"]) == 2


def test_empty_request_id_merges_on_message_id():
    """Z.ai-served transcripts carry no requestId (absent or ""), but
    every content-block line of one API message shares message.id. Those
    lines max-merge exactly like a requestId group: ONE record at the
    first line, the usage and stop_reason the closing line carried, the
    reply latency the first line consumed. request_id stays the stored
    '' — the fallback is a merge key, not a column value."""
    out = parse.parse_file("zai/p/sess-m/sess-m.jsonl", _read("message_id_merge.jsonl"))
    assert len(out["records"]) == 1
    r = out["records"][0]
    assert r["line_num"] == 2
    assert r["request_id"] == ""
    assert (r["fresh_tokens"], r["cache_read_tokens"], r["output_tokens"]) \
        == (100, 50, 20)
    assert r["stop_reason"] == "tool_use"
    assert r["reply_latency_s"] == pytest.approx(5.0)
    assert r["text_chars"] == 2
    # The tool call keeps the line it was written on, as for a
    # requestId group.
    assert [(t["line_num"], t["tool_use_id"]) for t in out["tool_uses"]] \
        == [(3, "t1")]
    assert [(t["line"], t["input"]) for t in out["ctx_turns"]] == [(2, 150)]


def test_empty_request_id_distinct_message_ids_stay_separate():
    """The fallback keys on message.id, so two messages stay two records."""
    line = (
        '{{"type":"assistant","timestamp":"2026-05-07T10:00:0{n}Z",'
        '"message":{{"id":"msg_{n}","role":"assistant","model":"m",'
        '"content":[],"usage":{{"input_tokens":1,"output_tokens":1}}}}}}\n'
    )
    blob = (line.format(n=1) + line.format(n=2)).encode()
    out = parse.parse_file("zai/p/s/s.jsonl", blob)
    assert [r["line_num"] for r in out["records"]] == [1, 2]


@pytest.mark.parametrize("fixture,file_key,is_error,tool_name", [
    pytest.param("tool_error.jsonl", "k/sess-err/sess-err.jsonl", True, "Bash", id="claude-error"),
    pytest.param("tool_success.jsonl", "k/sess-ok/sess-ok.jsonl", False, None, id="claude-success"),
    pytest.param("tool_unmatched.jsonl", "k/sess-pending/sess-pending.jsonl", None, None, id="claude-unmatched"),
    pytest.param("kimi_tool_error.jsonl", "sessions/projErr/sess-err/wire.jsonl", True, "Bash", id="kimi-error"),
    pytest.param("kimi_tool_success.jsonl", "sessions/projOk/sess-ok/wire.jsonl", False, None, id="kimi-success"),
    pytest.param("kimi_tool_unmatched.jsonl", "sessions/projPending/sess-pending/wire.jsonl", None, None, id="kimi-unmatched"),
    pytest.param("kimi_code.jsonl", "sessions/projKC/sess-kc/wire.jsonl", False, "Bash", id="kimi-code-success"),
])
def test_tool_use_matched_to_error_result(fixture, file_key, is_error, tool_name):
    """Tool results settle their matching call; unmatched calls stay pending."""
    out = parse.parse_file(file_key, _read(fixture))
    assert len(out["tool_uses"]) == 1
    tu = out["tool_uses"][0]
    if tool_name is not None:
        assert tu["tool_name"] == tool_name
    assert tu["is_error"] is is_error


def test_iterations_flattened_to_sum():
    """Multi-iteration usage: top-level fields are partial snapshots.
    Parser must sum across iterations for billing tokens."""
    out = parse.parse_file("k/sess-it/sess-it.jsonl", _read("iterations_flatten.jsonl"))
    assert len(out["records"]) == 1
    r = out["records"][0]
    # Top-level in fixture: fresh=2, create=3690, read=232289, output=292
    # Sum across iterations: fresh=118735, create=3690, read=232289, output=5396
    assert r["fresh_tokens"] == 118735
    assert r["cache_creation_tokens"] == 3690
    assert r["cache_read_tokens"] == 232289
    assert r["output_tokens"] == 5396
    # eph1h = 2623 + 1067 = 3690, eph5 = 0
    assert r["eph1h_tokens"] == 3690
    assert r["eph5_tokens"] == 0
    assert r["ctx_input"] == 118733  # peak call, rather than the 354714 billing sum


def test_an_advisor_of_another_model_gets_a_record_at_its_own_rate():
    out = parse.parse_file("k/s/s.jsonl", _read("advisor.jsonl"))
    asked, follow_up, advisor = out["records"]
    assert [(r["line_num"], r["uuid"], r["model"], r["fresh_tokens"], r["ctx_input"], r["cache_write_tokens"])
            for r in (asked, advisor)] == [(1, "a1", "claude-haiku-4-5", 4, 70_002, 0),
                                           (2, "a1:1", "claude-opus-4-8", 90_000, 90_000, 0)]
    assert advisor["cost_usd"] == round(pricing.compute_cost(
        "claude-opus-4-8", fresh=90_000, output=9_000, eph5=0, eph1h=0, unsplit_create=0, read=0,
        ts=advisor["ts"]), 6)
    assert [turn["line"] for turn in out["ctx_turns"]] == [follow_up["line_num"]]


def test_a_codex_request_is_priced_at_the_tier_in_force(monkeypatch):
    key = pricing.resolve("gpt-5.6-sol").key
    monkeypatch.setattr(pricing, "SERVICE_TIERS", {"priority": {key: 3}})
    blob = (FIX.parent / "codex" / "rollout_service_tier.jsonl").read_bytes()
    records = parse.parse_file("codex/sessions/p/s/w.jsonl", blob)["records"]
    assert [r["provider"] for r in records] == [None, "priority", "flex", None]
    assert records[1]["web_search_requests"] == 1
    search = pricing.resolve("gpt-5.6-sol", records[1]["ts"]).rates.get("web_search", 0)
    assert records[1]["cost_usd"] == pytest.approx(3 * records[0]["cost_usd"] + search, abs=2e-6)


def test_a_fast_mode_reply_is_priced_at_the_fast_tier(monkeypatch):
    monkeypatch.setattr(pricing, "SERVICE_TIERS", {"fast": {pricing.resolve("claude-opus-5-5").key: 3}})
    standard, fast = parse.parse_file("k/s/s.jsonl", _read("fast_mode.jsonl"))["records"]
    assert (standard["provider"], fast["provider"]) == (None, "fast")
    assert fast["cost_usd"] == pytest.approx(3 * standard["cost_usd"], abs=2e-6)


def test_prompt_count_excludes_instrumentation_and_interrupts():
    """prompt_count tracks substantive user text only — bash-IO blobs,
    command stubs, and interrupt markers don't count as prompts."""
    blob = (
        b'{"type":"user","timestamp":"2026-05-07T10:00:00Z","uuid":"u1",'
        b'"message":{"role":"user","content":"real prompt"}}\n'
        b'{"type":"user","timestamp":"2026-05-07T10:00:01Z","uuid":"u2",'
        b'"message":{"role":"user","content":"<bash-input>ls</bash-input>"}}\n'
        b'{"type":"user","timestamp":"2026-05-07T10:00:02Z","uuid":"u3",'
        b'"message":{"role":"user","content":"<command-name>foo</command-name>"}}\n'
        b'{"type":"user","timestamp":"2026-05-07T10:00:03Z","uuid":"u4",'
        b'"message":{"role":"user","content":"[Request interrupted by user]"}}\n'
        b'{"type":"user","timestamp":"2026-05-07T10:00:04Z","uuid":"u5",'
        b'"message":{"role":"user","content":"another real prompt"}}\n'
    )
    out = parse.parse_file("k/sess-p/sess-p.jsonl", blob)
    assert out["prompt_count"] == 2


def test_user_text_lines_drive_turn_boundaries():
    """compute_context_growth uses user_text lines as turn boundaries.
    Within one turn (between two user_text lines), the LAST
    assistant_usage is the turn's representative.
    Build a fixture: 1 user msg → 2 assistant_usage → 1 user msg →
    1 assistant_usage. Expect 2 ctx_turns."""
    blob = (
        b'{"type":"user","timestamp":"2026-05-07T10:00:00Z","uuid":"u1",'
        b'"message":{"role":"user","content":"first"}}\n'
        b'{"type":"assistant","timestamp":"2026-05-07T10:00:01Z","uuid":"a1",'
        b'"requestId":"r1",'
        b'"message":{"role":"assistant","model":"claude-sonnet-4-5",'
        b'"content":[{"type":"text","text":"x"}],'
        b'"usage":{"input_tokens":50,"output_tokens":1,'
        b'"cache_creation_input_tokens":0,"cache_read_input_tokens":0}}}\n'
        b'{"type":"assistant","timestamp":"2026-05-07T10:00:02Z","uuid":"a2",'
        b'"requestId":"r2",'
        b'"message":{"role":"assistant","model":"claude-sonnet-4-5",'
        b'"content":[{"type":"text","text":"x"}],'
        b'"usage":{"input_tokens":100,"output_tokens":2,'
        b'"cache_creation_input_tokens":0,"cache_read_input_tokens":0}}}\n'
        b'{"type":"user","timestamp":"2026-05-07T10:00:03Z","uuid":"u2",'
        b'"message":{"role":"user","content":"second"}}\n'
        b'{"type":"assistant","timestamp":"2026-05-07T10:00:04Z","uuid":"a3",'
        b'"requestId":"r3",'
        b'"message":{"role":"assistant","model":"claude-sonnet-4-5",'
        b'"content":[{"type":"text","text":"x"}],'
        b'"usage":{"input_tokens":200,"output_tokens":3,'
        b'"cache_creation_input_tokens":0,"cache_read_input_tokens":0}}}\n'
    )
    out = parse.parse_file("k/sess-x/sess-x.jsonl", blob)
    # Two user_text lines → two turns. Each turn's representative is the
    # LAST assistant_usage before the next user line.
    assert len(out["ctx_turns"]) == 2
    assert out["ctx_turns"][0]["input"] == 100  # a2 wins turn 1
    assert out["ctx_turns"][0]["output"] == 2
    assert out["ctx_turns"][1]["input"] == 200  # a3 wins turn 2
    assert out["ctx_turns"][1]["delta"] == 100


def test_mixed_dated_and_undated_records_sort_undated_first():
    """An undated usage row sorts before aware timestamps without a
    naive/aware comparison crash."""
    out = parse.parse_file("k/sess-mixed/sess-mixed.jsonl", _read("mixed_timestamps.jsonl"))
    assert [(t["ts"], t["input"]) for t in out["ctx_turns"]] == [
        ("", 10),
        ("2026-05-07T10:00:02+00:00", 20),
    ]


def test_naive_timestamp_is_stored_and_priced_as_utc():
    """An offset-less timestamp is UTC: the same instant is
    priced and stored, so a reprice of the stored row prices what a
    reparse of the raw text prices. A naive datetime handed on as-is
    reaches pricing as UTC AND the driver in the session zone, so the
    two could disagree across a rate cutover."""
    out = parse.parse_file("k/sess-naive/sess-naive.jsonl", _read("naive_timestamp.jsonl"))
    assert len(out["records"]) == 1
    assert out["records"][0]["ts"] == datetime(2026, 9, 10, 0, 30, tzinfo=timezone.utc)


def test_reply_latency_terminated_by_list_form_interrupt():
    """List-form interrupt content must terminate the reply-latency window,
    not be ignored, or the window runs on into a bogus latency outlier."""
    out = parse.parse_file(
        "k/sess-interrupt/sess-interrupt.jsonl",
        _read("interrupt_list_content.jsonl"),
    )
    assert len(out["records"]) == 1
    assert out["records"][0]["reply_latency_s"] is None
    assert out["prompt_count"] == 1  # interrupt must not count as a prompt


def test_reply_latency_anchored_by_list_form_user_text():
    """Genuine user text in list-form content anchors the latency window
    and counts toward prompt_count."""
    out = parse.parse_file(
        "k/sess-list/sess-list.jsonl",
        _read("list_content_anchor.jsonl"),
    )
    assert len(out["records"]) == 1
    assert out["records"][0]["reply_latency_s"] == pytest.approx(10.0)
    assert out["prompt_count"] == 1


def test_reply_latency_ignores_replayed_prompt():
    """A verbatim re-dispatched user record (same uuid, different line)
    must not anchor reply-latency windows, or re-dispatched subagent
    transcripts show bogus latency outliers."""
    out = parse.parse_file("k/sess-rp/sess-rp.jsonl", _read("replayed_prompt.jsonl"))
    assert len(out["records"]) == 2
    assert out["records"][0]["reply_latency_s"] == pytest.approx(5.0)
    assert out["records"][1]["reply_latency_s"] is None
    assert out["prompt_count"] == 2


def test_reply_latency_terminated_by_synthetic_error_reply():
    """A `<synthetic>` API-error assistant record (e.g. "Login expired")
    is an assistant-side response: it TERMINATES the latency window even
    though it carries no billable usage and so gets no `records` row.
    Otherwise the anchor survives until the session resumes, possibly hours
    later, producing a bogus reply-latency outlier."""
    out = parse.parse_file(
        "k/sess-synth/sess-synth.jsonl",
        _read("synthetic_error_terminator.jsonl"),
    )
    assert len(out["records"]) == 1
    assert out["records"][0]["reply_latency_s"] is None


def test_reply_latency_terminated_by_rate_limit_reply():
    """A rate-limit assistant record terminates the window for the same
    reason: it is the assistant responding, just not with usage."""
    out = parse.parse_file(
        "k/sess-rlt/sess-rlt.jsonl",
        _read("rate_limit_terminator.jsonl"),
    )
    assert len(out["records"]) == 1
    assert out["records"][0]["reply_latency_s"] is None
    assert len(out["rate_limit_hits"]) == 1


def test_rate_limit_detection_is_shape_based_not_wording_based():
    """Count every rate-limit error except transient per-minute 429s.
    Do not allow-list a single message: weekly and extra-usage wording can differ."""
    out = parse.parse_file("k/sess-rlw/sess-rlw.jsonl", _read("rate_limit_weekly.jsonl"))
    hits = out["rate_limit_hits"]
    # 1 weekly cap, 3 legacy "out of extra usage", 4 session cap.
    # 2 transient 429, 5 model-unavailable, 6 proxy 429 are NOT caps.
    assert [h["line"] for h in hits] == [1, 3, 4]
    assert "weekly limit" in hits[0]["content"]
    assert "out of extra usage" in hits[1]["content"]
    assert "session limit" in hits[2]["content"]


@pytest.mark.parametrize("fixture,file_key,expected", [
    pytest.param("edit_churn.jsonl", "k/sess-edit/sess-edit.jsonl", {"tool_name": "Edit", "is_error": False, "lines_added": 2, "lines_deleted": 0}, id="edit-diffs-context"),
    pytest.param("write_churn.jsonl", "k/sess-write/sess-write.jsonl", {"tool_name": "Write", "lines_added": 3, "lines_deleted": 0}, id="write-whole-content"),
    pytest.param("edit_error.jsonl", "k/sess-editerr/sess-editerr.jsonl", {"is_error": True, "lines_added": 0, "lines_deleted": 0}, id="errored-edit"),
    pytest.param("tool_success.jsonl", "k/sess-ok/sess-ok.jsonl",
                 {"tool_name": "Bash", "lines_added": 0, "lines_deleted": 0},
                 id="non-edit"),
    pytest.param("bash_churn.jsonl", "k/sess-bash/sess-bash.jsonl",
                 {"tool_name": "Bash", "is_error": False, "lines_added": 3, "lines_deleted": 0},
                 id="bash-heredoc"),
    pytest.param("tool_use_error_refused.jsonl", "claude/p/s/s.jsonl",
                 [{"tool_name": name, "error_kind": "tool_error", "write_targets": [],
                   "lines_added": 0, "lines_deleted": 0} for name in ("Edit", "Bash", "Write")],
                 id="tool-use-error-refused"),
    pytest.param("notebook_edit_refused.jsonl", "k/s/s.jsonl", {"tool_name": "NotebookEdit", "error_kind": "tool_error", "write_targets": []}, id="notebook-edit-refused"),
    pytest.param("bash_exit_code_echoes_tool_use_error.jsonl", "k/s/s.jsonl", {"write_targets": ["/w/d.txt"], "lines_added": 1}, id="exit-code-echoes-tool-use-error"),
    pytest.param("edit_structured_patch_churn.jsonl", "claude/p/s/s.jsonl", [{"lines_added": a, "lines_deleted": d} for a, d in ((1, 0), (1, 1), (0, 0), (1, 0))], id="edit-structured-patch-churn"),
])
def test_tool_call_churn(fixture, file_key, expected):
    rows = expected if isinstance(expected, list) else [expected]
    tools = parse.parse_file(file_key, _read(fixture))["tool_uses"]
    assert [{field: tool[field] for field in row} for tool, row in zip(tools, rows, strict=True)] == rows


def test_dated_rate_prices_each_record_at_its_own_timestamp(synthetic_dated_rate):
    # A record on either side of a dated cutover must be priced by when it
    # was spent, not by when the file is parsed. Driven through conftest's
    # synthetic window: the live DATED_RATES table is empty, so nothing real
    # straddles a cutover, but ingest must still honour per-record timestamps.
    w = synthetic_dated_rate
    out = parse.parse_file("k/sess-d/sess-d.jsonl", _read("dated_rate_sonnet5.jsonl"))
    before, after = out["records"][0], out["records"][1]
    assert before["cost_usd"] == pytest.approx(w.before["fresh"])
    assert after["cost_usd"] == pytest.approx(w.after["fresh"])


def test_a_flat_rate_prices_records_at_both_fixture_timestamps(monkeypatch):
    monkeypatch.setitem(pricing.MODEL_RATES, SPLIT_MODEL, dict(SPLIT_RATES, fresh=2.0))
    raw = _read("dated_rate_sonnet5.jsonl").replace(b"claude-sonnet-5", SPLIT_MODEL.encode())
    out = parse.parse_file("k/sess-d/sess-d.jsonl", raw)
    assert [r["cost_usd"] for r in out["records"]] == [
        pytest.approx(2.00), pytest.approx(2.00),
    ]


def test_bash_brace_expansion_write_targets():
    tool = parse.parse_file("k/s/s.jsonl", _read("bash_brace_expansion_write_targets.jsonl"))["tool_uses"][0]
    assert tool["write_targets"] == ["/tmp/a", "/tmp/a/x.s", "/tmp/a/x.t"]
    assert (tool["lines_added"], tool["lines_deleted"]) == (0, 0)


def test_bash_gh_repo_clone_write_targets():
    tool = parse.parse_file("k/s/s.jsonl", _read("bash_gh_repo_clone_write_targets.jsonl"))["tool_uses"][0]
    assert tool["write_targets"] == ["/tmp/d"]
    assert (tool["lines_added"], tool["lines_deleted"]) == (0, 0)


def test_bash_mkdir_checkout_yields_directory_write_targets():
    """mkdir, git worktree add and a bare git clone name what they put
    on disk, resolved against the command's cwd."""
    out = parse.parse_file("k/sess-mkc/sess-mkc.jsonl", _read("bash_mkdir_checkout.jsonl"))
    assert [tu["write_targets"] for tu in out["tool_uses"]] == [
        ["/tmp/wt", "/tmp/wt/issue200"],
        ["/work/y"],
    ]


@pytest.mark.parametrize("fixture,file_key", [
    pytest.param("bash_mktemp.jsonl", "k/sess-mkt/sess-mkt.jsonl", id="bare"),
    pytest.param("bash_mktemp_capture.jsonl", "k/sess-mktc/sess-mktc.jsonl", id="captured"),
])
def test_bash_mktemp_template_is_a_write_target(fixture, file_key):
    out = parse.parse_file(file_key, _read(fixture))
    assert out["tool_uses"][0]["write_targets"] == ["/tmp/probe.XXXXXX"]


def test_bash_quoted_capture_paren_template_is_a_write_target():
    """the double-quoted capture tokenizes its body with quote
    provenance intact, so a literal paren in a quoted template books."""
    out = parse.parse_file("k/sess-mktq/sess-mktq.jsonl", _read("bash_quoted_capture.jsonl"))
    assert out["tool_uses"][0]["write_targets"] == ["/tmp/p(1).XXXXXX"]


def test_bash_subshell_group_books_targets():
    """commands inside a `( …)` subshell book reads and writes,
    and a redirect on the closing paren books its target."""
    out = parse.parse_file("k/sess-ssg/sess-ssg.jsonl", _read("bash_subshell_group.jsonl"))
    tool = out["tool_uses"][0]
    assert tool["read_targets"] == ["/work/a.py"]
    assert tool["write_targets"] == ["/work/b.txt", "/work/c.txt"]


def test_bash_declaration_flag_capture_books_write_target():
    """option flags after a declaration builtin are transparent to
    the capture scan, so a flagged capture books its inner writes."""
    out = parse.parse_file("k/sess-dfc/sess-dfc.jsonl", _read("bash_declaration_flag_capture.jsonl"))
    assert out["tool_uses"][0]["write_targets"] == ["/tmp/probe.XXXXXX"]


def test_bash_nested_subshell_books_write_target():
    """parens spaced apart are a real nested subshell, scanned
    like any other group; only the unspaced `((` stays refused."""
    out = parse.parse_file("k/sess-nss/sess-nss.jsonl", _read("bash_nested_subshell.jsonl"))
    assert out["tool_uses"][0]["write_targets"] == ["/work/deep.txt"]


def test_agent_type_from_cli_agent_setting():
    """A `claude --agent X` session records a type:"agent-setting" line
    instead — a separate signal, not attributionAgent."""
    out = parse.parse_file("k/sess-1/sess-1.jsonl", _read("agent_setting.jsonl"))
    assert out["agent_type"] == "code-reviewer"


def test_agent_type_prefers_attribution_over_agent_setting():
    """Precedence, in the (unobserved) case both are present: the
    dispatch attribution beats the session's startup flag."""
    out = parse.parse_file("k/sess-1/sess-1.jsonl", _read("agent_attribution_wins.jsonl"))
    assert out["agent_type"] == "adversary"


def test_agent_type_defaults_when_transcript_records_no_role():
    """A transcript carrying neither signal is unattributable. It could
    be a plain lead, a lead started with an explicit --agent flag, or a
    subagent predating Claude Code 2.1.126 — the file cannot tell them
    apart, so all three land in the one honest bucket."""
    out = parse.parse_file("k/sess-1/sess-1.jsonl", _read("single_turn.jsonl"))
    assert out["agent_type"] == parse.DEFAULT_AGENT_TYPE == "general-purpose"


def test_non_string_agent_setting_falls_back_to_the_default():
    """agentSetting is transcript data, so its type is not guaranteed.
    Dropping the isinstance guard resolves this file to the int 42 —
    a bar labelled 42, and a non-TEXT value handed to the files insert.
    (An EMPTY name is deliberately not the case tested here: the `or`
    in resolve_agent_type covers that independently, so no single
    defect makes such a test fail.)"""
    out = parse.parse_file("k/sess-1/sess-1.jsonl", _read("agent_setting_nonstring.jsonl"))
    assert out["agent_type"] == "general-purpose"


def test_nul_in_tool_name_and_argument_stays_in_parse_output():
    """A NUL (\\u0000 in the JSON) inside a tool name or tool argument
    reaches tool_uses intact at parse level: the parser
    keeps the call, and the persist-level choke point strips the byte
    before it can reach a PostgreSQL text column (tests.test_ingest).
    """
    out = parse.parse_file("k/sess-nul/sess-nul.jsonl", _read("nul_tool_use.jsonl"))
    tus = out["tool_uses"]
    assert sorted(tu["tool_name"] for tu in tus) == ["Read", "Skill\x00Skill"]
    read_tu = next(tu for tu in tus if tu["tool_name"] == "Read")
    assert read_tu["read_targets"] == ["/tmp/a\x00b.md"]
