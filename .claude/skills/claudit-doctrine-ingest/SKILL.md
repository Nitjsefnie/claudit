---
name: claudit-doctrine-ingest
description: Use before changing the schema, ingest, file identity, deduplication, project aliases, suppressed models or the precomputed rollups and the routes that read them.
---

# claudit Doctrine — ingest and identity

## Schema is applied at startup, not by a human (SV-SCHEMA-AUTOAPPLY)

`db.apply_schema()` runs the idempotent static files in
`backend/schema_files.py::SCHEMA_PATHS`, followed by the fixed analytical
index policy in `backend/schema_indexes.py`, before `schema_check()`.
`schema_stamp` hashes that complete static-plus-policy SQL string; DDL and
stamp commit in one transaction under a Postgres advisory lock, with an
under-lock stamp recheck. The static reader stays independent of policy.
Resolve CONFIG lazily at startup, after dotenv, never through a db/schema
module's import-time snapshot.

A current effective stamp skips all DDL and migration locks. A changed
index-affecting collection choice changes the SQL/hash and reapplies the
whole script without manual stamp deletion. Display switches and unrelated
collection choices do not change this stamp. `tool_uses_read_targets_idx`
and `tool_uses_reread_idx` exist iff `context_intake` is collected. Static
SQL never creates those indexes, so fresh OFF startup never builds them.
`records_request_idx` and `tool_uses_tool_idx` are unconditionally dropped:
no app query needs them. Keep identity, timestamp, canonical and latency
indexes intact.

Ordinary index CREATEs run in the same transaction; CONCURRENTLY cannot.
Initial or reenable builds may block startup and writes. Transaction-local
`lock_timeout` bounds waits, not build duration; production duration is
unmeasured. Any failure rolls back DDL and stamp before advisory unlock;
systemd retries, and the next successful boot converges atomically.
An out-of-band catalog mutation still needs `DELETE FROM schema_stamp`
to force reapplication: a matching stamp proves the script ran, not that
later catalog state is intact. The schema stamp is separate from code
parser versions and `files.collection_flags` collection metadata.

`ingest_derived_state` is likewise `CREATE TABLE IF NOT EXISTS`. Ingest
commits `complete = FALSE` and the fingerprint `incomplete` before mutating
`files`, `records`, `tool_uses` or `api_errors`. It stores the real
fingerprint once every derived phase, `_close_run` and the notification
succeed, and `complete = TRUE` once `warm_common` succeeds too and no object
failed. The full-rebuild time (`last_full_at`) advances with `complete`, and
only if the scope was full when the first hour-keyed rollup began. A run that
finds `complete = FALSE` rebuilds fully. If it finds another fingerprint than
its own, none, or `incomplete` (an earlier run was aborted, failed,
interrupted or promoted after the first hour-keyed rollup), the cache may hold
answers from the old rollups, warmed at startup, so once rebuilt it marks the
response cache stale and broadcasts `ingest_done` even when it changed
nothing; an object or a warm-up that fails on every run leaves the real
fingerprint and repeats no refresh. Older binaries may ignore the marker.

Rollback is one-directional — an older binary runs against a newer
schema. Typed file timeline columns and latency outlier arrays are not
readable by a binary that predates them. Additive nullable columns and nullable relaxations preserve old
named-column writers; relaxations retain types, defaults, primary keys and
identities. `files.collection_flags TEXT[]` is nullable; NULL and an empty
array both denote all collections ON. Nonconstraint index removal and
collection-conditioned analytical indexes are compatible changes to access
paths, not stored data. Guarded, idempotent widening exceptions are:

- The DO blocks swapping `usage_rollup`'s primary key to widen the grain
  (`long_context`, then `provider`, then the stored long-context factor
  pair, then the three stored cache factors, every factor column
  defaulting to 0): the table is derived,
  DELETE+INSERT-rebuilt state and the swap only widens. An older binary's
  `schema_widths.sql` guard does not recognise the wider column signature,
  so it drops the table and recreates it empty at its own width; its next
  ingest rebuilds it from `records` and `records_price`.
- The int→bigint widening of `user_session.user_id`: not derived state,
  but inert for older binaries — they only wrote INTEGER-sized values
  and read ids into Python ints.
- The int→bigint widening of `web_metrics.user_id`: same shape and same
  reason — the session layer reports the auth database's user id, which
  is a BIGINT there, so an older binary reading them is indifferent to
  this column's width.

Older binaries' reads ignore unknown columns, and their ingest never
reparses a file whose stored `parser_version` is newer than their own,
so newer column values survive a rollback (erasure already done by even
older binaries is not repaired). A row keeps the version it was parsed at
until its format's floor passes it (SV-PARSER-VERSION), so a new column
that ingest writes ships with a version bump: a binary that cannot write
it then sees every row holding it as newer. An older binary applying its
own schema may recreate removed indexes and write its own differing stamp;
the next forward boot reapplies its effective script and restores policy.
Any other migration that drops or retypes a column needs a different mechanism, not a
quiet exception.

## Schema fail-fast (SV-SCHEMA-FAIL-FAST)

`backend/db.schema_check()` runs at every startup and aborts with a
clear error unless (a) `claudit.files` exists and (b) the auth DB's
`users` table carries every column the app reads — `user_id` (an
integer: the login lookup key) and `config` (JSONB) — each diagnosed
three ways when not visible (wrong database / missing SELECT grant /
genuinely absent). The map of checked columns is `db.AUTH_COLUMNS`;
everything else the login path needs is a JSON key inside config, never
a column, and the map does not grow with one.

## Per-file files+records contract (SV-FILES-RECORDS)

Stored file identity is bucket-qualified: `files.file_key` is
`<bucket>/<object-key>`, the bucket one of `CLAUDIT_R2_BUCKET`'s names (several
joined by `+`). Transcript and sidecar serving derive the bucket from
the stored `file_key`, never the request; `r2._configured` refuses an
unconfigured bucket. The bucket segment never leaves the server: every
`file_key` in an API response goes through `r2.public_key`, which strips
it (unchanged when the first segment is not a configured bucket). A psql
`LIKE` filter over `records`/`tool_uses` is on `files.file_key`, joined on
`file_id`, and starts with the bucket.

The same object key in two buckets is two files but one project and
session: rows dedup by uuid where the format has them (Claude, Codex),
and a read picking one main file per session id goes through
`api_common.main_file_sql` (most canonical records, then fewest `/`,
then lowest `file_key`); a summary or distribution counting sessions
reads `api_common.counted_files`, under which a session counts one file
per copy (the generated column `files.copy`: its main files are one copy, any other
file is its key below its thread's directory, the session's or a
`rollouts/<id>/` in it, less an `.xz` suffix), so a session or subagent
stored in two buckets counts its prompts, turns and context sizes once.
Codex's `thread/revert` starts a new rollout that references the history
it keeps instead of copying it, so the rollouts of one thread share no
prompt or reply: they are one session with one final context, that of the
resolved main file, and `CountedFiles.rollouts` adds the prompts, turns and
context sizes of the others. The planned
`codex+kimi` pairing needs no handling; the same session id in two
buckets with a uuid-less format (kimi-code, legacy Kimi) double-counts
its records at session level.

One lane session shape is not data: a lane session named
exactly `test` — `sessions/<project>/test/…`, subagents included — is
the kimi-code test suite's scratch archive (its runs write under a
session named `test` inside a hash-named project), carries no usage,
and classifies as nothing: `key_layout.classify()` and `sidecar_stem()`
answer None for the subtree, the walk never lists it, and the orphan
sweep deletes rows already stored there.

Project identity follows the directory, not the lane: a lane project
whose project.json marker names a directory is keyed by that directory's
Claude slug (`key_layout.project_slug`), so one directory is one project
across buckets; without a marker it keeps its hash. Both routes meet in
`key_layout.canonical_project_id`: a Windows slug (drive letter then
`--`) is lowercased, since Windows paths are case-insensitive; a POSIX
slug (starts with `-`) is never folded.

The schema is per-file, not per-session; ordered schema files are applied
through `backend/schema_files.py`, starting with `backend/schema.sql`:

- `files(file_id PK, file_key UNIQUE, project_id, session_id, is_main,
  r2_etag, r2_size_bytes, r2_last_modified, parsed_at, parser_version,
  transcript_format, collection_flags TEXT[], agent_type, teammate_name,
  models TEXT[],
  ctx_ts TIMESTAMPTZ[], ctx_line INTEGER[], ctx_input INTEGER[],
  ctx_output INTEGER[], prompt_ts TIMESTAMPTZ[], repeated_prompts,
  repeated_turns, prompt_count, turn_count, rate_limit_hits, start_cwd,
  instruction_lines INTEGER[], instruction_until INTEGER[],
  instruction_paths TEXT[], instruction_chars INTEGER[])` — one row per
  ingested JSONL. The four context arrays have equal cardinality, with
  turn index and input delta derived by readers; the four instruction
  arrays have equal cardinality too (SV-CONTEXT-INTAKE).
- `records(file_id, line_num, uuid_col, seq, fallback, request_id, ts,
  model_id, provider_id, fresh_tokens, cache_creation_tokens,
  cache_read_tokens, cache_write_tokens, output_tokens, eph5_tokens,
  eph1h_tokens, thinking_tokens, web_search_requests, text_chars,
  reply_latency_s, generation_s, output_tokens_per_s, stop_reason_id,
  effort_id, cli_version_id, turn_flags, turn_tool_results,
  is_canonical, is_replay, ctx_input)` PK `(file_id, line_num)` — one row per
  usage-bearing line after per-file Phase 1 max-merge on `request_id`, and one
  per advisor call of another model (SV-PARSER-SPEC). `ctx_input` is NULL
  unless it differs from the sum of the stored input tokens.
  `uuid_col`, `seq` and `fallback` are the line's uuid, split and rebuilt
  by `backend/uuid_split.py`.
- `records_price(file_id, line_num, cost_usd, request_fee_usd,
  long_context, long_context_input_mult, long_context_output_mult,
  long_context_create_5m_mult, long_context_create_1h_mult,
  long_context_read_mult, pricing_version_id, rate_fingerprint_id)`
  PK `(file_id, line_num)` — the price of each `records` row, one to one,
  apart so that a reprice rewrites only this table.
- `api_errors(ts, file_id, line_num, api_error_kind_id, uuid, error,
  api_error, api_error_status, api_error_type, error_text, is_system,
  is_canonical)` PK `(file_id, line_num)` — one row per API error record of a
  Claude or kimi-code transcript (SV-API-ERRORS), written by
  `ingest_api_errors.replace_rows`; project and session come from `files`.
- `sessions(ses_id PK, proj_id, session_id)` UNIQUE
  `(proj_id, session_id)` — the integer id `usage_rollup` stores for a
  session of a project (`projects.proj_id`).
  `ingest_rollup_hourly.ensure_sessions` adds the pairs missing for the
  stored `files` in the transaction of each rebuild of that rollup, under a
  `SHARE` lock on `files`: a file another instance stores meanwhile waits for
  the commit, so no rollup row lacks its pair. The rebuild waits for that lock
  for `_FILES_LOCK_TIMEOUT` at most, then aborts the run naming it; the marker
  stays incomplete, so the next run rebuilds fully. A row goes with its
  project, not with its files.

A label column `<name>_id` (`model_id`, `effort_id`) holds an id of
`dim_<name>(id, value)`, and a rule that names the label (`records.model`)
means that `value`. No foreign key checks the id, because the check would
cost a lookup per written row: a writer resolves it through `dims.dim_ids`
or copies it from a stored row, and no code deletes a dimension row. A
delete by hand must itself spare every id in use (PRIVACY.md, step 3).
`files` stores its labels as text. `agent_rollup` joins the type through
`dim_agent_type`: `ingest_rollup_hourly.ensure_agent_type_dims` adds the values
missing for the stored `files` as `ensure_sessions` adds the pairs, in the
rebuild's transaction and under the same lock, so the rollup leaves out no
stored file's records. There a main file without a recorded role is
`main session` (`agent_types.REPORTED_TYPE_SQL`); `files` keeps the default.

Cross-file dedup lives in `records.is_canonical` (SV-CANONICAL-FLAG).
There is no `record_uuids` or `session_requests` table, per-session rollup
or materialized hourly view. Adding a persisted rollup or any cross-session
table requires a new migration, not a quiet code change.

## Dedup is a flag, not a read-time sort (SV-CANONICAL-FLAG)

`records.is_canonical` marks the row
`DISTINCT ON (uuid) ORDER BY uuid, <replay-last>, <unattributed-last>,
<subagent-last>, files.file_key` would select. A replayed copy loses to an original of the same
uuid whatever the key order: a forked Codex rollout re-journals its
parent's requests in its replayed prefix, its `subagents/…` key sorts
before the parent's `wire.jsonl`, and the prefix is attributed (by the
declarations it repeats, else the file's first), so a bare
attribution-then-key rank would let the fork's copy win and count the
parent's history as the fork's —
`records.is_replay`/`tool_uses.is_replay`, set by
`codex_fork.mark_replay` on the rows before the fork's own history begins, of a
Codex rollout or a forked Claude session (SV-PARSER-SPEC), rank those copies last. Then the copy whose
model is attributed beats an unattributed one — the lane fallback
`unknown`, the Claude fallback `(unknown)`, the empty string and NULL
all count unattributed, as does `<synthetic>` (Claude's
harness-fabricated stub model: it names no model at all) — then a main
file's copy beats a subagent's (`agent-…` sorts before some session ids), then
`files.file_key`; `line_num` breaks ties within a file. NULL (every row of a file
that is no fork and every row parsed before the replay flag existed) ranks
as an original. NULL-`uuid` rows (legacy) are always canonical.

Within a session one request counts once too: the file of a fork agent repeats
the answer that launched it under a new uuid. Of the rows of one project and
session with the same non-empty `request_id` and `seq` (which keeps an advisor
call apart from its request), one is canonical: a winner of its uuid first, so
that a request never loses every row, then an original before a replay, a row
with output before one without, the earliest `ts`, `files.file_key` and
`line_num`. Copies in different sessions are found by uuid alone. The browser has
no such rank: it parses one transcript at a time.

A Claude subagent's file can open with its session's history: a compaction's,
an aside's, a resumed agent's. `files.repeated_prompts` and `repeated_turns`
count what it repeats, up to its last row whose uuid's canonical row is in
another file of the project and session with another `files.copy`, and a prompt
the main file has at the same time. `ingest_repeated.settle_repeated` sets them
from the settled flags in the same pass, in an incremental run for the files of
the sessions it ranks. A read that counts prompts or turns of files that are
not main takes `api_common.OWN_PROMPTS`, `OWN_TURNS` and `OWN_INPUTS`, the
arrays past that part.

Reads must filter `WHERE is_canonical` and must not reintroduce
`DISTINCT ON (uuid)`: that re-sorts the whole table per read.

`ingest.recompute_canonical()` runs after every successful ingest. A
full rebuild ranks the full tables; an incremental run ranks only UUIDs,
tool-use ids and patch ids contributed by dirty files before or after
mutation, so deleting a former winner still promotes the next row. It
reaches the UUIDs through `records_uuid_idx` and `records_fallback_idx`:
`uuid_split.uuid_probe_sql` returns a UUID with every counter of it, whole
partitions that rank as in a full rebuild. `request_id` has no index, so the
run also ranks, in the sessions those UUIDs or its dirty files belong to, each
request with several rows and each row that is not canonical. Dirty files' NULL-identity rows
(a tool row also without patch ids) are set canonical. The UPDATE touches
only rows whose flag flips, and each flip adds its project-hour to the
rollup scope via the UTC-instant normalizer, so both folds of a repeated
local hour stay distinct. The column defaults to TRUE, so a
migrated-but-unrecomputed DB over-counts rather than drops rows.

Changing the winner rule changes `recompute_canonical()` and
`src/record-dedup.js` (the browser dedup parser.js calls) in lockstep
(SV-PARSER-SPEC).

`tool_uses.is_canonical` is the same rule keyed on `tool_use_id`, set in
the same pass — a compaction sidecar (`agent-acompact-*`) replays the
main file's tool_use blocks. A NULL-`tool_use_id` row is canonical unless
it carries `patch_ids`, the ids of the Codex patches whose churn a row
holds: then it is canonical only if it wins every patch id it carries,
where a row with a `tool_use_id` outranks any id-less row and id-less
rows otherwise take the order above. A forked rollout replays its
parent's patch events as id-less rows, so its copy of a patch the parent
holds loses whatever its `is_replay`, and a fork stored alone keeps it.
Every rollup and live read over `tool_uses` must filter
`tu.is_canonical`.

`api_errors.is_canonical` is the same rule keyed on the error's `uuid`,
which a forked session's main file repeats: the lowest `files.file_key`,
then `line_num`, wins, because an error is never a Codex replay and names no
model to rank on. A row without a uuid is canonical.
`ingest_api_errors.settle_canonical` runs in the same pass and ranks the
whole table in an incremental run too (it holds errors only, so it is
small); it writes only the flags that flip and adds their project-hours to
the scope. Every rollup and live read over `api_errors` must filter
`is_canonical`.

A replayed copy that loses also adopts the winner's model when the
winner is an original — `adopt_original_models()`, the canonical pass's
tail. A replayed row from before any repeated declaration carries the
file's first declared model, and only the parent's own copy carries the
model the parent had in force for the record; the adoption rewrites
`records.model_id` by uuid and `tool_uses.model_id` by `tool_use_id`, and
extends `files.models` with the adopted models. With no original of the
identity present, a replayed row keeps the model it was parsed with; a NULL
winner model is never adopted; a replay promoted after the original's
deletion keeps the model it adopted while the original was there. An
incremental run reads the winner's model with a window over the probed
partitions: joining replays to originals nests a loop over every pair while
the statistics miss a new fork. The pass rewrites only non-canonical rows, so no
rollup re-scope follows. The browser half is the codex lane's record dedup
(see SV-PARSER-SPEC).

## Foreign models are purged, not filtered (SV-SUPPRESSED-MODELS)

`suppressed_models(pattern, note, added_at)` lists models whose records
must not count. `ingest.purge_suppressed()` runs first in
`_rebuild_derived_state()`, before the canonical pass, and DELETEs
matching `records` plus `tool_uses` whose own `model` matches (and, for
rows whose `model_id` is NULL, those on a matching record's line).

It is a delete, not a read-time predicate: every read and rollup treats
`records` as the truth. The `tool_uses` half matches the call's own
`model`, not a join on `(file_id, line_num)`, because most calls sit
on lines with no record (a Claude tool_use usually follows its
requestId's merged record; a lane call never shares a line with one)
and would keep counting. A full rebuild checks every row; an
incremental run checks only dirty files, since an unchanged suppression
fingerprint means stored rows were already purged.

Matching is `model ILIKE pattern`: `glm-%` covers a family, a bare id
matches exactly. The table ships empty in `schema.sql` and must stay so
— the same code runs as glmmeter over the `zai` bucket, where `glm-%`
would suppress everything. Populate per deploy. Purpose: a lane switch
interleaves another provider's entries into a transcript this bucket
owns — real usage, but not ours, and priced against our table it
invents cost. Editing the table changes the derived-state fingerprint
(full rebuild). Removing a pattern restores rows only on reparse (bump
`PARSER_VERSION` and every floor); a derived rebuild cannot restore
deleted rows.

`files.models` lists every model that answered in the file, recorded at
parse time so it survives the purge — the only trace of a lane switch.
An analysis that must skip mixed-lane sessions joins it against
`suppressed_models`.

## Project aliases fold identity at ingest (SV-PROJECT-ALIASES)

`project_aliases(pattern, project_id, note, added_at)` ships empty in
`schema.sql` and is populated per deploy. It and `suppressed_models`
are bucket-external state the operator backs up and restores across a
rebuild.

Patterns are case-sensitive SQL `LIKE` (`%`, `_` wildcards, no
`ESCAPE`), because POSIX slugs are case-sensitive. The first match in
lexicographic `pattern` order (the PRIMARY KEY) wins. A parsed file is
stored under the end of its id's alias chain (`fold_tracked`, before the
first persist), so no project row of the raw id is written. The fold pass
handles the ids already stored: each pass
resolves every stored id once against the pre-fold id set; aliases do
not chain within a pass, so a matched target advances one hop per pass.
Repeated passes converge without duplicating or losing files while the
alias set is acyclic on the ids it matches; a cycle is an operator
error (folded ids rotate on each ingest) — fix the table. A pass with
no matching source ids moves nothing; a project whose id equals its
target is never moved or deleted. Every alias-target id is labelled
with its own id on every ingest, regardless of its folded files' paths;
other projects keep their labels.

The fold pass runs at ingest before rollups rebuild, so every read path —
`/api/projects` included — sees only the target. Adding or editing a
row changes the derived-state fingerprint: full rebuild next ingest,
with no reparse, R2 fetch or `PARSER_VERSION` bump. With an unchanged
table, a fold alone does not force a full rebuild: moved files join the
dirty scope, and both source and target project-hour instants are
UTC-normalized and replaced. The zero-argument `rekey_folded_projects()`
reports moved keys to the active scope itself, preserving the ingest
phase's monkeypatch seam.

Deleting a row stops folding new files. Already-folded rows stay at the
target until another identity pass re-keys them: a reparse derives the
raw id from the object key; marker-backed lane files re-converge next
ingest to the marker slug's bounded alias-chain destination under the
remaining aliases (with none left, the marker slug). The walk stops at
an unmatched id, before a revisited id, or at eight hops, so it may
return an id that still matches an alias.

`/api/projects` keeps its inner join: a project whose files carry zero
usage records is not listed (pinned by test).

## Aggregates are precomputed at ingest (SV-ROLLUP)

`usage_rollup` holds pre-summed usage at grain
`(session_id, hour, model, provider, is_main, long_context,
long_context_input_mult, long_context_output_mult,
long_context_create_5m_mult, long_context_create_1h_mult,
long_context_read_mult)`, rebuilt by
`ingest.rebuild_rollup()` after every successful ingest, after
`recompute_canonical()` (it reads `is_canonical`).

A run's derived scope is the dirty file keys, affected record UUIDs,
tool-use ids and patch ids, the files whose records' canonical flag
flipped, the `(project_id, session_id)` pairs whose `tool_uses` rows were
written, deleted, moved or reflagged, and the union of dirty
`(project_id, hour)` keys from `records`, `tool_uses` and `api_errors`, so
an hour that holds only errors is rebuilt too.
Ingest captures old contributions before reparse or orphan deletion, and
current ones after persistence and identity moves. Scope stores every hour
as a UTC-aware instant, so distinct fall-back folds survive; full-rebuild
grouping uses `date_trunc` in the DB session timezone.

An incremental rollup reads its source table by timestamp alone: the ranges its
dirty hours or replaced buckets span, merged across projects so that no row is
read twice (`ingest_rollup_ranges.py`). Reaching the rows through `files`
instead reads the whole history of every dirty project. `OFFSET 0` fences hold
that order: the planner cannot estimate a range it gets as a parameter, and a
join it moves ahead of the filter multiplies the rows. It guesses a share of the
whole table for such a range, so on a large table a statement's estimated cost
can pass the JIT threshold however few rows it reads: the scoped hour-keyed and
display-bucket rollups turn `jit` off for their transaction. The eight
hour-keyed rollups delete by exact `(project_id, hour)` instant equality, read
`[hour, hour + 1 hour)`, and keep a row only if its own `(project_id,
date_trunc('hour', ts))` is a dirty instant. `date_trunc` keeps the row's own
UTC offset, so that range holds every row of the hour in any timezone, a
repeated hour included. Prices are looked up per kept row by primary key.

A full run of the three hour-keyed rollups that read prices turns
`enable_nestloop` and `enable_sort` off for its transaction, so that at the
default `random_page_cost` the planner neither looks up each record's price by
itself nor sorts every record to group.

`latency_rollup` and `response_size_rollup` (the canonical rows' positive
`text_chars` p50/p90, at the same grain) replace whole affected display
buckets for each dirty project and the all-projects row, because
percentiles need the whole population. Buckets are epoch-aligned; `date_bin`
counts them from the start of year 1, before any stored time, since PostgreSQL
before 16.3, 15.7 and 14.12 bins an edge before its origin one bucket early.
Each dirty-hour instant replaces every bucket overlapping
`[hour, hour + 2 hours)`, and the per-project insert writes exactly the
`(project, bucket)` pairs it deleted. A full run of either reads `records`
once: `response_size_rollup` is one statement over `GROUPING SETS`, two per
width with the model before the project so that one sort serves both, and
`latency_rollup` copies its rows into a temporary table that its inserts read,
because a single grouped statement would rank a copy of every row per set in
one sort. A record with a NULL `ts` is in neither, whatever latency it holds.
Tied outlier latencies order by `file_key, line_num`. Outlier dots store
five parallel arrays: `out_ts TIMESTAMPTZ[]`,
`out_latency_s DOUBLE PRECISION[]`, `out_file_id INTEGER[]`,
`out_line_num INTEGER[]`, and `out_high BOOLEAN[]` (`kind = 'high'`).
They are all NULL for a group without outliers; otherwise all are non-NULL
with equal cardinality. Startup converts any stored JSONB dots in place, preserving
element order and resolving `files.file_id`; a missing file keeps a NULL id.
Outlier timestamps use PostgreSQL `to_json` in the reading session's TimeZone,
not the rebuilding session's; the two spellings agree when rebuilds and reads
share one TimeZone, as production's single pool does.
The reader resolves public file keys through `files` (NULL if missing).
An incremental run resolves the role of a teammate file that is dirty or
whose session is in the scope, and reads the tool rows of those sessions'
files only; a full one resolves every teammate file. The role is the one
named by the session's last canonical dispatch of that name that did not fail
and is no later than the file's first record: latest `ts`, then highest
`line_num`, then lowest `file_key`, then highest `idx`. Files whose role
changed add their record hours to the scope because `agent_rollup` reads
`files.agent_type`.

`api_error_rollup` counts the canonical `api_errors` that have a `ts`, at
grain `(hour, project, api_error_kind)`, bounded by the kinds of
`error_records.KINDS` and `unknown`. Its `n` is a pure count, so it composes
over any window of whole hours. An error row stores no model, so
SV-SUPPRESSED-MODELS never removes one.

`context_impact_rollup` is the one day-keyed rollup, grain
`(day, project_id, path_key)`, bounded by the distinct paths a project-day
read or loaded (terms: SV-CONTEXT-INTAKE). `day` is the date on the
page's clock (`buckets.page_days`). An incremental run replaces whole project-days: those of
the dirty hours, and every day with a tool call in a file whose records'
canonical flag flipped. A read is charged to its own day for the requests
that follow it, so a flipped request changes the rows of earlier days, even
in a transcript the run did not reparse. Each replaced day is recomputed
from every file of the project with a record or tool call on it, over that
file's whole request sequence. Rows hold the path keys themselves, with no
dimension table, so replacing the rows removes a key no remaining file names.
A row of day `-infinity` holds a path's sums over all days, ranked by an index
within its project: most paths occur on one day, so days condense little and the
range All would sum nearly every row. An incremental run moves these rows by the
difference between the replaced days' old and new rows, in their transaction, and
drops one left with neither a read nor a request. A query over days must
exclude them; `day >=` a date does.

`ingest_derived_state` stores the fingerprint of the derived semantics the
rollups were last rebuilt under and the last full-rebuild time. The
fingerprint covers `constants.DERIVED_STATE_VERSION`, `PARSER_VERSION`, the
collection flags, the latency/context bucket constants, the default agent
type, the ordered contents of `suppressed_models` and `project_aliases`, and
the sorted stored pricing versions newer than `PRICING_VERSION`. Bump
`DERIVED_STATE_VERSION` whenever rollup SQL semantics change (full derived
rebuild, no reparse). A full rebuild also runs when the state is missing or
incomplete (marker lifecycle: SV-SCHEMA-AUTOAPPLY), the last full rebuild is
over 24 hours old, dirty files exceed the smaller of 2,000 or 20% of the
stored corpus, a lane identity rekey moves files, or repricing changes any
row's rate-derived data (a restamp-only pass changes nothing).

`PRICING_VERSION` itself is not an input: the rollups and the teammate
pass read stored prices, never the rate tables, and the canonical pass
prices only the replays it adopts, so a bump that reprices no record
needs no rebuild. The adoption pass leaves a replay priced by a newer
version as it is. The newer-version list changes, and the run is full,
whenever a stored version starts or stops being newer than the running
one: on a rollback below a stored version, and on the return to it, so the
first run allowed to adopt such a replay does. A forward bump with no newer
version stored keeps the list empty, and a return to a version in between
that was never stored keeps it unchanged: neither forces a full run.

After an out-of-band mutation of `records`, `records_price`, `tool_uses`,
`api_errors` or `files`, run `DELETE FROM ingest_derived_state`; the next ingest
rebuilds fully.

The grain is load-bearing; do not "simplify" it:

- **Hour, not session.** A range sums only in-range hours; a session
  grain would count a boundary-straddling session whole.
- **Model.** A session's dominant model is `argmax(SUM(requests))` over
  in-range rows — what `MODE() WITHIN GROUP` gave over raw records.
- **`long_context` and the stored factors.** Each row prices by its own
  meter at the input/output pair and the three cache factors its records
  stored, 0 standing for none. A flat row has none; a legacy long-context
  row has no pair, which `/api/dashboard` serves as NULL and the browser
  prices at the global defaults; a row whose band omits a cache factor has
  none for it, which `/api/dashboard` leaves out and the browser prices at
  the row's input factor, each as the read-time fold does. So a re-derived
  breakdown reconciles with `cost_usd` (SV-DATED-RATES); a row summed
  across both meters, a model's bands, or records stored at different
  factors could not.
- **`provider`** (`''` when none): one model prices differently per host or tier
  (SV-PROVIDER-RATES).
- **`first_ts`/`last_ts`.** Burn-rate span `MAX(last_ts) - MIN(first_ts)`
  composes; a stored duration would not.
- **`max_output_tokens`, `max_cache_creation_tokens`, `max_cache_read_tokens`.**
  The ten largest requests stand in the ten rows with the largest maxima, so
  `/api/cache` reads only those rows' hours from `records`.

Only pure sums/counts/min/max may be served from it. **PERCENTILE_CONT
does not compose**, so `response_sizes` reads `response_size_rollup` at a
stored width (`window.Window.stored`), serving the first in-range bucket whole
as the latency panels do, and is a live pass over `records` at any other
width.

The rollup is valid only for display buckets ≥ 1 hour: `/api/dashboard`
uses it when `bucket_s >= 3600`, otherwise a live subquery with the same
column names, so both paths share one query set. The 24h view (5-minute
buckets) is live.

It is derived state: anything mutating `records` or `records_price`
outside ingest must rebuild or clear it. Its totals (requests, tokens,
cost, distinct sessions) equal the aggregate over those two tables — keep
that true. A group whose records have no price row costs 0 here, in
`ctx_cost_rollup` and in `agent_rollup`.

`ctx_cost_rollup`, grain `(hour, project_id, model, ctx_bucket)` holding
`requests`, `total_tokens` and `cost_usd`, serves cost-by-context:
`usage_rollup` sums tokens per (session, hour, model), destroying the
per-call window size the x-axis needs. Its columns are pure sums.
`total_tokens` drives the panel's tokens variant — the only measure a
free lane has.

A cost panel is hidden when the range cost nothing, never drawn as
zeros: Cost by Model, Cost by Agent Type, Cost by Context Size, Token
Breakdown's cost half, the total-cost card and the heatmap's cost
metric. Their tokens counterparts always show.

Its bucket edges (`constants.CTX_BUCKET_WIDTH` / `CTX_BUCKET_MAX`) are
baked into stored rows like `LATENCY_BUCKETS`: changing either needs a
rollup rebuild, not a `PARSER_VERSION` bump. The context size of a request is
that of its largest call: `records.ctx_input`, or the stored
`fresh + cache_creation + cache_read` where that is NULL.

`records` cascades from `files`, `files` from `projects`. Reparse is
idempotent: deleting a file's `records` and re-ingesting leaves the
table byte-identical.

## The first boot of this build over an existing DB re-keys every file (SV-REKEY-CUTOVER)

The first boot of this build over any database from an earlier build
re-keys stored identity from the bare object key to
`<bucket>/<object-key>`, whatever `CLAUDIT_R2_BUCKET` says, deleting and
re-inserting each row. Adding a bucket on an already-migrated deploy
re-keys nothing. It is one-time and converging, with windows that close
when the first clean run finishes — run it off-peak and watch `/health`:

- (a) during the run, new rows (default canonical) and unswept old rows
  are both canonical, so reads double-count; kimi-code and legacy tool
  ids are `file_key`-scoped and cannot dedup at all.
- (b) a fatal mid-run keeps the double-count until the next clean run.
- (c) a transcript or sidecar request for an unswept old row errors
  (its key names an unconfigured bucket).
- (d) a per-object fetch failure drops that file's rows until the next
  hourly run.

A fresh DB has none of these.
