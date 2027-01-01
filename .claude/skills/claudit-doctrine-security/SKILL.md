---
name: claudit-doctrine-security
description: Use before changing sign-in, password hashing, cookies, sessions, user management, rate limiting or any route's access check.
---

# claudit: security rules

- **Auth**: PBKDF2-SHA256, per-user hex salts. A stored hash is a bare hex
  digest (legacy, verified at 200,000 iterations) or
  `pbkdf2_sha256$<iterations>$<salt>$<hash>`; new writes use 600,000.
  `web_password_salt` must stay populated (the verifier gates on it), so
  external user management can issue credentials. Cookies: HMAC-signed,
  `HttpOnly`, `Secure` (`CLAUDIT_COOKIE_SECURE`), `SameSite=strict`, 7-day
  TTL.
- **Login**: every credential failure (unknown id, no password, wrong
  password) returns the same generic 401 body and costs about one PBKDF2 run
  at the write count, so ids cannot be enumerated by response or timing
  (residual: a hash versioned above that count costs longer). Rate limits: 5
  failures per IP+user and 20 per IP, per 5-minute window. Both limiters
  prune on access; history tables and in-flight reservation maps cap at
  4,096 keys (expired swept first, then unseen keys refused); in-flight keys
  reserve history capacity and live windows are never evicted.
- **Guest mode**: `user_id=0` sessions use a per-process secret, so cookies
  die on restart. Guests are blocked from `/api/projects`, `/api/context-impact`,
  `/api/project-course`, `/api/limits`, `/api/sessions*`, `/api/export*` and `?project=`. `/api/api-errors` serves
  them the counts per kind and withholds the `unknown` list and
  `unknown_omitted`: each entry names a project and a session and quotes the
  transcript. One cached body serves every caller, so a route that withholds
  fields removes them from a copy, after the cache.
- **Server-side logout, credential-bound sessions**: each user's session
  secret, `generation` and credential fingerprint live in claudit's
  `user_session` table. A token needs a matching generation, and the auth-DB
  user must still exist with the hash and salt of the last login (cached
  ≤ 60 s, so deletion or a password change revokes within that). Rows
  without a fingerprint are invalid until the next login. `GET /logout`
  bumps the generation.
- **No auth-DB writes**: the app only reads `users.config`.
- **Admin**: `POST /admin/ingest` checks `X-Admin-Token` with
  `hmac.compare_digest`.
- **Same-origin**: every mutating route, `/login` and `/login/guest`
  included, requires the Origin or Referer host to match Host (no Host →
  refused). `GET /logout` is exempt and relies on `SameSite=strict`.
- **R2 file-mode traversal**: `_safe_join` in `backend/r2.py` refuses keys
  escaping the root via `os.path.realpath`.
- **No local upload path** (SV-NO-LOCAL-UPLOAD).
