---
name: claudit-doctrine-config
description: Use before adding or renaming an environment variable claudit reads.
---

# claudit doctrine: configuration names

How claudit names the environment variables it reads.

## Configuration names carry the app prefix (SV-ENV-PREFIX)

Every environment variable claudit reads for its own configuration is named
`CLAUDIT_<NAME>`. Previously released unprefixed names are kept in
`backend/env_config.py`'s `DEPRECATED_ENV_FALLBACKS` map; Compose repeats its
own as nested `${CLAUDIT_X-${X...}}` fallbacks, the sole home of a name only
Compose reads. Each remains a deprecated fallback for one release after a
rename, and the prefixed name wins, including an explicitly empty value.
Unreleased names get no fallback. Startup reports the map's active deprecated
names once, without values. Platform variables claudit does not own and
documented contributor-tool overrides are allow-listed with a reason in
`tests/test_env_prefix.py` and `tests/test_env_prefix_scripts.py`. The
tracked-tree guard is a backstop for accidental unprefixed reads in ordinary
forms: Python `os.environ.get(...)`, `os.environ[...]`, and `os.getenv(...)`;
JavaScript `process.env.X` and `process.env['X']` (including optional chaining
and parenthesized access); shell `$X` and `${X}`; Compose `$X` and `${X}` in
YAML scalar values. Aliases of `process` or the environment object,
destructuring `env` from `process`, `node:process` imports, reflection
(`Reflect.get` or `getattr` with a non-literal name), `printenv "$var"` or
indirect expansion, `eval`, and generated code are deliberate evasions outside
the guard's scope. Treat a new spelling as an issue only when it appears in
real tracked-tree code.
