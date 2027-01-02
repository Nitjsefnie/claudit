# claudit

Overview: [`README.md`](README.md). Process, setup detail, the CI workflow
catalogue and the module map: [`CONTRIBUTING.md`](CONTRIBUTING.md).
Invariants are the numbered SV-* rules: the core in
[`.claude/rules/claudit-doctrine.md`](.claude/rules/claudit-doctrine.md), each
domain in a skill under [`.claude/skills/`](.claude/skills/) that the core file
lists. This brief points at them instead of restating them.

## Project overview

**claudit** (Claude Code Usage Dashboard) is a self-hosted web app that
ingests AI coding-session JSONL transcripts (Claude Code, Codex, Kimi) from
Cloudflare R2 (or a local `file://` mirror), parses them into Postgres, and
serves dashboards and raw transcripts to a React frontend rendered via
in-browser Babel (no npm/build step). It exposes statistics only: no
session-quality analysis, coaching or "auditor", deliberately
([Scope](README.md#scope)).

Panels: README.md. Lines Added/Deleted is per-call churn from tool-call
arguments, stored on `tool_uses`: Edit/Write plus the Bash shapes whose line
counts are readable off the command text (SV-BASH-CHURN).

## Technology stack

- Backend: Python 3.14+ (the deployed service runs CPython 3.15.1),
  FastAPI, Uvicorn, psycopg3 (pooled), APScheduler
  (BackgroundScheduler, hourly ingest), the repository's own C extensions
  `claudit_json` (JSON) and `claudit_shell` (recorded shell commands).
- Frontend: vendored React 18, in-browser Babel, vanilla JS/JSX; no webpack,
  vite or npm install. The root `package.json` is the **CI toolchain only**
  (eslint, eslint-plugin-react, AST coverage, globals; devDependencies,
  nothing served), so Dependabot sees the eslint gate's pin.
- Database: PostgreSQL, `claudit` for app data plus an external auth DB for
  user credentials.
- Object storage: Cloudflare R2 via the S3 API, or a local `file://` mirror.
- Testing: pytest, pytest-asyncio, httpx2 (TestClient). Deployment: systemd
  (`examples/claudit.service`).

React, ReactDOM and Babel are pinned builds in `public/vendor/`, served from
`/vendor/` via SRI-hashed tags in `public/index.html`, comments and
source-map references stripped; upstream notices in
`public/vendor/LICENSES.txt`. The two fonts ship there too, so no page loads
anything off-site (README: Client-side internet requirement).

## Project structure

Per-file detail: [Module map](CONTRIBUTING.md#module-map).

- `backend/` (FastAPI): `app.py` startup, routes, static serving and
  index.html rewriting; `api*.py` endpoints; `parse*.py`, `codex_fork.py`,
  `instruction_files.py`, `kimi_content.py`, `prompt_gate.py`,
  `reply_timing.py`, `error_records.py`, `turn_flags.py`, `bash_*.py` the parsers, with the Bash scans and Codex exec programs in `native/src/sh_*.c`
  (SV-PARSER-SPEC, SV-BASH-CHURN, SV-CONTEXT-INTAKE, SV-API-ERRORS); `ingest*.py` R2 walk,
  persistence, rollups, reprice; `pricing.py` (logic only), `pricing_load.py`,
  `long_context.py`, `rate_*.py` rates (SV-RATE-DATA, SV-PROVIDER-RATES);
  `auth.py`, `login*.py`, `session.py` auth; `db.py` `viz_pool` and
  `auth_pool` (auth DB, read-only; pools never join across DBs);
  `schema*.sql` applied at every startup (SV-SCHEMA-AUTOAPPLY); `branding.py`, `login_page.py` (SV-BRAND-ESCAPE);
  `tool_errors.py` (SV-WHY-COLUMNS); `project_aliases.py` (SV-PROJECT-ALIASES).
- `public/`: `index.html` (rewritten per request to inject
  `window.BACKEND_URL`, `window.IS_GUEST` and mtime `?v=` cache-busts),
  `app.css`, `vendor/`.
- `src/` (served at `/src/*`): `app.jsx` shell; `parser.js`,
  `parser-lanes.js`, `parser-codex.js`, `ctx-input.js`, `record-dedup.js`,
  `rates.js` the browser mirrors of the backend parsers and rate resolution
  (SV-PARSER-SPEC lockstep, SV-CANONICAL-FLAG); `pricing.json` every rate
  table (SV-RATE-DATA); `dashboard-*`, `views/` and the other `.jsx` files
  the panels.
- `native/`: `claudit_json` and `claudit_shell`, the backend's C extensions
  (C sources, `.pyi` stubs, libFuzzer harnesses), not in `backend/requirements.txt`:
  installed after it from `requirements-build.txt` and `./native`.
- `scripts/plots/` DB-backed usage plot; `scripts/ci/` CI entry points;
  `tests/` pytest (conftest.py forces file-mode R2 and test-safe env
  defaults); `fixtures/` parser/, codex/, r2_mini/ (SV-FIXTURE-SIZE);
  `examples/claudit.service`; `.claude/rules/` and `.claude/skills/` the
  SV-* doctrine.

## Build and test commands

Setup detail lives in CONTRIBUTING.md; the short form:

```bash
createdb claudit
psql claudit -f backend/schema.sql        # idempotent; also auto-applies at startup

# External auth DB — this repo owns no schema for it. Startup aborts on
# db.schema_check() unless users carries the two columns the login reads.
createdb claudit_auth
psql claudit_auth -c "CREATE TABLE users (user_id BIGINT PRIMARY KEY, \
config JSONB NOT NULL DEFAULT '{}'::jsonb)"

cp backend/.env.example .env              # edit: CLAUDIT_DATABASE_URL_VIZ, CLAUDIT_DATABASE_URL_AUTH, CLAUDIT_R2_*, CLAUDIT_ADMIN_TOKEN
mkdir -p /tmp/r2/claude                   # the local mirror .env names
python3 -m venv .venv && . .venv/bin/activate
pip install -r backend/requirements.txt
pip install --require-hashes --only-binary=:all: -r requirements-build.txt
pip install --no-build-isolation ./native  # claudit_json, claudit_shell (needs a C compiler)

python3 -m uvicorn backend.app:app --host 127.0.0.1 --port 8000
```

Runtime collection and feature switches: [Configuration](README.md#configuration); stored-field
inventory: [Privacy: collection switch inventory](PRIVACY.md#collection-switch-inventory).

The first request may block on the startup ingest (~30 s warm, minutes cold
against a large bucket); `/health` reflects ingest state via `ingest_runs`.
Without R2 credentials, point `CLAUDIT_R2_ENDPOINT` at `fixtures/r2_mini/`.

```bash
# Out-of-band ingest; admin POSTs need a same-origin Origin header.
curl -X POST http://127.0.0.1:8000/admin/ingest \
  -H "X-Admin-Token: $CLAUDIT_ADMIN_TOKEN" \
  -H "Origin: http://127.0.0.1:8000"
```

A service restart also kicks an ingest (`systemctl restart|status claudit`,
`journalctl -u claudit -f`).

## Code style

Authoritative in CONTRIBUTING.md (House style): `from __future__ import
annotations` and type hints; raw parameterised (`%s`) psycopg3 SQL, never
interpolated, no ORM; ES2020-ish functional React with `window.` globals;
`snake_case` / `camelCase` / singular SQL table names; style opinions off.
Parsers skip malformed JSON lines silently (`claudit_json.JSONDecodeError` →
`continue`); ingest catches broad exceptions, logs to `ingest_runs.error`,
never crashes the scheduler.

## Testing

Parser tests (`tests/test_parse.py`) are fixture-driven: add a fixture to
`fixtures/parser/` before changing parser behaviour, test name 1:1 with the
feature (SV-FIXTURE-SIZE). API tests mount only `api.router` (auth bypassed)
against a fresh temporary DB + mini R2 mirror. Portable subset
(`-m "not db"`) and db-marker mechanics: CONTRIBUTING.md. Tests never pin
repository-managed data (SV-TEST-DATA).

## Security considerations

Auth, login, sessions and access checks: the `claudit-doctrine-security` skill
(`.claude/skills/claudit-doctrine-security/SKILL.md`), read before changing any of
them.

## Deployment process

Runs under systemd behind a reverse proxy
([`examples/claudit.service`](examples/claudit.service) holds the unit's
shutdown and restart settings). A restart mid-ingest aborts the run
cooperatively (`ingest_runs` says "aborted"); the next successful run
rebuilds derived state. Schema applies at every startup
(SV-SCHEMA-AUTOAPPLY), so a restart suffices after editing `schema.sql`.
A change under `native/` needs `pip install --no-build-isolation ./native`
in the service's venv before the restart.
Version bumps ship with their cause (SV-PARSER-VERSION, SV-REPRICE).
`backend/constants.VERSION` reads the tree `VERSION`; `/health` reports it.

## CI — batch your pushes

- **Push a batch of commits once, not one at a time**: only the tip's run
  tells you anything.
- `ci-gate.yml` owns the push/PR surface and folds its gate legs into
  **`ci gate / aggregate`**; per-workflow catalogue, the registry-image
  cache and the Postgres composite: CONTRIBUTING.md. Documentation-only
  changes (`*.md`, `PRESENTATION.txt`, `examples/`, `.claude/`, licences)
  skip the expensive legs by classification and still pass, except a path a
  leg reads: `PRIVACY.md` (the tests leg runs its SQL commands) or
  `examples/claudit.service` runs the full gate set.
- Deliberate shapes, not drift: the tests canary runs the suite-cost bench
  and gates it against committed instruction budgets
  (`scripts/ci/suite_bench.py`), and `refresh-pricing.yml` keeps its
  dependency installs uncached despite the pip-cache rule.
- **Releases are cut by editing the root `VERSION`** (one semver line, no
  `v`). Between releases it carries the next version with `-dev`; a release
  drops the suffix (`release.yml` waits for every other check, then tags),
  and right after, `VERSION` is bumped by hand to the next `-dev` (patch vs
  minor is a judgement). `version-guard.yml` refuses a `VERSION` naming a
  published release.
- **Actions are hash-pinned** with the version in a trailing comment; never
  "tidy" back to `@v4`. Every workflow sets `permissions:` explicitly;
  `zizmor` enforces that and `persist-credentials: false`. A zizmor
  suppression goes at the offending line with a justification, never as a
  raised `--min-severity`.
- **`.gitignore` is deny-by-default**: `*` first, then each shipped path
  named back. A new file of an unlisted type is invisible to `git status`;
  `git check-ignore -v <path>` names the hiding rule, and the fix is a
  name-back rule in the file's directory block, never loosening `*`.
- **Coverage and file size are self-raising ratchets** (SV-CI-RATCHETS).

## Development conventions

Panels, charts, stored fields and the queries over them: the
`claudit-conventions` skill (`.claude/skills/claudit-conventions/SKILL.md`), read
before building on any of them.
