---
name: claudit-doctrine-cost
description: Use before changing any code that prices, decomposes or totals tokens, in the backend or the dashboard.
---

# claudit doctrine: cost arithmetic

How a cost is computed and summed, at every site that prices or totals tokens.

## Cost accounting is split TTL, always (SV-COST-SPLIT)

Every cost computed from `usage` must split `cache_creation` into
`ephemeral_5m` (1.25× base input) and `ephemeral_1h` (2× base input).
Tokens with no `ephemeral_*` split are charged at the **1h rate**, and
on the long-context meter at the band's 1h write factor (SV-RATE-DATA).
The web-search component is additive: `web_search_requests` times the
record's dated `web_search` rate. It never changes the token TTL split;
the read-time fold exposes it in a separate `web_search` cost bucket.
Every site that prices or decomposes cost follows this —
`pricing.compute_cost`, the `/api/cache` fold
(`api_common._accumulate_buckets`), the browser parser in `src/parser.js`,
the dashboard projection in `src/dashboard-shape.js`, and the Inspector
breakdown in `src/token-breakdown.js`
— or a breakdown stops summing to its stored total.

Single-rate `cache_create` cost is banned. A rate change that reprices
stored records bumps `PRICING_VERSION` in `backend/constants.py`; the
next ingest reprices in place — no reparse, no R2 fetch (SV-REPRICE).

## A token type may be a subset (SV-SUBSET-TOKENS)

`records.thinking_tokens` is part of `output_tokens`, not a sixth billed
slice: the API reports it under `usage.output_tokens_details`, and
`pricing` never sees it. It is in `api_dashboard.TOKEN_TYPE_FIELDS`
because that tuple drives zero-suppression and panel order. It must
Never enter an arithmetic total: not `t.total` in `src/dashboard-view.jsx`, not the
Token Breakdown rows, not a cost. `usage_rollup` carries it as a
pre-aggregate — summed, never added to the other types.
