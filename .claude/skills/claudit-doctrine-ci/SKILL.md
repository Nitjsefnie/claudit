---
name: claudit-doctrine-ci
description: Use before changing a workflow, a CI script or threshold, a test's data or a fixture.
---

# claudit Doctrine — CI and tests

## CI thresholds are self-raising ratchets (SV-CI-RATCHETS)

Coverage is governed by `.github/ci-thresholds.json`, validated by
`scripts/ci/thresholds.py` and enforced by `ci-gate.yml`'s `report` job
(`Nitjsefnie-Actions/test-ratchet`) — never hand-set numbers in a workflow. Module size is gated by the
`Nitjsefnie-Actions/size-ratchet` action, whose records live at
`.github/size-baseline.json`, not in this document.

- Coverage: per language (`python`, `javascript`, `c`), `measured` and
  `floor = measured − 1.5`. `report` merges the canary cell's shards
  and, on a `master` push, raises a record only when the run beats
  `measured` by more than the 1.5 hysteresis.
  Never lower a floor by hand, for any reason.
- Python measures the canary cell's pytest run (`source: backend`).
  JavaScript is the V8 coverage of every Node process the tests start,
  narrowed to `src/**/*.js` (`javascript`) — the files node executes. `.jsx` panels are
  outside it: node parses no JSX, and an eval'd fragment has no file
  URL to map. C is the gcov line coverage of `native/src` (`c`): only
  the canary builds `native/` with `CLAUDIT_NATIVE_COVERAGE=1`
  (`gcc --coverage`, unoptimised), and `run` reads its `.gcno` and
  `.gcda` files under `native/build` with that gcc's `gcov`. A record
  `report` seeds carries the `cell` it was measured on. Each language
  gates against its own floor in `report`.
- **The gap sits above the measured value for every cost family, and
  Below it for every quality family.** This is not a typo: coverage is
  a quality (higher is better, `floor = measured - 1.5`); a cost
  family's `floor` is the ceiling the recorded value may be exceeded
  by, `floor = measured + 1.5`, and only a run that got cheaper moves
  it. Writing a cost family the coverage way round puts the ceiling
  below the measurement that recorded it, and every later run at that
  measurement fails a gate no change can satisfy.
- Reparse (`reparse`): one record per phase of one reparse pass
  (`scripts/ci/reparse_bench.py`, called from `tests.yml` through
  `.github/actions/reparse-bench`), each phase carrying two instruments
  because each sees something the other cannot — and only one of them
  gates:
  - `bytecodes` — hundreds of bytecode instructions per file, counted
    with `sys.monitoring`'s instruction event
    (`scripts/ci/reparse_phases.py`). Exact: the same tree retires the
    same number on a loaded machine and an idle one, under any
    `PYTHONHASHSEED`. It catches the uniform per-file slowdown, and
    needs no amplification to be stable; its gap is sized for
    interpreter drift, not for noise. This is the gated instrument: the
    enforced set is `thresholds.REPARSE_GATED_METRICS`, which the gate
    reads, and it fails closed — a count that was not taken fails the
    gate, because a gate whose only instrument is missing must not read
    as a pass.
  - `share` — the phase's percent of that run's own CPU,
    `time.process_time()` (never wall). Scale-free inside one run; it
    shows where the pass spends its work, and it is still measured,
    printed and recorded — but it is telemetry: nothing compares it
    against the recorded share budgets and the ratchet never tightens
    them. A proportion of a timed run is not a count of work: its
    runner-to-runner spread measures 1.9-2.7 points against the 1.5-point
    gap it would be judged against, and it moves when the corpus mix
    shifts between formats of different parse cost even with no code path
    slower and every count under its own ceiling.
    The measurement doctrine's own principle decides it: counters gate,
    derived proportions do not. The share members stay in
    `.github/ci-thresholds.json`, carrying the reading they recorded, and
    the loader and the direction guard keep validating and defending them
    like any recorded number; nothing fails on them.
  Both are costs: `floor = measured + 1.5`, and
  `scripts/ci/reparse_ratchet.py` mirrors the coverage raise with every
  comparison reversed, one gated phase at a time. The pass is
  decomposed by wrapping the callables the real path calls, and the
  residual — everything they do not account for — is a phase of its
  own, named and ratcheted, so an unmeasured phase cannot hide inside a
  measured one. `perf stat`'s machine-instruction count rides along as
  a cross-check and nothing more: it prices a whole process rather
  than a phase, and needs a counter facility a hosted runner may
  refuse. When an instrument is unavailable the bench prints not
  Measured with the reason — an absent measurement must never read as
  a passing one. Budget raises require a judged feature commit under
  the direction guard's rule below. Every run that wrote its measurement
  uploads it as the `reparse-measurement` workflow artifact. An absent
  family gates no recorded budget; master seeds it from that run's
  measurement through `reparse_ratchet.py`'s tighten path.
- Native reparse (`reparse_native`): compiled code retires no bytecodes,
  so the shell-command analysis (`native/src/sh_*.c`) has one cost record
  of its own, the C source lines it executes per parse pass, in
  thirty-thousands of lines. `scripts/ci/reparse_native.py` builds a
  scratch copy of `native/` with `CLAUDIT_NATIVE_COVERAGE=1`, parses the
  pinned shell-calling fixtures (`scripts/ci/reparse_native_files.txt`)
  through `parse_file` in one child N times and in another zero times,
  and differences their `gcov --json-format` line counts. The count
  follows the gcc that built the code, so the same action measures it in
  the image `.github/actions/reparse-bench/Dockerfile` pins by digest; a
  new compiler that moves the reading removes the family with its
  `reparse_native=definition` trailer. Independent of
  machine load, with no privileged counter (`perf stat` finds no events
  on a hosted runner); exact but for the address-keyed hash table's probe
  counts, which address randomisation moves by far less than one 0.1
  step. Its gate step is separate from the bytecode gate's, so each
  prints its verdict whatever the other's is, and
  its measurement rides in the `reparse-measurement` artifact; it fails
  closed on a count not taken or a `sh_*.c` file the workload no longer
  reaches. `floor = measured + 1.5`; master's ratchet job seeds an absent
  record and tightens it past the hysteresis with `--tighten`.
- Pylint suppressions (`pylint_suppression_baseline`): the per-file
  count of inline `pylint: disable`/`disable-next` comments naming a
  complexity check (`too-many-*`) over tracked `*.py` under `backend/`
  and `scripts/` (`tests/` stays outside), checked and tightened by
  `scripts/ci/suppression_baseline.py` under the same never-added,
  never-raised, only-shrinks rules as the size-ratchet action applies
  to its records.
- Comment share: `.github/workflows/comment-share.yml` runs the pinned
  `Nitjsefnie-Actions/comment-ratchet` action on every pull request,
  checking against the records at its base. The action measures tracked
  Python, JavaScript/TypeScript, YAML, shell and SQL files at a 15% target;
  only files above it carry exact `[comment bytes, non-whitespace bytes]`
  records in `.github/comment-share.json`. On a master push the action
  tightens the records and commits them itself with the `master-push`
  deploy key. Keep the action pinned and its records
  separate from `.github/ci-thresholds.json`.
- Suite cost (`suite_cost`): per-phase instruction counts (millions of
  bytecode instructions, one decimal; phases `collection`, `run`,
  `residual`) of one pytest pass over the pinned fixture
  `scripts/ci/suite_bench_files.txt`, measured by
  `scripts/ci/suite_bench.py` with `sys.monitoring`'s instruction
  events (the `process_time` fallback is telemetry that fails closed
  at `--check`). This is the suite-cost gate's instrument — runner wall is void, and a
  count is exact within one environment state (the bench records its
  across-state bound) — and the gap sits above the measured value because the number is a
  cost ceiling, not a quality floor. The measured workload loads the
  bounded `scripts/ci/suite_pricing_doc.json`, not the deployed
  document: the bench sets the tables from it, unread, before any
  counted window opens (bench-side injection; the deployed app gains no
  override — `backend/` reads no environment and always loads
  `src/pricing.json`), so a data-only refresh cannot move the gate;
  `tests/test_suite_cost_pricing_growth.py` fails when the
  measurement moves with, or cannot run without, the deployed document
  (issue #840).
  Seeded and tightened from a runner measurement by the master-push
  bot (`suite_ratchet.py --tighten`, past the 1.5 hysteresis for existing
  budgets, both fields, never raised). The gate and the
  master-push record path share that environment; `residual` is
  environment-sensitive, so a non-runner seed would gate runners red.
  The interpreter micro is pinned in the
  workflows that run the bench. The budgets are bound to the workload
  They measured: the fixture's files, the conftest and the helpers they
  import all live under ``tests/``, so a change to that tree's content
  can move the counts with no fixture-list, interpreter or machine
  change. Every
  measurement records the workload identity `tests_tree_lines` (the
  tests/*.py line total) whenever its tree has one, and a seed writes
  it beside the budgets when its reading carries it; the gate names a
  drifted identity when a phase breaches instead of reading it as
  slowness, and the guard refuses a hand-moved identity on an
  established family. A fresh seed binds the budgets to the measured
  tree; a breach never licenses moving the recorded identity.
- Any entry or family may be removed in a PR for exactly two reasons:

  1. What it measures is gone from the tree: its file, test or family
     was deleted, renamed, split or merged. A successor is seeded fresh.
  2. The recorded number is wrong or no longer comparable: a fixed
     measurement bug, or a tool, tool-version or counting change that
     redefines the metric. Show before and after numbers on the same tree.

  A breach is never a reason: over a cost budget, trim tests; under a
  coverage floor, add tests. The before/after numbers are review evidence
  in the seat's report to the manager, never the PR body or PR comments.
- The direction guard (`scripts/ci/thresholds_guard.py`, a step in
  `tests.yml`) enforces the mechanically checkable removal rule: a removed
  entry whose subject still exists is refused unless the judged range
  carries a `Thresholds-Removed: <entry>=<bug|definition>` trailer naming
  it. Tokens are exact; only the path-typed baseline family
  (`pylint_suppression_baseline`) admits a bare
  family name declaring its entries, while `coverage`, `suite_cost`,
  `reparse` and `reparse_native` require full entry names.
  Path-typed baseline entries whose file is gone need no declaration.
  Coverage languages, `suite_cost`, `reparse` and `reparse_native`
  always need one.
  Missing or unreadable history fails closed. The judged range is
  merge-base..HEAD on a PR, the pushed range on a push; declarations do
  not replace review of the removal reason and measurement evidence.
- An absent entry or family is seeded from its measurement on the next
  full master run: `report` for coverage; `reparse_ratchet.py`'s tighten
  path from the reparse measurement and `reparse_native.py --tighten`
  from the native one; `suite_ratchet.py --tighten` from
  the suite measurement through `ratchet-push.yml`; and the baseline
  writer (`suppression_baseline.py`)
  with `--tighten` for its entries; coverage
  without a calibration still measures and reports, but gates no floor.
  A thresholds-only change schedules no measurement; a valid removal
  ships with the code change or subject deletion that justifies it, and
  the only thresholds-only removal is an entry whose file is already
  gone and needs no measurement.
  The baseline checks honour an approved declared removal by exempting
  exactly the declared path entries from the unrecorded default ceiling
  until master's ratchet seeds the successor.
- The direction guard also refuses lowered coverage, raised baseline
  entries, hand-added entries under the frozen core families, and moved
  workload identity. Suite-cost, reparse and reparse_native budget
  raises require a
  `feat` subject (`feat:` or `feat(scope):`, either with `!` before the
  colon) in the judged range. Missing, unreadable or empty ranges prove
  no feature and refuse raises. The feature exception admits numeric
  cost budget raises only; every other refusal stands. The bots'
  coverage raises, cost and baseline tightens, and measured seeds remain
  legal.
- The reparse floor guard (`scripts/ci/reparse_scope.py`, the step after the
  direction guard, over the same range) refuses a `PARSER_VERSION` bump that
  leaves behind the floor of a format its diff reaches (SV-PARSER-VERSION). It
  computes the reach from what the definitions of `backend/*.py` reference,
  starting at the parsers, the code every format runs through and the two
  ingest passes that overwrite parsed values, the teammate roles
  (`resolve_teammate_agent_types`, `claude`) and the adopted models
  (`adopt_original_models`, `codex`), plus the files under `native/` and
  `backend/schema*`. It judges what changed, not whether the output differs, so
  a refactor of shared code riding in a bump raises every floor it reaches. A
  bump's history entry must come last, be the only one for its version and name
  its pull request. A diff with no bump may not move a floor or change the
  entries from the current version on. Renaming a parser entry point or one of
  those two passes means renaming it in the guard's roots too.
- Coverage numbers carry exactly one decimal (`92.0`, never `92` or
  `92.00`) — what `report` writes, a total as `coverage report
  --precision=1` shows it. The document is always the bytes one of its
  writers publishes: the loader's canonical form, or `report`'s, which
  appends a language it seeds; never hand-edit it.
- The bots' raise/tighten commits on master touch only records files:
  `.github/ci-thresholds.json`, `.github/comment-share.json`,
  `.github/size-baseline.json` or `.github/test-times.json` (`report`
  commits the first and last together). `ci-gate.yml` and `version-guard.yml`
  ignore those paths so a data-only commit restarts neither the suite nor
  the version guard.

## Tests never pin repository-managed data (SV-TEST-DATA)

A test never depends on data the repository changes by design — the
rate rows in `src/pricing.json`, the committed `PARSER_VERSION` /
`PRICING_VERSION` / `MARKER_READER_VERSION`, or the model and host set the
refresh maintains (SV-RATE-REFRESH, SV-VENDOR-RATES): which model ids are
tracked, which version of a model family is the newest (and so what its tier
fallback costs), and which hosts price a model. Assert against synthetic data, or
values derived at run time (`str(int(constants.PRICING_VERSION) + 1)`).
A rounded expectation is exact only when computed by the same algorithm
over the same values in the same order as the code under test;
otherwise tolerate one unit in the rounded place (plus the code's
accumulated rounding).

One more legitimate shape: a literal rate vector on a synthetic row pinned
at a fixed past instant inside an already-closed dated window, testing
end-exclusivity and promotion boundaries against known vectors. The
perturbation leg only adds entries stamped after every real stamp, so
closed-window pins stay perturbation-invariant. A live row never backs a
rate pin: the automated refresh can rewrite any log-backed history,
including its closed windows (SV-RATE-REFRESH). Tests seed their own rows
and histories; `tests/test_provider_pricing.py`'s `synthetic_seeded_provider`
fixture and `SEEDED` instant are the closed-window exemplar. Live-tree
assertions may compare a resolution or cost with the same row loaded in
that run, so a rewrite moves both sides together. A test may read the
`openrouter.models` keys at run time; it never pins which ids they are or
which version is newest.

Enforcement is the perturbed-data CI leg plus review. The leg
(`scripts/ci/perturb_test_data.py`) runs the suite on a tree changed as a
refresh changes it, so a hidden dependency fails as a test, not as a
broken refresh: each rate row gains five appended entries — ×2, ×0.37, a
per-row irregular factor, five independent per-field factors, and a
single-field move, in seeded-shuffled row order; each tracked Claude family
gains a priced next minor and next major version, and each tracked, priced
model one host that did not price it (`scripts/ci/perturb_additions.py`);
and the version constants are bumped. Each seed also starts the Python
children and threads of a third of the tests late
(`scripts/ci/late_starts.py`), so a failure there can be a tight wall-clock
margin instead of pinned data. Reviewers read each test for the shapes the
leg may miss: a literal assigned to one of the three constants, a read of
the committed document (`pricing.PRICING_JSON`), or a rate call naming a
live model or host.

## Test fixtures stay small (SV-FIXTURE-SIZE)

- `fixtures/parser/*.jsonl`: hand-crafted single-record samples, each
  under 1 KB.
- `fixtures/codex/`: exempt from the cap, but grep it clean of real
  paths, ids and secrets before committing.
- `fixtures/r2_mini/`: the end-to-end mini mirror (2 projects, 4
  sessions, 1 sidecar, 1 cross-session shared uuid).

Don't grow them. Larger samples stay in a local mirror outside the
working tree, reached via `CLAUDIT_R2_ENDPOINT`.
