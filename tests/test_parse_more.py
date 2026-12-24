from __future__ import annotations

import json
from typing import Any

import pytest

from backend import constants, parse, pricing
from backend.ctx_input import usage_ctx_input
from backend.parse_projection_usage import _usage_tokens
from backend.rereads import resolve_rereads

from tests.test_parse import (
    _read,
)


@pytest.mark.parametrize(("iterations", "expected"), [
    pytest.param(None, 21, id="top-level"),
    pytest.param({"input_tokens": 90}, 21, id="malformed-container"),
    pytest.param([None, "invalid"], 21, id="no-valid-iterations"),
    pytest.param([{"input_tokens": 90}], 21, id="single-iteration"),
    pytest.param([None, {"input_tokens": 90}], 21, id="one-valid-iteration"),
    pytest.param([{"input_tokens": 31, "cache_creation_input_tokens": 2},
                  {"input_tokens": 4, "cache_read_input_tokens": 45}],
                 49, id="multiple-valid-iterations"),
])
def test_projection_context_preserves_iteration_fallback_and_peak(iterations: object, expected: int) -> None:
    """Context uses the single-call peak only when two valid calls survive."""
    usage = {"input_tokens": 11, "cache_creation_input_tokens": 7,
             "cache_read_input_tokens": 3, "iterations": iterations}
    assert usage_ctx_input(usage) == expected
    assert _usage_tokens(usage).ctx_input == expected


def test_a_full_million_token_window_is_still_a_turn():
    """The bound must not clip a legitimate [1m] request. Guards against
    setting it at or below the real 1M window."""
    assert constants.MAX_PLAUSIBLE_CTX > 1_000_000


def test_error_text_carries_no_nul_byte():
    """A failed tool_result that read binary content puts a NUL in the
    result text. PostgreSQL text columns cannot hold one, so a NUL that
    survives parsing aborts the whole ingest transaction and leaves every
    derived rollup unbuilt. The classification and the
    readable part of the message must survive the stripping.
    """
    out = parse.parse_file("k/sess-nul/sess-nul.jsonl", _read("nul_in_error_text.jsonl"))
    tu = out["tool_uses"][0]
    assert tu["error_kind"] is not None
    assert "\x00" not in tu["error_text"]
    assert "binary junk" in tu["error_text"]


def test_dispatch_briefing_shape_captured():
    """A dispatch records how it was briefed: prompt length, and whether
    the opening directive points at a written brief file instead of
    carrying the instructions inline.

    The late-path case is the one that matters -- a prompt mentioning a
    .md path only after BRIEF_REF_SCAN carries its brief inline and
    happens to cite a file, which is not the same thing as delegating
    to one.
    """
    out = parse.parse_file("k/sess-b/sess-b.jsonl", _read("dispatch_brief_shape.jsonl"))
    by_idx = {tu["idx"]: tu for tu in out["tool_uses"]}

    assert by_idx[0]["dispatch_brief_ref"] is True
    assert by_idx[0]["dispatch_prompt_chars"] > 0

    assert by_idx[1]["dispatch_brief_ref"] is False
    assert by_idx[1]["dispatch_prompt_chars"] == 188

    assert by_idx[2]["dispatch_brief_ref"] is False, \
        "a path beyond the scan window is not a brief reference"

    # A dispatch with no prompt argument has no briefing shape at all,
    # which is distinct from having one that is inline.
    assert by_idx[3]["dispatch_brief_ref"] is None
    assert by_idx[3]["dispatch_prompt_chars"] is None

    # A non-dispatch tool never carries them, even naming a .md path.
    assert by_idx[4]["tool_name"] == "Bash"
    assert by_idx[4]["dispatch_brief_ref"] is None


def test_dispatch_agent_type_takes_its_canonical_name(tmp_path):
    """One role, one name: the asked type folds a plugin
    namespace and a cross-lane spelling, exactly like the stored side."""
    dispatch_line = {
        "type": "assistant", "sessionId": "s", "uuid": "a0",
        "requestId": "req-0", "timestamp": "2026-05-07T10:00:01Z",
        "message": {"role": "assistant", "model": "m",
                    "content": [{"type": "tool_use", "id": "t1",
                                 "name": "Task",
                                 "input": {"subagent_type":
                                           "superpowers:code-reviewer",
                                           "prompt": "review"}}],
                    "usage": {"input_tokens": 1, "output_tokens": 1}},
    }
    blob = "\n".join([
        json.dumps({"type": "user", "sessionId": "s", "uuid": "u0",
                    "timestamp": "2026-05-07T10:00:00Z",
                    "message": {"role": "user", "content": "go"}}),
        json.dumps(dispatch_line),
    ]) + "\n"
    key = "k/sess-canon/sess-canon.jsonl"
    path = tmp_path / "canon.jsonl"
    path.write_text(blob)
    out = parse.parse_file(key, path.read_bytes())
    assert out["tool_uses"][0]["agent_type"] == "code-reviewer"


def test_the_file_agent_type_folds_in_band_names(tmp_path):
    """attributionAgent and agent-setting take the canonical name too
    ."""
    blob = "\n".join([
        json.dumps({"type": "user", "sessionId": "s", "uuid": "u0",
                    "isSidechain": True, "attributionAgent": "explorer",
                    "timestamp": "2026-05-07T10:00:00Z",
                    "message": {"role": "user", "content": "go"}}),
        json.dumps({"type": "assistant", "sessionId": "s", "uuid": "a0",
                    "requestId": "req-0", "isSidechain": True,
                    "attributionAgent": "explorer",
                    "timestamp": "2026-05-07T10:00:01Z",
                    "message": {"role": "assistant", "model": "m",
                                "content": [{"type": "text", "text": "ok"}],
                                "usage": {"input_tokens": 1,
                                          "output_tokens": 1}}}),
    ]) + "\n"
    path = tmp_path / "fold.jsonl"
    path.write_text(blob)
    out = parse.parse_file("k/sess-fold/sess-fold.jsonl", path.read_bytes())
    assert out["agent_type"] == "Explore"
    assert out["agent_type_in_band"] is True


def test_reread_flag_marks_only_the_redundant_whole_read():
    """cat, cat again, grep, edit, cat: only the second call added
    nothing new to the context."""
    out = parse.parse_file("k/sess-reread/sess-reread.jsonl", _read("reread.jsonl"))
    tus = out["tool_uses"]
    assert [tu["is_reread"] for tu in tus] == [False, True, None, None, False]


def test_reread_records_read_kind_and_targets():
    out = parse.parse_file("k/sess-reread/sess-reread.jsonl", _read("reread.jsonl"))
    tus = out["tool_uses"]
    first, sliced, edited = tus[0], tus[2], tus[3]
    assert first["read_kind"] == "whole"
    assert first["read_targets"] == ["/repo/n.md"]
    assert sliced["read_kind"] == "slice"
    assert sliced["read_targets"] == ["/repo/n.md"]
    # The Edit names what it CHANGED, which is what invalidates the
    # pending re-read; it reads nothing.
    assert edited["read_targets"] == []
    assert edited["write_targets"] == ["/repo/n.md"]


def test_result_chars_counts_every_settled_call():
    out = parse.parse_file("k/sess-reread/sess-reread.jsonl", _read("reread.jsonl"))
    assert [tu["result_chars"] for tu in out["tool_uses"]] == [
        len("alpha"), len("alpha"), len("1:alpha"), len("ok"), len("delta"),
    ]


@pytest.mark.parametrize("accesses,expected", [
    pytest.param([
        ("whole", ["/a"], [], True),
        ("whole", ["/a"], [], False),
    ], [None, False], id="errored-read"),
    pytest.param([
        ("whole", ["/a"], [], False),
        ("whole", ["/a", "/b"], [], False),
    ], [False, False], id="partial-overlap"),
    *[pytest.param([
        ("whole", ["/work/README.md"], [], False),
        "bash_" + family + ".jsonl",
        ("whole", ["/work/README.md"], [], False),
    ], [False, None, False], id=family.replace("_", "-") + "-invalidates")
      for family in ("move", "fd_redirects")],
])
def test_reread_resolution(accesses, expected):
    rows = []
    for access in accesses:
        if isinstance(access, str):
            rows.append(parse.parse_file("k/s/s.jsonl", _read(access))["tool_uses"][0])
        else:
            kind, reads, writes, is_error = access
            rows.append({"read_kind": kind, "read_targets": reads,
                         "write_targets": writes, "is_error": is_error,
                         "is_reread": None})
    resolve_rereads(rows)
    assert [row["is_reread"] for row in rows] == expected


def test_errored_compound_bash_keeps_the_heredoc_write():
    """`cat > f <<EOF … EOF` followed by `python3 f` that exits 1: the
    result is an error, but the exit status is the LAST stage's and the
    heredoc landed on disk before it ran. Zeroing here hides the write
    that most editing under bypass permissions goes through."""
    out = parse.parse_file("k/sess-hd/sess-hd.jsonl", _read("bash_heredoc_error.jsonl"))
    tu = out["tool_uses"][0]
    assert tu["is_error"] is True
    assert tu["lines_added"] == 2
    assert tu["lines_deleted"] == 0
    # The mkdir limb books the directory it creates beside the
    # heredoc's file.
    assert tu["write_targets"] == ["/repo/scripts", "/repo/scripts/gen.py"]


def test_a_call_that_never_ran_wrote_nothing():
    """A hook denial or a user rejection stops the call before the
    shell sees it: its write targets must not invalidate a later
    re-read, because the bytes did not change."""
    out = parse.parse_file("k/sess-exit/sess-exit.jsonl", _read("bash_exit_kinds.jsonl"))
    by_idx = {tu["idx"]: tu for tu in out["tool_uses"]}
    assert by_idx[1]["write_targets"] == []
    assert by_idx[2]["write_targets"] == []
    assert by_idx[1]["lines_added"] == 0


@pytest.mark.parametrize("fixture,expected,paths,is_error", [
    pytest.param("bash_estimate_redirect.jsonl", (1, 0), ["/work/out.txt"], None, id="estimate-redirect"),
    pytest.param("bash_estimate_echo.jsonl", (1, 0), ["/work/out.txt"], None, id="estimate-echo"),
    pytest.param("bash_estimate_python.jsonl", (1, 0), [], None, id="estimate-python"),
    pytest.param("bash_estimate_sed.jsonl", (1, 1), ["/work/out.txt"], None, id="estimate-sed"),
    pytest.param("bash_review_destination_null.jsonl", (0, 0), [], None, id="review-destination-null"),
    pytest.param("bash_review_cat_empty.jsonl", (0, 0), ["/work/out.txt"], None, id="review-cat-empty"),
    pytest.param("bash_review_helper_empty.jsonl", (0, 0), ["/work/out.txt"], None, id="review-helper-empty"),
    pytest.param("bash_review_edit_discarded.jsonl", (0, 0), ["/work/out.txt"], None, id="review-edit-discarded"),
    pytest.param("bash_review_edit_overwritten.jsonl", (0, 0), ["/work/out.txt"], None, id="review-edit-overwritten"),
    pytest.param("bash_review_edit_written.jsonl", (2, 1), ["/work/out.txt"], None, id="review-edit-written"),
    pytest.param("bash_review_helper_rebind.jsonl", (1, 0), ["/work/out.txt"], None, id="review-helper-rebind"),
    pytest.param("bash_review_helper_deferred.jsonl", (0, 0), [], None, id="review-helper-deferred"),
    pytest.param("bash_review_copy_empty.jsonl", (0, 0), ["/work/out.txt"], None, id="review-copy-empty"),
    pytest.param("bash_review_perl_unknown.jsonl", (1, 0), [], None, id="review-perl-unknown"),
    pytest.param("bash_printf.jsonl", (2, 0), ["/work/probe.txt"], None, id="printf"),
    pytest.param("bash_copy.jsonl", (1, 0), ["/work/dst.txt"], None, id="copy"),
    pytest.param("bash_brace_words.jsonl", (1, 0), ["/work/{dest}"], None, id="brace-words"),
    pytest.param("bash_install.jsonl", (1, 0), ["/work/dst.dump"], None, id="install"),
    pytest.param("bash_move.jsonl", (1, 0), ["/work/README.md"], None, id="move"),
    pytest.param("bash_fd_redirects.jsonl", (1, 0), ["/work/README.md"], None, id="fd-redirects"),
    pytest.param("bash_heredoc_override.jsonl", (1, 0), ["/work/out.txt"], None, id="heredoc-override"),
    pytest.param("bash_perl.jsonl", (1, 0), ["/work/file.ts"], None, id="perl"),
    pytest.param("bash_sed_append.jsonl", (3, 0), ["/work/.gitignore"], None, id="sed-append"),
    pytest.param("bash_python_loop.jsonl", (1, 0), ["/work/a.md", "/work/b.md"], None, id="python-loop"),
    pytest.param("bash_python_concat.jsonl", (1, 0), ["/work/README.md"], None, id="python-concat"),
    pytest.param("bash_exit_marker.jsonl", (1, 0), ["/tmp/v3run.out"], False, id="exit-marker"),
    pytest.param("windows_copy.jsonl", (1, 0), [r"C:\w\out\f.py"], None, id="windows-copy"),
])
def test_bash_write_estimate_fixtures(fixture, expected, paths, is_error):
    tool = parse.parse_file("k/s/s.jsonl", _read(fixture))["tool_uses"][0]
    assert (tool["lines_added"], tool["lines_deleted"]) == expected
    assert tool["write_targets"] == paths
    if is_error is not None:
        assert tool["is_error"] is is_error


@pytest.mark.parametrize("fixture,result", [
    *[pytest.param("bash_estimate_" + family + ".jsonl", result,
                   id=family + "-" + result_id)
      for family in ("redirect", "echo", "python", "sed")
      for result, result_id in (
          ("Exit code 1", "exit-error"),
          ("PreToolUse hook denied this call", "hook-denied"),
          ("User rejected tool use", "user-rejected"))],
    pytest.param("bash_printf.jsonl", "Exit code 1", id="printf-exit-error"),
    pytest.param("bash_exit_marker.jsonl", "Exit code 1", id="exit-marker-exit-error"),
    pytest.param("bash_exit_marker.jsonl", "PreToolUse hook denied this call",
                 id="exit-marker-hook-denied"),
])
def test_bash_write_estimates_remain_zero_on_error(fixture, result):
    data = _read(fixture).replace(b'"content":"ok"', ('"content":"' + result + '","is_error":true').encode())
    tool = parse.parse_file("k/s/s.jsonl", data)["tool_uses"][0]
    assert tool["is_error"] is True
    assert (tool["lines_added"], tool["lines_deleted"]) == (0, 0)


@pytest.mark.parametrize("fixture,paths,churn", [
    pytest.param("windows_reread.jsonl", (["C:/w/f.py"], [r"C:\w\f.py"], ["C:/w/f.py"]), (1, 1), id="sed-raw-spellings"),
    pytest.param("windows_verbatim_drive.jsonl", None, (1, 0), id="verbatim-drive-copy"),
    pytest.param("windows_verbatim_unc.jsonl", None, (1, 0), id="verbatim-unc-copy"),
    pytest.param("notebook_edit_reread.jsonl", (["/w/nb.ipynb"],) * 3, (0, 0), id="notebook-edit"),
])
def test_write_invalidates_raw_read_without_rewriting_paths(fixture, paths, churn):
    tools = parse.parse_file("k/s/s.jsonl", _read(fixture))["tool_uses"]
    assert [row["is_reread"] for row in tools] == [False, None, False]
    if paths is None:
        assert tools[0]["read_targets"] == tools[1]["write_targets"] == tools[2]["read_targets"]
    else:
        assert (tools[0]["read_targets"], tools[1]["write_targets"], tools[2]["read_targets"]) == paths
    assert (tools[1]["lines_added"], tools[1]["lines_deleted"]) == churn


@pytest.mark.parametrize("first,second,expected", [
    ('C:\\Work\\f.py', '\\\\?\\C:\\Work\\f.py', False),
    (r"C:\Work\f.py", "c:/Work/f.py", True),
    ("C:/Work/./f.py", r"C:\Work\f.py", True),
    (r"C:\Work\f.py", r"C:\Work\F.py", False),
    (r"C:\Work\f.py", "/c/Work/f.py", False),
    ("/work/f.py", "/work/F.py", False),
    ("/work/./f.py", "/work/f.py", False),
    (r"\\server\share\x\..\f.py", r"\\server\share\f.py", True),
    ("//server/share/f.py", r"\\server\share\f.py", False),
    (r"\\?\C:\Work\.\f.py", r"\\?\C:\Work\f.py", False),
])
def test_rereads_compare_supported_windows_spellings_only(first, second, expected):
    rows = [{"read_kind": "whole", "read_targets": [path], "write_targets": [], "is_error": False, "is_reread": None}
            for path in (first, second)]
    resolve_rereads(rows)
    assert rows[1]["is_reread"] is expected
    assert [row["read_targets"] for row in rows] == [[first], [second]]


@pytest.mark.parametrize("path", [None, "", 7, ["/w/nb.ipynb"]])
def test_notebook_edit_without_a_usable_path_writes_nothing(path):
    assert parse._tool_access("NotebookEdit", {"notebook_path": path, "file_path": "/w/f"}) == (None, [], [])  # pylint: disable=protected-access


@pytest.mark.parametrize("name,key", [("Write", "file_path"), ("Edit", "file_path"), ("NotebookEdit", "notebook_path")])
def test_raw_windows_write_invalidates_equivalent_read_without_rewriting(name, key):
    first, written = "C:/Work/f.py", r"c:\Work\f.py"
    kind, reads, writes = parse._tool_access(name, {key: written})  # pylint: disable=protected-access
    rows = [{"read_kind": "whole", "read_targets": [first], "write_targets": [], "is_error": False, "is_reread": None},
            {"read_kind": kind, "read_targets": reads, "write_targets": writes, "is_error": False, "is_reread": None},
            {"read_kind": "whole", "read_targets": [first], "write_targets": [], "is_error": False, "is_reread": None}]
    resolve_rereads(rows)
    assert [row["is_reread"] for row in rows] == [False, None, False]
    assert rows[1]["write_targets"] == [written]


def test_stop_reason_effort_thinking_merge_per_request():
    """The closing line of a streamed reply carries stop_reason; the
    opening line carries effort and a placeholder output count. One
    record per requestId keeps the closing stop_reason, the first
    effort, and the max thinking_tokens. A request that never closes
    keeps stop_reason NULL, which is how the output undercount is found."""
    out = parse.parse_file("k/sess-sr/sess-sr.jsonl", _read("stop_reason_merge.jsonl"))
    assert len(out["records"]) == 2
    closed, unclosed = out["records"]
    assert [closed[key] for key in ("stop_reason", "effort", "thinking_tokens", "output_tokens")] == ["end_turn", "high", 120, 300]
    assert [unclosed[key] for key in ("stop_reason", "effort", "thinking_tokens")] == [None, None, 0]


def test_tool_use_id_kept_on_tool_uses():
    """tool_use_id survives error resolution: ingest dedups sidecar
    replays on it (tool_uses.is_canonical)."""
    out = parse.parse_file("k/sess-err/sess-err.jsonl", _read("tool_error.jsonl"))
    assert out["tool_uses"][0]["tool_use_id"] == "toolu_01"


@pytest.mark.parametrize("fixture,file_key,expected", [
    pytest.param("turn_flags.jsonl", "k/sess-tf/sess-tf.jsonl", [
        {"turn_flags": ["date_change", "stop_hook_block", "user_prompt"],
         "turn_tool_results": 0, "cli_version": "2.1.250"},
        {"turn_flags": ["effort_switch", "image_result", "model_switch", "version_switch"],
         "turn_tool_results": 2, "cli_version": "2.1.251"},
        {"turn_flags": [], "turn_tool_results": 0},
    ], id="window-events"),
    pytest.param("prompt_snapshot.jsonl", "k/sess-ps/sess-ps.jsonl", [
        {"turn_flags": ["resume", "user_prompt"],
         "turn_tool_results": 0, "cli_version": "2.1.272"},
        {"turn_flags": ["tools_change"], "turn_tool_results": 1},
    ], id="snapshot-backfill"),
])
def test_turn_flags_attach_window_events_to_next_request(fixture, file_key, expected):
    records = parse.parse_file(file_key, _read(fixture))["records"]
    assert len(records) == len(expected)
    for record, fields in zip(records, expected):
        assert {field: record[field] for field in fields} == fields


@pytest.mark.parametrize("fixture,file_key,expected", [
    pytest.param("turn_flags_user_prompt_pasted_content.jsonl", "k/s/s.jsonl",
                 [["user_prompt"]], id="pasted-content"),
    pytest.param("turn_flags_user_prompt_image_only.jsonl", "k/s/s.jsonl",
                 [["user_prompt"]], id="image-only"),
    pytest.param("turn_flags_user_prompt_excludes_is_meta_text.jsonl", "k/s/s.jsonl",
                 [[]], id="excludes-meta-text"),
    pytest.param("prompt_is_meta_injected.jsonl", "k/s/s.jsonl",
                 [["user_prompt"], ["stop_hook_block"], []], id="meta-injections"),
    pytest.param("prompt_is_meta_typed_command.jsonl", "k/s/s.jsonl",
                 [["user_prompt"]], id="meta-typed-command"),
    pytest.param("prompt_is_meta_scheduled_wake.jsonl", "k/s/s.jsonl",
                 [["user_prompt"], []], id="meta-command-then-wake"),
    pytest.param("prompt_rerender.jsonl", "k/sess-pr/sess-pr.jsonl", [
        ["user_prompt"],
        ["cwd_rebuild", "cwd_switch", "system_change", "user_prompt"],
        ["prompt_rerender", "resume", "user_prompt"],
    ], id="rerender-system-resume"),
])
def test_turn_flags_user_prompt_pasted_content(fixture, file_key, expected):
    out = parse.parse_file(file_key, _read(fixture))
    assert [record["turn_flags"] for record in out["records"]] == expected


def test_cwd_rebuild_marks_only_the_turn_that_reopens_on_a_new_cwd():
    """The record cwd follows the shell cwd, but the system prompt only
    re-resolves at a turn boundary: r2 moved mid-turn (cwd_switch only),
    and r3 opens a turn on a cwd different from the previous turn start
    (cwd_rebuild without cwd_switch, since r2 already sat there)."""
    out = parse.parse_file("k/sess-cr/sess-cr.jsonl", _read("cwd_rebuild.jsonl"))
    first, second, third = out["records"]
    assert first["turn_flags"] == ["user_prompt"]
    assert second["turn_flags"] == ["cwd_switch"]
    assert second["turn_tool_results"] == 1
    assert third["turn_flags"] == ["cwd_rebuild", "user_prompt"]
    assert third["turn_tool_results"] == 0


def test_models_lists_every_model_in_the_file():
    out = parse.parse_file("k/sess-sr/sess-sr.jsonl", _read("stop_reason_merge.jsonl"))
    assert out["models"] == ["claude-sonnet-4-5"]


def test_openrouter_provider_is_stored_and_prices_the_record():
    """An OpenRouter assistant line names its serving host as
    message.provider; the record keeps it and is priced from that host's
    row. A line without the field stores NULL and prices by the model
    alone."""
    out = parse.parse_file("k/s/s.jsonl", _read("openrouter_provider.jsonl"))
    novita, bare = out["records"]
    assert novita["provider"] == "Novita"
    assert bare["provider"] is None
    # Priced at the record's own time: the host's row, and the bare model
    # lane alone.
    tokens: dict[str, Any] = {"fresh": 1000, "eph5": 0, "eph1h": 0, "unsplit_create": 0, "read": 2000, "output": 300}
    assert novita["cost_usd"] == pytest.approx(round(pricing.compute_cost(novita["model"], ts=novita["ts"], res=pricing.resolve(novita["model"], novita["ts"], "Novita"), **tokens), 6))
    assert bare["cost_usd"] == pytest.approx(round(pricing.compute_cost(bare["model"], ts=bare["ts"], **tokens), 6))


def test_search_requests_fold_into_parse_cost_without_a_fee_column(monkeypatch):
    """Claude's nested server_tool_use count multiplies the host's
    explicit per-search rate, while an uncounted record stays NULL."""
    search_rate = 0.0137
    pair = ("acme/acme-9", "SearchHost")
    token_rates = {"fresh": 2.0, "create_5m": 2.5, "create_1h": 4.0, "read": 0.2, "output": 10.0}
    monkeypatch.setitem(pricing.PROVIDER_RATES, pair, {
        **token_rates, "web_search": search_rate,
    })
    monkeypatch.setattr(pricing, "PROVIDER_DATED_RATES", {})
    out = parse.parse_file("k/s/request_fee.jsonl", _read("request_fee.jsonl"))
    search_rec, bare = out["records"]
    assert search_rec["provider"] == "SearchHost"
    assert search_rec["web_search_requests"] == 3
    assert bare["web_search_requests"] is None
    tokens: dict[str, Any] = {"fresh": 1000, "eph5": 0, "eph1h": 0, "unsplit_create": 0, "read": 2000, "output": 300}
    assert search_rec["cost_usd"] == round(pricing.compute_cost(
        search_rec["model"], ts=search_rec["ts"], **tokens,
        adjustments=pricing.CostAdjustments(web_search_requests=3),
        res=pricing.resolve(search_rec["model"],
                            search_rec["ts"], "SearchHost")), 6)
    assert bare["cost_usd"] == pytest.approx(round(
        pricing.compute_cost(bare["model"], ts=bare["ts"],
                             fresh=500, eph5=0, eph1h=0, unsplit_create=0,
                             read=0, output=100), 6))


def test_provider_merges_across_streaming_chunks_first_non_null_wins():
    """One streamed reply is written as several assistant lines sharing a
    requestId, and the serving host is named on whichever chunk carries
    message.provider — often not the first. The merged record keeps the
    FIRST non-null provider: a later chunk fills an empty one, and an
    absent one never wipes it — while usage max-merges."""
    out = parse.parse_file("k/sess-pm/sess-pm.jsonl", _read("provider_merge.jsonl"))
    assert len(out["records"]) == 2
    carried, kept = out["records"]
    assert carried["request_id"] == "req-1"
    assert kept["request_id"] == "req-2"
    # req-1's provider arrives on the SECOND chunk and must still be kept.
    assert carried["provider"] == "Novita"
    # req-2's trailing provider-less chunk must not wipe its provider.
    assert kept["provider"] == "Novita"
    # usage max-merged, and one record per requestId.
    assert carried["output_tokens"] == 200
    assert carried["fresh_tokens"] == 1000
    assert kept["output_tokens"] == 300
    assert kept["fresh_tokens"] == 1000


def test_provider_merge_conflicting_providers_first_wins():
    """The case the sibling test leaves open: two chunks of ONE reply
    naming DIFFERENT non-null hosts. The merged record keeps the FIRST
    provider it saw — a later chunk never overwrites an already-named
    host — while usage still max-merges across the conflicting lines."""
    out = parse.parse_file("k/sess-pmc/sess-pmc.jsonl", _read("provider_merge_conflict.jsonl"))
    assert len(out["records"]) == 1
    merged = out["records"][0]
    assert merged["request_id"] == "req-1"
    # 'Chutes' arrives on the second chunk; the record keeps 'Novita'.
    assert merged["provider"] == "Novita"
    assert merged["output_tokens"] == 200


@pytest.mark.parametrize("message,expected", [
    pytest.param({"provider": " Chutes "}, "Chutes", id="trimmed"),
    pytest.param({"provider": "   "}, None, id="blank"),
    pytest.param({"provider": 42}, None, id="integer"),
    pytest.param({"provider": None}, None, id="null"),
    pytest.param({"provider": ["Novita"]}, None, id="array"),
    pytest.param({}, None, id="missing"),
])
def test_provider_normalizes_optional_host(message, expected):
    actual = parse._provider(message)  # pylint: disable=protected-access
    if expected is None:
        assert actual is None
    else:
        assert actual == expected
