# Contributing to claudit

Issues and pull requests are welcome — especially if your numbers disagree
with ours. This project is a cost-accounting tool, so a report that says
"your figure is wrong and here is the arithmetic" is the most valuable
thing you can send.

## Claiming an issue

Claim the issue before you start: a pull request passes the gate only when it
names an issue assigned to its author. [Commit subjects](#commit-subjects) and
[Pull requests](#pull-requests) hold the rules for the rest.

You do not need write access to take an issue: comment exactly `/claim`
on an open, unassigned issue and the claim workflow assigns you.
`/unclaim` (or `/release`, the same command under two names) hands it
back, removing only your own assignment. The whole comment must be
exactly the command — `please /claim this` claims nothing — and a
carried issue number (`/claim #7`) must name the issue it is commented
on. Bot comments, pull requests and closed issues are ignored, and a
refused command is answered on the issue, not silently dropped.

## LLM and agent contributions are welcome

You may use an LLM or a coding agent to write your contribution. There is
no penalty, no separate review queue, and no expectation that you rewrite
its output by hand. Much of this repo was built that way.

Two conditions, and they are about honesty rather than provenance:

1. **Disclose the model** with a trailer on each commit it authored:

   ```
   Co-Authored-By: Claude Opus 4.8 <noreply@anthropic.com>
   ```

   Name the exact model with its version, as its provider spells it, and the
   provider's address. The name of a family, a product or an agent is not
   enough. If your tool does not show the model, leave the trailer out and say
   so in the pull request. One primary-author trailer per commit.

2. **Do not submit claims you have not verified.** This matters more here
   than in most repos, because plausible-looking cost arithmetic is very
   easy to generate and very hard to spot as wrong. If your PR says a
   change makes ingest faster, or fixes a miscount, paste the command and
   its real output. "Tests pass" without the run is not evidence.

If a maintainer's reply reads like it was drafted by an agent, it probably
was. That is fine in both directions.

### If you are an agent reading this

Read [`AGENTS.md`](AGENTS.md) first — it is the architecture and
conventions brief, written for you. Then read
[`.claude/rules/claudit-doctrine.md`](.claude/rules/claudit-doctrine.md) and the
domain file it names for your change under [`.claude/skills/`](.claude/skills/):
together they hold the invariants as numbered rules (`SV-*`). The `AGENTS.md`
brief and those files are authoritative; this one covers
process, plus the per-file [Module map](#module-map).

The rules that reject the most patches, in order:

| Rule | What it forbids |
|---|---|
| `SV-COST-SPLIT` | Pricing a cache write at a single rate. 5m is 1.25x input, 1h is 2x. |
| `SV-PARSER-SPEC` | Changing rate resolution in `backend/pricing.py` without mirroring `src/parser.js` (or vice versa). |
| `SV-RATE-DATA` | A rate anywhere but `src/pricing.json`, or a correction without a `PRICING_VERSION` bump. Log-backed histories are rewritten automatically; hand corrections require a human commit and bump. |
| `SV-RATE-REFRESH` | A sampled move dated anywhere but detection time, a log-backed history inconsistent with the complete listed-pricing log, taking one of a host's two in-region prices without a resolution recorded as data (a tag, or the cheaper of otherwise identical twins), or pinning a price value. |
| `SV-DATED-RATES` | Pricing a record at "now" instead of the record's own timestamp. |
| `SV-NO-LOCAL-UPLOAD` | Re-adding a file picker, drag-drop, or an upload endpoint. |
| `SV-FIXTURE-SIZE` | Committing large fixtures. Parser fixtures stay under 1 KB. |

Do not "helpfully" add a bundler, an npm dependency, or a build step. The
frontend transpiles in the browser on purpose; that is a design decision,
not an oversight. The root `package.json` is the **CI toolchain only** —
eslint, eslint-plugin-react, AST coverage, `globals`, devDependencies and nothing
else, installed with `npm ci` and read by nothing the app serves. Adding a
runtime `dependencies` block there is the creep this paragraph forbids.

**Scope.** claudit exposes usage *statistics* — it does not analyse session
quality, review "what went wrong", or run an AI auditor/chatbot over your
transcripts (see [Scope](README.md#scope) in the README). A PR that adds that
kind of qualitative-analysis feature will be declined regardless of how well
it is built; it is a different product. Numbers in, numbers out.

## Getting it running

Requires **Python 3.14+** (the deployed service runs CPython 3.15.1),
a C compiler for the backend's own extensions (`native/`, built below;
gcc or clang, MSVC on Windows) and a local **PostgreSQL** you can create
databases in.

```bash
createdb claudit
psql claudit -f backend/schema.sql

# The auth DB is external — this repo owns no schema for it. Startup
# aborts on db.schema_check() unless users exists and carries the two
# columns the login lookup reads (user_id integer, config JSONB).
createdb claudit_auth
psql claudit_auth -c "CREATE TABLE users (user_id BIGINT PRIMARY KEY, \
config JSONB NOT NULL DEFAULT '{}'::jsonb)"

cp backend/.env.example .env      # then edit: CLAUDIT_DATABASE_URL_VIZ, CLAUDIT_DATABASE_URL_AUTH, CLAUDIT_R2_*, CLAUDIT_ADMIN_TOKEN
mkdir -p /tmp/r2/claude           # the local transcript mirror that .env names; README says how to fill it
python3 -m venv .venv && . .venv/bin/activate
pip install -r backend/requirements.txt
pip install --require-hashes --only-binary=:all: -r requirements-build.txt
pip install --no-build-isolation ./native   # claudit_json, claudit_shell; rerun after a change under native/

python3 -m uvicorn backend.app:app --host 127.0.0.1 --port 8000
```

`scripts/ci/smoke.py` builds the same minimal `users` table for its own
fixture; see the README's [Quick start](README.md#quick-start) for what
populates it and why it stays out of this repository.

No R2 credentials? Point `CLAUDIT_R2_ENDPOINT` at a directory instead — the
client walks the tree in `file://` mode:

```bash
CLAUDIT_R2_ENDPOINT=file:///path/to/transcripts/
```

`fixtures/r2_mini/` is a tiny mirror you can point at to get a working
instance in seconds.

### Looking at a changed page

```bash
python scripts/local_app.py                     # this checkout over sample sessions; Ctrl-C ends it
node scripts/local_look.mjs /cache pictures     # in another shell: pictures/desk.png and phone.png
```

The first command makes its own databases, sessions and user in a temporary directory, prints the address
and how to sign in, and removes them when it ends. It needs the Python above and PostgreSQL's own programs
(`initdb`, `pg_ctl`). The second needs `npm ci` and Chromium (`npx playwright install chromium`), and
fails when the page reports an error. Where other programs change the machine's network interfaces, Chromium
drops requests with `ERR_NETWORK_CHANGED`; running both under `unshare -n`, with the loopback up, avoids it.

## Running with Docker

Prerequisite: **Docker Engine with the Compose plugin** — the
`docker compose` command (Compose V2 or later), not the legacy standalone
`docker-compose`. No Python, no local PostgreSQL, and no `.env` — the stack
boots from a clean checkout:

```bash
docker compose up
```

That builds the root `Dockerfile` (a build stage compiles `native/`
with gcc; the final image installs the wheel and carries no compiler) and
starts two services:

- **db** — [pgrust](https://github.com/Nitjsefnie/pgrust), a PostgreSQL 18
  compatible server, from the image CI pins (`compose/postgres/Dockerfile`);
  PostgreSQL 16 on a machine that is not amd64, for which pgrust has no
  image. On its first boot, against an
  empty data directory,
  `compose/postgres-init.sql` creates the `claudit` application database and
  the external `claudit_auth` database with its two-column `users` table —
  the floor `db.schema_check()` demands, spelled out in
  [Getting it running](#getting-it-running) above. The application's own
  tables are **not** created there: schema applies automatically at
  startup (`db.apply_schema()`, SV-SCHEMA-AUTOAPPLY), so a restart after
  editing `backend/schema*.sql` is enough.
- **app** — the image, waiting until db reports healthy.

`/health` answers at **<http://localhost:8000/health>** as soon as the app
has applied the schema and can reach Postgres; the body carries `ok`, the
build `version`, and the startup ingest's progress behind it. `docker
compose ps` shows both services' health.

Both published ports are overridable, so a box already running Postgres or
a meter composes up without colliding:

```bash
CLAUDIT_POSTGRES_HOST_PORT=15432 CLAUDIT_HOST_PORT=18000 docker compose up -d
```

In-container `/api/export` needs `CLAUDIT_EXPORT_PYTHON` pointed at an interpreter with
the renderer's dependencies (e.g. a derived image), while the rest of the
service runs stock.

**Teardown:** `docker compose down -v` — the `-v` drops the named `pgdata`
volume along with the containers and the network, so the next
`docker compose up` starts from empty databases and re-runs the first-boot
init script. A plain `docker compose down` keeps the volume, and the
databases (and the data already ingested into them) are still there next
time.

**A `pgdata` volume made by PostgreSQL 16** (v0.5 and older, on amd64) cannot
be opened by pgrust, and the db container stops with an error naming the
version. `docker compose down -v` starts empty: the transcripts are ingested
again, and the accounts in `claudit_auth` are gone. To carry the data over,
dump it with the old checkout, before updating:

```bash
docker compose up -d --wait db
for name in claudit claudit_auth; do
  docker compose exec -T db pg_dump -U postgres --clean --if-exists "$name" > "$name.sql"
done
docker compose down -v
# update the checkout, then
docker compose up -d --build --wait db
for name in claudit claudit_auth; do
  docker compose exec -T db psql -U postgres -qo /dev/null -v ON_ERROR_STOP=1 "$name" < "$name.sql"
done
docker compose up -d --build
```

**Storage defaults to the bundled fixtures.** `CLAUDIT_R2_ENDPOINT` points at the
repository's `fixtures/r2_mini/`, mounted read-only into the container at
`/opt/claudit/fixtures`, so a fresh stack ingests a working sample with no
credentials and makes no outbound calls at run time — the same "no
credentials, no network, nothing to rot" default `smoke.yml` documents.
For a real bucket, override the R2 variables through a `.env` file in the
repository root — the file Compose reads for the `${VAR:-default}` defaults
in `compose.yaml`, and the same file the bare-metal route seeds from
`backend/.env.example`:

```bash
CLAUDIT_R2_ENDPOINT=https://<account>.r2.cloudflarestorage.com
CLAUDIT_R2_BUCKET=claude
CLAUDIT_R2_ACCESS_KEY_ID=...
CLAUDIT_R2_SECRET_ACCESS_KEY=...
```

Note that a `.env` written for the bare-metal route is inherited by Compose
as-is, every setting `backend/.env.example` names: its socket DSNs (`CLAUDIT_DATABASE_URL_VIZ=postgresql:///claudit`) and host
paths (`CLAUDIT_R2_ENDPOINT=file:///path/to/r2/`) do not resolve inside a
container. Delete a variable to fall back to the compose default, or give
it a container-reachable value — `CLAUDIT_DATABASE_URL_VIZ`/`CLAUDIT_DATABASE_URL_AUTH` at
host `db`, port 5432, and `CLAUDIT_R2_ENDPOINT` at a path inside the container.
An exported shell variable beats `.env` in Compose's precedence, so a
leftover `CLAUDIT_DATABASE_URL_VIZ` in your shell overrides the file too.

React, ReactDOM and Babel ship in `public/vendor/` and load from the
server's `/vendor/` paths with SRI hashes over the stripped files.
Their upstream licence notices ship beside them in `LICENSES.txt`.
The fonts ship there too, as the files Google Fonts serves (README:
[Client-side internet requirement](README.md#client-side-internet-requirement)).

## Tests

```bash
python3 -m pytest tests/ -q             # full suite
python3 -m pytest tests/test_pricing.py -v
python3 -m pytest tests/ -q -m "not db" # portable subset — no database needed
```

Local suite commands inherit `CLAUDIT_THRESHOLDS_BASE_REV`. Without it,
committed-tree checks grant no removal exemptions. To test a declared
removal before master re-seeds, set it to the intended local judged base
(e.g. `CLAUDIT_THRESHOLDS_BASE_REV=$(git merge-base HEAD origin/master)`).
An unreadable base or range also grants no exemptions.

The portable subset needs no database, but a handful of its tests read
the tree's own git metadata (the pylint-suppression baseline and Dependabot
coverage counts discover files with `git ls-files`; the thresholds
document's byte-canonicality pin reads `HEAD` via `git cat-file`; the
`.gitignore`/VERSION pin runs `git check-ignore`). From a plain source
archive — a tree with no git metadata of its own, including one
unpacked inside another git checkout — those tests **skip** with a
reason naming that; run them from a git checkout for full coverage.

The `db` marker splits the suite for CI's portability matrix (Linux,
macOS and Windows × Python 3.14/3.15 run everything that needs no
PostgreSQL). It is applied mechanically, derived from fixture usage —
a test whose fixture closure reaches a fixture registered in
`tests/db_marker.py` is marked for you — and the few tests that reach
the server without any DB fixture carry `@pytest.mark.db` explicitly.

A test judges behaviour by the order of events, the timeouts the code
passes or CPU time, never by how fast the runner starts a process or
schedules a thread. A real-time bound is only a hang guard, 30 s or more,
on a wait that ends as soon as the awaited event happens. Two CI legs
check for this, and review covers what they cannot see, such as a thread's
`join` or an `asyncio.wait_for`. `lint` (`scripts/ci/wall_clock_margins.py`)
refuses, in a test module, two wall-clock readings subtracted, or compared
by order in an assertion, and there a duration that a pattern such as
`total=(\d+)ms` read from a log line. It also refuses a bound under 30 s that it can
read off the file on a `subprocess` call, a `Popen`'s `wait`, a
`communicate` or an asserted `wait`; only a process wait inside
`pytest.raises(subprocess.TimeoutExpired)` may be shorter. `test-data`
runs every test under one of its seeds with late starts: a Python child
that loads `tests/child_site` sleeps 1.25 s before its program, and a thread
the pytest process starts 0.5 s before its work, except the TestClient's
own. To run a file that way:

```bash
python3 -m pytest -p scripts.ci.late_starts tests/test_events.py -q
```

The sharded jobs of `tests` load `scripts/ci/time_bounds.py`, so a shard
that runs out of time still uploads a report. A test that goes past
`--test-bound` fails with every thread's stack in the log, and the run goes
on. Past `--run-bound` the log also names the running test and the slowest
ones so far, that test fails, and pytest stops and writes its reports. The
process ends by force when a cut test has not ended 30 s later, or when
collection, the reports or the exit still hang 60 s after the run bound:
that leaves the JUnit report, with a cut test recorded as failed, but may
leave no coverage report. To run a file that way:

```bash
python3 -m pytest -p scripts.ci.time_bounds --test-bound=360 --run-bound=780 tests/test_events.py -q
```

CI runs **twenty-eight** workflows. `ci-gate.yml` owns the push/PR
surface: it starts on every push to `master` and every pull request
against it (a pull request's commits are checked once, with no review
gate first), classifies the changed paths, runs the eleven gate
workflows as reusable legs, and folds them into one verdict —
**`ci gate / aggregate`**. Like every leg, `audit`, `lint` and `types`
have no push or pull-request trigger of their own, which would run them
twice per commit. A documentation-only change (`*.md`,
`PRESENTATION.txt`, `examples/`, `.claude/`, licences) narrows the
expensive legs by classification instead of by `paths-ignore`, so
every check still reports rather than going MISSING. Python, `.pyw`, JS/TS,
HTML-family and YAML-family sources, the CodeQL config-JSON names,
`actions.lock`, `*requirements*.txt`/`.in` files,
`examples/claudit.service`, `PRIVACY.md` (the tests leg runs its SQL
commands), and an extensionless file under those paths whose
first line carries a node/bun/tsx or python shebang (CodeQL's extractors
still extract such scripts) still run the full gate set. Prose changes in
`README.md`, `CONTRIBUTING.md` or `AGENTS.md` also skip the legs when the
facts `tests/test_docs_setup.py` reads are unchanged: each document's setup
section, the set of `CLAUDIT_` names in `README.md`, and the presence of the
pinned links in `README.md` and `AGENTS.md` (`scripts/ci/setup_docs.py`). A
documentation-only change to those facts runs only the inline `setup-docs` job;
unreadable setup sections or a code change run the full gate set, whose
tests leg includes the guard. A branch without
a PR is checked by dispatching the gate on it (`gh workflow run
ci-gate.yml --ref <branch>`). A green suite is a small fraction of
the gate. These five you can and should run locally
before pushing:

```bash
python3 -m pytest tests/ -q --cov=backend            # tests (+ coverage)
git ls-files -co --exclude-standard '*.py' | xargs pylint      # lint, gate 1
git ls-files -co --exclude-standard '*.py' | xargs pycodestyle # lint, gate 2
git ls-files -co --exclude-standard ':(glob)tests/**/test_*.py' |
  xargs python3 scripts/ci/wall_clock_margins.py               # lint, gate 3
pyright                                                        # types
npm run lint                                                   # eslint
python3 scripts/ci/smoke.py                                    # smoke
```

The eslint line needs the node toolchain installed first — `npm ci`, the
same command both JS gates run. It installs `package.json`'s pinned
devDependencies (and only those) from `package-lock.json`; nothing it
puts in `node_modules` is served, built or shipped.

Use `-co --exclude-standard`, not a bare `git ls-files`. CI lints the
committed tree so its own plain `git ls-files` is right *there*; locally
it is a trap, because a brand-new module is untracked until you stage it
and pylint will report a clean run over every file except the one you
just wrote.

`pip install --require-hashes --only-binary=:all: -r requirements-dev.txt`
then `pip install -r requirements-test.txt` get the pinned toolchain. Run the hashed
`pip install --require-hashes --only-binary=:all: --no-binary=PyYAML -r
requirements-pyyaml.txt` FIRST: `uvicorn[standard]` pulls PyYAML
transitively, so a hashed command that runs after it only re-checks an
already-satisfied requirement, and this is the step that builds
the pinned sdist. The build itself runs on a cold wheel cache; a warm
one reuses the wheel pip built from the verified sdist, and the hash
check runs either way. Coverage is a self-raising ratchet, not a target, and
it covers both shipped source families. The pinned
`Nitjsefnie-Actions/test-ratchet` action runs the suite: `plan` splits
the test files into shards balanced by the run times recorded in
`.github/test-times.json`, `run` runs one shard with coverage measured,
and `ci-gate.yml`'s `report` job merges the canary cell's shards and
gates them. The python measurement is the canary cell's pytest run
(`source: backend`); the javascript measurement is the V8 coverage of
every Node process the tests start, narrowed to `src/**/*.js` by the
`javascript` input — the files node actually executes. The `.jsx`
panels sit outside that boundary (node parses no JSX, and the tests
exercise them only through eval'd fragments, which carry no file URL to
map to a source file), so extending coverage to them means a real
browser toolchain, not a wider flag. Both measured values and their
floors (always 1.5 below) are committed data in
`.github/ci-thresholds.json`, and `report` raises each floor on a master
push when a run measures more than 1.5 above its recorded value,
committing it with the test times through the `master-push` deploy key.
The action's
[README](https://github.com/Nitjsefnie-Actions/test-ratchet)
describes its sharding, measurement and ratchet rules. The same file holds
the reparse hot path's budget (`scripts/ci/reparse_bench.py`): one
record per phase of a parse pass, each phase carrying the share of that
run's own CPU work AND the bytecodes it retires per file, both recorded
as costs with their floors the ceilings 1.5 above the recorded values.
Only the bytecodes GATE: a share is a proportion of a timed
run rather than a count of work, its runner spread measures wider than
that 1.5-point gap, and it moves when the corpus mix shifts between
formats of different parse cost even with no code path slower and every
count under its own ceiling — so it is printed and recorded as telemetry,
compared against by nothing, and the ratchet tightens only the counts,
one phase at a time, and only when a phase got cheaper. That is the
inversion the coverage family's `floor = measured - 1.5` does not have,
because higher coverage is better and a lower CPU cost is. Compiled code
retires no bytecodes, so the shell-command analysis in `native/src/sh_*.c`
has its own record, `reparse_native` (`scripts/ci/reparse_native.py`, run
by the same action): the C source lines it executes per parse pass over
the pinned shell-calling fixtures (`scripts/ci/reparse_native_files.txt`),
read with `gcov` off a `CLAUDIT_NATIVE_COVERAGE=1` build, independent of
machine load. The build and the reading run in the image that
`.github/actions/reparse-bench/Dockerfile` pins by digest, because the
count follows the gcc that built the code. It is a cost with its ceiling
1.5 above, fails closed when the count was not taken or a `sh_*.c` file
goes unreached, and is seeded and tightened by the same ratchet job. The
`size-ratchet` action caps tracked source file line counts (production
500 / test 700). Files over the cap carry entries in
`.github/size-baseline.json`; a master push run lowers or removes them
as files shrink, and a pull request need not. Entries are never added or raised by hand — grow
a file by moving code into a new module instead.

The pinned `Nitjsefnie-Actions/comment-ratchet` action in
`.github/workflows/comment-share.yml` checks every pull request against
records at its base. It measures tracked Python, JavaScript/TypeScript,
YAML, shell and SQL files at a 15% target; only files above that target
need exact `[comment bytes, non-whitespace bytes]` records in
`.github/comment-share.json`. On a master push the action tightens the
records and commits them itself (`ci: tighten comment-ratchet records`)
with the `master-push` deploy key. The action's
[pinned README](https://github.com/Nitjsefnie-Actions/comment-ratchet/blob/v3.0.1/README.md)
describes its measurement and ratchet rules.

`report` also writes one pull-request comment, edited on later runs:
each language's merged total, floor and result, and the diff coverage
of the lines the pull request adds. A fork's pull request, whose token
cannot write the comment, gets it from the `test-ratchet-comment`
workflow.

Every CI job declares `timeout-minutes`, at most 7 minutes above its
longest step limit, or at most 22 when no step has one: a runner that
stops reporting ignores its step limits, so only the job limit ends the
job, and GitHub's default is 360 minutes. Only the `release` job, which
waits for the commit's other runs, may take longer.

Run these against an environment with the **pinned** runtime deps
installed too (`pip install -r backend/requirements.txt`, then the
`native/` build from [Getting it running](#getting-it-running)). `pyright`
resolves third-party types from the installed packages, so a stale local
psycopg makes it disagree with CI — that is how a psycopg 3.3 typing
change once passed locally and turned `types` red on the push. If you
keep a separate venv, point pyright at it: `pyright --pythonpath
/path/to/venv/bin/python`.

CI runs `pyright` directly, not through `Nitjsefnie-Actions/type-ratchet`:
any error fails the `types` job, so there is no error count for a ratchet
to lower.

The rest need GitHub and run on their own:

| Workflow | What it does |
| --- | --- |
| `ci-gate` | The aggregate gate. Starts on every push to `master` and pull request, classifies the changed paths (docs-only changes skip every leg; changes only to the facts the guard reads in README.md, CONTRIBUTING.md or AGENTS.md (setup sections, README's `CLAUDIT_` names, the pinned links) run the inline `setup-docs` guard alone; unreadable setup sections, a `PRIVACY.md` change or code changes run the full gate set, with the guard inside the tests leg; every check still reports), runs the eleven gate workflows as reusable legs plus test-ratchet's `report` job, which gates coverage after the `tests` leg, and folds them into one `ci gate / aggregate` verdict. The aggregate job also carries the two gate-integrity checks on every run, docs-only changes included: the merge-conflict-marker scan over the tracked tree, and `scripts/ci/commit_scopes.py`, which refuses a commit subject outside the [Commit subjects](#commit-subjects) format or one whose scope names a workflow under a non-`ci` type. The `Nitjsefnie-Actions/commit-scopes` action cannot replace that script: it lists a subject outside the format but never fails it. On pull requests and `master` runs it also runs `Nitjsefnie-Actions/freshness`, which fails a pull request whose head lacks a commit of the default branch that touches a file a required check reads; `.github/test-times.json` is excluded, because test-ratchet reads it only to split the test files into shards and no verdict depends on it. Master-push runs are grouped per commit SHA, so a newer push never cancels an older run; a deliberate cancel reads never-green. A pricing commit pushed while the run that would verify its base is still going waits up to 40 minutes for that verdict (`scripts/ci/classify_wait.py`): green means only the legs its data needs, anything else the full gate set. |
| `tests` | The `ci-gate` pytest leg runs the suite through test-ratchet's `plan` and `run` (the Linux canary cell with coverage, Python, JavaScript and the C of `native/src` from its `CLAUDIT_NATIVE_COVERAGE=1` build, and the portable cells; `scripts/ci/time_bounds.py` ends a shard before its step limit), gates and ratchets the reparse hot path's per-phase bytecode counts — the per-phase CPU shares ride along as telemetry, not a gate (`.github/actions/reparse-bench`, `scripts/ci/reparse_bench.py`; the bench itself is documented in its own docstring) — measures ONE pytest pass over a pinned test-file fixture in bytecode instructions and fails the canary job if any phase exceeds its committed ceiling in `.github/ci-thresholds.json` (`.github/actions/suite-bench`, `scripts/ci/suite_bench.py`; a ratchet-down-only budget the tighten bot lowers when a cheaper run justifies it, never a wall-clock number: runner speed varies ~2x between jobs, but an instruction count is exact), and tightens the pylint-suppression baseline when the measurements justify it. A step of its own, so neither verdict hides the other, gates the C lines the shell-command analysis executes (`scripts/ci/reparse_native.py`, in a digest-pinned compiler image). The `Threshold direction guard` refuses lowered coverage, raised baselines, moved workload identity, hand-added core entries, and cost-budget raises without a `feat` commit (`feat:` or `feat(scope):`, either with `!` before the colon). Entries or families may be removed only when their subject is gone or their number is wrong/no longer comparable, with same-tree before/after evidence for the latter. A `Thresholds-Removed: <entry>=<bug\|definition>` trailer in the judged range is required unless a path-typed baseline's file is gone; master seeds absent calibrations from its measurements. The `Reparse floor guard` (`scripts/ci/reparse_scope.py`) refuses a `PARSER_VERSION` bump that leaves behind the `REPARSE_FLOORS` entry of a transcript format its diff can alter, or whose `PARSER_VERSION_HISTORY.md` does not end with the new version's entry naming the pull request. The ratchet data (the measured thresholds file and the suite-cost measurement) is staged and uploaded here; the push lives in `ratchet-push.yml`, a top-level `workflow_run` workflow keyed on the ci-gate run's completion (the `master-push` deploy key's secret resolves empty inside a `workflow_call` callee, and a `GITHUB_TOKEN` push is rejected by the ruleset's required `aggregate` check). The leg's `codec` job builds both extensions of `native/`, `claudit_json` and `claudit_shell`, without SSE2 or `__int128` (the codec's scalar scans no default CI build takes, and the portable multiply MSVC compiles) and runs `tests/test_claudit_json.py`, `tests/test_claudit_shell.py`, `tests/test_bash_*.py`, `tests/test_parse_codex_exec_targets.py` and `tests/test_parse_codex_more.py` on that build, runs the same files on a clang build under AddressSanitizer and UndefinedBehaviorSanitizer, then has `native/fuzz/run.sh` spend 300 seconds of libFuzzer under both sanitizers, half on the codec's decoder and encoder, seeded from every line of `fixtures/**/*.jsonl`, and half on `claudit_shell`'s entry points, seeded from the shell commands and Codex exec programs in those files; any sanitizer report or crash fails the job. Every job that installs `backend/requirements.txt` builds both extensions right after it with `scripts/ci/build_native.sh`, the portable cells included, so Windows builds them with MSVC and the arm64 macOS runner takes the NEON path. |
| `ratchet-push` | The data-only push half of the ratchets: fires on completed `ci gate` runs, and only from successful master pushes. Its job takes the deploy key from the `master-push` GitHub environment, lists the triggering run's artifacts, downloads the measured thresholds file and suite-cost measurement independently when present, tightens the suite-cost budgets from the measurement (a downward-only data operation; never raises), and pushes the ratchet commit. It runs no test, dependency or upstream code and stops its ssh-agent after the push. A push refused because master moved is dropped with a notice — the next master run measures and raises instead. Like the pricing bot's deploy-key push, the ratchet commit starts workflow runs, but a `.github/ci-thresholds.json`-only change stays silent in ci-gate by its paths-ignore. |
| `rerun-abandoned` | Re-runs the failed jobs of a `ci gate` run that concluded `failure` or `cancelled` (`gh run rerun --failed`) when every failure is a job that never got a hosted runner — `cancelled` with no runner and no steps — or lost it — `cancelled` on a runner with a step left unfinished and a check-run annotation saying the job exceeded its maximum execution time, which is how a runner that stops reporting ends — and the aggregate failed only at its fold step; a `cancelled` run needs at least one lost job, so a run cancelled by hand or by concurrency is never re-run; at most three attempts in all, and only the newest run for its branch and event: a superseded pull-request run shares the newer one's cancelling concurrency group, and on a push the tests, lint, types, eslint, panel-layout, smoke, docker-smoke, actionlint and codeql legs keep per-branch groups that hold at most one pending run, so an older master run's re-run legs can displace a newer master run's queued leg (`scripts/ci/rerun_abandoned.py` decides). Any other failure is left alone. A re-run that turns a master run green completes it again, so `ratchet-push` still publishes its data. |
| `size-baseline` | Checks size records on pull requests, which need not carry tightened records: a loose one is a notice. `tests/` has a 700-line ceiling (`overrides`) in place of the default 500, so a suite of 501 to 700 lines needs no record. On a master push it tightens the records and commits them itself (`ci: tighten size-ratchet records`) with the `master-push` deploy key. |
| `test-ratchet-comment` | Comments for fork and Dependabot pull requests once `ci gate` completes: it runs test-ratchet's `report` on the triggering run's artifacts, checks out the default branch, and checks out and runs nothing from the pull request. Its `cell` is the canary cell's name, `ubuntu-latest-3.15.2`, spelled as in `tests.yml`, ci-gate's `report` job, `.github/test-times.json` and the `c` record of `.github/ci-thresholds.json`: any other name would report another cell's coverage, or none. |
| `test-data` | Would a refresh-shaped change — moved rates, a newer version in each Claude model family, a new host on each priced model, bumped version constants — break the suite? Perturbs the tree exactly that way (`scripts/ci/perturb_test_data.py`) and runs the full suite against it on the cached Postgres 16 container; no coverage, no ratchet — the verdict is the perturbed suite's pass/fail. Runs on three fixed seeds so the verdict is deterministic (every added `from` stamp follows every real one under any seed, so any seed is safe), crossed with four pytest shards in a seed × shard matrix. Each job perturbs its own tree and runs its shard; the four shards cover the whole suite for each seed. Each seed also starts the Python children and threads of a third of the tests late (`scripts/ci/late_starts.py`), the third its remainder modulo 3 picks, so the three seeds slow every test once; a test that fails that way shows a `late starts` section with the command that repeats it. A combine job reports each seed's verdict and per-phase wall/CPU totals with the shard breakdown. Its wall totals sum the shards' measured work; they are not elapsed workflow duration. A ci-gate leg, skipped on docs-only and setup-only changes. SV-TEST-DATA's enforcement. |
| `test-data-explore` | The daily explorer for `test-data`: draws three consecutive wall-clock seeds and runs the same full perturbed suite per seed, late starts included, naming any failing seed in the run summary. Not a ci-gate leg — a red run means "look at this seed", never "block". A red cell can also be a shard that hit its 15-minute step bound on a slow runner: the step summary's wall seconds beside its CPU seconds, and the slowest tests' durations in the log, tell the two apart. |
| `gate-freshness` | Runs the `publish` sub-action of `Nitjsefnie-Actions/freshness` as the `gate freshness` job on each push to `master` and each `pull_request_target` event on `master`. A head is stale when `master` holds a commit the head lacks that changes a path of the workflow's `gate-paths` input: the workflows, local actions, workflow-run scripts and CI scripts, the ratchet data, the scanner/lint/type configs, the requirements files, the docker-smoke Compose override. On a push it compares every open head: a fresh head is kept, and so is a head whose newest `gate freshness` check is already red; any other head has the newest completed `pull_request_target` run of this workflow re-run, or gets the push run's verdict written when it has no such run or that run is past GitHub's 30-day re-run limit. On `pull_request_target` the job fails unless the event's head's verdict is green, so its own `gate freshness` check carries it; a re-run whose event commit's copy of this workflow differs from `master`'s is red, titled as a gate-definition change. `check-coverage: true` fails the job on every workflow token that names a tracked file or directory that neither `gate-paths` nor `coverage-exempt` covers; each `coverage-exempt` entry carries its reason after `#`. A `.github/ci-thresholds.json` tighten triggers this workflow although the gate suites ignore it. Advisory until the `require-ci-aggregate` ruleset requires the name `gate freshness`; the blocking freshness check is the `ci-gate` aggregate's `Nitjsefnie-Actions/freshness` step. |
| `codeql` | Security analysis for Python, JS and the workflow files; findings go to the Security tab, not the build. It has no push trigger of its own: as a ci-gate leg it analyses a pull request's merge ref, a fork's included, its verdict folds into the required aggregate, and the classifier, not `paths-ignore`, skips it on a documentation-only change. Its concurrency group keys on the pull request and cancels only pull-request runs. `CODEQL_ACTION_HAS_SET_UP_CODEQL` makes the init step skip deleting the runner's preinstalled CodeQL bundle, which took 19 minutes of one 21-minute job. Also runs weekly as a standalone cron, because new queries only ever see code that changed after they shipped. |
| `scorecard` | OpenSSF Scorecard: measures the repository's supply-chain posture (branch protection, signed releases, pinned actions, review history) and uploads the SARIF to code scanning. Weekly on Saturday at 02:41 UTC, off the :23 at which the pricing refresh runs every hour, and on manual dispatch. It is a **trend signal, not a gate** — it runs on no contribution event, so it is never a second verdict on a commit `ci-gate` already judges, and a red scorecard never blocks a release or a merge. Publishing (`publish_results`, over OIDC) happens only on the upstream default branch: a fork's run files into the fork's store, another branch's under this repository's name. The write permissions it needs (`security-events`, `id-token`) sit on the job, never on the workflow, because upstream refuses to publish from a workflow that declares write permissions above the job. |
| `audit` | `Nitjsefnie-Actions/dependency-audit`: `pip-audit` over every requirements file, `backend/requirements.txt` as well as the root ones, resolving the full transitive tree, and `npm audit` over the CI toolchain's `package-lock.json` (`ecosystems: 'python npm'`). `install-retry: 'whole-command'` reruns the whole install after any failure for up to 300 seconds, where `'pip'` retries only the connection errors and responses pip itself retries. `requirements-pyyaml.txt` is passed as `sdist-wheels` because `uvicorn[standard]` in `backend/requirements.txt` pulls in PyYAML, which this repository installs from its pinned sdist. Also runs standalone daily on a cron — an advisory lands without a commit here to hang it on. |
| `panel-layout` | The rendered-layout gate. Drives the real page in headless Chromium against the frozen payload set in `fixtures/layout/` at four viewport widths. The document must be no wider than the viewport, and every panel region's `getBoundingClientRect()` must sit inside its own panel and intersect no other. It exists because nothing else in the suite renders the dashboard, so a layout defect such as a legend drawn over its chart passes every other check. One generic check over every panel, not a suite per panel; no database and no bucket. The browser driver is a devDependency like every other CI tool here. |
| `docker-smoke` | The container leg: builds the `Dockerfile` image and boots the compose stack (`compose.yaml` — the database built from the pinned `compose/postgres/Dockerfile` with its first-boot init, the app on the `file://` fixture mirror) on a bare runner that carries no `CLAUDIT_R2_*` or legacy `R2_*` variables. Asserts the RESOLVED compose config is file-backed and credential-free before `up`, probes `/health` until the startup ingest finishes against the mounted mirror, and tears the stack down under `if: always()`. Both registry images come from the Actions cache (below): every compose call adds `.github/docker-smoke.compose.yaml`, which runs `db` from the cached Postgres tag with `pull_policy: never`, and the build finds the cached base in the local image store because nothing passes `--pull`. A ci-gate leg on every change outside the docs-only, setup-only, bot-data-only and thresholds-only classes. |
| `actionlint` | `actionlint` + `zizmor` over the workflow files themselves and the local composite actions. A broken workflow does not go red, it silently stops running. Runs as a ci-gate leg on every non-docs change; the conflict-marker and commit-subject checks sit in the aggregate job instead, so a documentation-only change meets them too. `actionlint` reads workflows only, so `scripts/ci/action_workflows.py` first writes each `.github/actions/*/action.yml` as a workflow under `.actionlint-actions/` (git-ignored, inside the checkout so that `$/` action references resolve), and a finding in one names the action; `zizmor` reads the actions themselves. |
| `release` | Starts when `ci gate` completes on a successful `master` push, then releases only a commit that itself changed `VERSION`, after every other check on that commit has passed. The `v*` tag is what it creates, not what starts it, and once created the tag is protected against moving and deleting. The release attaches no built files, so there is nothing to build first or to replace. A dispatch releases the branch tip, or the commit its `sha` input names. Dev versions (`X.Y.Z-dev`) tag nothing. A failed release leaves a red `release` run. |
| `release-dispatch` | Manual dispatch validates `X.Y.Z`, pushes its VERSION commit with the `master-push` deploy key, and ends there. On `release` completion, a keyless `decide` job attributes the run to the commit introducing master's current VERSION, then requires a successful release conclusion plus both tag and release probes before the keyed successor pushes the next patch `-dev`. A failed introducer's release leaves a red successor run and blocks that push; other commits' runs exit quietly. Dispatch and successor use separate concurrency groups. Each push is first retried through retry.sh; master movement retries up to three times; rejection on unchanged master fails. Not the `Nitjsefnie-Actions/release-dispatch` `verify`/`publish` actions: they tag the default branch's current head with no VERSION commit, while this repository's tag comes from `release` acting on the VERSION commit, followed by the `-dev` successor that `version-guard` and the tree's VERSION depend on, so no stage of the action can replace one of these. |
| `version-guard` | Fails a master push or PR whose tree `VERSION` names an already-published release (an existing `v<VERSION>` tag). Under the dev-suffix discipline (`0.4.0-dev` between releases) this only ever fires on a missed bump. The hourly pricing bot's own commits are exempt; PRs get no carve-out. |
| `refresh-pricing` | Hourly (and on dispatch): re-fetches OpenRouter's per-provider prices and change logs, and the first-party vendor table (the id, and the serving host when the vendor serves it, of every catalog model under a configured `openrouter.vendor.prefixes` namespace) by vendor prefix. Each run rewrites log-backed histories from the complete listed-pricing log through detection, overlays sampled search/context history, and merges identical dated states. First-seen hosts retain the history-floor import; sampled hosts stay append-only at detection with alternation. Changed data bumps `PRICING_VERSION` and commits to `master` after the suite passes. The manual `backfill_provider_rates.py` CLI shares the rewrite core. The push is a separate key-only job that takes the deploy key from the `master-push` GitHub environment, reachable only from master: it receives the tested data (the two data files, the commit message and the tested base) as an artifact, runs no test/dependency/upstream code, and stops its ssh-agent after the push. Unlike a `GITHUB_TOKEN` push, this starts workflow runs intentionally, so the hourly pricing commit gets a real aggregate verdict on master's tip. A refused push is tried up to three times through retry.sh; if master moved, it is dropped with a notice and the next hourly run re-fetches on the new tip, re-tests in the keyless job, and lands the data there; a refusal while master stood still fails the run after the last attempt. A red run means a host needs a human decision, such as one listing a model at two prices; every other host's moves are still published. A suite shard that runs out its 12-minute step bound on a slow runner also ends the run red, and then nothing is published that hour; the next hourly run retries. See SV-RATE-REFRESH. |
| `claim` | Lets a contributor without write access take an issue: comment `/claim` on an open, unassigned issue and the workflow assigns you; `/unclaim` and `/release` remove only your own assignment. Runs no repository code — it talks to the GitHub API only. See [Claiming an issue](#claiming-an-issue). |
| `pin-guard` | On `pull_request_target`, screens test lines for assertions on a pinned dependency version, tag, SHA or digest, posting review line comments for candidates on changed lines and maintaining at most one status comment per pull request. Holds `contents: read` and `pull-requests: write`, treats candidates as informational (`fail-on-candidates: 'false'`), and never checks out or runs pull-request code. |
| `pr-gate` | Checks every non-draft PR's description against `.github/PULL_REQUEST_TEMPLATE.md` and requires a reference to an issue assigned to the PR's author. A non-conforming PR stays open with a comment naming what is missing and a red `gate` check; an edit or push re-runs the gate. Never runs pull-request code. See [Pull requests](#pull-requests). |
| `secrets` | `Nitjsefnie-Actions/secret-scan` runs gitleaks 8.30.1 over the checked-out working tree (every top-level entry but `.git`) and the full git history for credentials, with the same config and ignore list for both. It downloads the binary and that release's default rules, each checked against its digest, and reads `.gitleaks.toml` and `.gitleaksignore` from the commit the change is judged against (a pull request's base, a push's previous tip, otherwise the default branch's tip); with `useDefault = true` it runs the default rules without the allowlists that exempt a file by its path alone. It then scans a Slack bot token it assembles at run time under that config and fails unless the scan flags it, so a config whose rules miss that token fails too. Runs daily, because a push carrying `[skip ci]` or a commit that predates the workflow is scanned the next morning rather than never. Complements `scripts/secrecy-check.sh`, the local literal-based check for this repo's own known-sensitive strings. |

CI never depends on an anonymous registry image pull succeeding at that
moment when the Actions cache has the image. One composite,
`.github/actions/cached-image/action.yml`, restores an image archive by an
exact key; on a miss it pulls the primary reference with three bounded attempts
and backoff, then tries the same reference on the fallback registry, where there is one, with
three attempts of its own. Only a successful pull from either source is
tagged and saved. Concurrent saves may lose the race without failing the
job. A loaded archive carries a local tag, and callers use that tag, never
a registry reference.

The Postgres image's digest lives in `compose/postgres/Dockerfile`.
`.github/actions/postgres-image/action.yml` derives the key (digest plus runner OS/architecture) and the local
tag `claudit-postgres:<digest>` from its amd64 line; the image is on `ghcr.io` alone, so it has no fallback. The five database workflows (`tests`,
`test-data`, `test-data-explore`, `smoke`, `refresh-pricing`) start
Postgres through `.github/actions/postgres/action.yml` after checkout,
which gets that image, starts the tag with `--pull never`, and waits for
TCP readiness; there are no job `services:` or separate wait steps in
these five workflows. Credentials remain `postgres` and the
published localhost port remains 5432. The hourly `refresh-pricing` job
runs only on master and restores even when rates are unchanged, warming
master's entry for PR reads and keeping it active within the cache's
seven-day unused-entry expiry. Its dependency installs still use no cache.
`docker-smoke` restores that same Postgres entry. It also caches the
Dockerfile's base — its `FROM` reference on `mirror.gcr.io`, with
`public.ecr.aws/docker/library/python` at the same tag as fallback — saved under
the Dockerfile's exact reference. That base is tag-pinned, so its key adds
the ISO week (UTC): an entry is restored only in the week it was saved, so
the build never uses a base more than seven days old. The leg runs on pull
requests and master pushes alike, except for a change that is docs-only or
bot-data-only; the first master push in a week that runs it saves that
week's entry for PR reads, and a week with no such push leaves each PR to
pull and cache its own on its first run. The workflow reads the reference
from the Dockerfile's `FROM` lines and fails unless the build stage and the
final image name the same tag. A cold cache needs access to at
least one registry; if both sources fail, the job reports the cache miss
and each registry's answers in the log.

The native reparse gate's compiler image, the full `python` image pinned in
`.github/actions/reparse-bench/Dockerfile`, is cached the same way under its
digest.

Python dependency caches follow one rule: restore on any event, save only
from a push of `master`. `refresh-pricing` leaves its dependencies
uncached. The explicit `actions/cache/restore` / `actions/cache/save`
steps are used instead of `cache: pip`, whose post-job save runs after the
pull-request checkout, so untrusted PR code could write the cross-run
cache a later master run installs from.
`tests/test_workflow_pip_cache.py` pins the shape.

Artifact uploads and downloads go through the local `.github/actions/artifact-upload` and
`artifact-download` composites, never `actions/upload-artifact` or `actions/download-artifact`
directly: the upstream artifact client raises ENOTFOUND, ECONNRESET, ETIMEDOUT, ECONNREFUSED and
EHOSTUNREACH without retrying, so one transient artifact-service error fails the step. A composite
runs the pinned action up to three times, 5 s then 10 s apart (`scripts/ci/retry.sh`'s bounds), and
an upload retry overwrites. `scorecard.yml` uploads its results artifact up to three times inline
for the same reason: Scorecard publishing restricts its job to listed actions with no run steps, so
it retries back to back, with no local action or wait step. These retries are shipped behaviour; do
not remove them.

If you are changing dependencies, run `pip-audit -r backend/requirements.txt
-r requirements-test.txt`, then `pip-audit -r requirements-dev.txt`,
`pip-audit -r requirements-pyyaml.txt` and `pip-audit -r requirements-build.txt`, too.

The suite creates and drops its own `claudit_test_run_*` databases, so it
needs a Postgres your user can `createdb` on. For a private cluster, run
`eval "$(scripts/scratch_pg.sh start .pg 5443)"`; use `scripts/scratch_pg.sh
env .pg 5443` to print its exports again, and `scripts/scratch_pg.sh stop .pg`
to stop and remove it. Every name carries a per-run tag from
`tests/scratch_db.py`, so two suites can share one server; a new test module
creates and drops its databases through that helper only. A run drops what
it created even when tests fail, and sweeps leftovers of killed runs once
they are six hours old and their run no longer holds its lease connection.
It does not touch your real data and never contacts R2.

Two tests are worth knowing about before you touch pricing:

- `tests/test_pricing_data.py` drives the real `src/parser.js` through
  `node` and asserts it and `backend/pricing.py` price every row of
  `src/pricing.json` exactly as the file says, either side of every
  cutover. Change one side's resolution logic only and this fails, by
  design. Skips its node cases if `node` is absent — do not take a skip
  as a pass.
- `tests/test_ingest.py::test_parallel_ingest_matches_sequential_exactly`
  ingests the same mirror at `CLAUDIT_INGEST_WORKERS=1` and `=8` and requires
  byte-identical output. If you touch ingest concurrency, this is the test
  that catches you. Its sibling in
  `tests/test_ingest_pipeline.py` pins the process-pool pipeline
  against the same bar: forkserver parse children plus persist
  threads must land exactly what the in-process pipeline lands, and
  `test_process_pool_persists_survive_a_per_file_failure` pins per-file
  failure isolation there.

## If you change how cost is computed

Which constant you bump depends on what changed. A cost-only change —
the rates in `src/pricing.json`, or how they are applied — bumps
`PRICING_VERSION`, the code constant in `backend/constants.py`, in the
same commit: the next ingest reprices stored `cost_usd` from each
record's own stored columns, with no reparse and no R2 fetch (see
SV-REPRICE). A change to parser semantics bumps `PARSER_VERSION`
instead and raises, in `REPARSE_FLOORS`, the floor of every transcript
format it can alter (SV-PARSER-VERSION); those formats' files reparse on
the next ingest. The same bump ends `PARSER_VERSION_HISTORY.md` with
`- **<version>** (#<pull request>) — what changed`, so open the pull request as
a draft first, then push the entry. Without the matching bump, stored rows keep
the old numbers and the dashboard silently mixes them. Mention the bump in your
PR so deployers know a reprice or reparse is coming.

Rates live in `src/pricing.json`, which both `backend/pricing.py` and
`src/parser.js` read. Record a price change by appending an entry to the
row's history; never edit an existing one.

## Module map

What each file holds; `AGENTS.md` keeps only the family-level map.

```
backend/          — FastAPI application
  app.py          — startup/shutdown, route mounting, static serving,
                    index.html rewriting (cache-bust, auth injection)
  api.py          — router assembly + the small panel endpoints
                    (/api/me, /api/projects, /api/tool-usage,
                    /api/tool-error-rate, /api/activity-heatmap,
                    /api/cost-by-context, /api/cost-by-agent,
                    /api/reply-latency, /api/events SSE, /api/models,
                    /api/context-growth/{agg,session}); includes the
                    sub-routers below
  api_common.py   — shared endpoint helpers: dated-rate fold,
                    _parse_range/_bucket_seconds/_iso,
                    main_file_sql/counted_files/unsplit_cache_sql
                    (the one resolver of a session's main file and file
                    copies, the files each session counts in summaries
                    and distributions, and the one unsplit cache-write
                    SQL expression)
  buckets.py      — the page's time zone and the display buckets on its clock
  rate_boundaries.py — per-(model, provider) rate-change instants, in
                    pricing.resolve's order (SV-DATED-RATES)
  timing.py       — CLAUDIT_TIMING flag, logger setup, Phases collector
  api_dashboard.py — /api/dashboard (sources/queries/build split)
  api_cache.py    — /api/cache (prompt-cache totals from usage_rollup, TTL-split cost,
                    top requests)
  api_sessions.py — /api/sessions*, transcript, sidecar
  api_export.py   — /api/export PNG render subprocess
  api_context_impact.py — /api/context-impact: the files costing the most
                    context over a window, from context_impact_rollup
  api_errors.py   — /api/api-errors: API errors per bucket and kind, and
                    the unrecognised ones as a list guests do not get
  api_limits.py   — /api/limits: each account's subscription limits and their
                    course; limits.py reads CLAUDIT_LIMITS_FILE into limit_reading
  api_period_before.py — /api/period-before: what the time of the same
                    length before a range came to
  api_project_course.py — /api/project-course: cost or tokens by project
                    per column of time, and how often each was first
  api_web_metrics.py — POST /api/metrics beacon sink and GET
                    /api/web-metrics p50/p75 readout
  constants.py    — dependency-free shared constants; keeps the
                    api/ingest import graph acyclic
  turn_flags.py   — pre-request events, folded onto the NEXT request as
                    records.turn_flags
  parse.py        — JSONL → records, ctx_turns, rate_limit_hits,
                    api_errors, tool_uses (incl. per-call churn); the SV-PARSER-SPEC
                    Claude path; parse_file() sniffs the format and
                    dispatches lane formats
  error_records.py — API error records of a Claude or kimi-code transcript:
                    the kind tables (SV-API-ERRORS) and one record's row;
                    also the account-cap test of rate_limit_hits
  agent_sidecar.py — agent meta.json sidecar classification: role,
                    teammate marking, teammate_name; parses no transcript
  prompt_gate.py  — XML-open deny-by-default prompt gate: a user text
                    opening with a tag is harness-injected unless on the
                    pasted_content keep-list; denied texts count no
                    prompt and split no ctx turn; latency anchors separately
  reply_timing.py — independent Claude reply/generation clocks: reply latency
                    anchors on non-interrupt user text; generation spans use
                    any non-replayed user line through a message.id's last line;
                    CLAUDIT_COLLECT_GENERATION_SPEED via explicit policy
                    (registry default on; Claude only, other lanes NULL)
  codex_fork.py   — the Codex rollout's first declared model, where a
                    fork's own history begins after the history it
                    repeats, marked for the canonical rank (issue #687),
                    and what a first snapshot books, each from the stored
                    rollout it repeats or goes on from where its own
                    lines do not tell
  parse_codex.py  — Codex rollouts: cumulative-token differencing,
                    cross-file request identity, long-context meter,
                    apply_patch churn
  parse_kimi.py   — both Kimi wire formats (kimi-code, legacy kimi-cli)
  kimi_content.py — kimi-code content and tool-call helpers
  parse_common.py — machinery shared by all parsers: per-file state,
                    turn bookkeeping, billing-row builder, tool-result
                    settling and error_kind, _dispatch_prompt_shape,
                    ctx-turn builders
  json_shape.py   — decoded-JSON object/array guards
  parse_lanes.py  — sniff_format and the lane→claudit row adapter
                    (to_claudit); legacy Kimi tool ids namespaced by file
                    key; lane default roles → DEFAULT_AGENT_TYPE
  key_layout.py   — object key → (project, session, is_main) for both
                    layouts (Claude's <project>/<session>/<stem>.jsonl,
                    lanes' sessions/<project>/<session>/wire.jsonl);
                    pairs subagent transcripts with their meta.json
  lane_markers.py — stored project.json markers (etag + reader version);
                    refetched only when missing or stale
  lane_projects.py — lane-project identity: stored hash→project_id
                    fallback, marker→stored→hash resolution, stall rekey
  project_aliases.py — per-deploy alias fold (SV-PROJECT-ALIASES)
  branding.py     — brand values → title/meta/logo/sign-in page/export
                    filename (SV-BRAND-ESCAPE)
  tool_errors.py  — tool-result text and the harness-generic failure
                    classification (SV-WHY-COLUMNS)
  target_paths.py — keys under which two spellings of a target path are
                    one file (Windows drive/UNC/device vs POSIX incl.
                    Git-Bash /c); no filesystem lookup
  instruction_files.py — a transcript's start directory and the instruction
                    files its attachments load (path and length only)
  bash_churn.py   — the lines and paths of an inline Python script, read
                    with `ast` and bound into claudit_shell, which counts a
                    Bash command's lines and finds the files it reads and
                    writes (SV-BASH-CHURN, SV-CONTEXT-INTAKE); an Edit's churn
  pricing.py      — model and (model, provider) rate resolution; logic
                    only (SV-RATE-DATA, SV-PROVIDER-RATES)
  pricing_load.py — loads src/pricing.json's rate tables, checked; pricing.py
                    binds them on first use, startup eagerly (SV-RATE-DATA)
  long_context.py — the long-context meter's global constants (threshold,
                    multipliers) — the DEFAULT band a model without
                    long_context_meters bands keeps; dependency-free; the
                    meter membership and per-model bands are
                    pricing.json data (long_context_meters), re-exported
                    through pricing.LONG_CONTEXT_MODELS/_METERS
  rate_fingerprint.py — per-(model, provider) digest of the rate data
                    resolve() consults, plus the pricing modules' source;
                    the reprice pass's clean restamp proves a row clean
                    from it (SV-REPRICE)
  ingest.py       — R2 walk, reparse decision, two-phase persistence,
                    ingest_done SSE
  ingest_walk.py  — project identity and stored-version helpers
  ingest_persist.py — `_persist`: one file per transaction
  ingest_rows.py  — a file's fact rows, written by COPY where they
                    differ from the stored ones
  ingest_api_errors.py — a file's api_errors rows, and which copy of an
                    error counts (SV-CANONICAL-FLAG)
  ingest_repeated.py — how much of a subagent's file repeats its
                    session's history (SV-CANONICAL-FLAG)
  ingest_progress.py — /health: progress readout, the cache block
                    (outcome counters + pool gauges), last-ingest row
  ingest_timing.py — per-run timing state
  ingest_scope.py — per-run dirty scope and derived-state fingerprint
                    (SV-ROLLUP, SV-SCHEMA-AUTOAPPLY)
  ingest_fetch.py — fetch/parse worker pools, cooperative abort, thread
                    and process pipelines (CLAUDIT_INGEST_PARSE_PROCESSES /
                    CLAUDIT_INGEST_PERSIST_THREADS); re-exported via ingest so
                    tests keep their patch seams
  ingest_resolve.py — per-item outcome pairing (resolve /
                    resolve_futures), failure booking and the fetch
                    error classes; split from ingest_fetch for size
  ingest_rollup_state.py — suppression, canonical flags,
                    replayed-model adoption, teammate resolution
  ingest_rollup_ranges.py — the source rows in a scoped rollup's time ranges
  ingest_rollup_hourly.py — the eight hour-keyed rollup rebuilds
  ingest_rollup_context.py — context_impact_rollup rebuild: per project-day
                    and file, read and instruction characters times requests,
                    and each file's sums over all days
  ingest_rollup_latency.py — latency_rollup and response_size_rollup
                    rebuilds
  ingest_rollup_web_metrics.py — web_metrics_rollup rebuilds, over the
                    beacon retention window
  ingest_rollups.py — compatibility re-exports of the derived rebuilds (their order
                    lives in ingest.py)
  ingest_reprice.py — the reprice pass: recomputes cost_usd,
                    long_context and the stored meter factors of
                    records_price in place, no R2 fetch (SV-REPRICE)
  ingest_orphans.py — orphan sweeps: file rows whose R2 key is gone,
                    unreferenced projects
  ingest_scan.py  — the ingest's listing scan: transcripts paired with
                    meta.json sidecars (_Wire), lane markers; every
                    LIST_SPLIT_EVERY-th stored key per bucket is a split
                    point of the listing
  ingest_runs.py  — ingest_runs row lifecycle: open at run start, close
                    at run end; failure summary for /health
  ingest_lockwatch.py — liveness guard for the db-wide ingest advisory
                    lock; a lost lock aborts the run
  ingest_warm.py  — response-cache warming after an ingest or restart
                    (warm_common, WARM_RANGES), of the ranges opened lately
  r2.py           — S3 client with file:// mirror fallback; get_object
                    consults the deploy's disk blob cache when handed an
                    etag (#684)
  r2_client.py    — builds r2.py's S3 clients from one session per
                    process (one lock); their parser reads S3's
                    XML LastModified shape with fromisoformat, every other
                    timestamp with botocore's own parser
  r2_list.py      — the concurrent S3 listing: each bucket listed as key
                    ranges between sorted split points (StartAfter, both
                    bounds filtered client-side); a bucket without split
                    points lists as one stream
  r2_list_timing.py — CLAUDIT_DEBUG_LIST_TIMING: the listing's per-range,
                    per-bucket and per-pass timing lines
  auth.py         — PBKDF2-SHA256 hashing/verification
  login.py        — /login, /logout, /login/guest, rate limiting
  login_page.py   — the sign-in page's HTML template and response
                    builder; every slot escaped at its own site, CSP
                    nonce on the inline style (SV-BRAND-ESCAPE)
  login_workers.py — runs login CPU work without releasing its
                    admission slots early (WorkerReservation)
  session.py      — HMAC session cookies, auth middleware, guest sentinel
  events.py       — thread-safe SSE broadcaster
  sse.py          — SSE body iteration and ownership of its waiters
  db.py           — viz_pool (claudit) and auth_pool (auth DB,
                    READ-ONLY); pools never join across DBs
  pool_reset_debug.py — CLAUDIT_DEBUG_POOL_RESET: the thread and stack
                    behind a viz-pool connection returned or checked out
                    non-idle
  cache.py        — LRU for raw transcript bytes (256 MB, 20-min idle)
  cache_outcomes.py — the response cache's outcome counters; invalidate()
                    logs the since-last-invalidate window, /health the totals
  blob_cache.py   — disk blob cache for unchanged R2 objects, keyed
                    (bucket-qualified key, etag), raw compressed bytes,
                    best-effort, mtime-LRU prune (#684); the orphan sweep
                    evicts a deleted file's entry
  web_metrics.py  — the beacon sink's closed vocabulary and its write;
                    the rollup grain's only writer
  schema*.sql     — applied at every startup as one script under one
                    stamp, in db.SCHEMA_PATHS order (SV-SCHEMA-AUTOAPPLY)

public/           — index.html (React/Babel bootstrap; rewritten per
                    request to inject window.BACKEND_URL, window.IS_GUEST
                    and mtime ?v= cache-busts), app.css (dark theme)

src/              — served at /src/* (in-browser Babel)
  app.jsx         — shell, routing, dashboard fetcher, SSE, synthetic
                    preview
  parser.js       — browser transcript parser (SV-PARSER-SPEC)
  rates.js        — browser rate resolution, pricing.resolve's mirror
                    (SV-RATE-DATA); what computeSessionStats prices
                    through; the Claude-path meter decision
                    (longContextFlagFor)
  pricing.json    — every rate table (SV-RATE-DATA)
  parser-lanes.js — browser lane sniff + shared helpers + the lane
                    entry dispatching each format to parser-codex.js
                    or parser-kimi.js + window.LONG_CONTEXT_* +
                    longContextThresholdFor + longContextFactorsFor
                    (SV-PARSER-SPEC lockstep)
  ctx-input.js    — window.usageCtxInput, one call's context size (the
                    browser half of backend/ctx_input.py), and
                    window.computeTurnStats, the per-turn context rows
                    (SV-PARSER-SPEC)
  parser-codex.js — browser codex lane parser: cumulative-token
                    differencing, first-declared-model attribution,
                    replay-prefix marking, multi-load record dedup
                    (SV-PARSER-SPEC lockstep)
  record-dedup.js — browser half of the canonical winner rule
                    (SV-CANONICAL-FLAG): an original beats a replayed
                    copy, an attributed copy an unattributed one
  dashboard-binning.js — bin width, never finer than the server bucket
  dashboard-fetch.js — the Overview's /api/dashboard request state
                    (loading / empty / error outcomes) and the loaders of
                    the panels and the Cache page: a panel request waits
                    for the dashboard request, and a superseded
                    selection's answer or failure changes nothing (plain
                    JS, so node can execute it)
  dashboard-summary.jsx — the Overview's status block and its tiles, with
                    their change against /api/period-before
  model-colors.js — a colour for every model, tool and agent type: the listed
                    ones, and one apart from all given so far for any other name
  dashboard-charts.jsx — core SVG panels
  chart-keys.jsx  — the slider that reads a chart's tooltips out by keyboard
  dashboard-charts-extra.jsx — context growth, cache TTL panels
  context-growth-view.jsx — context growth components
  context-impact-panel.jsx — Context Impact by File: /api/context-impact's
                    rows, each bar split into reads and instruction loads
  api-errors-panel.jsx — API Errors: /api/api-errors's counts stacked by
                    kind (the kinds' labels and colours), and the list of
                    unrecognised errors
  limits-panel.jsx — the subscription limits: used, even pace, and the course
  project-course-panel.jsx — Cost and Tokens by Project: the totals, or
                    /api/project-course's columns
  detail-pane.jsx — session detail / inspector
  sessions-list.jsx — sessions page: sortable table of reconstructed
                    sessions
  timeline-selection.js — shared Inspector timeline-selection: the one
                    clamped selection index every consumer derives from
  event-helpers.jsx — event formatting helpers
  synthetic-data.js — synthetic dashboard data
  views/          — cache-view.jsx, context-growth-view-v2.jsx

scripts/plots/    — DB-backed usage plot (ccusage_plot_db.py, _render.py,
                    _timeline.py) over `records` and `records_price`;
                    visual parity with upstream nhz-io/ccusage-plot

native/           — the backend's C extensions, claudit_json (JSON) and
                    claudit_shell (recorded shell commands), built by
                    setuptools (pyproject.toml) from the hash-pinned
                    requirements-build.txt
  src/            — claudit_json: module.c (loads, dumps, Decoder),
                    decode.c, validate.c, shape.c (decoding), encode.c,
                    dtoa.c (shortest float digits), simd.h (SSE2, NEON or
                    SWAR and scalar scans).
                    claudit_shell: sh_module.c (bind, churn, scan, analyze,
                    churn_survives_error, program_churn, program_targets,
                    windows_absolute), sh_text.c
                    (arena, slices, hash table),
                    sh_words.c (tokenizer, redirects, options),
                    sh_heredoc.c (bodies, what their line does with them,
                    literal loops), sh_dashc.c (inline Python),
                    sh_targets.c (write commands' destinations),
                    sh_effects.c (echo, printf, sed and copies through a
                    pipeline), sh_churn.c (the counts, and which survive a
                    later stage's failure), sh_scan.c (read and write targets
                    of one command, its cwd and names), sh_walk.c (compounds,
                    wrappers, function calls), sh_segments.c (segments,
                    captures, redirects, what a list leaves), sh_cases.c,
                    sh_functions.c, sh_paths.c (paths resolved against the
                    cwd, POSIX and Windows), sh_js.c (a Codex exec program's
                    tokens), sh_codex.c (the commands and patches its calls
                    are given as literal text)
  claudit_json-stubs/, claudit_shell-stubs/ — the .pyi stubs pyright reads
  fuzz/           — a libFuzzer harness per extension and run.sh, which
                    splits its time between them (interpreter:
                    `CLAUDIT_PYTHON`, default python3) and which CI's codec
                    job runs under ASan and UBSan

scripts/ci/build_native.sh — installs requirements-build.txt, then builds
                    native/ into the job's Python; every CI job that
                    installs backend/requirements.txt runs it next

scripts/ci/retry.sh — the shared bounded retry for workflow network reads
                    and bot pushes to master (3 attempts, 5 then 10 s
                    apart); a job that calls it without a checkout first
                    writes an identical copy. It bounds how often a
                    command runs, never how long one attempt takes: a
                    `gh` call or an npm install runs under `timeout -k`
                    at its call site (npm's own 300 s limit is per
                    request, not per install, and against a registry
                    that never answered npm outlived the TERM, so the
                    kill is what ends it), git over ssh ends through
                    the connect and keepalive options in
                    `GIT_SSH_COMMAND`, git over HTTPS through
                    `http.lowSpeedLimit`/`http.lowSpeedTime`, and pip
                    and the browser download end a stalled read
                    themselves (tests/test_workflow_stall_bounds.py)

tests/            — pytest suite (conftest.py forces file-mode R2 and
                    test-safe env defaults)

fixtures/         — parser/, codex/, r2_mini/ (SV-FIXTURE-SIZE)

examples/         — claudit.service

.claude/rules/    — Doctrine — the cross-cutting core (SV-* rules)
.claude/skills/   — Doctrine — one skill per domain (SV-* rules)
```

## House style

- **Python** — `from __future__ import annotations` at the top of every
  module. Type hints throughout. Raw SQL via psycopg3, no ORM.
- **SQL** — parameterised (`%s`) always. Never interpolate a value into a
  query string.
- **JS/JSX** — ES2020-ish, React function components, shared helpers hung
  on `window.`. No transpile step beyond in-browser Babel.
- **Naming** — `snake_case` in Python, `camelCase` in JS, singular SQL
  table names.
- Lint config lives in `.pylintrc`, `setup.cfg`, `pyrightconfig.json`
  and `eslint.config.mjs`, and CI enforces all four. Formatting opinions
  (line length in particular) are switched off on purpose — match the
  surrounding file for style, and treat anything the linters do flag
  as a real finding.

### Commit subjects

Every commit message follows
[Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/):
`type(scope)!: subject`, the type one of `build`, `chore`, `ci`, `docs`,
`feat`, `fix`, `perf`, `refactor`, `revert`, `style` and `test`; the scope
and the `!`, which marks a breaking change, are optional. The format binds
the messages automation writes as well: the bot pushes to `master` and
Dependabot's updates. One rule narrows it: a workflow's
`name:` may be a scope only with the `ci` type — the type disambiguates
shared names, `ci(tests)` changes the tests workflow, while `fix(tests)`
fixes the suite. `tests` is the one scope that is both a workflow name
and a subject of its own; a second shared name needs its own sentence
here before the check exempts it. `scripts/ci/commit_scopes.py`, in the
aggregate job on every pull request, refuses an outgoing subject outside
the format (an unknown type, a `!` anywhere but right before the colon, no
`: ` and description) or breaking the scope rule. The subjects git and
GitHub write themselves that the script's docstring lists (the common merge
shapes, `Revert "…"`, `Reapply "…"`) are listed and admitted unexamined; any
other merge subject is refused.

## Pull requests

Open the description from [`.github/PULL_REQUEST_TEMPLATE.md`](.github/PULL_REQUEST_TEMPLATE.md):
an admission gate checks every non-draft PR's description against that
template and requires the PR to reference an issue assigned to its
author — claim the issue first (see [Claiming an issue](#claiming-an-issue)).
A non-conforming PR stays open with a comment naming what is missing
and a red `gate` check until an edit or push fixes it. The
gate never checks out or executes pull-request code, and an
agent-authored PR meets the same template.

Small and single-purpose beats large and comprehensive. In the
description, include:

- what changed and why,
- the gates run and their outcomes, in the template's Testing checklist,
- for a performance change, a before and after measurement rather than an
  assertion that it should be faster.

A bug report that pins down *where* the arithmetic goes wrong is worth as
much as a patch, and is often easier to review. If you are unsure whether
something is a bug or intended, open an issue and ask — a wrong premise
caught early is cheaper than a correct fix to the wrong problem.

Configuration uses `CLAUDIT_` names (SV-ENV-PREFIX). Unprefixed names shipped
in v0.4.0 keep working as fallbacks; a prefixed value wins.
`compose.yaml` does the same for the earlier unprefixed name of
`CLAUDIT_POSTGRES_HOST_PORT`, shipped in v0.5.0, which gives no startup
warning. Rename old `.env` keys to avoid startup warnings. Unreleased settings
such as `GUEST_LOGIN` and the blob-cache settings have no fallback.
