---
name: claudit-conventions
description: Use before adding or changing a dashboard panel, a chart, a record or tool-row field, or a query over the stored columns.
---

# claudit: development conventions

- **Base a new panel on the closest existing one**: existing panels encode
  non-obvious fixes. Cost by Context is bars plus a cumulative line, as
  `TimeSeriesPanel`'s **Cost (USD)** (`src/dashboard-charts.jsx`) already is:
  - bars are a dim field (`fillOpacity` 0.3, 0.85 on hover), leaving room
    for a line over them;
  - the cumulative line is the same hue, made legible by a white halo
    (`stroke="#fff" strokeOpacity="0.15" strokeWidth="4"`) drawn under it;
  - hover lives on the container (the tooltip's `offsetParent`), guarded to
    the plot area;
  - axes are named by rotated captions, not a legend.

  `tests/test_panel_wiring.py` pins these at source level on purpose: node
  cannot parse JSX and nothing renders React, so a panel can pass the suite
  and still draw a black rectangle.
- **A new panel's figures join `tests/test_figures_recount.py`**: it counts every
  panel's totals a second time from the written transcript lines, so two parts
  that are right alone and wrong together show there.
- **`records` carries `stop_reason`, `effort`, `thinking_tokens`,
  `cli_version`, `turn_flags` and `turn_tool_results`** beside the token
  columns. `stop_reason` comes only from a reply's closing line, so NULL
  marks a reply whose closing usage never arrived; use `text_chars / 4` for
  its `output_tokens`. `turn_flags` are the events in the window before a
  request plus the `prompt_snapshot` diffs, backfilled onto the request
  Before the snapshot line (the vocabulary is `backend/turn_flags.py`'s
  `FLAG_*` constants); attribute a prompt-cache miss with a GROUP BY over
  them instead of re-reading the raw file.
- **Rollup grains** (SV-ROLLUP): `usage_rollup` (session × hour × model ×
  provider × is_main × long_context × the stored long-context factors:
  the input/output pair and three cache factors), `tool_rollup` (hour × project × model
  × tool), `tool_error_rollup` (+ error_kind), `api_error_rollup` (hour ×
  project × API error kind), `dispatch_rollup` (hour ×
  project × agent_type × agent_model), `dispatch_brief_rollup` (hour ×
  project × agent_type × brief_ref, with summed prompt length),
  `ctx_cost_rollup` and `agent_rollup` (both carry `total_tokens` beside
  `cost_usd`), `context_impact_rollup` (day × project × path key, bounded by
  the distinct paths a project-day read or loaded, and each path's sum over
  all days on day `-infinity`), `latency_rollup` and
  `response_size_rollup`.
- **`latency_rollup` and `response_size_rollup` are stored once per display
  bucket width** (`buckets.stored_widths`: `constants.LATENCY_BUCKETS`, and
  weeks once the history nears `constants.MAX_DAYS`; epoch-aligned and few:
  percentiles do not compose), plus an all-projects row (`project_id = ''`):
  a project filter changes each group's population, so an all-projects p50
  is not derivable from per-project ones.
- **A record above its model's lowest long-context threshold bills the
  whole record on the meter, at its band**: the bands are per-model data
  (pricing.json's `long_context_meters`, one band per threshold group a key
  sits in; a model without bands keeps the Codex meter's one band above
  272k), the record bills at the factors of the highest band its prompt
  exceeds (a band may give cache writes and reads their own factors, each
  defaulting to the band's input factor), a Claude-format row of a meter member
  carries the flag too, and the flag persists on `records_price.long_context`
  beside its band's stored factors (SV-DATED-RATES).
- **The rest is doctrine**; read the rule before touching its area: cost
  split (SV-COST-SPLIT), canonical dedup (SV-CANONICAL-FLAG), suppression
  (SV-SUPPRESSED-MODELS), incremental rollups (SV-ROLLUP), context intake
  and its per-file rollup (SV-CONTEXT-INTAKE), subset tokens
  (SV-SUBSET-TOKENS), version bumps (SV-PARSER-VERSION, SV-REPRICE),
  multi-bucket identity (SV-FILES-RECORDS), parser lockstep and
  self-containment (SV-PARSER-SPEC, SV-READ-ONLY-CANONICAL).
