---
name: claudit-doctrine-parser
description: Use before changing how a transcript is parsed or what a tool row stores: the backend parse modules and their browser mirror, tool-error and dispatch columns, the parser and pricing version constants, or the parser fixtures.
---

# claudit Doctrine — parser

## Parser-spec ownership (SV-PARSER-SPEC)

This rule is the parse spec. `backend/parse.py` and the in-browser
`src/parser.js` implement it; `fixtures/parser/` (driven by
`tests/test_parse.py`) pins it. Keep both in lockstep on:

- Per-file requestId `_merge_usage_max` at ingest (Phase 1, persisted
  into `records`).
- Calls of other models: a call in `usage.iterations[]` whose `model` differs
  from the request's, an advisor's or that of a model that declined before
  another answered, is a record of its own under that model
  (`backend/usage_calls.py`, `src/parser-usage.js`), apart from the request's
  usage and context. A decline before any output books no record, since it is not
  billed, unless the `fallback` block that names the model gives a category in
  `BILLED_DECLINES`. Its uuid is `<uuid of the first line that carries it>:<n>`,
  its line the first from that one that holds no record. It has no reply, is in
  no context turn and is no step in the derived `cache_write_tokens`.
- Cross-file UUID dedup, resolved at ingest into `records.is_canonical`
  (SV-CANONICAL-FLAG): the winner is what
  `DISTINCT ON (uuid) ORDER BY uuid, <replay-last>, <unattributed-last>,
  file_key` picks. No persisted Phase 2 rollup.
- `<task-notification>` ref detection for sub-agent jsonls.
- Text Claude Code writes as a user record is no prompt and splits no turn: a
  record with `isMeta` that no typed command precedes, one with
  `isCompactSummary`, a text that opens with an XML tag, and the
  `[Workflow harness — user request]` an agent gets before its task.
- Sidecar `data/subagents/agent-*.jsonl` resolution.
- Context turns: backend and browser `computeTurnStats` use line order, take a
  turn's last usage and drop a turn whose context is zero or above
  `MAX_PLAUSIBLE_CTX`. Claude (`_build_ctx_turns`) splits at user text and keeps
  pre-prompt turns. A Codex or Kimi usage belongs to the turn open at its line,
  and to none when no turn is open; the browser reads that from `ctxTurn`. A
  Codex prompt is one `task_started`: the browser emits one `user_message`
  there, whose text is what was typed in the turn, else the first message sent
  to it that is not injected context, else a placeholder, never blank.
- Claude forks: a session started by `/branch` or `--fork-session` opens with a
  copy of the one it continues, uuids and times included. A copied line has
  `forkedFrom` or, an answer since about version 2.1.335, the `requestSessionId`
  of the session that made it; no session's own line has either
  (`parse.is_copied`). Every line up to the last one so marked is a copy.
- Copies in a fork, Claude's or Codex's: the rows of its copied lines are marked
  `is_replay`, and its prompts, context turns and rate-limit hits are its own
  only. One whose original is not stored is counted nowhere, while its requests
  then count for the fork.
- Codex forks: a forked rollout opens with a `session_meta` per thread, its own
  first, then its parent's and so on, each with the `timestamp` the thread was
  created at, and repeats its ancestors' history, model declarations included.
  A repeated line's own `timestamp` is rewritten, but a `task_started` keeps its
  `started_at`. So the fork's own history begins at the first `task_started`
  whose `started_at` is not before the fork's creation, in whole seconds; every
  row before it is marked `is_replay`, and all of them are when none comes
  (`backend/codex_fork.py`). A fork in which nothing carries `started_at` begins
  its own history at its first model declaration behind the lines it repeats of a
  stored thread (below), and at the first in the file where none is at hand, as
  in the browser. In any rollout, records before the first declaration take its
  model.
- Codex request identity: a request's uuid is `<owner>:<cumulative
  total_tokens>`, a compaction's `<owner>:<response_id>`. The owner is the
  thread that made the request, so the uuid is one in every file that repeats
  it; a session id would not do, since a session's threads share it while a fork
  the user starts gets another. In a file that is not a fork the owner is the
  first `session_meta`'s `id`. A fork opens with its oldest thread known (the
  last `session_meta`'s `forked_from_id`, or its `id` when it names none), and
  each `task_started` hands over to every thread created by its `started_at`. A
  thread whose turns carry no `started_at` takes nothing over, since a fork of
  it could not tell where its requests begin: in its own file and in every fork
  of it they keep the owner before it, so one is taken for that owner's request
  at the same total. A `session_meta` without an `id` falls back to the session
  id, and a file without a `session_id` to `<file_key>:<line>`, which no other
  file shares.
- Codex baseline: a `token_count` books its total less the one before it, and
  nothing if no counter but `total_tokens` advanced: when a request exceeds the
  context window, Codex sets that one alone, to the window's size. In rollouts
  of a source build the counter can start again from zero with a turn. A total
  that differs from the one before it and counts input is then that request's
  alone and books whole: if it equals its own `last_token_usage`, a counter left
  out being zero, or if that usage counts nothing, as after a response that
  ended incomplete, and the total is the lower one in any counter or equals the
  usage of the last `token_usage_record` no request is booked for. Any other
  total below the one before it is taken for no request. A rollout's first
  `token_count` books the request its `last_token_usage` holds, since the total
  may go on from another rollout: nothing if that holds `total_tokens` alone, an
  estimate of the context after a compaction. If that usage counts nothing, as
  after a first response that ended incomplete, it books the usage of the last
  `token_usage_record` before it no request is booked for, or nothing without
  one. In the rollout a revert or a fork starts, whose first `session_meta`
  names a `history_base` it does not repeat, `last_token_usage` can be that of
  the other rollout's last request: Codex repeats it when a request is refused,
  as by the usage limit, or interrupted. There the first `token_count` books
  that record's usage whenever there is one (`codex_fork.first_usage`). Without
  one it books its total less the last total of the other rollout's history,
  which the ingest reads (below): nothing if the two are equal or its own counts
  no input, as in that case, and its whole total, since the counter started
  again, if that equals `last_token_usage` or is the lower one in any counter.
  Where that history is not at hand, as in the browser, it books nothing if the
  `cli_version` is 0.153 or later, which writes a record for each answered
  request. An older version or a source build (`0.0.0`) books `last_token_usage`
  if the turn holds a `response_item` of the model's, or if that usage counts
  output and the turn completes without an error on the next line, as after an
  answer of nothing but an item type that version did not know. Known limits:
  without that history, an interrupted request, or an incomplete response
  without an id, that left output in the turn books the other rollout's last
  request again, and an answer cut before its `token_count` is not booked where
  its version writes no `token_usage_record`; without it, or in a rollout that names none, a first response that
  ends incomplete without an id is not booked, since only the total holds its
  tokens; of one without an id at which the counter started again, at a total
  not below the one before it in any counter, only what exceeds that one books;
  a request after the counter started again, at a total its thread had already
  reached before, has that request's uuid and counts as it.
- Codex usage records: each answered request writes a `token_usage_record` and
  then the `token_count` that books it, or for a compaction a `compacted` on the
  next line, which books the record. A record with neither when the next one, the
  turn's end, a `task_started` or the end of the file comes books by itself, under
  `<owner>:<response_id>`, at its own line, time, model and tier, with the
  searches pending then. Like a compaction's, it is no reply and takes none of
  the turn's text. One that counts nothing books nothing. Later totals leave it
  out if Codex was killed, and include it if only the turn ended: where the next
  total's advance less the usage of such records is the request's own, or is
  nothing and no newer record waits, it books only what is left.
- Codex service tier: a request takes the `service_tier` of the last
  `thread_settings_applied` before it, stored as its `provider`
  (SV-PROVIDER-RATES); `default` or none stores NULL.
- Web-search requests: Claude reads
  `usage.server_tool_use.web_search_requests` per merged reply and adds the
  `toolUseResult.searchCount` of each `WebSearch` call to the request that made
  it, since the request that ran the search is in no transcript; Codex counts
  each `response_item/web_search_call` once, plus each standalone `web.run`
  `web_search_end` (an `exec-` call id, or a booked `web.run` call's); any
  other `web_search_end` counts nothing, and neither does either of them whose
  `action.type` is there and is not `search` (`open_page`, `find_in_page`), which
  costs no search fee. Codex searches join the request the next
  `token_count` books. Each search pending at one that does not advance the
  counter books a record of its own, at the search's line, in every rollout:
  zero tokens, no reply and no context, its uuid that request's plus the
  search's id, so a replayed copy loses to the original search by search. It
  counts as a request and leaves the derived `cache_write_tokens` of the request
  before it 0. A search without an id joins the record booked before it in the
  file instead, repriced, or books that request's uuid when there is none; a
  fork's own takes its thread's id, empty when it has none, plus the search's
  line as its id. A search in a fork's replayed prefix belongs to the thread
  that made it, whose file counts it: where the history passes to the next
  thread, may pass to it (a `task_started` without `started_at`), or the fork's
  own begins, the searches still pending join the last replayed request, which
  loses to its original, and are left out when no request was replayed yet. Known
  limits: a middle fork's search that a fork of it joins to a replayed request
  (one without an id, or one still pending where the next thread begins or may
  begin) is counted only if the middle fork is stored or that request's original
  is not; and where nothing in a fork carries `started_at`, the fork counts again
  an earlier thread's search that the nearest thread at hand (below) does not
  hold, if a model declaration which that one does not hold either comes before
  the search, and the search is still pending where the fork's own turns begin, or
  has no id and books a record of its own.
  Both Kimi wires store NULL because they carry no count.
- Timestamps: one conversion a side (`parse_common._to_dt`, `laneToIso`) reads
  every format's. A string is ISO 8601, UTC when it has no offset; a number is
  epoch seconds, and kimi-code's `time` and `created_at` are numbers of epoch
  milliseconds only. Anything else, a number no date holds and a time whose UTC
  year is 1 or 9999 (rollup intervals and time zones would push it out of
  range) is no time: the line is kept without one, and the browser's `ts` is
  `''`. The backend stores the instant in UTC, since PostgreSQL refuses an
  offset of 16 hours or more.
- Kimi models: a usage record naming a `local/` model, in any case, keeps that
  id, which costs $0; any other id, or none (a `model` that is not a string
  names none), becomes `kimi-k3`, `kimi-k2-7-code` or `kimi-k2-6`
  (`parse_kimi._model_for`, `laneModelFor`).
- Rate resolution (normalisation, key matching, window selection) over
  `src/pricing.json` (SV-RATE-DATA).

Request timing (`reply_latency_s`, `generation_s`, `output_tokens_per_s`)
is computed only by the backend parser; the browser parser does not mirror
it. A prompt's reply latency is stored on the first reply after it (in a lane,
the first usage line), and nowhere when that line has no usable time. The
Reply Latency panel reads `reply_latency_s` through its endpoint;
`generation_s` and `output_tokens_per_s` are stored only, with no reader.
`CLAUDIT_COLLECT_GENERATION_SPEED` uses the registry startup grammar and
explicit per-file policy: all four formats map `generation_s` and
`output_tokens_per_s` from their own wires under this switch. OFF skips
the generation clock and stores both fields as NULL. The backend parser
computes these fields only; browser parsers do not mirror request timing.
No speed rollup exists, and nothing displays these fields. Reply latency
remains collected independently.

**Lane parsers are a second lockstep pair.** `parse_file()` sniffs the
format and dispatches Codex rollouts and both Kimi wire formats to
`backend/parse_codex.py` / `backend/parse_kimi.py` (shared machinery in
`backend/parse_common.py`, adapted to claudit's columns by
`backend/parse_lanes.py`). Their browser mirror is `src/parser-lanes.js`:
a backend change to how a lane parses — record identity,
cumulative-token differencing, the long-context decision, model
attribution, tool-result settling — requires the same change there, or
the Inspector disagrees with the database. `tests/test_parser_js_lanes.py`
fails on drift; the lane browser test fails when
`window.LONG_CONTEXT_THRESHOLD` / `LONG_CONTEXT_INPUT_MULT` /
`LONG_CONTEXT_OUTPUT_MULT` stop matching `pricing.LONG_CONTEXT_*`, or
when the loader's `window.longContextModels` / `window.longContextMeters`
stop matching the grouped `long_context_meters` field after folding
(membership is its key set), and `tests/test_parser_js_meter_factors.py`
fails when a band's browser factors (`window.longContextFactorsFor(model,
billedInput)`: fresh, 5m write, 1h write, read, output) or the cost each
browser pricing site computes from them stop matching the backend's
(`pricing.long_context_factors(model, window)`), or when an hourly row
stops pricing at its stored factors.

Server optional collection is distinct from retained parsing semantics.
`parse_file(..., collection=ALL_COLLECTIONS_ON)` takes an explicit policy;
parsers read no environment. OFF skips independent optional producers and
masks only registry-owned fields to None, after retained decisions settle.
Browser parsers continue interpreting raw transcripts unchanged. Billing,
request/tool identities, model attribution, failure/churn interpretation,
latency, `prompt_ts` and `ctx_turns` retain semantic lockstep. An OFF policy
never permits drift in those meanings. Exact switches and storage ownership
live in `backend/flag_registry.py` and PRIVACY's collection switch inventory.

Resolve a discrepancy against this spec and the fixtures: fix the side
that departs. If the spec itself is wrong, change it here, in both
implementations, and add a pinning fixture, all in one commit.

The replayed-model adoption is INGEST-level, not parser semantics, and
is deliberately not a parser change on either side: a parse sees one
file, and the parent's model in force lives in a different one. In a
browser parse of a lone fork file each replayed record keeps the model it was
parsed with — that is the record the Inspector shows for a session whose
parent never loads with it. What the browser does mirror is the cross-file
record dedup: `parseLaneCodex` feeds the lane's derived record identities
through `recordDedup.decide` + `retract` when a shared `seenUuids` map is
passed, so with a parent and its fork both loaded the parent's originals
survive and the fork's replayed records leave — the same winner the DB's
canonical rows hold. The tool_use_id pass is mirrored the same way:
`parseLaneCodex` decides each `tool_call` into a shared `seenToolIds` map
through `recordDedup.decideTool` and drops the copies the standing winner
outranks with `recordDedup.dropMaskedTools`, tool_call and tool_result
events together — the same winner the DB's `tool_uses.is_canonical` rows
hold.

The history a `history_base` points at, and the threads whose lines a fork
repeats, are INGEST-level in the same way: they lie in other rollouts, so a
browser parse goes without them. `fetch_and_parse` hands the backend parser a
reader of what is stored for a thread of the same project
(`key_layout.lane_thread_keys`), and the parser calls it only for a first
`token_count` without a `token_usage_record` in a rollout that names a
`history_base`, and for a fork in which nothing carries `started_at`, so no other
file costs a fetch. Such a fork holds the rollout of the thread before it, copied
line by line behind its own `session_meta`. It is compared with that of the
nearest earlier thread that is stored, up to the first line that differs in more
than its `timestamp` or a payload field that is null, which a copy can gain.
The history of a `history_base` is the first `end_byte_offset` bytes of the
rollout of its `thread_id`, whose last line has the `ordinal` before
`end_ordinal_exclusive`. One without a total goes on from its own
`history_base`, or from zero when it names none. It is not at hand when that
rollout is the file itself, is not stored as a session of the project or a
subagent of the file's session, cannot be decompressed, or does not hold that
line there. Any other failed fetch fails the file, so the next run retries it.
When a rollout is stored only after one that goes on from it or repeats it was
parsed, it is not read until that one is parsed again.

## Bash line churn is an estimate from command text (SV-BASH-CHURN)

Count payload lines for heredocs, patches, Python edits and literal
printf/echo/sed output. An Edit whose result record carries a non-empty
`toolUseResult.structuredPatch` counts the `+` and `-` lines of its
hunks, exact for `replace_all` too; the decoder builds that member and
`searchCount` and nothing else of the result. Python replacements and any other Edit count
one occurrence, diffed: `bash_churn.replace_churn` line-diffs old against
new, so context repeated on both sides is not churn, and a payload
ending mid-line changes that whole line (git's count). No match
multiplication; a successful exit does not prove a line changed. A
recognized Bash file write of unknown addition size counts one added
line per call, only if no additions were already counted. Known-empty
operations and whole-line deletions add zero; removing text inside a
line is +1/-1. Never infer old contents for copies/overwrites, invent
paths for unresolved targets, execute recorded commands, or infer writes
from opaque script names or arbitrary object methods. Read-only calls,
null sinks and rejected/unlaunched/failed writes get no fallback churn.
Keep the existing heredoc-write-before-later-error rule.

A heredoc inside `for x in W1 W2 …; do … done`, or the same loop with a `{ … }`
body, whose words are all literal, wherever the loop itself stands (in a group,
a condition, a `case` arm, or as the body of a function or a `coproc`), has its
churn multiplied by the product of its enclosing literal loops
(`native/src/sh_heredoc.c`). A loop whose last command is a `break` or an `exit`
behind no condition runs once, unless it holds a `continue`. An `exit` then ends
the loops around that one too, and `break N`, N one digit, the N innermost, up
to one that holds a `continue`, to a `while`, `until` or `select`, whose body
may not run, or to a loop or group that stands behind a condition (`&&`, `||`,
an `if`, a `case`) or in a shell of its own (a `( … )`, a `$( … )`, a pipeline,
a background job). Any other `break` or `exit` changes no count. An unknowable
count — a runtime word (`$x`, `$(…)`, an unquoted glob, `"$@"`), a bare
`for NAME`, `while`/`until`/`select`, or a command the tokenizer rejects —
counts one. A heredoc in the `$( … )` of a default that the scan finds Bash does
not run (SV-CONTEXT-INTAKE) counts nothing. Only heredoc bodies repeat;
`echo`/`printf` and `python -c` in a loop count once. Write targets unroll the
same literal loop, with a `do` body only, scanning its body once per word with
the loop variable bound to it, so `for f in x y; do touch $f; done` writes `x`
and `y` (`sh_walk.c`). It unrolls only within 16 iterations, a one-word loop
counting as 2, multiplied across every enclosing unrolled loop, subshell and
substitution included, and within the walk budget (SV-CONTEXT-INTAKE); any other
loop, a brace or tilde word, or a body with `break`, `continue`, `exit` or
`return` leaves the variable unknown, and a path built from it yields nothing.

## Context intake is stored per call and summed per file (SV-CONTEXT-INTAKE)

With default-ON context-intake collection, five `tool_uses` columns record
what a call put into the context window and whether it was already there:

- `result_chars` — tool_result size, images included (base64 is the
  largest payload a result carries); recorded for errored calls too.
- `read_targets` / `write_targets` — TEXT[], since one call can name
  several files (`cat a b`, `diff a b`).
- `read_kind` — `whole` | `slice`. Load-bearing: `grep -n x big.py` and
  `cat big.py` name one file but only the second loads it; scoring them
  alike ranks grep-then-narrow as more wasteful than a blind `cat`.
- `is_reread` — set by `rereads.resolve_rereads`; NULL unless a settled
  whole-file read.

Five `files` columns record where a Claude transcript started and the
instruction files its `instructions` attachments loaded
(`backend/instruction_files.py`). Only a file's path and length are stored,
never its content:

- `start_cwd` — the `cwd` of the first line that carries one.
- `instruction_lines`, `instruction_until`, `instruction_paths`,
  `instruction_chars` — parallel arrays, one entry per attachment and listed
  file: the attachment's line, the line of the attachment that ended the
  entry (NULL while the file is still loaded at end of file), the path and
  the content's length in characters. A later attachment ends the entry if
  it lists the same path, or if it omits the path without being marked
  `changed: true` (such an attachment lists only what changed).

The arrays are NULL in a transcript without such an attachment, and lane
formats store NULL in all five columns.

`CLAUDIT_COLLECT_CONTEXT_INTAKE` OFF skips target scans, result sizing,
reread resolution and the scans for the start directory and the instruction
files, stores all ten columns as NULL and empties `context_impact_rollup`.
Line churn and the full failed-result text needed for heredoc survival are
retained.

Targets come from tool arguments for `Read`/`Edit`/`Write` (`file_path`) and
`NotebookEdit` (`notebook_path`), from Command text for `Bash`
(`native/src/sh_scan.c`), and from the shell commands and patches a Codex exec
program's calls are given as literal text (`native/src/sh_codex.c`). Bash write
targets cover `>`/`>>`/`tee`, `sed -i` (a write, never a slice read; its script
operand is never a file), and the paths an inline Python script opens for
writing. Such a script is the word after `python3 -c`, or the heredoc that is
the last stdin redirect of `python3 -`, with `-c` or `-` as the first argument,
redirects aside, wherever the scan reaches the command: behind a wrapper
(`uv run python -`) and in a `$( … )`, quoted (`v="$(python3 - <<'PY' …)"`) or
not. Its paths resolve and expand there, with the cwd and names in force, once
per pass of an unrolled loop; a script that calls `os.chdir`, or any function
of that name, books only the paths written in it as absolute, so
`open('$D/m','w')` in one books nothing even after `D=/tmp/d`. A script in
which Bash expands nothing (a `-c` word in single quotes or with every `$`
escaped, a heredoc whose tag is quoted: `<<\PY`, or in part, `<<P'Y'`) keeps its
`$`, so `$f` there is part of the file's name. Any other books a path only if
its text spells each `$NAME` of the path live: a heredoc books neither `'\$f'` nor
`'\x24f'`, and a `-c` word with both live and escaped or single-quoted `$` no
path that holds a `$`. The text of another command's argument
(`ssh host python3 -c …`, `ssh host "python3 - <<'PY' …"`) and another
command's stdin book nothing. The scan pairs heredocs with commands in text
order, those in quoted substitutions included; when it does not find as many
places for a heredoc as the command has, no heredoc script books. Reads, their
kind and writes alike come from the commands inside `if`, `while`, `until`,
`for` and `case` bodies and `{ … }` groups, behind `!`, `time`, `sudo`, `env`,
`nohup`, `nice`, `timeout` and `uv run`, each with options its table in
`sh_walk.c` lists (behind any other option the command is unknown), and in the
literal string of a shell (`sh`, `bash`, `zsh`, `dash`, `ksh`, `ash`) run with
`-c`, `-lc`, `-ic` or `-lic`; the commands inside each `$( … )` add their
writes only, since the substitution captures their output (`sh_scan.c`). One in
double quotes runs as an unquoted one does, in any argument
(`ssh host "$( … )"`), and its quotes are its own; one in single quotes, behind
`\$` or in a `${ … }`, however quoted (`${x:-"$(touch a)"}`), is not scanned,
nor is a quoted one that holds a backslash or a backtick outside its own
quotes. A `${ … }` whose quotes close early (`"${x:-"a; b"}"`) is one word up to
the `}` that ends it, each blank and operator in it text, so nothing in it books
but a `$( … )` behind one of these (`"${x:-"a $(touch e)"}"`), and that not if
the command gave `x` a value with which Bash does not run the default. One
inside a `$( … )` that itself stands in such a `${ … }` is still split at its
blanks and operators. A leading assignment gives the value for those behind it
(`x=1 d="${x:-…}"`), not for the command's words (`x=1 echo "${x:-…}"`). An
unquoted backtick span is one runtime word and is not scanned. Such a nested
scan's paths join the command's as that scan resolved them, so `touch '$f'`
inside one books a file named `$f`. `builtin cd`, `command cd` (also `-p`, `--`)
and `pushd DIR` (or `pushd -- DIR`) move the cwd as `cd` does. It is unknown
after `popd`, any other `pushd`, a `cd` with several operands or behind leading
redirects (`> o cd s`), a relative one once CDPATH has a value (an empty one is
none) or `read` and its kind may have given it one, `eval`, an assignment behind
leading redirects, whether a command word follows (`> o A=1 cd s`) or not
(`> o B=2`), a command word behind a redirect the scan cannot read, and `source`
or `.` of any file but a virtualenv's `activate` (known by its path alone:
`bin/activate`, or one ending in `/bin/activate`), since what `eval` and
`source` run is not followed: until a `cd` to an absolute path, only absolute
paths book. `eval`, such a file, assignment or command word makes every name
unknown until it is assigned again. Behind a wrapper, in a `( … )`, a
substitution or a `bash -c` string each of them, `cd` included, leaves the cwd
and names outside as they were. A `cd` in a body that may not run (an `if`
branch, a `case` arm, a `while`/`until` body, a `for` body that does not unroll)
leaves the cwd unknown after it, and so does one that leaves a condition or arm
of a compound away from where the compound began, even when a later condition,
arm or body `cd`s back there, and a variable assigned in such a body is unknown
after it; only a literal `for` loop that unrolls (see SV-BASH-CHURN) moves the
cwd and keeps its names as bash does. The scan follows a command list by list
(`sh_segments.c`); an operator between `[[` and `]]` or in a `(( … ))` command
or a `$((…))` is part of that test, `<` and `>` included, so `[[ a > b ]]`,
`(( a > b ))` and `$((a > b))` book and count nothing. A command after `&&` sees
the cwd and names the one before it left. A `cd` behind `!` leaves the cwd
unknown to the rest of its list and to the body behind its condition, and, as
the list's first command, moves it where the list ends:
`! cd s && touch a; touch b` books only `s/b`. A later `||` in that list leaves
the cwd unknown there too, since `! cd s && x || exit 1; touch a` reaches
`touch` only when the `cd` failed. From a list's first `||` on, the cwd is the
list's opening one if nothing before moved it, else unknown, names assigned
after the list's first command are unknown, and a later `cd` or assignment
leaves the cwd or that name unknown to the list's end. Where the list ends (`;`,
a newline), the cwd is the one its first command left unless a later command
moved it, and names later commands assigned are unknown. A command holding,
outside quotes, a compound keyword, `!`, a wrapper, a `$(` bash runs (inside
double quotes too), a shell with an inline flag, a `{` group, a function header
or a `${ … }` whose quotes close early is walked (`sh_walk.c`);
`grep 'for x' f | head` and `awk '{ print }' f` are not. In a walked command a
compound or group is one command of the list it stands in, so
`x && { cd s; touch m; }; touch n` books only `s/m`. The lists inside it are its
own: a condition, an arm, a body and each pass of an unrolled loop start one,
and the next `then`, `do`, `elif`, `else` or `case` pattern or the closer ends
it. A compound's closing redirects open at its opening cwd, so `{ cd s; } > o`
books `o`, and expand before its body runs, so a closer that expands a word
leaves the names its body assigned unknown, to it and after it. Pipelines and
background jobs run in subshells: a list ended by `&` leaves the cwd where the
list opened and every name it assigned unknown, and each command of a pipeline,
a compound or group included, runs at the pipeline's opening cwd, its names
unknown after it, so `cd s & touch m` and `true | { cd s; }; touch m` book `m`;
if the command mentions `lastpipe`, a `cd` in a pipeline's last command leaves
the cwd unknown.

A function definition (`f() BODY`, `function f BODY`, BODY a `{ … }` or `( … )`
with its redirects, on the same line or the next) books nothing and changes
nothing: the walk steps past it (`sh_functions.c`), and its body books nowhere.
Before the walk the scan collects every name a function header in the command
gives, wherever it stands: before or after a call, in a branch or a loop, in a
`( … )`, a `$( … )` or a quoted `bash -c` string; every nested scan sees the
same names. A call is a command whose word, after any assignments and reserved
words, is one of them, quoted or not, a builtin's name included
(`cd() { :; }; cd s`); behind a wrapper, `command` or `builtin` it is an
ordinary command. A call books its own redirects, then leaves the cwd and every
name unknown to the end of the scan that runs it, as structure the walk did not
open does: `g() { cd s; }; touch a; g; touch k /abs/k` books `a` and `/abs/k`,
and one inside a `( … )` or `$( … )` ends only that scan, so
`g() { cd s; }; (g; touch a); touch k` books `k`. A literal `for` loop still
unrolls, and a call in its body cuts on the first pass. Once the command
defines any function, the scan finds the command word behind leading redirects
(`> o cd s` then moves the cwd) and expands a `$c` command word (so does
`c=cd; $c s`); `eval`, a command word that does not resolve to text (`"$@"`,
`$cmd`, a backtick; a `~` path is no function) and one behind a redirect the
scan cannot read cut the same way, since each may call a function.

The walk opens a compound only from a command's leading reserved words. A
function header with any other body or with none the walk can close, after
which the walk looks for no more bodies, a `{`, `for`, `select` or `case` past
those words and outside a `( … )` (as after `coproc`), a loop whose body is a
`{ … }` in place of `do`, a `for ((…))` whose `do` follows without a `;` or
newline, and a `then`, `do`, `elif`, `else`, `fi`, `done` or `}` that belongs to
no compound the walk opened each leave the cwd and every name unknown to the
walk's end, a later `cd`, assignment or list end included, and every compound
opened before them without its opening cwd: from there any command, a closer
included, books only a literal absolute path and the commands of a `( … )`,
`$( … )` or `bash -c`, which track their own `cd` and names. `$VAR` expands only
when the same command assigns it (`S=/tmp/s && cat > $S/f`). An assignment
before a command word changes neither that command's words nor later ones:
`f=a; f=b touch $f` books `a`; one before `export` and its kind leaves the name
unknown. `export` and its kind, behind leading redirects too, expand all their
words, a `$( … )` included, before they set a name, so `A=2; export A=1 B=$A`
leaves `B` at 2; a plain assignment's value, a `$( … )` in it included, sees the
names set before it. An array's own name is unknown, and so is a name assigned
behind an array value (`A=(…) T=/t`), except to a `$( … )` in a later assignment
of the same command. A name that `NAME+=…`, a `for` header's `((…))` or
`$((…))`, `read`, `mapfile`, `getopts`, `printf -v`, `let`, `(( … ))`, `unset`,
or an `export NAME=…` or its kind behind `builtin` or `command` sets or unsets,
behind leading redirects too, is unknown, as is every name from a nameref
(`declare -n`, behind `builtin` or `command` too) on, and any surviving `$`
means a runtime path, which yields nothing. An unquoted `~` that leads a word or
a value, or follows a `:` in a value (`D=a:~/x`), is HOME, unknown like `$HOME`,
and so is the directory after a bare `cd`, `cd ~` or `cd -`: relative targets
after it yield nothing, absolute ones still book. Every arm of a `case` books,
matched or not (`sh_cases.c` drops the patterns and marks where the arms start).
An arm starts at the cwd the `case` opened at, except that one after `;&`, or
anywhere after an arm that ended in `;;&`, has none once an earlier arm moved,
and a name an earlier arm assigned is unknown in it. A pattern is words and `|`:
at a `case` with anything else in one (an extglob group, a `$( … )`) or with no
`esac`, the scan of a command or `bash -c` string ends before the outermost
`case` still open, keeps what came before and books nothing after, a `python3`
script included. Nested scans and unrolled loop passes share one walk budget of
as many tokens as the command has characters, plus 65536 (`WALK_FLOOR` in
`sh_scan.c`): a substitution, subshell or `bash -c` scan past it books nothing,
and a loop past it does not unroll. Three more budgets each count characters
over the whole command or Codex program: 4,000,000 that expanding names makes,
as many that brace expansion reads and 16,000,000 in the booked paths. Past the
first two a word to expand is unknown, past the third no path books. A
backslash-newline is dropped before anything else is read, for line churn too,
unless it stands in single quotes, a comment or the body of a heredoc with a
quoted tag, so a continued command books and counts what its one-line form does.
The body of one with an unquoted tag is joined before its closing tag is looked
for. Heredoc bodies are stripped before the scan; a here-string (`<<<`) has none
and is only its own command's stdin. A command with a redirect the scan cannot
read, or a file redirect whose word brace-expands to several (`> {a,b}`), books
nothing, and a `cd` with one leaves the cwd unknown. A compound or group whose
closer has such a file redirect does not run: it books no write, a name its body
assigned is unknown after it, and so is the cwd if the body moved it. Where the
closer belongs to no compound the walk opened, no write books from the outermost
compound open when the walk first met such structure.

`is_reread` is a CONSERVATIVE floor. It excludes slices, reads after a
write to the same path, errored reads, and partial overlap (`cat a b`
after only `a`). Scope is one jsonl, where a session's context restarts.

`context_impact_rollup` (SV-ROLLUP) sums what each file cost the context,
and `/api/context-impact` and its panel, Context Impact by File, serve it.
Its terms:

- **Request**: a canonical `records` row. Its **input** is
  `fresh_tokens + cache_creation_tokens + cache_read_tokens`. One without a
  `ts` belongs to no day and is not counted, but its input still takes part
  in finding compactions.
- **Compaction**: a request whose input is under half that of the previous
  request in the same transcript.
- **Read**: a canonical call with a `ts`, a non-empty `read_targets` and
  `result_chars > 0` that did not fail, slices included. Its characters are
  split evenly across all its targets. Its **carried count** is the number of
  requests after its line and before the next compaction, in the same
  transcript. Only Claude Code transcripts have reads: the lane formats
  (Codex, Kimi) store no `result_chars`, though the input the panel's shares
  divide by includes theirs.
- **Instruction coverage**: an entry of the `files` arrays costs its length
  once per request from its attachment's line until the entry ends.
- **Path key** (`target_paths.relative_key`): the path below `start_cwd`,
  `.` for that directory itself. Any other path is as recorded, except that a
  Windows path is normalised unless it is a `\\?\` or `\\.\` device path
  (`target_paths.target_key`). One file read through several worktrees is one
  row only where each transcript started at its worktree's root and
  `project_aliases` folds the worktrees into one project; read from a
  transcript started anywhere else, it keeps a row of its own.

A read counts on its own day, an instruction file on each request's day. The
rollup stores characters times requests; the endpoint divides them by its
`CHARS_PER_TOKEN` (3.5) into token-requests.

The per-call columns themselves are for psql, like `error_text`. **Do not
chart them raw**, for two separate reasons:

- `result_chars` counts an image's base64, so its total sits in a few
  image-heavy sessions and a chart would show an outlier as a trend. The
  rollup leaves out targets with an image or PDF extension.
- `read_targets` is unbounded. The rollup's grain (day, project, path key)
  bounds its rows to the distinct paths read or loaded per project-day.

Query the raw columns:

    SELECT sum(result_chars) FROM tool_uses WHERE is_reread;

## Failure causes and dispatches are stored, not re-derived (SV-WHY-COLUMNS)

`tool_uses.is_error` says that a call failed. Default-ON optional columns say why, and
what a dispatch asked for:

- `error_kind` — `rejected` | `tool_error` | `failed`, NULL unless the
  call errored. Harness-generic: a PreToolUse hook denial carries the
  deploy's wording, so it lands in `failed`; never add a kind for one
  operator's hooks. `tool_error` is a `<tool_use_error>` wrapper or a
  Bash result opening `Exit code N`. Only the second ran: it keeps its
  `write_targets` and goes through the churn-survival check. A
  `<tool_use_error>` refusal, `rejected` and `failed` never ran, so they
  carry no `write_targets` and no churn. Lane wires have no status
  field, so the lane classifier reads the failure text: errored and not
  a recognizable rejection →
  `tool_error`; errored with no readable text → `failed`. A Codex call
  also fails when a command in it exits with an error, which its output
  need not say: a `CommandExecution` item with an `exit_code` other than 0
  marks the call that waited for its output when the command started
  (`started_at_ms`; without it, when it ends), of several the one whose
  program holds the command's text, as `tool_error` with `Exit code N` and
  the command's output as its text, and the call keeps its churn. The item
  can follow that call's output. Known limit: Codex 0.146 writes no such
  item.
- `error_text` — the first `parse.ERROR_TEXT_MAX` chars of the failed
  result. Grouping on it separates hook denials from real failures, so
  the parser needs no hook vocabulary.
- `agent_type` / `agent_model` — from `Agent`/`Task` call arguments, a
  Codex `spawn_agent` / `multi_agent_v1__spawn_agent` call's arguments,
  and a Kimi `Agent` call's (`subagent_type`, `model`).
  `files.agent_type` records what ran (only when the subagent wrote a
  JSONL); these record what was asked, so a fileless dispatch is still
  attributable. Codex dispatches keep `dispatch_prompt_chars` /
  `dispatch_brief_ref` NULL: their `message` is encrypted.
  Both sides store the canonical name (`agent_types.canonical_agent_type`):
  one role is one name across lanes (Claude's `Explore`, Kimi's `explore`,
  Codex's `explorer` are one), a plugin-namespaced type folds to the type
  (`superpowers:code-reviewer` → `code-reviewer`), Kimi's `coder` profile is
  the implementer role, and Codex's `worker` — the lone lane default — is not
  a role at all: it lands in `DEFAULT_AGENT_TYPE`, the bucket a transcript
  that named nothing shares. A workflow-tree sidecar's
  `agentType: workflow-subagent` is a container marker, not a role: it stands
  only when nothing more specific was recorded, and an in-band role outranks
  it (the standing sidecar precedence).

Collection policy may NULL `error_kind`, `error_text`, `agent_model`,
`dispatch_prompt_chars` and `dispatch_brief_ref`. Keep error classification
and full failure text internally until retained churn/write-survival decisions
settle. Persist `agent_type` and `dispatch_name` for teammate identity regardless
of dispatch analytics; collection never disables `is_error` or line churn.

`tool_error_rollup` and `dispatch_rollup` carry the composable counts.
`error_text` never enters a rollup grain (unbounded cardinality).

## Every API error record is parsed with a kind (SV-API-ERRORS)

A Claude Code transcript, main or subagent, has two error shapes: an
`assistant` record with `isApiErrorMessage` true and a `system` record with
`subtype` `api_error`. `parse_file()['api_errors']` has a row for each (None
for Codex and legacy Kimi), built by `backend/error_records.error_row`. The one
table `error_records.KINDS` names the kind: the first matching row wins, and a
row matches on the shape and field values first. A status row (`Status`)
matches `apiErrorStatus` of an `assistant` record or `status` of a `system`
record's error, given as a number or a string of ASCII digits (never a bool
or a float), and may be a range: `server_error` is 500 to 599, after the
`overloaded` 529 rows so 529 stays `overloaded`. A `system` 429 is
`rate_limit_transient` on its status alone. The text is read only where no
field tells two kinds apart. Most text rows name what clients wrote no field
for (`connection_lost`, `prompt_too_long`, `safeguard`, `malformed_response`
and the `assistant` `connection_error`) and are bound to an absent
`apiError`. The `assistant` `rate_limit_transient` row reads it because a
transient 429 and an account cap agree in every field. It shares
`TRANSIENT_RATE_LIMIT_MARKERS` with `error_records.is_account_cap`, the
account-cap test of `rate_limit_hits` for `assistant` records, and the two
rate-limit rows stay first in the table, so a kind cannot disagree with a
hit. Rows are appended after the existing ones, so a record that has a kind
keeps it. An error no row matches is `unknown` and keeps its `error`,
`apiError`, status, type and text, each cut to `ERROR_TEXT_MAX`; a known kind
stores none of them. A numeric `timestamp` is stored as NULL. A kind named
later is one row plus a `PARSER_VERSION` bump with the `claude` floor (a
`KIMI_CODE_KINDS` entry raises the `kimi-code` floor), and the reparse re-kinds
the stored errors. There is no browser mirror: `src/parser.js` does not read
API errors.

A kimi-code transcript's error is an `llm.error` record, and each one is a
row (`error_records.kimi_code_error_row`): no uuid, `is_system` false, its
time from `time`. Its `kind` maps through `error_records.KIMI_CODE_KINDS` onto
the kinds above (`quota_exhausted` is `rate_limit`, `rate_limit` is
`rate_limit_transient`, `5xx_server` is `server_error`, `context_overflow` is
`prompt_too_long`, `empty_response` is `malformed_response`; `overloaded` and
`auth` keep their names); any other is `unknown` and keeps `kind` as `error`,
`statusCode`, `errorName` and `message`, cut alike. Only `quota_exhausted` is
also a rate-limit hit.

Ingest stores the rows in `api_errors`, counts an error copied into several
files once (SV-CANONICAL-FLAG) and sums them in `api_error_rollup` (SV-ROLLUP);
`/api/api-errors` serves the counts and, to a signed-in user, the `unknown`
errors grouped by their stored fields. `CLAUDIT_COLLECT_API_ERRORS` OFF builds
no row, so the result's `api_errors` is None: the reparse deletes the file's
stored rows, and the rollup is emptied. `rate_limit_hits` and the `api_error`
turn flag do not depend on this switch.

## The parser and pricing versions are code, never the environment (SV-PARSER-VERSION)

`parser_version.PARSER_VERSION` lives in `backend/parser_version.py`, a
dependency-free module outside the pricing bot's write surface
(`backend/constants.py`). It stamps each stored Parse result, and beside it
`REPARSE_FLOORS` holds, per transcript format (`sniff_format`'s labels), the
version of the last change that could alter that format's stored rows. Ingest
reparses a stored file, refetching it from R2, when its `parser_version` is
below the floor of its recorded `files.transcript_format`, or when no known
format is recorded; a file at or above its floor keeps the version it was
parsed at. The bump rule: raise `PARSER_VERSION`, and set to the new version
the floor of every format whose stored rows the change can alter. That is every
format that runs through the changed code, at parse or in one of the two ingest
passes that overwrite parsed values: the teammate roles
(`resolve_teammate_agent_types`, `claude`) and the adopted models
(`adopt_original_models`, `codex`). It is all four for a change to dispatch,
format detection or persist, or for any schema change that drops, rebuilds or
empties a table a reparse refills (`records`, `records_price`, `tool_uses`,
`api_errors`), whichever parser shipped with it. A floor left behind leaves
stale rows with no error, so CI's reparse floor guard
(`scripts/ci/reparse_scope.py`) refuses the bump, naming the format and the
change that reaches it. A bump also ends PARSER_VERSION_HISTORY.md with
`- **<version>** (#<pull request>) — what changed`, the only one for that
version, which the guard requires: two pull requests taking one number then add
different lines at the same place, so the second meets a merge conflict that no
earlier green run gets past. After a rebase that re-bumps the version, the
entry and the floors the branch moved go to the new version too.
`constants.PRICING_VERSION` invalidates stored prices: bumping it
reprices stale records in place from their stored tokens via
`pricing.compute_cost`, batched, no R2 fetch (SV-REPRICE). A
parse-semantics change bumps PARSER_VERSION and floors; a rate-data change
bumps PRICING_VERSION. Both live in code so the bump ships in the same commit
as its cause; never reintroduce an env override. The explicit per-file collection
policy is separate: `files.collection_flags` records sorted disabled keys;
NULL/empty means all ON. Policy changes belong to the reparse key, while
`PARSER_VERSION` remains code. Newer stored parser versions remain protected
from older binaries. The startup schema's static-plus-index-policy hash is
another stamp, independent of both parser version and collection metadata.
