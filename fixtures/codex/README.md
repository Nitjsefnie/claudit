# Codex rollout fixtures

**Every file here is generated, not captured.** None of it is an excerpt
of anyone's session: the prompts, replies, reasoning summaries, commands,
paths, diffs and ids are all invented, and the timestamps are a round
sequence starting at `2026-06-14T12:00:00Z`. They describe one toy
project at `/workspace/toy-project` — a `greeter` module and its tests —
carried across the fixture set so they read as one corpus.

What is *not* invented is the grammar. Record `type` values
(`session_meta`, `turn_context`, `event_msg`, `response_item`,
`world_state`, `compacted`, `inter_agent_communication_metadata`,
`token_usage_record`), the
`payload.type` discriminators — including the `item.type` second
discriminator the `item_completed` envelope adds — the field names, and
the arithmetic relating `total_token_usage` to `last_token_usage` are
reproduced as `~/.codex/sessions/**/rollout-*.jsonl` emits them. A fixture that stops
reproducing the format is worse than no fixture, so the numbers below are
chosen to keep the parser's four costly properties (see the module
docstring of `backend/parse_codex.py`) detectable rather than to look
plausible.

| fixture | lines | what it carries |
|---|---|---|
| `rollout_fork_prefix.jsonl` | 47 | a fork — `session_meta` whose `session_id` and `forked_from_id` are the PARENT thread's and whose `id` is this file's own — opening on 40,000,000 inherited cumulative tokens; 20 `token_count` events of which 2 repeat the previous snapshot; ~98% cache-read rate; declares no model at all — the issue-653 refusal fixture: nothing derives the model in force, so parse_file refuses the file instead of storing `unknown` rows |
| `rollout_fork_model_switch.jsonl` | 13 | a fork like `rollout_fork_prefix.jsonl` that replays its parent's history (two `token_count` events reproducing the parent's cumulative totals, with NO model declaration in front) and THEN declares two models — `gpt-5.6-sol` at its first `turn_context`, `gpt-5.6-terra` at a second — so the replayed prefix takes the file's first declared model — the parent's model in force at the fork point — and its records carry the parent's uuids, which the winner rule orders (SV-CANONICAL-FLAG: attribution ranks first, file_key breaks the tie the other way). The parent they replay is built by `tests/test_canonical_model_attribution.py` |
| `rollout_model_switch.jsonl` | 48 | a mid-session model switch, `gpt-5.6-sol` through line 28 and `gpt-5.6-terra` from line 29, with `token_count` records on both sides; five turns including one `turn_aborted`; no `session_meta`, so it stands in for a window cut from the middle of a file |
| `rollout_settings_switch.jsonl` | 3 | a model switch carried ONLY by `thread_settings_applied` — a `turn_context` names `gpt-5.6-sol`, the settings record names `gpt-5.6-terra`, and the one `token_count` after it lands before any `turn_context` re-declares — so a parser that ignores the settings record bills the request under the old model and rate |
| `rollout_sole_model_prefix.jsonl` | 25 | five `token_count` records BEFORE the file's only model declaration (line 20) — the backfill case a fork's replayed history creates |
| `rollout_patch_linked.jsonl` | 30 | seven tool calls (five `exec_command`, two `apply_patch`), each with its output, and both `patch_apply_end` events that belong to the `apply_patch` calls |
| `rollout_shell_churn.jsonl` | 8 | three exec programs whose shell payloads are the churn: a `cat > ... <<'EOF'` heredoc in a `cmd` string, a `tools.monitor({command:["bash","-lc",...]})` argv array, and a plain pytest run that must count zero. No `patch_apply_end` anywhere, so it isolates text-derived churn from the journalled kind |
| `rollout_patch_subagent.jsonl` | 12 | a `patch_apply_end` with **no** `apply_patch` tool call anywhere in the file — a subagent's edit, which the parent rollout journals without the call that made it |
| `rollout_item_completed.jsonl` | 15 | the post-2026-08-18 spelling: two `item_completed` `FileChange` items — one linked to an `apply_patch` call by turn, one `status: "failed"` and one unlinked — carrying all three change types (`update` with a `unified_diff`, `add` and `delete` with `content`), plus two `AgentMessage` items in place of `agent_message`. No `patch_apply_end` and no `event_msg/agent_message`, because no real file mixes the spellings |
| `rollout_patch_call_id.jsonl` | 8 | one `exec_command` `function_call` running `apply_patch`, then a `FileChange` item whose `id` is that call's `call_id`, then the call's output: the patch event's churn belongs on the call's row and books no row of its own |
| `rollout_patch_fork_parent.jsonl` | 8 | a parent whose `exec` call runs `apply_patch`, with a `patch_apply_end` whose `call_id` (`exec-p`) is not the call's own: the same-turn rule puts its churn and patch id on the call's row |
| `rollout_patch_fork.jsonl` | 7 | a fork of that parent replaying its `patch_apply_end` before the fork's first model declaration: an id-less replayed row carrying the parent's patch id, which ranks it below the parent's call (`tests/test_tool_canonical.py`) |
| `rollout_web_search.jsonl` | 5 | one `response_item` `web_search_call` with an `id`, `status`, and `action: {type: "search", query: ...}`, followed by two cumulative `token_count` replies; the count is 1 on the first reply and NULL on the second, proving it resets |
| `rollout_web_search_end.jsonl` | 14 | standalone `web.run` searches, which write only a `web_search_end` event: two with code-mode `exec-` ids (one `exec` program calling `tools.web__run`) and one whose id is a booked `web` / `run` function call's; the same replies carry a hosted-shaped `ws_synth_1` end and an end whose id is an `exec_command` call's, which add nothing. Counts per reply: 2, 1, NULL |
| `rollout_web_search_fold.jsonl` | 8 | a `web_search_call` before one `token_count` request, then a second search, also without an `id`, before a `token_count` that repeats the same cumulative snapshot: the second search joins the request at line 5, which books under `t-1:101000` with 2 searches, and the repeated snapshot books no record of its own |
| `rollout_web_search_fork.jsonl` | 13 | a fork of the parent built by `tests/test_canonical_model_attribution.py`: laid out as `rollout_web_search_recorded_fork.jsonl` repeats it, with the `timestamp` it was created at and the `started_at` of both turns: its replayed prefix holds the parent's two requests and a search after them (`exec-p1`), then its own turn: after the first `turn_context` two searches of its own (`exec-f1`, `exec-f2`), each before a `token_count` that repeats the replayed total, and one request. The replayed request at line 5 keeps `exec-p1`; each own search books a zero-token record at its line, under `<the fork's id>:110920:exec-f1` and `<the fork's id>:110920:exec-f2` |
| `rollout_web_search_recorded_fork.jsonl` | 25 | a fork of `rollout_web_search_fork.jsonl`, laid out as recorded files are: the `session_meta` of each thread at the head, youngest first, with the `timestamp` it was created at; then the first parent's turn, cut by a `turn_aborted`, and the middle fork's, each with its `started_at` and its own model declarations (one a `thread_settings_applied`), all under rewritten line timestamps; then the fork's own turn from line 21. The middle fork is created 0.25 s into the second its turn starts in. Everything before line 21 is replayed: `exec-p1` is pending at the middle fork's `task_started`, so it joins the request at line 10, and `exec-f1` and `exec-f2`, each before a repeated snapshot, book records of their own (lines 16, 18), so they are counted whether or not the middle fork is stored. A tool call sits on each side of the boundary (lines 6, 23) |
| `rollout_compaction_usage.jsonl` | 8 | one request with its `token_usage_record` and `token_count`, then a second `token_usage_record` that sits right before a `compacted` record and is the compaction's own request, which no `token_count` reports. Two records: the second books 310,000 input and 4,000 output under `t-1:resp-2` |
| `rollout_cut_request.jsonl` | 25 | four requests without a `token_count` of their own in the turn: `r2`, in whose tool call Codex was killed, so the next total leaves it out; `r4`, whose turn was aborted, so the next total includes it; `r6`, whose `token_count` comes after the next `task_started`; and `r7` at the end of the file. Each of the seven requests books once. `r2` keeps the model and the standard tier of its line, which the next turn changes, and takes the one `search` action behind it; the `open_page` and `find_in_page` actions count nothing |
| `rollout_compaction_gap.jsonl` | 14 | a `token_usage_record` booked by the `compacted` right after it, with a `web_search_call` and a 5-character `agent_message` before it, then a `token_usage_record` with a `world_state` between it and the next `compacted`, which books nothing. The closing `token_count` carries the pending search and differences from the counter's own baseline: records `t-2:1100`, `t-2:resp-2`, `t-2:4160` with searches NULL, NULL, 1 and reply text 0, 0, 5 characters: the compaction takes none of the turn's text |
| `rollout_compaction_latency.jsonl` | 8 | a turn that opens with a compaction (`token_usage_record` then `compacted`) before its first reply: the compaction record carries no reply latency, and the turn's reply keeps its own, from `task_started` to the `agent_message` (31.9 s) |
| `rollout_prompts.jsonl` | 35 | five turns, each with one `token_count`, whose prompts are: a `user_message` beside its `response_item` mirror; a second `user_message` in the same turn (a steer); an image alone (`"message":""`); an `item_completed` `UserMessage` behind a `response_item` of injected context; and an `agent_message` response item, a task another agent sent, behind two more of injected context, one `AGENTS.md` and one tagged. Three more `token_count` records sit outside any turn: before the first, between a `task_complete` and the next `task_started`, and after the `turn_aborted` that ends the last |
| `rollout_reverted_limit.jsonl` | 13 | the rollout a revert starts: its `session_meta` names the history it keeps (`history_base`), which the file does not repeat. The usage limit refuses the first request, so its `token_count` (line 7) repeats the total and the last usage from before the revert, 110,920 and 10,420, with no `token_usage_record` before it, which its `cli_version` would write for an answer, and no output of the model, only the prompt and a message another agent sent (lines 5, 6); it books no record and no turn. Its `rate_limits` name no `rate_limit_reached_type`, as in a recorded refusal. The next request (line 12) is answered and books `<the thread's id>:121620` |

## Invariants an edit must preserve

`tests/test_parse_codex.py` reads its expected numbers off these files, so
it will tell you when one moves. It cannot tell you when a fixture stops
being able to catch a wrong parser, which is what these rules are for.

1. **`total_token_usage` is cumulative and monotonic**, and equals
   `input_tokens + output_tokens`. `cached_input_tokens` and
   `cache_write_input_tokens` are SUBSETS of `input_tokens`;
   `reasoning_output_tokens` is a subset of `output_tokens`.
2. **The fork's inherited head has to dwarf its real work.** Its first
   snapshot carries 40,000,000 tokens of a parent's usage against a
   100,500-token first request, and its final cumulative counter is 17x
   the work the file actually did. Shrink that gap and a parser that
   bills the snapshot instead of the delta starts passing.
3. **The two duplicate `token_count` events** (lines 35 and 44) must
   repeat the preceding cumulative snapshot exactly. Line 35 is the shape
   a compaction emits — same totals, `last_token_usage` zeroed.
4. **The cache-read rate has to stay high** (~98%). At a low rate,
   adding the cache instead of subtracting it is a small enough error to
   slip past the assertions.
5. **Model declarations must sit between the requests they govern**, and
   `token_count` payloads must never name a model of their own.
   `thread_settings_applied` is a model declaration: a switch may be
   carried by it alone, with no `turn_context` re-declaring before the
   next request (`rollout_settings_switch.jsonl` exists to catch a parser
   that reads only `turn_context`).
6. **The two spellings must stay unmixed.** Five fixtures carry
   `item_completed`: `rollout_item_completed.jsonl`,
   `rollout_patch_call_id.jsonl` (a `FileChange`),
   `rollout_generation_old_ordering.jsonl` (a `Reasoning` and an
   `AgentMessage`), `rollout_prompts.jsonl` (a `UserMessage`) and
   `rollout_reverted_limit.jsonl` (an `AgentMessage`). None of them
   carries `patch_apply_end`, and only `rollout_prompts.jsonl` carries
   `event_msg/agent_message`. It also holds both prompt spellings
   (`user_message` and `UserMessage`), never both in one turn, and
   `rollout_generation_old_ordering.jsonl` holds both reasoning spellings
   (`agent_reasoning` and `Reasoning`). Giving a file both spellings of a patch
   or of a reply would assert a file shape Codex has never emitted, and would
   hide a parser that double-counts a patch it sees twice.
7. **Requests within a thread must land on distinct cumulative totals**,
   because `<thread id>:<total_tokens>` is the record uuid that dedups a
   replayed request across files, the thread being the one that made the
   request. Two threads of a session may meet at one total.
8. **A fork's own history begins where its data says it does.**
   `rollout_web_search_recorded_fork.jsonl` needs the `timestamp` of each
   `session_meta` payload and the `started_at` of each `task_started`: they put
   the boundary at line 21, long after the first model declaration.
   `rollout_web_search_fork.jsonl` has the same ones as its middle fork, whose own
   file it is, so a request has one uuid in both. The other forks but
   `rollout_sole_model_prefix.jsonl` hold no `started_at`, so their boundary is
   their first model declaration and their requests keep their parent's id. The
   replayed prefix of `rollout_fork_model_switch.jsonl` must keep no declaration
   in front of it, and its cumulative totals must stay exactly the two the parent
   built by
   `tests/test_canonical_model_attribution.py` reproduces: a declaration moved
   ahead of the replay would retire the fixture from testing the records that
   take the file's first declared model.
9. **A search is a `web_search_call` item or a standalone `web_search_end`.**
   A hosted search writes the item and no end event; a standalone `web.run`
   search writes only the end, with an `exec-` id (code mode) or a booked
   `web.run` call's id. Any other end counts nothing.

## What they deliberately do NOT cover

- **`cache_write_input_tokens`.** Zero on all 30,249 `token_count`
  payloads measured on the reference corpus, so a fixture carrying one
  would misrepresent the format. `tests/test_parse_codex.py` constructs
  the case in memory instead.
- **The long-context meter.** The largest request here is 230,000 input
  tokens against a 272,000 threshold; the largest measured real request
  was 243,093, so nothing crosses it. The multiplier is asserted on the
  rate function.
- **A rate-limit hit the parser books.** It books one from
  `rate_limit_reached_type` or `spend_control_reached`, and both are null
  wherever a fixture has them, as they were on every payload measured. The
  request the usage limit refuses in `rollout_reverted_limit.jsonl` is no
  exception: only its turn's `task_complete` names the error.
- **An item type that carries no measurement.**
  `CommandExecution`, `SubAgentActivity`,
  `ContextCompaction`, `Extension`, `ImageView` and `CollabAgentToolCall`
  are all real `item_completed` items, and the parser reads none of them —
  `CommandExecution` in particular restates a `custom_tool_call` that is
  already booked, so a fixture carrying one would only be able to catch a
  double count that the tool-call assertions already catch.

`item_completed/Reasoning` is covered by
`rollout_generation_old_ordering.jsonl`. The parser uses it to advance
request timing without adding a billing record or tool row.

## Placeholders

`encrypted_content` is a real field on `response_item/reasoning` and on
the items a `compacted` record replays, so it is present — but its value
is the literal filler `gAAAAAB` followed by a run of `A`s. It is not
ciphertext, nothing decrypts it, and the parser never reads the field.

Ids follow the format's shapes without being drawn from it: threads and
turns are UUID-shaped runs of zeros (`00000000-0000-4000-8000-…`), and
tool calls, messages and reasoning items carry a `_synth_` infix, and
an item's `exec-`-prefixed id is a zero-run UUID of the same shape.
