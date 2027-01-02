# PARSER_VERSION history

`PARSER_VERSION` lives in `backend/parser_version.py`, outside the hourly
pricing bot's write surface, and the history of every bump is kept here.
That module is kept dependency-free, like `constants.py`: any module may import it,
and it imports nothing. It lives apart from every other version
constant on purpose: the hourly pricing bot rewrites
`backend/constants.py` to bump `PRICING_VERSION`, and a shared file
would put every parser-version bump in the bot's changed file and
rebase it on the bot's hourly commits. The bot's write surface and
that module are disjoint, pinned by `tests/test_parser_version_home.py`.

## What the constant is

The parse-output schema/semantics version, stored on each file as
`parser_version` beside its `transcript_format`. `REPARSE_FLOORS`, in the
same module, holds per format the version of the last change that could
alter that format's stored rows. Ingest reparses a file whose stored
version is below its format's floor, or whose row records no known format.
This code version invalidates parse output; `files.collection_flags`
separately records the explicit collection policy.

It lives in code, and not in the environment: a parser change and the
reparse it requires must travel in the same commit. Read from `.env`, a
parser change shipped without an operator also editing that file would
leave every stored row at the old semantics with nothing to detect it,
and a deploy that never set the variable would sit forever on the `"1"`
default.

## Bump rule

BUMP `PARSER_VERSION` in the same commit as any change to `parse.py`
semantics or to the set of columns `parse_file()` emits, and set to the new
version the floor of every format whose stored rows the change can alter:
every format that runs through the changed code, and all four for a change
to dispatch, format detection or persist, or for any schema change that
drops, rebuilds or empties a table a reparse refills (`records`,
`records_price`, `tool_uses`, `api_errors`), whichever parser shipped with
it. A floor left behind leaves stale rows with no error. After a rebase
that re-bumps the version, the floors the branch moved go to the new
version too. Each bump also appends its entry to the end of this file,
`- **<version>** (#<pull request>) — what changed`, naming the formats it reparses;
a rebase that re-bumps the version re-numbers the entry. A rate change in
`src/pricing.json` reprices stored records instead of reparsing them: bump
`PRICING_VERSION` in `constants.py` for that.

## Per-version history

- **108** — issue #959: the persist path stores dim FK ids and file_id,
  and the startup migration drops `records`/`tool_uses`; without a bump
  the stored `parser_version` would match and ingest would skip the
  reparse that refills the dropped facts.
- **109** — issue #959 task 7: the migration drops and rebuilds the
  facts again (SMALLINT/INTEGER storage widths, widest-first order,
  `cli_version` as a dim, `read_kind` as boolean) and persist now
  stores empty read/write target arrays as NULL — same reason, same
  fix: the bump is what makes ingest refill what dropped.
- **110** — issue #959 task 8: `records.uuid` becomes the split column
  set (`uuid_col`/`seq`/`fallback`, `backend/uuid_split.py` — the split
  happens at persist, so `parse.py` output is unchanged), and the shape
  guard drops any records still carrying the TEXT uuid. Dropping rows
  alone cannot refill them: `files.parser_version` would still match,
  so the bump is what forces the reparse that restores the dropped
  facts.
- **111** — issue #1023: Bash write targets now include link names,
  touch operands, local rsync destinations, explicit extraction directories,
  curl/wget output files and Python venv directories. Reparse stored calls
  to populate their previously empty write-target arrays. Downloads,
  extraction, rsync and venv creation use the per-call unknown-size churn
  fallback; touch and ln add zero content lines.
- **112** — issue #1023: Bash write targets and unknown-size churn
  include worktree add, explicit checkout pathspecs, worktree restore,
  compiler outputs, pdftotext outputs, initdb data directories, clone
  directories, git init, Perl in-place edits and rustfmt files. Bare clones
  preserve the existing name derivation; initdb show-only modes write
  nothing. Reparse stored calls for their targets and per-call churn.
- **113** — issue #983: `backend/lane_generation.py` maps lane response
  windows to generation duration and output tokens per second. Codex
  anchors on user messages and tool outputs, advances on response lines,
  and binds the latest completed window only at advancing token counts
  in either journal ordering. Collection OFF stores NULL without creating
  a generation clock. Browser parsers do not mirror request timing.
- **114** — issue #983: both Kimi formats map request generation windows
  to `generation_s` and `output_tokens_per_s`. kimi-code `usage.record`
  follows `step.end` and books the completed cycle; legacy `StatusUpdate`
  with nonempty `token_usage` books the window whose lines precede it.
  Kimi-code steers anchor at delivery, and every `llm.error` invalidates
  its request's span. Collection OFF leaves both fields NULL.
- **115** — issue #983: Codex `web_search_call` and `local_shell_call`
  response items advance generation timing through their own timestamps.
  Reparse stored records to include these model-issued tool calls in
  the last-response-line duration and output-token rate. Web-search
  billing and advancing-token-only timing binding are unchanged.
- **116** — issues #1091 and #1092: recover Bash write targets across brace
  expansions, enumerate bounded comma-list operands and keep the destination
  for unresolved source expansions. Book explicit and inferred `gh repo clone`
  directories, ignoring git passthrough arguments after `--`. Brace recovery
  preserves scalar assignment values and also scans quoted captures. Line
  churn keeps its existing tokenizer and estimates.
- **117** — Codex code-mode exec calls collect literal apply_patch write
  targets and exec_command/monitor shell targets under context-intake
  collection, using each call object's workdir. Rejected calls clear their
  write targets; unwrapped function calls and line churn stay unchanged.
- **119** — under context-intake collection each Claude transcript stores
  the directory it started in and, per `instructions` attachment and listed
  file, the file's path, length and the line range it stayed loaded over.
  A transcript without an attachment stores NULL arrays and keeps its
  directory; lane formats store NULL in all five. File content is never kept
  and no other parse output changes.
- **120** — every Claude transcript's API error records (an `assistant`
  record with `isApiErrorMessage` and a `system` `api_error` record) are
  parsed into `api_errors` rows with a kind from the table in
  `backend/error_records.py` (SV-API-ERRORS); lane formats give None. An
  `unknown` error keeps its fields. Rate-limit hits, turn flags and timing
  are unchanged; reparse stored files for the new rows.
- **121** — API errors whose status, field or text already names them gain a
  kind: a `system` 429 is `rate_limit_transient`, a 529 in either shape
  `overloaded`, any other 5xx `server_error`, and `auth`,
  `org_access_disabled`, `malformed_response`, `max_output_tokens` are new;
  `connection_lost` takes the "response stopped arriving" and "server error
  mid-response" wordings and `connection_error` an `assistant` "can't reach
  the API server". A status matches as a number or a digit string. The
  reparse re-kinds the stored errors, and an error that gains a kind loses
  its stored fields and text.
- **122** — a Claude Code call the harness refused (its errored result
  carries a `<tool_use_error>` wrapper) never ran, so whatever the tool it
  stores no `write_targets` and zero line churn. A shell result opening
  `Exit code N` still keeps its targets and its churn-survival check, and
  `error_kind` values are unchanged. An Edit whose result record carries a
  non-empty `toolUseResult.structuredPatch` counts the `+` and `-` lines of
  its hunks rather than diffing its arguments, so an edit that appends
  after a whole-line match no longer counts that line as changed and a
  `replace_all` counts every occurrence; an Edit without a patch, or with
  an empty one, and every other tool keep their counts. A Claude Code user
  record marked `isMeta` (Stop-hook feedback, a peer message, a skill body,
  a scheduled wake) is harness-written: it adds no `prompt_count` or
  `prompt_ts` entry, starts no context turn, raises no `user_prompt` flag
  and is no user message in the inspector, unless the user record just
  before it is a non-meta one holding `<command-name>`, whose expansion it
  is and which it counts as one prompt, now with `user_prompt`. Such text
  still anchors reply latency.
- **123** — Codex. A `FileChange` item or `patch_apply_end` event whose
  id is the `call_id` of a call already booked in the file (an
  `exec_command` running `apply_patch`) adds its churn to that call's row
  and books no row of its own; a failed one marks the call `failed`
  through its later output. With no matching call the same-turn
  `apply_patch` rule and the separate row stay. The row holding a patch's
  churn stores the patch's id in the new `tool_uses.patch_ids`, which
  ranks a fork's replayed id-less copy of the patch below its parent's
  (SV-CANONICAL-FLAG). A standalone `web.run` search, which writes only a
  `web_search_end` event, counts one search when its id is a code-mode
  `exec-` id or a booked `web.run` call's; any other end still counts
  nothing. Searches pending at a `token_count` that does not advance the
  cumulative counter join the request booked before it in the file,
  which is repriced with their fee, instead of booking a zero-token
  record under that request's uuid that lost the canonical pass; with no
  request booked yet, the snapshot still books the fee record. A
  compaction's own request, which no `token_count` reports, is booked
  from the `token_usage_record` on the line just before the `compacted`
  record, under the session id and its `response_id`, split and priced
  like any other request, long-context meter included.
- **124** — Kimi. kimi-code `prompt_count` and `prompt_ts` count each
  `turn.prompt` and `turn.steer` (`origin.kind` `user`, or no `origin`) once,
  at its own time, plus a subagent's task prompt (`system_trigger` named
  `subagent`). Any other origin (a background-task notice, a retry) counts
  nothing and splits no context turn. The next `step.begin` after an input
  adopts its `turnId` if a turn is open; a new `turnId` still starts a turn,
  counted as no prompt. A legacy `SteerInput` is handled like a `TurnBegin`:
  a prompt, a context-turn boundary and the start of reply and generation
  timing. Every kimi-code `llm.error` is an API-error row, its `kind` mapped
  onto claudit's kinds (SV-API-ERRORS).
- **125** — Bash targets. A target spelled with an unquoted leading `~`
  (`~/f`, `~user/f`, or a variable assigned one) is under HOME, which no
  transcript records, so it is left out instead of booked as a literal `~`
  directory under the cwd; a quoted `'~/f'` is still that literal name. A bare
  `cd`, `cd ~` or `cd -` leaves the cwd unknown, past any `-L`/`-P`/`-e`
  options up to a `--`, and so does an option bash rejects (`cd -@ x`): later
  relative targets are left out, absolute ones still book. A `python3 -c`
  script (also behind a wrapper, `sudo python3 -c`) or a heredoc fed to
  `python3 -` resolves the paths it writes against the cwd of its own command,
  not the cwd the whole call ends in; one the scan cannot tie to its command
  resolves against the starting cwd only when the call has no `cd`, no wrapper
  option the scan does not know (`env -C`, `sudo -D`) and no nested scan
  skipped for depth or budget. Read targets, read kind and write targets now
  come from the commands inside `if`/`while`/`until`/`for` bodies and `{ … }`
  groups, behind `!` and the `sudo`/`env`/`time`/`nohup`/`nice`/`timeout`
  wrappers and in the literal string of a shell (`sh`, `bash`, `zsh`, `dash`,
  `ksh`, `ash`) run with `-c`, `-lc`, `-ic` or `-lic` (`sudo cat f` reads `f`
  whole), and the writes from inside every `$( … )` of a command, whose own
  redirects still book; such a nested scan's paths join the command's as it
  resolved them, so `touch '$f'` inside one books a file named `$f`. A `cd`
  behind a wrapper runs in a child process and leaves the cwd as it was;
  behind the `time` keyword or `!` it moves it. A literal `for` list whose
  body has no `break`, `continue`, `exit` or `return`, within 16 iterations
  across enclosing unrolled loops (a one-word list counts as 2), runs its body
  once per word with the loop variable bound
  (`for f in x y; do touch $f; done` writes `x` and `y`) and moves the cwd as
  bash does; any other loop leaves the variable unknown. A `do` among the
  words of a `for` list is one of them, for the heredoc count too. A `cd` in a
  body that may not run (an `if` branch, a `while`/`until` body, a `for` body
  that does not unroll) leaves the cwd unknown after it, and so does one that
  leaves a condition or arm of a compound away from where the compound began,
  even when a later condition, arm or body `cd`s back there, and a `cd` inside
  a substitution or `bash -c` does not leave it. A variable assigned in such a
  body, assigned a captured `$( … )`, named in a `for` header's `((…))` or
  `$((…))`, or set or unset by `read`, `mapfile`/`readarray`, `getopts`,
  `printf -v`, `let`, `(( … ))` or `unset` is unknown instead of keeping its
  earlier value. In a command holding, outside quotes, a compound keyword,
  `!`, a wrapper, a `$(` bash runs (inside double quotes too), a shell with an
  inline flag, `| {`, or `}`, past redirects, before `|`, `&`, `&&` or `||`
  (`grep 'for x' f | head` holds none), the cwd and every name are unknown
  from the first `|`, `|&` or background `&` to the end of the command, a
  later `cd` or assignment included, as pipelines and background jobs run in
  subshells: only a literal absolute path, a closing redirect and the commands
  of a `( … )`, `$( … )` or `bash -c`, which track their own `cd` and names,
  still book; a compound's closing redirects open at its opening cwd and
  expand before its body runs, so a closer that expands a word leaves the
  names its body assigned unknown, to it and after it. The walk opens a
  compound only from a command's leading reserved words. A function header
  (`f()`, `function f`), whose body runs only when called, a `{`, `for` or
  `select` past those words and outside a `( … )` (as after `coproc`), and a
  `then`, `do`, `elif`, `else`, `fi`, `done` or `}` that belongs to no
  compound the walk opened each cut the same way and also leave every compound
  opened before them without its opening cwd: from there a closer, like any
  command, books only a literal absolute path and the commands of a `( … )`,
  `$( … )` or `bash -c`. Writes after a Bash `case` word are not booked:
  `case` arms are not modelled, so from the first unquoted `case` in command
  position (after a list operator, `{`, `(`, a leading reserved word, a
  function header, or `coproc` and the word after it) on, a command (or a
  `bash -c` string) books no further write or read, a `python3` script after
  it included, while everything before it books as before; `echo case` is an
  ordinary word. Nested scans and unrolled loop passes share a budget of as
  many tokens as the command has characters, plus 65536: a substitution,
  subshell or `bash -c` scan past it books nothing, and a loop past it does
  not unroll.
- **126** — Bash targets. The scan follows list operators: a command after
  `&&` runs at the cwd and names the command before it left; from a list's
  first `||` the cwd is the list's opening cwd if nothing before moved it,
  otherwise unknown, names assigned after the list's first command are
  unknown, and a later `cd` or assignment leaves the cwd or that name unknown
  to the list's end; where the list ends the cwd is the one its first command
  left unless a later command moved it, and names later commands assigned are
  unknown (`f=a; false && f=b; touch $f` books nothing,
  `cd /x || exit 1; touch a` books `/x/a`). Every command with a `{ … }` group
  is walked as a compound, and in the walk a compound or group is one command
  of the list it stands in, with lists of its own inside:
  `x && { cd s; touch a; }; touch b` books only `s/a`,
  `cd t && { x & echo $! > pid; }` nothing, and `{ cd s; } > out` opens `out`
  at the group's opening cwd. A reserved word right after a closer, `( … )` or
  `[[ … ]]` (`{ { a; } }`, `if (a) then`) is followed, and a loop whose body
  is a `{ … }` in place of `do`, or a `for ((…))` whose `do` follows without a
  `;`, cuts the walk. A walked command keeps its cut at the first `|`, `|&` or
  background `&`. In any other, a list ended by `&` leaves the cwd where the
  list opened and every name it assigned unknown, and each command of a
  pipeline runs at the pipeline's opening cwd, its names unknown after it, so
  `cd s & touch a` and `cd s | true; touch a` book `a`; in a command that
  mentions `lastpipe`, a `cd` in a pipeline's last command leaves the cwd
  unknown. `builtin cd`, `command cd` (also `-p`, `--`) and `pushd DIR` (or
  `pushd -- DIR`) move the cwd like `cd`; any other `pushd`, and `popd`, leave
  it unknown, and behind a wrapper each runs in a child. A here-string (`<<<`)
  is its own command's stdin, no longer a heredoc opener: the lines after it
  are commands again, for line churn and targets, not a body, and the
  command's own targets still book (`jq . <<< "$x" > f` writes `f`). A `cd`
  with a redirect the scan cannot read leaves the cwd unknown. An unquoted
  backtick span is one word of unknown value: its operators are no list
  operators and its commands are not scanned. An operator between `[[` and
  `]]` is part of that test and ends no command.
- **127** — Bash write targets. An inline Python script books its paths when
  the scan reaches the command that runs it: `python3 -c SCRIPT`, or
  `python3 -` whose last stdin redirect is a heredoc, with `-c` or `-` as the
  first argument, redirects aside (`python3 <<EOF -`), also behind `sudo`,
  `env` and the other wrappers. The paths resolve and expand with the cwd and
  names in force at that command, so `f=a; python3 -c "open('$f','w')"; f=b`
  books `a` (it booked `b`), and in an unrolled loop every pass books its own.
  A script in which Bash expands nothing (a `-c` word in single quotes or with
  every `$` escaped, a heredoc with a quoted tag) keeps its `$`:
  `f=a; python3 - <<'EOF'` with `open('$f','w')` and
  `python3 -c "open('\$f','w')"` book a file named `$f`. A `-c` word with both
  live and escaped or single-quoted `$` books no path that holds a `$`, and a
  heredoc with an unquoted tag books no path that holds `\$`. Nothing books
  from a `python3 -` or `-c` in another command's arguments
  (`ssh host python3 - <<EOF`, `echo bash -c 'python3 - ' <<EOF`), a heredoc
  that is another command's stdin (`cat <<EOF | python3 -`), that a later stdin
  redirect replaces or that the scan cannot pair with its command, a script
  whose command has a redirect the scan cannot read, or one in a part of the
  command the scan does not reach. A `<&` inside a heredoc body no longer keeps
  the command's scripts from being matched to their commands. Line churn is
  unchanged.
- **128** — Bash read and write targets. A walked command (one with a
  compound, a `{ … }` group, a function header, a wrapper or a `$( … )`)
  follows its pipelines and background jobs as any other command does, instead
  of losing the cwd and every name at the first `|`, `|&` or `&`. After a background list the cwd is
  the one the list opened at and the names it assigned are unknown; every
  command of a pipeline, a compound or group included, starts at the
  pipeline's opening cwd, its `cd` reaches nothing after it, and its names are
  unknown afterwards. `{ cd s; } && touch k & touch z` books `s/k` and `z`,
  `for d in s t; do cd $d; touch m & done` books `s/m` and `s/t/m`, and
  `for x in a; do :; done; cat r.txt | head` reads `r.txt`. A `case` no longer
  ends the scan: the commands of every arm book, matched or not, and so do
  those after `esac`. An arm starts at the cwd the `case` opened at, one
  reached through `;&`, or anywhere after an arm that ended in `;;&`, at an
  unknown one once an arm before it moved; a name an arm assigned is unknown
  in later arms and after `esac`, and so is the cwd after `esac` once an arm
  moved it. `case $x in (a|b) touch a;; *)
  touch b; esac > o; touch k` books `a`, `b`, `o` and `k`. A pattern of more
  than words and `|`, or a `case` with no `esac`, still ends the scan. An `elif`
  or `else` after a condition or body that moved starts without a cwd even when
  a later `cd` came back: `if cd s && x; then cd /w; else touch a; fi` booked
  `/w/a`. A function definition with a `{ … }` or `( … )` body books nothing
  where it stands and leaves the cwd and names as they were: `g() { touch m; };
  touch k` books `k`. A call of a function the command defines anywhere books
  its own redirects, and from there the cwd and every name are unknown to the
  end of the scan that runs it: `g() { cd s; }; touch a; g; touch k` books `a`.
  A function body books nothing, a literal absolute path in it included.
- **129** — Bash read and write targets and line churn. The cwd is unknown
  after `source FILE` and `. FILE`, since the file may `cd` and the scan does
  not follow it: `. ./env.sh; touch k /abs/k` books `/abs/k` alone, where it
  also booked `k` in the directory the command started in. An inline Python
  script that calls `os.chdir`, or any function of that name, books only the
  paths written in it as absolute: a relative one before the call is left out
  too, and so is `'$D/m'` after `D=/tmp/d`. Its line counts stay. A
  backslash-newline outside single quotes, comments and heredoc bodies is
  dropped before the command is split into words, as bash drops it, so a
  continued command books and counts what the same command on one line does.
  One in the body of a heredoc with an unquoted tag is dropped too, before the
  closing tag is looked for: `cat > f <<E⏎a \⏎b⏎E` counts one added line,
  where it counted two. A continuation used to leave an empty word where it met the next
  line's indentation, which hid the command behind it: `cat x | \⏎  tee /o/f`
  books `/o/f`, and `cd s && \⏎  touch a` books `s/a`. One in double quotes no
  longer empties the whole command, and one on a heredoc opener's line joins
  the next line to the opener's, the body starting after both:
  `cat <<'EOF' \⏎  > /o/f` books `/o/f`. A continued
  `printf 'a\nb\n' | \⏎  tee /o/f` counts two added lines. A command behind
  `uv run` books as one behind `sudo` or `env` does, an inline script included:
  `uv run python - <<'PY'⏎open('/o/f','w')⏎PY` books `/o/f`. A `cd` behind it
  leaves the cwd as it was, and an option that `wrappers[]` in
  `native/src/sh_walk.c` does not list for it, such as `--directory`, leaves
  the command unknown. The commands of a `$( … )` in double quotes book their
  writes in any argument, as those of an unquoted one do, and no longer only
  where it is the whole value of a last assignment. Its own quotes are read, so
  `v="$(python3 -c "open('a','w')")"` books `a` and `echo "$(grep "a > b" f)"`
  no longer books a file. A heredoc inside one is paired with its command, which
  used to book nothing and to unpair every other heredoc: `python3 -
  <<'A'⏎open('t.py','w')⏎A⏎git commit -m "$(cat <<'EOF'⏎…⏎EOF⏎)"` books `t.py`.
  A script in the double-quoted argument of `ssh` still books nothing, and so
  does the `$( … )` of `"${x:-$( … )}"`.
- **130** — Bash read and write targets. A sourced virtualenv script keeps the
  cwd: after `source FILE` or `. FILE` where FILE is `bin/activate` or ends in
  `/bin/activate`, a relative path books as it does without the `source`.
  `source .venv/bin/activate && cat f.py && touch k` books its read of `f.py`
  and its write of `k`, where it booked neither. The scan goes by the name
  alone, so after another script of that name that does `cd`, a relative path
  books in the wrong directory.
- **131** — each stored file records its transcript format
  (`files.transcript_format`), which its reparse floor is keyed on. Reparses
  `claude`, `codex`, `kimi-code` and `legacy`.
- **132** (#1724) — a timestamp that cannot be used is a missing one. One that
  is neither a string nor a number, a number no date holds (`1e30`) and any time
  whose UTC year is 1 or 9999 give no time: the line is stored without one,
  where it used to fail its whole file or the ingest run. Every stored time is
  in UTC, so an offset PostgreSQL refuses (`+16:00`) is stored as the instant it
  names, the time of a Claude rate-limit hit included. A kimi-code `time` or
  `created_at` that is no number gives no time. A `NotebookEdit` books its
  `notebook_path` as its write target, where it booked none, so a whole read of
  that notebook after it is no longer a reread. A kimi-code usage record naming
  a `local/` model keeps that id, on its tool calls too, and costs $0, where it
  was stored and priced as a Kimi model. One whose `model` is not a string
  counts as naming none, where it used to fail its whole file. A Codex or Kimi
  turn whose last usage has a context above 2,000,000 tokens is no context turn
  and leaves `turn_count`, as in a Claude transcript. A web search a forked
  Codex rollout makes after its fork point, billed at a `token_count` that
  repeats the replayed total, books its own record of zero tokens, where its fee
  joined the replayed request and was counted nowhere once the parent was stored
  too; that record follows the last replayed request, whose derived
  `cache_write_tokens` is then 0. A search from before the fork point that no
  request has taken by then is the parent's and joins the last replayed request,
  or no record when the fork replays none, where the fork's next record could
  take it, and it was then counted twice once the parent was stored too.
  Reparses `claude`, `codex`, `kimi-code` and `legacy`.
- **133** (#1730) — Bash read and write targets and line churn. The cwd is
  unknown after `eval`, a `cd` with several operands, one behind leading
  redirects (`> o cd s`), a relative one once CDPATH has a value, and in what a
  negated one guards: `cd x y; touch a` booked `x/a` and `! cd s && touch a`
  booked `s/a`. `eval` and a nameref (`declare -n`) leave every name unknown,
  `f+=j` leaves `f` and `D=a:~/x` leaves `D`, where `touch $f` and `touch $D`
  booked a file. An assignment before a command word no longer reaches that
  command's words or later ones: `f=a; f=b touch $f` books `a`, where it booked
  `b`, and `S=/t cat > $S/f` books nothing. `for x do` and `select x do` leave
  the cwd and every name unknown, as `for ((…)) do` does. A command redirected
  to several words (`echo a > {b,c}`) books nothing, where it booked `b`. `<`
  and `>` in a `[[ … ]]` compare: `[[ a > b ]]` booked a write of `b` and
  counted an added line. A heredoc tag quoted in part (`<<PY''`, `<<P'Y'`) makes
  the body literal and is closed by `PY`. In a script Bash expands, a path whose
  `$` only Python makes (`open('\x24f','w')`) books nothing, where `f=a` made it
  `a`. A `$( … )` in a `${ … }` books nothing whatever the quoting:
  `${x:-"$(touch a)"}` booked `a`. A line continued behind a quote inside
  `"$( … )"` joins the next: `echo "$(echo "see #1")" && \⏎  touch k` books `k`,
  where it booked nothing. A heredoc in a literal `for` loop behind `time`
  counts once per pass, where it counted once. The characters one command or
  Codex program may spend on expanding names, on braces and on booked paths are
  bounded: past a bound a word is unknown or a path is left out. Reparses
  `claude`, `codex`, `kimi-code` and `legacy`.
- **134** (#1733) — a Codex web search pending at a `token_count` that repeats the
  total books a record of its own in every rollout, original or fork: zero tokens,
  no reply, no context, at the search's line, under that request's uuid plus the
  search's id. It joined the request before it, so a fork that replayed its middle
  fork's search counted it nowhere once the first rollout was stored and the middle
  one was not. A search without an id still joins the record before it, except a
  fork's own, whose id is its thread's plus the search's line; so does, at a
  repeated total before a fork's first model declaration, one from before the open
  turn, which its parent may count. Two cases stay wrong. A middle fork's search
  joined that way is not counted while the middle fork is missing and the first
  rollout is stored. A search its parent billed in its next request, and a fork
  meets at a repeated total, counts twice where the fork's replay holds its
  parent's declarations and so is not marked as one. The request such a
  record follows now has a derived `cache_write_tokens` of 0 in an original too.
  A Bash write is left out where the scan booked a path Bash did not write: after
  leading redirects with an assignment behind them (`> o A=1 cd s`, `> o B=2`), a
  name `read` or `unset` sets behind them, a value `export` gives from a name it
  sets itself (`export A=1 B=$A`), a relative `cd` once `read` may have given
  CDPATH a value, `! cd s || exit 1`, and a compound redirected to several words
  (`{ touch a; } > {b,c}`). A `$( … )` behind the closed `${ … }` of
  `"${x:-"$(date)"}"$(touch b)` books `b`, where it booked nothing. After
  `source` or `.` of any file but a virtualenv's `activate` a name assigned
  before it is unknown: `f=/w/k; . ./env.sh; touch $f` booked `/w/k`. The lines of
  a heredoc in a literal `for` loop count once per pass where the loop stands
  behind `{`, `(`, `if`, `while` or `until` too, a `>` between `[[` and `]]` on the
  opener's line is no longer taken for the redirect of `cat`, and `<<\EOF` opens a
  heredoc whose body is literal; its line booked no write and counted none.
  Reparses `claude`, `codex`, `kimi-code` and `legacy`.
- **135** (#1743) — a forked Codex rollout's own history begins at the first
  `task_started` whose `started_at` is not before the fork's creation, the
  `timestamp` in its own `session_meta`, both in whole seconds. It began at the
  file's first model declaration, but the history a fork repeats holds
  declarations of its own, so most repeated requests and tool calls were not
  marked as replayed and the fork's copy could win over its parent's. A fork with
  no `started_at` in it keeps that boundary, and one whose own turn never starts is
  replayed whole. A request's uuid opens with the id of the thread that made it,
  not with the session id: a session's forks and subagents share that, so two
  requests at one cumulative total were one record, and a fork the user starts has
  another, so a request it repeats was counted twice. Reparses `codex`.
- **136** (#1750) — a Codex rollout that goes on from another one, which its first
  `session_meta` names as `history_base` and it does not repeat, books nothing for a
  first `token_count` that only repeats that rollout's last request. Codex writes
  one when a request is refused, as by the usage limit, after a revert or in a fork.
  It was booked as a request, so after a revert the turn counted twice, and in a
  fork the request and its tokens too. A web search pending where the next thread of
  a fork's history begins joins the last replayed request there. It waited for the
  next `token_count`, so a middle fork's first request could take the first thread's
  search, which then counted twice while the middle fork was not stored. A middle
  fork's search billed in a later turn at a repeated total books a record of its
  own, where it joined the record before it. The id a fork's search without one gets
  holds nothing for a missing thread id, where it held `None`. A Bash write is left
  out where the scan booked a path Bash did not write: a `$( … )` behind `export`
  does not see the names that command sets (`export T=/t d=$(touch $T/k)` booked
  `/t/k`), a group that calls a function books nothing when its closer is redirected
  to several words (`{ touch a; f; } > {b,c}` booked `a`), any later `||` behind a
  negated `cd` leaves the cwd unknown after the list
  (`! cd s && x || exit 1; touch a` booked `s/a`), and a `$( … )` in a default whose
  quotes close early books nothing (`"${x:-"$(date)"$(touch e)}"` booked `e`). An
  `export` behind a leading redirect sets its names: `f=a; > o export f=b; touch $f`
  books `b`, where it booked `a`. A `>` in a `(( … ))` command on a heredoc opener's
  line is no longer taken for the redirect of `cat`. A `{` that is an argument opens
  no group, so a heredoc in a loop behind it (`while echo { for x in a b; do …`)
  counts once, where it counted once per word. Reparses `claude`, `codex`,
  `kimi-code` and `legacy`.
- **137** (#1762) — a usage line of a Codex or Kimi transcript that carries no usable
  time has no reply latency, as a Claude reply without one has none. It took the time
  from the prompt to the first output before it, and the latency rollup's full rebuild
  stopped at a latency without a time. It still ends its turn's window, so a later
  request of that turn has none either. The first `token_count` of a Codex rollout
  that names a `history_base` books the usage of the `token_usage_record` before it,
  and nothing without one if its Codex, 0.153 or later, writes them. It booked the
  other rollout's last request again when that one counted no output, when a request
  was refused after an interrupted one had left output, and in place of a response
  that ended incomplete. In a rollout of an older version a request counts as answered
  if its turn holds output, or completes at once without an error, as after an answer
  of an item type that version did not store. A web search pending at a `task_started`
  without `started_at` in the history a fork repeats joins the last request before it:
  the next thread's first request could take it, which counted it twice. A Bash write
  is left out, or booked where Bash made it, where the scan booked another path: a
  `$( … )` in any of several assignments sees those before it
  (`T=/a; T=/t d=$(touch $T/k) e=1` booked `/a/k`). `for x do` opens a loop: the
  relative writes in and after it book, which were left out, and the group around it
  books nothing when its closer is redirected to several words. A `$( … )` behind a
  blank in a default books nothing when the default is not needed
  (`x=1; echo "${x:-"a $(touch e)"}"` booked `e`). `builtin export f=b` or
  `command export f=b` leaves `f` unknown, where it kept its old value. A quoted
  `$( … )` behind the `}` of a default books with a `{}` after it too. A `>` in a
  `$((…))` on a heredoc opener's line is no longer taken for the redirect of `cat`. A
  `do`, `then` or `!` that is an argument starts no command, so a heredoc in a loop
  behind it (`while echo do for x in a b; do …`) counts once, where it counted once
  per word. One in a loop behind `coproc`, or in a group behind the first pattern of a
  `case` in a `$( … )`, counts once per word, where it counted once. Reparses
  `claude`, `codex`, `kimi-code` and `legacy`.
- **138** (#1768) — a Codex request at which the cumulative counter starts again from
  zero, as it can with a turn in rollouts of a source build, is booked whole. Its
  total was differenced from the one before it, so it booked nothing, or only the
  counters that still exceeded the old ones. The turn's reply latency is that
  request's, where the request after it had it, and the derived cache write of that
  next request follows from it. The first `token_count` of a rollout whose last usage
  counts nothing books the usage of the `token_usage_record` before it, in a new
  thread and in the history a fork repeats. It booked nothing when a thread's first
  response ended incomplete on Codex 0.163 or later. A fork in which nothing carries
  `started_at` keeps its requests and web searches under the thread its history opens
  with. They took the fork's own id in its own file and the first thread's in a fork
  of it, so each counted twice. The first `token_count` of a rollout that names a
  `history_base`, without a usage record, books its total less the last total of the
  rollout it goes on from, which the ingest reads if it is stored, or its whole total
  if the counter started again. It booked that rollout's last request again when its
  own was refused after an interrupted one had left output, or in place of an
  incomplete response without an id, and left out such a response that had no output.
  A Bash write is left out, or booked where Bash made it, in five more forms. A
  `$( … )` behind an array value sees the assignments before it
  (`T=/a; T=/t A=(1 2) d=$(touch $T/k) e=1` booked `/a/k`). One in a default that Bash
  does not run books nothing behind a `;` in the default
  (`x=1; echo "${x:-"a; $(touch e)"}"` booked `e`), nor where an assignment of the
  same command gives the value (`x=1 d="${x:-"a $(touch e)"}"`). A group around a
  compound the scan does not follow (`for ((;;)) do`) books nothing when its closer is
  redirected to several words. `builtin declare -n` or `command declare -n` leaves
  every name unknown. A heredoc in a literal loop counts once per word where the loop
  stands in a `case` arm, is the body of a function without braces, stands behind a
  named `coproc`, or holds a `for ((…)) do` or `while ( … ) do` before the heredoc; it
  counted once. One in a loop whose last command is a `break` behind no condition
  counts once, where it counted once per word. One in a default that Bash does not run
  counts nothing, where it counted once. Reparses `claude`, `codex`, `kimi-code` and
  `legacy`.
- **139** (#1772) — a Codex `token_count` in which `total_tokens` advances alone books
  nothing: Codex sets that counter to the window's size when a request exceeds the
  context window, and a rollout can open with an estimate of the context after a
  compaction. Each stored a record without tokens. A request at which the cumulative
  counter starts again from zero is booked whole in two more cases, where it booked
  nothing or only what exceeded the total before it: its last usage leaves out a counter
  that is zero, or that usage counts nothing because the response ended incomplete, and
  either a counter fell or the total is that of the request's `token_usage_record`. In a
  fork of a fork in which nothing carries `started_at`, a web search of an earlier
  thread that has no id, or is still pending where the fork's own turns begin, counts
  once: the ingest compares the fork with the nearest earlier thread that is stored, and
  the fork's own history begins at the first model declaration behind the lines the two
  share. It began at the first one in the file, so the fork counted the search again. A
  Bash write is left out in three more forms. An array's own name is unknown
  (`A=(x y); touch "$A/k"` booked `/k`), and so is a name assigned behind an array value
  (`T=/a; A=(1) T=/t; touch $T/k` booked `/a/k`). A `${ … }` whose quotes close early is
  one word up to the `}` that ends it. A blank in it ended a word
  (`d=/a; d="${x:-"b c"}"; touch $d/k` booked `/a/k`), and an operator in it a command
  (`x=1; echo "${x:-"a; touch e"}"` booked `e}`) or a list
  (`cd s && echo "${x:-"a & b"}"; touch k` booked `k`, and now `s/k`). A heredoc in a
  literal loop whose body is a `{ … }` counts once per word, where it counted once. A
  literal loop whose last command, behind no condition, is an `exit` counts its heredocs
  once, and so do the loops around it in the same shell that are sure to reach it. A
  `break N` ends the N innermost loops in the same way, `break 1` a single one. Each of
  these loops counted its heredocs once per word. Reparses `claude`, `codex`,
  `kimi-code` and `legacy`.
- **140** (#1794) — a Codex request made while `thread_settings.service_tier` names
  another tier than `default` stores that tier as its `provider` and is priced at the
  tier's factor on the model's rates, where it was priced at standard. An
  `advisor_message` of a Claude request whose `model` differs from the request's is a
  record of its own under that model; its tokens were added to the request and priced at
  the rate of the model that asked. `records.ctx_input` stores the largest single context
  of a request of several calls. Reparses `claude`, `codex`, `kimi-code` and `legacy`.
- **141** (#1862) — every call in a Claude request's `usage.iterations[]` whose `model`
  differs from the request's is a record of its own under that model, where only an
  `advisor_message` was: the tokens of a model that declined were added to the request
  and priced at the rate of the model that answered. A decline before any output books no
  record unless its refusal category is a billed one. The searches a `WebSearch` result
  names in `toolUseResult.searchCount` count in `web_search_requests` of the request that
  made the call, and cost their fee. Reparses `claude`.
- **142** (#1898) — a Claude request that names no host and whose `usage.speed` is `fast`
  stores `fast` as its `provider` and is priced at the fast tier's factor on the model's
  rates, where it was priced at standard. Reparses `claude`.
- **143** (#1916) — a Codex request cut before its `token_count` is booked from its
  `token_usage_record`, where it was missing, and a web action other than `search`
  (`open_page`, `find_in_page`) no longer counts and costs as a search. The lines a forked
  Claude session copies are marked `is_replay`, and the prompts, turns and rate-limit hits a
  fork of Claude or Codex copies count for the session they come from. A compaction's summary
  and the user's request a workflow shows its agent are no prompts. A Codex or Kimi request has
  the text of its own reply, where it had that of the turn so far, and a Codex call in which a
  command exits with an error is a failed one. The check for a free model is cached, which
  changes no price. Reparses `claude`, `codex`, `kimi-code` and `legacy`.
- **144** (#PRNUM) — a Codex command that exits with an error fails the call that was
  waiting when the command started. One that ended between two calls, or while several were
  open, failed none, and one that ended during a later call failed that. Reparses `codex`.
