"""A parent and its fork loaded in the browser, in either order, keep the parent's
original records and model; the first session_meta says whether a file is a fork."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from tests.node_run import BOUNDED_PRICING, run_node
from tests.test_canonical_model_attribution import _searching_parent_rollout, _switching_parent_rollout
from tests.test_parse_codex import (
    FIRST_REQUEST_VARIANTS, FORK_SEARCH_VARIANTS, RESTART_VARIANTS, THREAD, restarted_rollout, reverted_rollout)

ROOT = Path(__file__).resolve().parents[1]
RECORD_DEDUP_JS = ROOT / "src" / "record-dedup.js"
FIX_CODEX = ROOT / "fixtures" / "codex"

DIFFERENT_MODEL_FORK = FIX_CODEX / "rollout_fork_different_model.jsonl"

_FORK_NODE_HEAD = f"\n{BOUNDED_PRICING}global.window = {{}};\n" + "".join(
    f"require({str(ROOT / 'src' / name)!r});\n"
    for name in ("parser-lanes.js", "parser-codex.js", "pricing-loader.js", "rates.js", "parser.js"))


def _node_output(script: str) -> list:
    # STDIN: Windows caps a command line at 32,767 characters.
    proc = run_node(["node"], input=script, capture_output=True, text=True, timeout=60, check=False)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_the_browser_fork_scan_advances_past_a_needle_mention():
    """A needle mention does not decide the fork flag - the first real meta does."""
    mention = ('{"timestamp":"2026-06-14T12:00:00.000Z","type":"event_msg",'
               '"payload":{"type":"agent_message",'
               '"message":"roles: [\\"session_meta\\"]"}}\n')
    fixture = DIFFERENT_MODEL_FORK.read_text(encoding="utf-8")
    text = mention + fixture
    # As in the backend, a whitespace-only forked_from_id is a non-empty string.
    ws = fixture.replace('"forked_from_id":"00000000-0000-4000-8000-000000000001"', '"forked_from_id":" "')
    script = _FORK_NODE_HEAD + f"""
      const verdict = (text) => window.parseTranscript(text).meta
        .filter(m => m.type === 'assistant_usage').map(m => [m.line, m.isReplay === true]);
      console.log(JSON.stringify([verdict({json.dumps(text)}), verdict({json.dumps(ws)})]));
    """
    assert _node_output(script) == [[[4, True], [5, True], [8, False]], [[3, True], [4, True], [7, False]]]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
@FIRST_REQUEST_VARIANTS
def test_the_browser_books_a_first_snapshot_only_as_a_request_of_its_own_rollout(version, edits, booked):
    script = _FORK_NODE_HEAD + f"""
      const {{ meta }} = window.parseTranscript({json.dumps(reverted_rollout(version, edits).decode())});
      console.log(JSON.stringify(meta.filter(m => m.ctxTurn).map(({{ line, usage }}) => [
        line, usage.input_tokens + usage.cache_creation_input_tokens + usage.cache_read_input_tokens, usage.output_tokens])));
    """
    assert _node_output(script) == [list(row) for row in booked]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
@RESTART_VARIANTS
def test_the_browser_books_a_request_at_which_the_counter_starts_again_whole(snapshots, booked):
    script = _FORK_NODE_HEAD + f"""
      const {{ meta }} = window.parseTranscript({json.dumps(restarted_rollout(snapshots).decode())});
      console.log(JSON.stringify(meta.map(({{ uuid, usage }}) => [uuid.slice(2), [
        usage.input_tokens + usage.cache_read_input_tokens, usage.cache_read_input_tokens, usage.output_tokens]])));
    """
    assert _node_output(script) == [[total, list(usage)] for total, usage in booked.items()]


def _surviving_usage(parent: bytes, fork: bytes, row: str) -> list:
    """`row` of each usage entry that survives the dedup: parent loaded first, fork first, fork alone."""
    script = _FORK_NODE_HEAD + f"""
      require({str(RECORD_DEDUP_JS)!r});
      const [parent, fork] = {json.dumps([parent.decode(), fork.decode()])};
      const run = (texts) => {{
        const seen = new Map();
        const allMeta = [];
        for (const text of texts) {{
          const {{ meta }} = window.parseTranscript(text, {{ seenUuids: seen }});
          allMeta.push(...meta.filter(m => m.type === 'assistant_usage'));
        }}
        window.recordDedup.dropMasked(allMeta, seen);
        return allMeta.map(m => {row}).sort();
      }};
      console.log(JSON.stringify([run([parent, fork]), run([fork, parent]), run([fork])]));
    """
    return _node_output(script)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_the_browser_parent_and_fork_agree_on_the_parents_model():
    """A lone fork cannot know the model its replayed prefix ran on, but loaded with its parent
    the parent's original wins each replayed uuid, in both load orders."""
    together = _surviving_usage(_switching_parent_rollout(), DIFFERENT_MODEL_FORK.read_bytes(),
                                "[m.uuid.slice(-6), m.model, m.isReplay === true]")[:2]
    assert together == [[["100500", "gpt-5.6-sol", False], ["110920", "gpt-5.6-terra", False],
                         ["215540", "gpt-5.6-terra", False]]] * 2


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
@FORK_SEARCH_VARIANTS
def test_the_browser_counts_each_search_of_a_parent_and_its_fork_once(fork, expected):
    parent = {"1:100500": None, "1:110920": None, "1:110920:exec-p1": 1}
    alone, together = (sorted([THREAD + key, n] for key, n in counts.items()) for counts in (expected, expected | parent))
    assert _surviving_usage(_searching_parent_rollout(), fork, "[m.uuid, m.web_search_requests]") == [together, together, alone]


def _tool_rollout(meta: dict, steps: list[tuple]) -> str:
    """A rollout of one session_meta, then one line a step: ctx model, text, call id body, out id body."""
    rows: list[tuple[str, dict]] = [("session_meta", meta | {
        "cwd": "/workspace/toy-project", "originator": "codex-tui", "cli_version": "1.0.0"})]
    for kind, *args in steps:
        if kind == "ctx":
            rows.append(("turn_context", {"model": args[0]}))
        elif kind == "text":
            rows.append(("event_msg", {"type": "agent_reasoning", "text": args[0]}))
        else:
            call = {} if args[0] is None else {"call_id": args[0]}
            rows.append(("response_item", (
                {"type": "custom_tool_call", "name": "exec", "input": args[1]} if kind == "call"
                else {"type": "custom_tool_call_output", "output": args[1]}) | call))
    return "".join(json.dumps({"timestamp": f"2026-06-14T11:00:{n:02d}.000Z", "type": kind, "payload": payload},
                              separators=(",", ":")) + "\n" for n, (kind, payload) in enumerate(rows, 1))


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_the_browser_dedups_a_forks_replayed_tool_calls():
    """With a parent and its fork loaded together, one copy of each replayed
    tool call survives: the parent's original, as tool_uses.is_canonical keeps.
    The fork's own calls and the empty-id calls are never deduped, and
    computeSessionStats counts each surviving call that is no copy once."""
    parent = _tool_rollout(
        {"session_id": "00000000-0000-4000-8000-000000000001", "id": "00000000-0000-4000-8000-000000000001"},
        [("ctx", "gpt-5.6-sol"), ("call", "c1", "alpha(1);"), ("out", "c1", "ok"),
         ("call", None, "gamma(3);"), ("out", None, "ok")])
    # The fork replays c1, then the boundary turn_context, then its own c2 and an empty-id call.
    fork_text = _tool_rollout(
        {"session_id": "00000000-0000-4000-8000-000000000002", "id": "00000000-0000-4000-8000-000000000005",
         "forked_from_id": "00000000-0000-4000-8000-000000000001",
         "parent_thread_id": "00000000-0000-4000-8000-000000000001"},
        [("text", "Replaying the parent's history."), ("call", "c1", "alpha(1)-REPLAY;"),
         ("out", "c1", "replayed-ok"), ("ctx", "gpt-5.6-terra"),
         ("text", "Picking up where the parent thread left off."), ("call", "c2", "beta(2);"), ("out", "c2", "own-ok"),
         ("call", None, "delta(4);"), ("out", None, "ok")])

    script = _FORK_NODE_HEAD + f"""
      require({str(RECORD_DEDUP_JS)!r});
      const [parent, fork] = {json.dumps([parent, fork_text])};
      const run = (texts) => {{
        const seen = new Map();
        const seenToolIds = new Map();
        const allEvents = [], allMeta = [];
        for (const text of texts) {{
          const {{ events, meta }} = window.parseTranscript(text, {{ seenUuids: seen, seenToolIds }});
          allEvents.push(...events);
          allMeta.push(...meta);
        }}
        window.recordDedup.dropMasked(allMeta, seen);
        window.recordDedup.dropMaskedTools(allEvents, seenToolIds);
        const stats = window.computeSessionStats(allEvents, allMeta);
        return {{
          calls: allEvents.filter(e => e.type === 'tool_call')
            .map(e => [e.tool_use_id, e.tool_input._raw, e.isReplay === true])
            .sort(),
          results: allEvents.filter(e => e.type === 'tool_result').map(e => [e.tool_use_id, e.detail]).sort(),
          statsToolCalls: stats.toolCalls,
        }};
      }};
      console.log(JSON.stringify([run([parent, fork]), run([fork, parent]), run([fork])]));
    """
    together = {
        "calls": sorted([
            ["c1", "alpha(1);", False],      # the parent's original wins
            ["c2", "beta(2);", False],       # the fork's own call survives
            ["", "delta(4);", False],        # NULL-identity: never deduped
            ["", "gamma(3);", False],
        ]),
        "results": sorted([["c1", "ok"], ["c2", "own-ok"], ["", "ok"], ["", "ok"]]),
        "statsToolCalls": 4,
    }
    lone_fork = {
        "calls": sorted([
            ["c1", "alpha(1)-REPLAY;", True],  # no parent: the fallback
            ["c2", "beta(2);", False],
            ["", "delta(4);", False],
        ]),
        "results": sorted([["c1", "replayed-ok"], ["c2", "own-ok"], ["", "ok"]]),
        "statsToolCalls": 2,
    }
    assert _node_output(script) == [together, together, lone_fork]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_the_header_counts_a_forks_own_requests_only():
    """Of the copied lines none counts, nor an advisor's call standing behind its request."""
    lines = [json.loads(line) for line in (ROOT / "fixtures" / "parser" / "claude_fork.jsonl").read_text(encoding="utf-8").splitlines()]
    lines[1]["message"]["usage"]["iterations"] = [{"input_tokens": 1, "output_tokens": 1}, {"type": "advisor_message", "model": "claude-fable-5-2", "input_tokens": 5, "output_tokens": 5}]
    script = _FORK_NODE_HEAD + f"""require({str(ROOT / 'src' / 'parser-usage.js')!r});
      const {{ events, meta }} = window.parseTranscript({json.dumps(chr(10).join(map(json.dumps, lines)))});
      const s = window.computeSessionStats(events, meta), own = meta.filter(m => m.type === 'assistant_usage' && m.line > 4);
      console.log(JSON.stringify([[s.userMsgs, s.turns, s.output, s.toolCalls], [1, own.length, own.reduce((n, m) => n + m.usage.output_tokens, 0), events.filter(e => e.type === 'tool_call' && e.line > 4).length], own.length]));
    """
    shown, expected, own = _node_output(script)
    assert shown == expected and own == 1
