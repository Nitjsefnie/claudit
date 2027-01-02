# Privacy: exporting and erasing one person's data

This is an operator runbook for a self-hosted claudit deployment. It
documents the mechanism — which stores hold a person's data, how to
export it, how to erase it — as procedure, not legal advice. Whether an
erasure or access request legally applies to you depends on your
jurisdiction and role; ask a specialist. There is no self-service UI:
every step below is an operator action against the bucket, the
databases or the service.

## Third-party requests

The dashboard loads React, ReactDOM and Babel from this server's `/vendor/`
paths. The browser keeps the page's compiled scripts, and no usage data, in its
Cache Storage. Its Google Fonts stylesheet and font files still load from
fonts.googleapis.com and fonts.gstatic.com. The sign-in page loads nothing
off-site.

## How a person appears in the data

Nothing in the schema names a person. Two identifiers matter:

- **Account data** is keyed by the numeric `user_id` of the external
  auth DB's `users` table (the id a person signs in with). Two tables of
  the app DB carry that id: `user_session` and `web_metrics`.
- **Transcript data** is keyed by project and session, never by user:
  `projects.project_id` is the slug of the project's directory path
  (every non-alphanumeric character replaced by `-`, so a POSIX slug
  starts with `-`) and `files.session_id` is the session id from the
  object key. A Windows slug (`c--users-subject-example-app`) is stored
  in lowercase, while its object keys keep the case of the path
  (`C--Users-Subject-Example-app`), so the lookups below ignore case.
  Directory paths commonly embed a username
  (`-home-subject-example-app`), which is how you find one person's
  projects. Only the Claude layout carries the slug in its object
  keys; the lane layout's keys are hash-segmented
  (`sessions/<hash>/...`), and the slug comes from the path named in
  the lane project's `project.json` marker at ingest time.

The link between an account and its transcripts is an operational fact
(the operator knows whose machine wrote which sessions), not something
the database stores. Establish it first; every step below depends on
it.

## Inventory: where a person's data can live

| Store | What it holds | Erase route |
|---|---|---|
| R2 bucket objects | The transcripts themselves, with the full message text | Operator deletes the objects (no delete API in the app) |
| Disk blob cache (the directory `CLAUDIT_R2_BLOB_CACHE` names; off unless set) | Raw bytes of the transcripts an ingest fetched, with the full message text, one file per object version under a hashed name; the least recently read go to hold it to its size cap, during a run too (`CLAUDIT_R2_BLOB_CACHE_MAX_BYTES`, 4 GiB by default) | Orphan sweep for the version the deleted row named; operator empties the directory for the others (step 3 below) |
| `projects`, `files`, `records`, `records_price`, `tool_uses`, `api_errors` (app DB) | Parsed rows derived from those transcripts, including stored-only `records.generation_s` and `records.output_tokens_per_s`; cascade from `projects` → `files` → `records`/`tool_uses`/`api_errors`, and from `records` → `records_price` | Ingest orphan sweep, after the objects are gone |
| `sessions` (app DB) | One row per project and session id. Cascades from `projects` only, so the rows outlive the files where an alias has folded them under a project that survives | Dropped with the project; otherwise operator `DELETE` after the ingest (step 3 below) |
| `dim_agent_type`, `dim_tool_name`, `dim_agent_model` (app DB) | One row per agent type, tool name and requested agent model seen in any transcript; other tables point at it by id. An agent, an MCP tool or a model can carry a name a person chose | Operator `DELETE` of the labels no row uses, after the ingest (step 3 below) |
| `dim_model`, `dim_provider`, `dim_error_kind`, `dim_api_error_kind`, `dim_stop_reason`, `dim_effort`, `dim_cli_version`, `dim_pricing_version`, `dim_rate_fingerprint` (app DB) | The same for models, providers, tool and API error kinds, stop reasons, effort levels, client versions and the rate stamps of a cost | The labels stay (step 3 below says why) |
| `lane_markers` (app DB) | The directory path each lane project marker named | Dropped when the marker object leaves the bucket and an ingest runs |
| Derived rollups (`usage_rollup`, `tool_rollup`, `tool_error_rollup`, `api_error_rollup`, `dispatch_rollup`, `dispatch_brief_rollup`, `ctx_cost_rollup`, `agent_rollup`, `context_impact_rollup`, `latency_rollup`, `response_size_rollup`) | Pre-summed aggregates rebuilt from `records`/`records_price`/`files`/`tool_uses`/`api_errors` at every ingest; `context_impact_rollup` names the files read or loaded | Automatic: rebuilt from what remains after the sweep |
| `ingest_runs`, `ingest_derived_state`, `schema_stamp` (app DB) | Run metadata — trigger, counts, a count-only error summary — and the stamp of the applied schema. No transcript content | Nothing to erase |
| `suppressed_models`, `project_aliases` (app DB) | Operator config, ships empty. The pattern and fold target of a `project_aliases` row can carry a person's slug, and its note, the operator's free text, can name a person | Operator `DELETE` of the alias rows whose pattern matches the slug or whose fold target is the slug (step 4 below). A name in a note goes when the operator clears the note: see [What erasing such a mention takes](#what-erasing-such-a-mention-takes) |
| `user_session` (app DB) | Per-user session secret, generation counter, credential fingerprint | Operator `DELETE` (step 7 below) |
| `web_metrics` (app DB) | One row per page-performance beacon a browser sent: the time, the signed-in `user_id` (0 for every guest), the metric, part, region and phase measured, and the value. No project, session or URL | Operator `DELETE` (step 7 below); otherwise each ingest that completes its rebuild deletes the rows older than 54 hours |
| `web_metrics_rollup` (app DB) | Count, p50, p75 and total of those beacons per time bucket, over all users together. No `user_id`. Kept indefinitely | Nothing to erase: no row names a person |
| `opened_range` (app DB) | The time any request last named each range preset of the dashboard, over all users together | Nothing to erase: no row names a person |
| `limit_reading` (app DB) | What the file `CLAUDIT_LIMITS_FILE` names said about each account's subscription limit: the account's name as the operator's tool writes it, the share used, when it was read and when it resets. Empty without the setting. Kept indefinitely | Operator `DELETE` (step 7 below) |
| External auth DB `users` | `user_id` + `config` JSONB holding the PBKDF2 `web_password_hash` and `web_password_salt`. Read-only to claudit | Deleted by your user-management process, outside this app |
| In-process caches | Raw transcript bytes (LRU keyed by etag); API responses, which beside the statistics hold project names, session ids, the file paths of `/api/context-impact` and the error text `/api/api-errors` and `/api/tool-error-rate` quote; short-lived login-rate-limit and auth-config entries | Orphan sweep (transcript LRU), 60 s / 5 min expiry (login and auth entries), process restart (everything). An ingest only marks an API response stale: see [What legitimately survives](#what-legitimately-survives) |
| Server and proxy logs, backups | Request lines (journald for the service, nginx access logs, Cloudflare edge), DB and bucket backups | Operator policy — outside this repo |

The databases hold statistics and metadata, not message text — with a
few deliberate fragments. `tool_uses.error_text` (the leading 200
characters of a failed tool result), `tool_uses.read_targets` /
`write_targets` (file paths a call named), `tool_uses.dispatch_name`
(the name a dispatch gave its agent) and, for an API error of a kind
claudit does not recognise, `api_errors.error_text` (the leading 200
characters of its message) with its `api_errors.error`, `api_error`,
`api_error_status` and `api_error_type` values cascade away with their
`files` row; `files.start_cwd` (the directory a transcript started in) and
`files.instruction_paths` (the instruction files it loaded) are columns
of that row and go with it; `context_impact_rollup.path_key` (the paths
of files read or loaded, relative to the start directory where they lie
under it) is rebuilt from the remaining rows at the next ingest;
`projects.project_id` / `display_name` (the directory-path slug and, for
a lane project, the path itself as the display name) go when the emptied
project row is dropped; and `lane_markers.path` (the directory path a
lane project marker named) goes when the marker object leaves the
bucket.

## Collection switch inventory

The `CLAUDIT_COLLECT_*` switches govern optional parsed data in the app
database. They are read at process startup; after a restart, the next
successful ingest sets the listed columns to SQL `NULL` when a group is OFF; the
API errors are a table of their own, and OFF deletes its rows. Optional rollups
listed below are emptied and stop rebuilding. Existing values remain until that
ingest runs.

The stored disabled-key stamp joins etag and the parser-version floor of the
file's format in the reparse decision, so unchanged transcripts are reparsed
when a collection switch flips in either direction. Reenabling refills the
fields from the source. Historical
NULL stamps mean all ON and alone cause no reparse. A stored parser version
newer than the running binary still blocks rewriting that file on rollback.
The collection policy also joins the derived-state fingerprint: a flip forces
a full rebuild, and disabled rollup tables are cleared globally even when no
file is queued. Display switches do not affect this collection lifecycle.

Each file's rows and actual parse-policy stamp commit together. A failed fetch,
parse or persistence transaction keeps the previous rows and stamp for retry;
other files can converge in the same run. Thus a run reporting failed files
cannot prove every historical value has cleared. Failed or aborted runs leave
the derived-state marker incomplete; the next clean ingest retries stale files
and rebuilds fully. Inspect the ingest failure summary before treating a policy
transition as complete.

| Environment switch | Stored fields set to `NULL` when OFF | Optional rollups emptied and not rebuilt |
|---|---|---|
| `CLAUDIT_COLLECT_TURN_CONTEXT` | `records.turn_flags`, `records.turn_tool_results`, `records.cli_version_id` | None |
| `CLAUDIT_COLLECT_REQUEST_METADATA` | `records.stop_reason_id`, `records.effort_id` | None |
| `CLAUDIT_COLLECT_CACHE_WRITE_TOKENS` | `records.cache_write_tokens` | None |
| `CLAUDIT_COLLECT_CONTEXT_INTAKE` | `tool_uses.result_chars`, `tool_uses.read_kind`, `tool_uses.read_targets`, `tool_uses.write_targets`, `tool_uses.is_reread`, `files.start_cwd`, `files.instruction_lines`, `files.instruction_until`, `files.instruction_paths`, `files.instruction_chars` | `context_impact_rollup` |
| `CLAUDIT_COLLECT_ERROR_TEXT` | `tool_uses.error_text` | None |
| `CLAUDIT_COLLECT_FILE_EXTRAS` | `files.models`, `files.prompt_count`, `files.turn_count` | None |
| `CLAUDIT_COLLECT_TOOL_ERROR_KINDS` | `tool_uses.error_kind_id` | `tool_error_rollup` |
| `CLAUDIT_COLLECT_DISPATCH_ANALYTICS` | `tool_uses.agent_model_id`, `tool_uses.dispatch_prompt_chars`, `tool_uses.dispatch_brief_ref` | `dispatch_rollup`, `dispatch_brief_rollup` |
| `CLAUDIT_COLLECT_GENERATION_SPEED` | `records.generation_s`, `records.output_tokens_per_s` (all formats; backend parser only, stored only) | None |
| `CLAUDIT_COLLECT_NOOP_COMMANDS` | `tool_uses.is_noop` (Claude format; backend parser only, stored only) | None |
| `CLAUDIT_COLLECT_API_ERRORS` | None; every row of `api_errors` is deleted (Claude and kimi-code formats; backend parser only) | `api_error_rollup` |

A column ending in `_id` points into the `dim_*` table of its name
(`records.effort_id` into `dim_effort`). OFF clears the column; the label
stays in the `dim_*` table.

Each group defaults ON independently. Parser callers pass the resolved policy
explicitly; OFF avoids independent analysis work, while values required for
retained decisions still exist internally. In particular, full failure text
and classification settle churn before optional error storage is masked.
`files.prompt_ts` and the parallel `files.ctx_ts`, `ctx_line`, `ctx_input`,
`ctx_output` arrays remain collected when file extras are
OFF; billing tokens, request/tool identities, latency and `is_error` remain.
`files.collection_flags` stores the sorted disabled keys for a file's parse;
NULL or an empty array means all ON, including future default-ON groups.
The code-owned parser version remains separate from this policy metadata.

These switches do not redact or delete transcript objects in R2 or raw bytes in
the disk blob cache. `tool_uses.agent_type_id`, `tool_uses.dispatch_name`,
`files.agent_type`, and `files.teammate_name` remain stored as role and name
identities; collection switches do not disable billing inputs or identities.

## Exporting one person's data

### Find their projects and sessions

```sql
-- Candidate projects. The slug replaces every non-alphanumeric
-- character of the directory path with '-', so /home/subject.example/app
-- is stored as -home-subject-example-app: search the SLUG form here
-- ('subject-example'), not the raw path form ('subject.example') — a
-- dot is a literal in a LIKE pattern and matches nothing on the slug.
-- display_name carries the raw directory path for a lane project, so
-- search the raw form there too. Both arms return candidates to
-- confirm by eye, not exact ids.
SELECT project_id, display_name, first_seen_at, last_seen_at
FROM projects
WHERE project_id ILIKE '%subject-example%'
   OR display_name ILIKE '%subject.example%';

-- Their files by OBJECT KEY, which keeps the directory slug even when
-- an operator alias has folded the person's project under a shared
-- project id (the fold re-keys rows, never the bucket objects).
-- Claude-layout keys embed the slug; lane keys are hash-segmented and
-- are found through the marker query in the erasure section instead.
SELECT file_key, project_id, session_id, is_main
FROM files WHERE file_key ILIKE '%subject-example%';

-- Operator aliases fold one project's rows under another project id.
-- Check every slug the person's directory paths produce (replace every
-- non-alphanumeric character with '-'): a row whose PATTERN matches a
-- slug is what folded that project, and its target id is where the
-- files now sit; a row whose target IS the person's slug folds other
-- projects onto them. There may be no projects row for a folded slug
-- at all; the object-key query above still finds the files themselves.
-- A row found only by its NOTE does not fold this slug, but the
-- operator's remark on it may name the person. A note is free text, so
-- search it for whatever names them (here the raw path form) and
-- confirm the hit by eye.
SELECT pattern, project_id, note
FROM project_aliases
WHERE '<project-slug>' ILIKE pattern OR project_id ILIKE '<project-slug>'
   OR note ILIKE '%subject.example%';
```

### Export the transcripts

Two routes; the first needs no claudit access at all:

- **Straight from the bucket.** Fetch the objects under the person's
  prefixes with any S3 client (`aws s3 cp`, `rclone copy`, the
  `wrangler r2 object get` commands), using the object keys from the
  `file_key` column minus the leading `<bucket>/` segment. Objects may
  be xz-compressed (`*.jsonl.xz`); the plain JSONL is inside.
- **Through the app.** `GET /api/sessions/{session_id}/transcript`
  returns a session's main transcript, and
  `GET /api/sessions/{session_id}/sidecar?path=<name>` fetches any file
  beside it — a subagent transcript (`subagents/agent-<id>.jsonl`) or
  its meta sidecar. Both require a signed-in non-guest session (a
  guest is refused on `/api/sessions*`). Subagent transcripts share the
  session id and sit in `files` as their own rows with
  `is_main = FALSE`.

This lists every file of a session, its subagent transcripts included:

```sql
SELECT file_key FROM files WHERE session_id = '<session-id>';
```

### Export the derived rows

`records`, `tool_uses` and `api_errors` name their file by `file_id`,
and their model, tool and error kind by an id into a `dim_*` table; the
cost of a record is in `records_price`, beside the rate version and the
long-context factors it came from, which are not exported. The commands
join the rest back, so each exported row carries its `file_key` and
readable values:

```sql
\copy (SELECT * FROM files WHERE file_key LIKE '<file-key-prefix>/%') TO 'files.csv' CSV HEADER
\copy (SELECT file_key, m.value AS model, p.cost_usd, r.* FROM records r JOIN files USING (file_id) JOIN dim_model m ON m.id = r.model_id LEFT JOIN records_price p USING (file_id, line_num) WHERE file_key LIKE '<file-key-prefix>/%') TO 'records.csv' CSV HEADER
\copy (SELECT file_key, n.value AS tool_name, k.value AS error_kind, t.* FROM tool_uses t JOIN files USING (file_id) JOIN dim_tool_name n ON n.id = t.tool_name_id LEFT JOIN dim_error_kind k ON k.id = t.error_kind_id WHERE file_key LIKE '<file-key-prefix>/%') TO 'tool_uses.csv' CSV HEADER
\copy (SELECT file_key, k.value AS api_error_kind, e.* FROM api_errors e JOIN files USING (file_id) JOIN dim_api_error_kind k ON k.id = e.api_error_kind_id WHERE file_key LIKE '<file-key-prefix>/%') TO 'api_errors.csv' CSV HEADER
```

The other dimension ids (`provider_id`, `effort_id`, `agent_type_id` and
so on) resolve the same way, each through the `dim_*` table of its name.

`<file-key-prefix>` is the start of the person's object keys. For a
Claude-layout project that is the bucket and the directory slug, in the
case the object-key query shows (`<bucket>/-home-subject-example-app`).
For a lane project it is `<bucket>/sessions/<hash>`, from the marker
query in the erasure section (lane keys are hash-segmented, so a
slug-shaped pattern would match none of them). The prefix selects the
person's files wherever an alias has put them. A `project_id` filter
would miss the folded ones and, under a shared project id, take other
people's. Run the commands once per prefix, each time in a new
directory, because they overwrite their CSV files.

The page-performance rows are keyed by the person, and the readings of
subscription limits by an account name that can name them, not by a file:

```sql
\copy (SELECT * FROM web_metrics WHERE user_id = <user-id>) TO 'web_metrics.csv' CSV HEADER
\copy (SELECT * FROM limit_reading WHERE account ILIKE '%subject.example%') TO 'limit_reading.csv' CSV HEADER
```

The rollups are not exported separately: the transcript rollups are pure
recombinations of
`records`/`records_price`/`tool_uses`/`api_errors`/`files`, and
`web_metrics_rollup` names no user. Run `psql` against the app DB
(`CLAUDIT_DATABASE_URL_VIZ` in the service's environment).

## Erasing one person's data

Do the steps in order. Steps 1–5 erase the transcript data and the
config rows naming the person; steps 6–7 erase the account data and
the page-performance rows stored under the same `user_id`.

### 1. Delete their objects from every configured bucket

Delete every object under the person's prefixes — transcripts,
subagent files, sidecars — in **every** bucket named in `CLAUDIT_R2_BUCKET`
(a deploy may serve several, joined by `+`). The prefixes come from the
export section's object-key query: `files.file_key` keeps the directory
slug even when an alias has folded the person's project under a shared
project id, so the keys are the fold-proof inventory of their objects.
For a lane project, also delete its `sessions/<hash>/project.json`
marker object: lane bucket keys are hash-segmented, so the marker sits
under no slug-derivable prefix, and the hash segment prefixes every
object of that lane project (`sessions/<hash>/...`). Find the exact
key from the path the marker named:

```sql
SELECT marker_key FROM lane_markers WHERE path ILIKE '%subject.example%';
```

(Claude-layout projects have no marker objects.) The marker key names
the lane project's whole subtree: from
`<bucket>/sessions/<hash>/project.json`, delete everything under
`<bucket>/sessions/<hash>/` — wire files, subagent transcripts,
sidecars, the marker. This is also the route for a lane project an
alias has folded under a shared project id: the hash-segmented keys
carry no slug, but the marker still names the person's path. claudit
has no delete API and never writes to the bucket, so this is an
operator action in the bucket itself. Deleting an object does not by
itself remove its database rows — they persist until the sweep — so
run step 2 promptly after step 1.

### 2. Run an ingest so the orphan sweep cascades the rows

```bash
curl -X POST http://127.0.0.1:8000/admin/ingest \
  -H "X-Admin-Token: $CLAUDIT_ADMIN_TOKEN" \
  -H "Origin: http://127.0.0.1:8000"
```

The steps after this one rely on a **complete run**: one in which the
sweep and the rebuild of the rollups both ran to the end. Read the
response before going on. The run is complete if `error` is `null`. It
is also complete if `error` only says how many objects failed (`2 objects
failed after retries`): the next ingest tries those again, and everything
else was done. It is not complete, so start another one, if the response
says

- `"skipped": true`: no ingest ran, because another one was still
  running or the service was stopping;
- any other `error`, the name of an exception or `aborted: …`: the run
  may have stopped before the rollups were rebuilt, and then they still
  name the person.

A `vacuum_warning` changes nothing here. Restarting the service also
kicks a fresh ingest; `/health` shows its `error` under `last_ingest`
once `ingest_running` is `false`.

The run lists every configured bucket, and the orphan sweep deletes
every `files` row whose bucket-qualified key the listing did not show.
The foreign keys cascade (`records`, `tool_uses` and `api_errors` reference
`files`, `records_price` references `records`) and emptied `projects` rows are
dropped. The bytes cached under each deleted row's key and `r2_etag`
leave the in-process transcript cache and the disk blob cache. The
transcript rollups are then rebuilt from what remains.

### 3. Delete what the sweep leaves behind

**Session ids.** The sweep leaves `sessions` alone: a row there goes only
with its project. Where an alias had folded the person's files under a
project that survives, their session ids are still listed under it.
Delete every session row that no stored file names:

```sql
DELETE FROM sessions AS s
WHERE NOT EXISTS (SELECT 1 FROM files AS f JOIN projects AS p USING (project_id)
                  WHERE p.proj_id = s.proj_id AND f.session_id = s.session_id);
```

No later ingest brings them back: it adds session rows only for the
files it has stored.

**Labels.** An agent type, a tool name or an agent model that only their
transcripts used is still in its `dim_*` table. Wait until `/health`
shows `"ingest_running": false`: a file being stored while its label goes
would keep an id that no longer names anything, and the database does not
refuse that. Then delete the labels that no file, no tool call and no
rollup uses; id 0 is the reserved empty label:

```sql
DELETE FROM dim_agent_type
WHERE id <> 0 AND value NOT IN (SELECT agent_type FROM files)
  AND id NOT IN (SELECT agent_type_id FROM tool_uses WHERE agent_type_id IS NOT NULL
                 UNION SELECT agent_type_id FROM agent_rollup
                 UNION SELECT agent_type_id FROM dispatch_rollup
                 UNION SELECT agent_type_id FROM dispatch_brief_rollup);
DELETE FROM dim_agent_model
WHERE id <> 0
  AND id NOT IN (SELECT agent_model_id FROM tool_uses WHERE agent_model_id IS NOT NULL
                 UNION SELECT agent_model_id FROM dispatch_rollup);
DELETE FROM dim_tool_name
WHERE id NOT IN (SELECT tool_name_id FROM tool_uses
                 UNION SELECT tool_name_id FROM tool_rollup
                 UNION SELECT tool_name_id FROM tool_error_rollup);
```

The rollups take their labels from `files` and `tool_uses`, so after a
complete run they use no other. A label that a rollup still holds stays,
and step 5 counts it.

The other `dim_*` tables keep their labels. `dim_error_kind` and
`dim_api_error_kind` hold fixed words of the parser, and
`dim_pricing_version` and `dim_rate_fingerprint` hold claudit's own
version numbers and hashes. The models, providers, stop reasons, effort
levels and client versions are what the API or the client wrote into the
transcript, shared by everyone who uses the same ones. The exception is
a model that somebody named after a person. Once `/health` shows no
running ingest, this deletes its label, unless a row still uses it:

```sql
DELETE FROM dim_model
WHERE id <> 0 AND value = '<model>'
  AND id NOT IN (SELECT model_id FROM records
                 UNION SELECT model_id FROM tool_uses WHERE model_id IS NOT NULL
                 UNION SELECT model_id FROM usage_rollup
                 UNION SELECT model_id FROM tool_rollup
                 UNION SELECT model_id FROM tool_error_rollup
                 UNION SELECT model_id FROM ctx_cost_rollup
                 UNION SELECT model_id FROM agent_rollup
                 UNION SELECT model_id FROM latency_rollup
                 UNION SELECT model_id FROM response_size_rollup);
```

If it deletes nothing, no label has that name or a row still uses it.

**Cached transcript versions.** Skip this only if the service has never
set `CLAUDIT_R2_BLOB_CACHE`: a directory it used before still holds its
transcripts. The sweep removed the one version of each file that its row
named, and only from the cache the service uses now. A transcript that
grew or was edited has an entry for each earlier version too, and a file
that was fetched but failed to parse has an entry and no row. Run this
with the variable set to the directory the service uses, and again for
each directory it used before:

```bash
find "${CLAUDIT_R2_BLOB_CACHE:?not set}/" -mindepth 2 -maxdepth 2 -type f -delete
```

The command refuses an unset or empty variable, and it deletes files only
at the depth where the cache keeps its entries. Nothing is lost: an
ingest that needs an object again fetches it from the bucket.

### 4. Remove the config rows naming them

`project_aliases` can fold the person's directories — as the pattern
that matched their slug and/or as a fold target. A pattern stores
wildcards where the slug had separators, so substring-searching it for
the slug finds nothing; test the slug AGAINST the pattern, which is
the fold's own matching rule. That rule is case-sensitive, so
`<project-slug>` is the slug in its stored form: a Windows slug in
lowercase, any other in the case of its path. The pattern is itself
personal data, and so is a note that names the person. The `DELETE` below
removes only the rows that match the slug in its stored form. The alias
query of [the export section](#find-their-projects-and-sessions) also
lists a row that matches it only in another case or is found only by its
note. If the note of any row the `DELETE` leaves names the person, clear
it as [What erasing such a mention takes](#what-erasing-such-a-mention-takes)
says. Run this once per slug of theirs:

```sql
DELETE FROM project_aliases
WHERE '<project-slug>' LIKE pattern OR project_id = '<project-slug>';
```

A broad pattern (`-home-%`) folds other people's directories too. Look
at the rows with the alias query of the export section first, and add
such a pattern again after step 5, or the others' new files stop being
folded.

(The next ingest takes a full derived rebuild over the alias-table
change; harmless, since the person's rows are already gone. Deleting a
row whose TARGET was the person's slug also un-folds, on later ingests
or reparses, files other aliases had folded onto them — their project
attribution moves back toward their own slugs; no data is deleted.)

### 5. Verify nothing remains

```sql
-- Every number must be 0; for projects, lane_markers and
-- project_aliases see below the block.
-- <prefix> is each bucket-qualified prefix you deleted in step 1
-- (e.g. <bucket>/-home-subject-example-app, or <bucket>/sessions/<hash>
-- for a lane project), one run per prefix.
-- The proof keys off what was actually deleted, not off the find
-- queries — an alias fold can hide a person's rows from those.
SELECT
  (SELECT count(*) FROM files WHERE file_key LIKE '<prefix>/%') AS files,
  (SELECT count(*) FROM records JOIN files USING (file_id)
   WHERE file_key LIKE '<prefix>/%') AS records,
  (SELECT count(*) FROM tool_uses JOIN files USING (file_id)
   WHERE file_key LIKE '<prefix>/%') AS tool_uses;

SELECT count(*) FROM projects
WHERE project_id ILIKE '%subject-example%' OR display_name ILIKE '%subject.example%';
SELECT count(*) FROM lane_markers WHERE path ILIKE '%subject.example%';
SELECT count(*) FROM project_aliases
WHERE '<project-slug>' ILIKE pattern OR project_id ILIKE '<project-slug>';

-- Session rows no stored file names, whoever they belonged to.
SELECT count(*) FROM sessions AS s
WHERE NOT EXISTS (SELECT 1 FROM files AS f JOIN projects AS p USING (project_id)
                  WHERE p.proj_id = s.proj_id AND f.session_id = s.session_id);

-- Labels no file and no tool call uses, whoever they belonged to.
SELECT
  (SELECT count(*) FROM dim_agent_type
   WHERE id <> 0 AND value NOT IN (SELECT agent_type FROM files)
     AND id NOT IN (SELECT agent_type_id FROM tool_uses WHERE agent_type_id IS NOT NULL)) AS agent_types,
  (SELECT count(*) FROM dim_agent_model
   WHERE id <> 0
     AND id NOT IN (SELECT agent_model_id FROM tool_uses WHERE agent_model_id IS NOT NULL)) AS agent_models,
  (SELECT count(*) FROM dim_tool_name
   WHERE id NOT IN (SELECT tool_name_id FROM tool_uses)) AS tool_names;
```

The numbers prove something only after a complete run (step 2). After
one that stopped early they can all be 0 while a rollup still names the
person, because the rollups are rebuilt last. `records`,
`records_price`, `tool_uses` and `api_errors` cannot outlive `files`
(the FKs cascade). If only the `sessions` number or a label number is
above 0, run the `DELETE`s of step 3 again. A label number that stays
above 0 counts a label that a rollup still holds: go back to step 2.

The `projects` and `lane_markers` numbers also count somebody else's
project that is named after the person, and the `projects` number also
one that an alias folded onto theirs; the section on a person in other
people's transcripts says what removes that name.

The `project_aliases` number looks at patterns and fold targets only, so
it can be 0 while a note still names the person (step 4 says where to
find one). It ignores case, unlike the `DELETE` of step 4, so a row it
still finds matches the slug only in another case. The directory of
somebody else can have the same name in another case: look at the row
with the alias query, and only if it is the person's, delete it by its
exact pattern. That query also lists an alias found only by its note,
which this number does not count.

### 6. Delete the user in the external auth DB

The `users` table is managed by your user-management process, outside
this application (claudit holds only a read-only connection to it).
Delete the user's row there **before** touching `user_session`: while
the auth user exists, a sign-in writes a fresh `user_session` row, so
deleting the session rows first leaves a surviving row behind if
anyone signs in between the two steps. With the auth user gone, no new
sign-in can succeed (every credential lookup fails), and any session
that somehow still resolves fails within about 60 seconds: session
resolution rechecks the stored credential fingerprint against the auth
DB through a 60-second cache, and a deleted or changed credential no
longer matches.

### 7. Delete their session, page-performance and limit rows

```sql
DELETE FROM user_session WHERE user_id = <user-id>;
DELETE FROM web_metrics WHERE user_id = <user-id>;
SELECT count(*) FROM user_session WHERE user_id = <user-id>;  -- must return 0
SELECT count(*) FROM web_metrics WHERE user_id = <user-id>;   -- must return 0
DELETE FROM limit_reading WHERE account ILIKE '%subject.example%';
SELECT count(*) FROM limit_reading WHERE account ILIKE '%subject.example%';   -- must return 0
```

The first `DELETE` invalidates their cookies immediately (session
resolution finds no row) and removes the stored secret, generation
counter and credential fingerprint. From then on no new request resolves
to that `user_id`. A beacon request already under way can still store
its rows after the second `DELETE`, so run the block again a minute
later. Beacons left in place would stay until an ingest completes its
rebuild more than 54 hours after they were sent. Guests have no row in
`user_session` — their sessions are signed with a per-process secret and
die on restart — and their beacons all carry `user_id` 0, which names
nobody.

### 8. Logs and backups

Access logs (journald for the service unit, nginx access logs, the
Cloudflare edge) can carry the transcript URLs a browser or API client
requested, and backups of the app DB, the auth DB and the buckets carry
pre-erasure copies. Both are operator-managed and outside this
repository: apply your retention and backup-rotation policy to them.

## A person who only appears inside other people's transcripts

Someone who never signed in can still appear inside sessions other
people wrote: their name or address in message text (which is in the
bucket objects, not in the databases), in `tool_uses.error_text` (the
leading 200 characters of a failed tool result), in
`api_errors.error_text`, `error`, `api_error`, `api_error_status` or
`api_error_type` (the message and the fields of an API error claudit
does not recognise), in `tool_uses.read_targets` / `write_targets` (the
file paths a call named), in `tool_uses.dispatch_name` (the name a
dispatch gave its agent), in `files.teammate_name` (a named teammate's
marking), in `files.start_cwd` and `files.instruction_paths` (the
directory a transcript started in and the instruction files it loaded),
in `files.agent_type` and the labels of `dim_agent_type`,
`dim_agent_model` and `dim_tool_name` (an agent, a model or a tool named
after them), in `context_impact_rollup.path_key` (the files a project
read or loaded on a day), in `projects.project_id` / `display_name` and
`lane_markers.path` (the slug and the path of a project directory named
after them), in `files.file_key` (that slug, in the Claude layout;
search it with the object-key query of the export section), or in
`project_aliases.pattern` / `project_id` / `note` (an alias that folds
such a project or folds others onto it, and the operator's remark on an
alias). None of it is keyed by a user id, and the per-person steps
above, which erase the person's own projects and account, leave it in
place. Find it by content:

```sql
-- Mentions in the database fragments. The needle is whatever
-- identifies the person (here a hypothetical third.person address and
-- their notes directory). All of these return candidates, not exact
-- matches: confirm a project, marker or alias by the name it shows, any
-- other hit by opening the transcript.
SELECT file_key, line_num, idx, k.value AS error_kind, error_text
FROM tool_uses JOIN files USING (file_id)
LEFT JOIN dim_error_kind AS k ON k.id = error_kind_id
WHERE error_text LIKE '%third.person%';

SELECT file_key, line_num, error, api_error, api_error_status, api_error_type, error_text
FROM api_errors JOIN files USING (file_id)
WHERE concat_ws(' ', error, api_error, api_error_status, api_error_type, error_text) LIKE '%third.person%';

SELECT file_key, line_num, idx, read_targets, write_targets
FROM tool_uses JOIN files USING (file_id)
WHERE EXISTS (SELECT 1 FROM unnest(read_targets) AS r(t)
              WHERE t LIKE '%third.person%')
   OR EXISTS (SELECT 1 FROM unnest(write_targets) AS w(t)
              WHERE t LIKE '%third.person%');

SELECT file_key, line_num, idx, dispatch_name
FROM tool_uses JOIN files USING (file_id)
WHERE dispatch_name LIKE '%third.person%';

SELECT file_key, session_id, teammate_name
FROM files WHERE teammate_name LIKE '%third.person%';

SELECT file_key, session_id, start_cwd, instruction_paths
FROM files
WHERE start_cwd LIKE '%third.person%'
   OR EXISTS (SELECT 1 FROM unnest(instruction_paths) AS i(p)
              WHERE p LIKE '%third.person%');

-- The files that use an agent type, agent model or tool name.
SELECT DISTINCT file_key, f.agent_type AS ran_as, a.value AS called_agent,
       m.value AS called_model, n.value AS tool_name
FROM files AS f LEFT JOIN tool_uses USING (file_id)
LEFT JOIN dim_agent_type AS a ON a.id = agent_type_id
LEFT JOIN dim_agent_model AS m ON m.id = agent_model_id
LEFT JOIN dim_tool_name AS n ON n.id = tool_name_id
WHERE f.agent_type LIKE '%third.person%' OR a.value LIKE '%third.person%'
   OR m.value LIKE '%third.person%' OR n.value LIKE '%third.person%';

-- A rollup row names its project and day, not a transcript. The
-- transcripts behind it hold the path in tool_uses.read_targets or
-- files.instruction_paths. Day -infinity is the sum over all days.
SELECT p.project_id, c.day, c.path_key
FROM context_impact_rollup AS c JOIN projects AS p USING (proj_id)
WHERE c.path_key LIKE '%third.person%';

-- Projects named after them: the slug form on project_id, the raw form
-- on display_name, as in the export section.
SELECT project_id, display_name
FROM projects
WHERE project_id ILIKE '%third-person%'
   OR display_name ILIKE '%third.person%';

-- A project that an alias folded has no projects row of its own. Its
-- marker still names the path of a lane project; the object-key query of
-- the export section finds a Claude-layout one.
SELECT marker_key, path
FROM lane_markers WHERE path ILIKE '%third.person%';

-- Aliases that fold such a project, fold others onto it, or name the
-- person in their note. A pattern can hold a wildcard where the slug has
-- '-', so search it with one.
SELECT pattern, project_id, note
FROM project_aliases
WHERE pattern ILIKE '%third%person%' OR project_id ILIKE '%third-person%'
   OR note ILIKE '%third.person%';
```

No database holds the message text itself, so an exhaustive search
mirrors the bucket and greps. It reads the transcripts and two kinds of
plain JSON: a subagent's sidecar, which can name a teammate
(`agent-<id>.meta.json` in the Claude layout, `meta.json` in the lane
layout), and a lane project's marker, which names its directory path
(`project.json`, the one name here that ingest does not read as `.xz`).

```bash
aws s3 cp s3://<bucket>/ ./mirror/ --recursive    # or any S3 client
find ./mirror -type f \( -name '*.jsonl' -o -name '*meta.json' -o -name 'project.json' \) \
  -exec grep -l 'third.person' {} +
find ./mirror -type f \( -name '*.jsonl.xz' -o -name '*meta.json.xz' \) \
  -exec sh -c 'xz -dc "$1" | grep -q "third.person" && echo "$1"' _ {} \;
```

Resolve a hit to its host session and project. A marker or a `projects`
row belongs to a whole project and has no `file_key`, so resolve it to
all the files of that project:

```sql
SELECT file_key, session_id, project_id
FROM files WHERE file_key = '<the file_key of a hit>';

-- For the marker <bucket>/sessions/<hash>/project.json.
SELECT file_key, session_id, project_id
FROM files WHERE file_key LIKE '<bucket>/sessions/<hash>/%';

-- For a projects row.
SELECT file_key, session_id, project_id
FROM files WHERE project_id = '<the project_id of a hit>';
```

A lane project with no `project.json` marker that an ingest could read
(some legacy lane sessions) has no stored route from the hash segment
of its keys back to a directory path: the searches above can find its
files by content, but no query attributes them to a person by name.
For those sessions the bucket grep is the only content search, and the
hash prefix of a hit is what names the subtree to erase.

### What erasing such a mention takes

claudit has no transcript-editing feature and this runbook does not
invent one. A mention in a transcript or a sidecar lives inside the host
session's objects, so the options are the operator's:

- **Delete the host session's objects** (steps 1–3 of the erasure
  section, using the host session's own prefixes). This removes the
  mention — and with it the whole host session. The host is a separate
  data subject; whether their consent or cooperation is needed is an
  operational question, not a technical one.
- **Edit the host session's objects** to remove the mention and put
  each object back under the same key. The next ingest sees the
  changed etag and reparses, which replaces the database rows from the
  edited content. Then run step 3 of the erasure section: it removes a
  label that only the edited line used, and the version before the edit
  from the disk blob cache. Edit whole JSONL lines only: the
  parsers skip a malformed line silently, so a broken line quietly
  disappears from the statistics instead of raising an error.

A project named after the person keeps its `projects` row until an ingest
finds no stored file under that id. Remove the name from each place that
gives files the id, aliases last, because a marker or an object key that
still holds the name can bring it back:

- **A lane marker.** Delete the lane project's whole subtree (steps 1–3 of
  the erasure section), or edit the `path` in the marker and put it back
  under the same key, in every bucket that holds it. The next ingest then
  stores the new path in `lane_markers` and moves the project's files to
  the project id that path gives. Deleting only the marker drops its
  `lane_markers` row, but the files keep their project and its name.
- **A Claude-layout object key.** The slug is part of every key, so the
  name stays in the keys and in `files.file_key` until those objects are
  deleted (steps 1–3). An alias that folds the project drops only its
  `projects` row.
- **An alias.** The row is your own configuration. If its note holds the
  name, clear the note whatever else the row holds: a renamed alias keeps
  its note. If its target holds the name, rename the target as below: after
  a mere delete or change of the row, the Claude-layout files it folded
  stay under the old id until they are parsed again. If its pattern holds
  the name but its target does not, delete the row.

To rename an alias target, choose an id that names nobody and that no
project uses, because the fold would merge the two projects and deleting
the aliases does not split them again. Fold the old id into it as well:

```sql
UPDATE project_aliases SET project_id = '<neutral-id>'
WHERE project_id = '<alias-target>';
INSERT INTO project_aliases (pattern, project_id)
VALUES ('<alias-target>', '<neutral-id>') ON CONFLICT DO NOTHING;
```

After a complete run (step 2 of the erasure section), delete the
temporary alias, and in the same way each renamed alias whose pattern
holds the name too:

```sql
DELETE FROM project_aliases WHERE pattern = '<alias-target>';
```

Most of these change another person's data. Whether erasure of such
mentions is required at all is a question for a specialist; this runbook
only documents where the mentions live, how to find them and what removes
them.

## What legitimately survives

- **Transcript aggregates never outlive their sources.** Every rollup of
  `records`/`records_price`/`files`/`tool_uses`/`api_errors` is
  DELETE+INSERT-rebuilt from them on each ingest, so once the source rows
  are gone the next rebuild cannot contain the person.
- **Page-performance aggregates survive.** `web_metrics_rollup` is kept
  indefinitely. An ingest recomputes a stored time bucket only if the
  bucket starts at or after the oldest beacon still stored, and none if
  no beacon is left. Earlier buckets keep the person's share of the
  count, p50, p75 and total, and nothing ties that share to them: the
  table holds no `user_id`, project or session.
- **Cached API responses, until a restart or a refresh.** The ingest of
  step 2 marks every entry of the in-process response cache stale but
  drops none. Unless `CLAUDIT_WARM_CACHE` is off, it then recomputes the
  unfiltered answers (every project, every model) of the project and
  model lists and of most Overview panels, for the preset ranges a
  request named in the last 14 days. Every other entry stays in memory with no time limit, until newer entries
  push it out: one for the erased project, and any of Cost and Tokens by
  Agent Type, Cost and Tokens by Context Size or the Cache page. The
  next request for the same range and filters is still answered from
  such an entry and starts its recomputation from the rebuilt tables. If
  that fails, the entry stays. Such an answer holds more than old
  totals. It can name the person's project, sessions and files, and to a
  signed-in user `/api/api-errors` quotes the stored text of an
  unrecognised error. Restart the service after step 4 to drop every
  in-process cache outright.
- **Login rate-limit histories** hold user ids, IP addresses and
  timestamps for five-minute windows in process memory and die with
  the process.
- **Mentions in other people's transcripts, project names and aliases
  survive** until you remove them as the previous section describes: the
  per-person steps erase only the person's own projects and account.
- **Logs and backups survive** until your operator policy says
  otherwise (step 8).
