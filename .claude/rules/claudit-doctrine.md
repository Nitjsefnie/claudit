# claudit Doctrine

Local rules for the claudit repo.

## Domain rules are skills

This file holds the cross-cutting rules only. Each domain's rules are a skill
under `.claude/skills/`, loaded with the Skill tool before work in its area:

- `claudit-doctrine-parser` — the parse spec, tool-row columns and the version
  constants (`SV-PARSER-SPEC`, `SV-BASH-CHURN`, `SV-CONTEXT-INTAKE`,
  `SV-WHY-COLUMNS`, `SV-PARSER-VERSION`).
- `claudit-doctrine-ingest` — schema, identity, dedup and rollups
  (`SV-SCHEMA-AUTOAPPLY`, `SV-SCHEMA-FAIL-FAST`, `SV-FILES-RECORDS`,
  `SV-CANONICAL-FLAG`, `SV-SUPPRESSED-MODELS`, `SV-PROJECT-ALIASES`,
  `SV-ROLLUP`, `SV-REKEY-CUTOVER`).
- `claudit-doctrine-pricing` — rate data, resolution and the refresh passes
  (`SV-DATED-RATES`, `SV-RATE-DATA`, `SV-RATE-REFRESH`, `SV-VENDOR-RATES`,
  `SV-REPRICE`, `SV-PROVIDER-RATES`, `SV-RATE-ESTIMATES`).
- `claudit-doctrine-cost` — cost arithmetic (`SV-COST-SPLIT`,
  `SV-SUBSET-TOKENS`).
- `claudit-doctrine-ci` — CI ratchets, test data and fixtures
  (`SV-CI-RATCHETS`, `SV-TEST-DATA`, `SV-FIXTURE-SIZE`).
- `claudit-doctrine-web` — the browser surface (`SV-NO-LOCAL-UPLOAD`,
  `SV-BRAND-ESCAPE`).
- `claudit-doctrine-config` — configuration names (`SV-ENV-PREFIX`).

Every `SV-*` rule lives in exactly one file. A rule cited by its id in code or
a test is in the skill this list names for it.

## Bundle distribution not applicable (SV-NO-BUNDLE)

claudit does not ship via `claude-setup.zip`. It ships via git: a checkout
installs `backend/requirements.txt`, then builds its own `claudit_json`
extension from `native/` with the hash-pinned `requirements-build.txt`
(`pip install --no-build-isolation ./native`).

## Develop against the full corpus, never the local tree (SV-FULL-CORPUS)

Measurements, probes and panel prototypes read the R2 corpus (or a full
mirror), never Claude Code's live session tree. That tree is pruned, so
a rate derived from it is silently biased. Use `backend/r2.py`
(`list_keys` / `get_stream`) so a probe honours `CLAUDIT_R2_ENDPOINT`. Stratify
and state the sample size; never present a corpus-wide claim from an
unstated subset.

## No external parser, vendored or invoked (SV-READ-ONLY-CANONICAL)

Parsing is self-contained: the backend never invokes, imports or shells
out to a parser or script outside this repository, and no copy, symlink
or hardlink of one is committed. Drift between the in-repo parsers is
fixed here (SV-PARSER-SPEC).

