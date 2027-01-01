---
name: claudit-doctrine-pricing
description: Use before changing rate data, price resolution, repricing or the rate-refresh scripts (src/pricing.json, backend/pricing*.py, scripts/ci/refresh_*.py), and before answering why a model's price is missing or estimated.
---

# claudit Doctrine — pricing and rates

## Rates are a function of (model, timestamp) (SV-DATED-RATES)

`pricing.rate_for(model, ts)`: a model may carry dated overrides in
`DATED_RATES`, `(end_exclusive_utc, rates)` windows per exact model key,
derived from its history in `src/pricing.json` (SV-RATE-DATA). Price at
the request's timestamp, never render time: `parse.py` passes each
record's own `ts`; omitting `ts` yields list price (never a silent
discount). The read-time fold agrees: `rate_epoch_sql` maps a NULL ts
to epoch -1, whose representative instant is None, pricing exactly as
persist and reprice did. The cache view's range predicate admits a
NULL-ts record in every range, so the fold decomposes the same record
its stored cost describes.

An expired window is never dropped. Every `PRICING_VERSION` bump
reprices every record through the windows (SV-REPRICE; a record stamped
by a newer binary is skipped), so removing a window reprices its history
at list. The machinery is tested through `tests/conftest.py`'s
`synthetic_dated_rate` fixture, not only live entries, so it cannot rot
while the table is empty.

A read path that re-derives rates from summed tokens must group each
record by its own rate epochs — the instants where
`pricing.resolve(model, ts, provider)` can change for its (model,
provider), listed by `rate_boundaries` — and by `COALESCE(long_context,
FALSE)` (the Codex meter multiplies the whole input side by 2 and output
by 1.5; a fold ignoring it drifts from `SUM(cost_usd)`) and by the
stored long-context factors. Reprice batches commit independently, so
records can carry different factors during an interrupted reprice; in
`records_price`, `long_context_input_mult` and `long_context_output_mult`
preserve the input/output pair that priced each record, and
`long_context_create_5m_mult`, `long_context_create_1h_mult` and
`long_context_read_mult` the cache factors its band carried. A
NULL pair on a metered row is a legacy row priced at the global defaults;
a NULL cache factor is the row's stored input factor. Totals always come from stored `cost_usd`; never recompute them at read time. The
bare first-party id of a tracked vendor row resolves through that row
(SV-RATE-DATA), so its epochs are the vendor row's dated-window ends.

Epochs are per (model, provider), never the global `pricing.RATE_EPOCHS`:
a log-backed provider row adds thousands of boundaries, and a fold over
the global list splits every record at every other row's changes. So
the cache view reads the distinct (model, provider) pairs from
`usage_rollup`, joins each record to its pair's boundary array, and
takes `width_bucket` over it. A pair `usage_rollup` does not list yet
(ingested before its rollup rebuild) falls back to the global list:
exact, only slower.

## Rates are data in one file (SV-RATE-DATA)

Every rate lives in `src/pricing.json`: `models` (normalised key →
history), `providers` (normalised model → provider → history),
`provider_rates_fetched`, and `openrouter` — the account's data region,
each provider-table model's OpenRouter id (SV-RATE-REFRESH), the vendor
configuration, and the tracked table. `openrouter.vendor.prefixes` lists
the namespaces whose first-party list pricing the file tracks; a tracked
entry `openrouter.models[key]` carries `id`, optional model-wide
`context_length`, and — when the key prices a
first-party vendor model — `vendor_host`: the host whose provider row
`providers[key][vendor_host]` holds that model's history, which the
vendor's bare first-party id resolves through. A bare id prices from
that row's dated windows, including its web-search rate, and without its
provider-specific schedule. The host's schedule applies only to requests
Through it. A transcript id
spelled with a tracked vendor prefix whose remainder is a tracked bare
form folds to that form and resolves through the tracked key's provider
rows. Every tracked entry with a derivable bare form joins the fold,
including entries without `vendor_host`: a key under a tracked prefix
derives its remainder, and an already-bare key derives itself. Other
namespaced keys stay outside the fold. Only entries carrying `vendor_host`
join the first-party host table; id-only entries supply no first-party
fallback when no provider row matches. A normalized
prefixed id whose remainder is not a tracked bare form stays unchanged and
follows the existing fallback: a Claude-family match gets its tier rate;
otherwise it gets the default, and no prefixed vendor row is selected. The
bare forms are a validated namespace: one bare form per fold entry,
including id-only entries, and never one that is also a models-table key — a transcript id
would otherwise resolve two ways, so the loaders refuse the file naming
both rows.
The grouped `long_context_meters` field is the sole long-context membership
and band source. Each group has exactly `threshold` and `models`:
`threshold` is a positive integer unique across groups, and `models` is a
non-empty list. A model key appears at most once per group and may appear in
several groups, one band per group; it names a models-table key or tracked
key, and is either a bare string (global multipliers) or a one-key object
mapping the key to an object with optional `input_mult`, `output_mult`,
`create_5m_mult`, `create_1h_mult` and `read_mult`.
Unknown fields, malformed entries, invalid thresholds or multipliers,
duplicate thresholds, empty groups, a key repeated within one group, and
keys naming neither table are refused. A
`long_context_models` field is refused if present. The loaders fold groups
to the in-memory `key -> [{threshold, input_mult?, output_mult?,
create_5m_mult?, create_1h_mult?, read_mult?}, ...]` map, each key's bands
in ascending threshold order; membership is exactly its key set, so every
member has at least one band.
`backend/pricing.py` and `src/rates.js` hold logic only and both read
it — the backend through `backend/pricing_load.py`, whose tables
`pricing.py` binds on first use (importing the backend loads no rate data;
service startup, before the database, and the parse forkserver's preload
bind them eagerly, so a broken document fails at startup and workers share
one load), the browser asynchronously, on the first
`window.loadPricing()`, whose promise resolves once the tables are
installed: the page is drawn without them, a view that prices in the browser
(Token Breakdown, the Inspector) awaits that promise first, and no script
reads the tables while it loads (node reads it beside the module,
synchronously). Nothing the deployed app reads may
redirect which document the backend loads; the suite-cost bench's
bounded document is injected on the bench side only (SV-CI-RATCHETS). The browser fetches the URL in the
pricing-loader tag's `data-pricing` attribute in `public/index.html`,
cache-busted like every `/src` asset; the file sits in `src/` because
that is what the app serves. No rate literal belongs in either source
file.

Beside the tables sits one grouped `long_context_meters` list. Each group
has a positive integer `threshold` (unique across groups) and a non-empty
`models` list. Each model entry is either its dashed string key, which uses
global multipliers, or a one-key object mapping that key to an object with
optional `input_mult`, `output_mult`, `create_5m_mult`, `create_1h_mult`
and `read_mult`. The key must name a models-table or
tracked key; it may appear in several groups, at most once in each, and
each group it appears in is one of its bands. Unknown fields, bad
group/model shapes, duplicate thresholds, empty groups, a key repeated
within one group, and invalid thresholds or multipliers are refused; a
`long_context_models` field is refused if present. Every optional
multiplier must be a finite positive number. `input_mult` and `output_mult`
override `pricing.LONG_CONTEXT_INPUT_MULT` and `LONG_CONTEXT_OUTPUT_MULT`
independently in each band; each cache factor, named after the rate it
scales, defaults to its band's input factor (its `input_mult`, else the
global); a member's bands replace `pricing.LONG_CONTEXT_THRESHOLD`. Both
loaders fold the list to `key -> [{threshold, input_mult?, output_mult?,
create_5m_mult?, create_1h_mult?, read_mult?}, ...]` in ascending
threshold order, and membership is exactly the map's keys. An id is looked
up by the key its price is found at (`pricing._meter_key`, in the browser
`window.meterKeyFor`), so a vendor prefix, a date or a bracketed size never
hides a band. A member's record is long-context when its context (fresh + cache_creation +
cache_read, of its largest call: `ctx_input`) exceeds the member's lowest
threshold, and the whole record is priced at the factors of the highest band
whose threshold it exceeds, at
every pricing site SV-COST-SPLIT names: fresh input at the input factor,
5m cache writes at the 5m write factor, 1h and unsplit cache writes at the
1h write factor, cache reads at the read factor, output at the output
factor. Every band, cache factors included, rides the reprice pass's
rate_fingerprint; the browser exposes the bands with every factor they
list as `window.longContextMeters`.

The stored document carries `_format: "pricing-rows/3"`. `models`
histories retain object entries. Each `providers[model][host]` series is
a non-empty list of positional rows: `[T, F, O, R]`, `[T, F, O, R, N]`,
`[T, F, O, R, {rest}]`, or `[T, F, O, R, N, {rest}]`. F/O/R are the
`fresh`/`output`/`read` rates, preserving their JSON int/float types. The
optional note N is a number only when rendering it as `n% off` restores
the identical string in both loaders; otherwise it is the original
string. The optional rest object carries other entry fields:
`create_5m`, `create_1h`, `web_search`, `context_length`, `published`, and `schedule`.
It cannot override `from`, `fresh`, `output`, `read`, or `note`.
`context_length` is not a rate, never enters a cost or the rate fingerprint,
and its move appends a detection-dated entry with unchanged token rates;
it creates no price window only when all other state, including `note`, is unchanged.

T is mandatory: null means the undated leading entry, an integer means
one instant, and a non-empty integer list means that state's several
instants. The first dated row's first instant is absolute Unix seconds
UTC; every subsequent row's first instant is a delta from the previous
row's first instant, not its last occurrence. Within a T-list, subsequent
numbers are deltas from the preceding element. Rows ascend by first
instant and lists ascend strictly; instants across the series are
distinct. Both loaders refuse negative, non-integer, duplicate, or
out-of-range deltas, malformed slots and rest objects, misplaced nulls,
missing/wrong format markers, and object-shaped stored provider entries,
naming the provider row where applicable. A fractional or exponent
spelling of a timestamp number is refused before JavaScript loses its
numeric spelling.

`backend/pricing_rows.py` and `src/pricing-rows.js` decode to object
entries. T-lists become `from` lists of canonical whole-second UTC
`YYYY-MM-DDTHH:MM:SSZ` strings; a scalar remains scalar. An undated
leading decoded entry explicitly carries `from: null`. Encoding and
`migrate_pricing_doc` accept either absent or null leading `from` and
store T=null. The losslessness bar is exact typed equality on this
explicit-null, canonical UTC decoded shape:
`decode(encode(doc)) == doc`, including int/float distinctions. Migration
converts legacy object histories after a rebase as well as at initial
conversion. Expanding/compacting an editable document preserves grouped
instants. At raw boundaries the order is decode, check stored shape,
expand defaults, then validate; no boundary decodes twice.

For lookup tables, flatten all grouped instants into chronological order.
The state owning instant j applies until instant j+1; the state owning
the latest instant is the list price, even when its stored row precedes
another row. Schedules follow each occurrence of their owning state. Every
instant is bounded by `provider_rates_fetched`. The first state covers all
earlier time, dated or not. Complete log histories stay
stored; timestamp lists carry oscillation without substituting schedules.
Schedules from `pricing.overrides` retain their weekly UTC behavior.

Each decoded row's history is append-only except for corrections and
SV-RATE-REFRESH's automatic log-backed rewrites. Its effective vector is
five finite non-negative token rates (`fresh`, `create_5m`, `create_1h`,
`read`, `output`). `fresh`, `read`, and `output` are always present;
`create_5m` and `create_1h` are present only when each differs from
`fresh`, and each absent cache-write rate defaults to `fresh`. An entry
also carries an optional string `note` and, on a provider entry only,
an optional `schedule`. Every schedule window has the same five effective
rates and the same absent-means-`fresh` rule. Both loaders refuse a `band`
key, naming the row. The leading model entry's `from` defaults
to `null` when absent. A provider row's first may name the instant a run
first saw the host; requests from before it cost the row's first price, the
nearest known one, so that instant is no rate epoch. Every later
model-history `from` is exactly
`YYYY-MM-DDTHH:MM:SS` plus `Z` or `±HH:MM`, every field in range (a
real calendar day, hour 0-23, minute/second 0-59, offset under 24:00),
strictly after its predecessor. A model history's newest entry is its
list price; each earlier one applies until its successor's `from`
(SV-DATED-RATES). Provider histories use the flattened order above.

A sampled price change appends an editable `{"from": T, ...}` entry, then
the shared serializer encodes provider storage rows. Entries are never
edited or removed by hand except to correct a misstated price or instant
in a human commit that bumps `PRICING_VERSION`. The refresh automatically
rewrites log-backed provider histories from the listed-pricing log each
run (SV-RATE-REFRESH), including closed windows: those windows are the
log's to rewrite. A rewrite that reprices stored usage bumps
`PRICING_VERSION`, repricing from stored columns with no reparse. Hand
corrections remain an additional path with the same bump requirement.
Both loaders refuse a rule-breaking file,
naming the row; in the browser a failed request or body read, a non-200
or redirected response, or a refused file rejects `window.loadPricing()`
with an error naming `pricing.json`, and the view that asked shows that
message in place of its costs.

A price taken from the provider's own page carries that page's URL in
`published`, a provider-entry field that is no rate: it prices nothing and
never enters the rate fingerprint. It holds from its `from` until the next
stored entry (on the newest entry, until the log's next change), and the log
rewrite leaves that span alone (SV-RATE-REFRESH). Both loaders refuse an
empty or non-string value and the field on a models-table entry.

A correction that moves a web-search price out of a legacy note and into
`web_search` is a human SV-RATE-DATA edit: keep any discount note, remove
the web-search sentence, and bump `PRICING_VERSION` in the same commit.

A provider history entry may also carry `web_search`, a finite
non-negative USD-per-search rate. Absent or zero means no search billing.
The field is independent of token schedules and price-log points; a
search-rate move is sampled from the listing at detection time and appended
as a normal dated entry whose token rates equal its predecessor. The
resulting instant is a `resolve()` epoch. Old `web_search` note text is
ordinary note text and never contributes a `request_fee`.

A provider entry may carry a weekly UTC `schedule`: a list of windows
`{days?, start?, end?, rates}`.

- `days`: distinct lowercase weekday names; absent means every day.
- `start`/`end`: HHMM JSON integers 0–2359, both or neither (neither is
  the whole day), end-exclusive, wrapping past midnight when `start` is
  later than `end`. A fraction or exponent spelling (`1400.0`) is
  refused on both sides. A wrapped window's `days` are the record's own
  UTC weekday, not the day the window opened.
- `rates`: the five rates.

Both loaders price a record by its UTC weekday and time: the first
window it falls in, else the entry's own rates (also the price with no
timestamp). Windows repeat weekly, so they are not rate epochs. The
browser prices each record exactly. The read-time fold (`api_common`)
cannot: a scheduled row's buckets take their split from the rates at
the epoch's representative time, scaled to stored `cost_usd`. The total
is always exact; the split is exact when every window scales all five
rates alike, as the live schedules do.

`note` is human annotation such as a discount; neither loader interprets
web-search note text as a price. `web_search` is the priced USD-per-search
field and resolves from the record's own `ts`, through the same history
and epoch machinery as token rates. `pricing.compute_cost` adds
`web_search_requests * web_search` to token cost. The legacy
`records_price.request_fee_usd` column remains additive and nullable, but ingest
does not write it and repricing sets it to NULL. `rate_fingerprint`
covers the per-search rate. The `/api/cache` fold groups by its epochs and
adds a separate `web_search` bucket, so the token TTL split stays intact
and the bucket sum reconciles with stored `cost_usd`. A lane without a
transcript search count stores NULL and bills no search.

Provider history rows render as one compact JSON line each. Outside
`providers`, the file retains sorted keys and two-space indentation.
Every writer uses the shared `serialize_pricing_doc`, keeping the file
valid JSON and byte-stable across writers.
File order never decides key matching — the longest matching key wins;
order only breaks a family-fallback tie between equal versions (first
key wins).

## Provider rates refresh from OpenRouter (SV-RATE-REFRESH)

`.github/workflows/refresh-pricing.yml` runs
`scripts/ci/refresh_provider_rates.py` hourly (identically on dispatch
without a vendor input; an optional vendor namespace is tracked first by
`scripts/ci/track_vendor.py`, then follows the same refresh and test path)
and commits to `master` as `github-actions[bot]` only after the full
suite passes on the new data. Hand corrections also require a human commit
and `PRICING_VERSION` bump (SV-RATE-DATA).

- Log-backed histories are rewritten from OpenRouter's recorded change
  points; sampled price moves append entries at detection time. A
  first-seen sampled host gets a row
  beginning then; a first-seen log-backed host gets its log from the
  last state in force at `HISTORY_FLOOR` (`refresh_provider_rates.py`,
  the account's first OpenRouter-lane record): states the account's
  OpenRouter-lane records predate price nothing the meters hold, and
  the state in force at the floor prices the floor onward. A
  host no longer listed keeps its row untouched and is reported.
- Normalisation: USD per token becomes USD per million. The listed
  price already has any promotional discount applied; the discount goes
  in `note` (`N% off`), never a rate. Cache writes take the listed
  write price when nonzero, else the input rate; an unlisted cache-read
  price is the input rate: a host that does not list a cache-read price
  bills cache reads at its fresh rate. A listed `input_cache_write_1h` is the `create_1h` rate,
  the one number the TTL split turns on (SV-COST-SPLIT); absent or
  zero, the 5m tier is it too, so a listing that does not split them
  changes nothing. A host whose listing splits them is sampled, never
  log-backed: the log's five fields carry no 1h tier, so no series can
  be joined to it. `web_search` is already USD per search; it remains a
  separate rate sampled from the listing at detection, independently of
  token log change times. Endpoints of one host at one price (token
  rates and schedule, plus long-context bands for a tracked entry
  without `vendor_host`) are one row.
- The account is billed only by endpoints in its data region,
  `openrouter.data_region`: `global` or a lowercase region code.
  - An endpoint tag is `host` or `host/<suffix>[/<suffix>...]`. A
    suffix is a region when it is a known region code (`global`, `us`,
    `eu`, `uk`, `ca`, `ap`, `asia` and the others the script lists),
    alone or qualified as `<region>-<area>`, `<region>-<area><digits>`,
    or `<region>-<area>-<digits>`, in any case (`us-east5`,
    `europe-west4`, `us-east-1`). A suffix that is neither a region nor
    a known quantization (`fp4`, `fp8`, `nvfp4`, `bf16`, …) is logged in
    the run's notices and refuses nothing.
  - The filter admits endpoints with no recognized region suffix and
    endpoints whose suffix names the configured region. Thus `global`
    admits `azure/global` and `google-vertex/global`, as well as a bare
    endpoint, and filters `google-vertex/europe`; `us` admits `/us` and
    bare endpoints and filters `/europe`.
  - A host whose endpoints all lie outside the region is not listed for
    the account, so it is reported as vanished.
- Endpoints are grouped by host first, so a malformed endpoint refuses
  only its host.
- **Schedules.** A host's `pricing.overrides` (weekly `utc_days` /
  `utc_start` / `utc_end` windows with the prices they override) become
  its entry's `schedule`. A change to the default rates or to the
  schedule (compared whole) is a move, and the whole entry is appended.
  - **The default.** OpenRouter lists a scheduled host's top-level
    price as the window active at fetch time. So the default comes from
    the top-level price only when the fetch is outside every window;
    inside one, the stored default is kept and only the schedule is
    compared (a whole-week schedule never moves its default). A
    first-seen host fetched inside a window is refused unless its
    schedule covers every instant of the week — then the default prices
    nothing, so the row starts with the listed top-level price and a
    notice reports the seeding; otherwise the next fetch outside every
    window starts the row.
  - A price a window does not name is the entry default (top-level
    outside every window, the kept default inside one).
  - An appended entry whose windows do not each scale all five default
    rates by one factor is reported as a "non-uniform schedule" notice:
    the fold's Token Breakdown split is then approximate (SV-RATE-DATA).
- **Log-backed rows are dated by OpenRouter's own change log**, a
  per-endpoint price history its model pages read and its documented
  API lacks:
  `https://openrouter.ai/api/frontend/v1/stats/listed-pricing?permaslug=<canonical_slug>&variant=standard&shape=v4&range=all`
  (`canonical_slug` from `/api/v1/models`). Per listed endpoint it
  returns `endpointId`, `providerName`, `providerSlug` and, per field
  (`input`, `output`, `cacheRead`, `cacheWrite`, `discount`), change
  points `{at, value}` in USD per million, discount applied, since
  first listing. Every run fetches it with `range=all` for every
  tracked model, beside the endpoints listing.
  - **Joining series to endpoints.** A series carries no tag. A host is
    log-backed only when: all its endpoints share one tag prefix
    (before the first `/`) no other host of the model uses; the log has
    exactly one series per such endpoint; each series' current state
    (newest rates, normalised below) equals exactly one endpoint's
    listed price, no two series matching one endpoint; no endpoint or
    series carries a schedule (`pricing.overrides` or a series
    `schedule`); the host has no active `cheapest` resolution; and the
    host's full endpoint selection — an explicit pin or the automatic
    rules of `refresh_selection_rules` — selects exactly one endpoint
    (an equal-price group with interchangeable tags remains ambiguous). The
    row's token history is that endpoint's series. `web_search` is not
    in the log and does not block this join. Anything else is
    ambiguous, and the host is sampled, never guessed.
  - **The listed-pricing log is the source of truth.** Every row the log
    can back is log-backed, including hand and stale rows. The refresh
    replaces any differing recorded rates even when stored costs change.
    Listed zeros do not exempt a row: the log's normalization is the record,
    including zero/absent cache writes normalized to input.
  - **Separate web-search sampling.** Every log-backed token entry carries
    forward the previous `web_search` rate. If the listing's search rate
    moved, append an entry at detection time with the predecessor's token
    rates and the newly sampled search rate. A search-only move creates a
    resolve epoch without changing token prices.
  - **Change points to entries.** A series' state at an instant is each
    field's newest value at or before it, and exists once `input` and
    `output` both have a point. Each instant at which the five rates
    change — normalised like the listing: cache read null/absent is the input rate,
    cache write null/absent/0 is the input rate, values rounded to 10
    decimal places — is one entry, `from` truncated to whole seconds
    (points in one second collapse to its last state). A discount-only
    change is not an entry; `note` is the discount in force at `from`.
    A `null` `input` or `output` is not a price: the host is sampled.
  - **Hourly rewrite and append.** Each run rewrites existing log-backed
    rows from the complete log through the fetch instant, retaining every
    logged oscillation at its own change points and overlaying sampled
    search/context history as below. An out-of-step stored row is corrected
    by replacement. First-seen log-backed hosts keep the history-floor
    import above. Sampled rows stay append-only at detection time under
    the alternation rule; alternation never applies to log rewrites.
  - **The log must match the listing.** The series' state at the fetch
    instant must equal the listed price fetched in the same run: the
    run reads each series truncated at that instant, so a point dated
    after it — an announced change not yet in force — never backs a row
    or enters its history, and lands when a later fetch instant passes
    it (the log is refetched in full each run). Otherwise the host is
    sampled this run, with a notice.
  - **Sampled rows.** A host the log does not back, and every host of a
    model whose log fetch fails (HTTP error, timeout, `canonical_slug`
    missing from `/api/v1/models`, unrecognised shape), refreshes by
    sampling: a move is an entry dated at detection, under the
    alternation rule below. A failed log never guesses or refuses: a
    "listed-pricing log unavailable" notice names the model and reason,
    and the run stays green. A host the log does not back goes in the
    run's report with the reason, not its notices.
- **Automated full-history rewrite.** Each refresh run replaces every
  existing log-backed row's history with the log's complete entries through
  the run's fetch instant, keeping the row's start: when the old first `from` (`null`
  included) precedes the log's first change point, the new first entry
  takes it. The rewrite merges identical dated states into one entry
  whose `from` lists all their instants; rows without repeated states
  stay list-free. Flattening those lists reconstructs every change point
  and its rates losslessly. Entries merge only when their full state
  except `from` matches: different notes or other state fields remain
  separate, and a null start stays scalar (it cannot share a timestamp
  list). The rewrite overlays the row's sampled `web_search` and
  `context_length` history at sampled instants strictly before the fetch
  instant, carrying their leading state forward, so a search price corrected back to
the row's first entry survives every rewrite. An entry marked `published`
replaces the log's states over its span, and the log's state in force
resumes at the next stored entry. The listing's current
  sampled state then follows the existing detection-time insert/defer rule.
  A candidate whose net priced and sampled state is identical to stored
  publishes no move and writes nothing. Annotation-only or grouping-only
  drift keeps the stored row and emits a notice. A priced rewrite carries
  the log's note/context corrections with it. The shared codec writes the
  stored row format. First-seen hosts retain the history-floor import;
  unbacked hosts follow sampling and alternation. The standalone
  `scripts/ci/backfill_provider_rates.py --as-of <instant>` remains a manual
  invocation of the same rewrite core through its supplied cutoff. Its
  source document must be band-free: the loaders refuse a `band` key,
  naming the row, before any fetch or write.
- **Alternating prices are reported, not appended — sampled rows
  only.** On a sampled row, when neither the listing nor the newest
  entry has a schedule and the listed rates equal a non-newest entry
  whose `from` is within 7 days of the detection time (never wall
  clock), the run reports an "alternating price" notice naming host and
  entry, and appends and bumps nothing. A first move away never
  matches; the flip back does. A genuine return to an older price is
  hand-appended, and the next run compares against it.
- **Unmodelled pricing refuses the host:** an override kind the script
  does not model, or any other pricing key at a nonzero price, naming the
  key. The non-text input modality prices `image`, `audio` and
  `input_audio_cache` are ignored for text pricing at top level, in a
  long-context band and in a weekly window: they enter no row, meter, price
  comparison or refusal.
  `internal_reasoning` passes only at the endpoint's `completion` price
  (equal by decimal value), since reasoning tokens bill at the output rate
  (SV-SUBSET-TOKENS); any other value refuses. `web_search`
  is a priced rate, validated as finite non-negative USD per search and
  stored in the provider entry, not in its note. Two endpoints differing
  only in that rate remain different listings. Its absence from the token
  price log leaves token history log-backed while search changes are
  sampled at detection.
- A run that reprices history or appends bumps `PRICING_VERSION` to one past the value in
  `backend/constants.py` — never a literal — in the same commit
  (records at or after a new `from` ingested before the deploy were
  priced at the old rate), and moves `provider_rates_fetched` to the later
  of its stored instant and detection. A run with no data move writes
  nothing. A new entry adds a rate epoch
  only to its own row's grouping (SV-DATED-RATES).
- The commit message omits a notice line the last committing run already
  carried, so a model still delisted — or a tag still unrecognised — is
  not reprinted every hour. The baseline is
  `src/pricing_notices.json`, committed beside the pricing document: that
  run's full rendered notice set, the lines it showed and the lines it
  suppressed. It must hold the suppressed lines — a baseline read from the
  previous commit's message would lose them and re-emit them in the next
  commit, alternating forever. A notice that is new, or that changed,
  still appears, but a line whose only change is a model's rekeyed name
  (SV-VENDOR-RATES) does not; an absent, unreadable or malformed file
  suppresses nothing, so the baseline can only under-suppress. A run with
  no data move publishes no commit, so it does not move the baseline.
- The commit body also drops the standing blocks — the vanished-host set
  (rows kept) and the sampled host classifications — so an unchanged set
  is not repeated in every run's commit. The run's own stdout report
  keeps both blocks, and a committing run records them in the same state
  file as `vanished` (model → hosts) and `sampled` (model → host → the
  display classification), so a changed set or classification shows as a
  diff of that file. The same file's `delisted` key records the sorted
  OpenRouter ids the run skipped as delisted. The subject carries this
  run's counts — changed, new, refused — and the bare keys of provider
  moves rekeyed by the same run; vanished hosts stay in the standing state.
- Ambiguity is never guessed. Each of these refuses its host or model,
  leaving its rows untouched:
  - a host with multiple in-region prices that remain ambiguous after
    any explicit resolution, unpinned automatic rule, or eligible
    same-quantization rule within a tag-only pin;
  - `cheapest` twins that differ beyond a recorded ignore, tie in price
    order, or have flipped order;
  - a resolution keyed on anything else, a price included;
  - an unrecognised response shape;
  - an empty endpoint list whose `data.id` names no model, or none in
    the data region; naming any (an alias too), the model is unserved,
    readable catalog or not: a notice, rows kept, no host vanished. An
    endpoints 404 means the same for an id the readable catalog lists
    and is refused while the catalog cannot be read. Every model of
    several reading as unserved is refused as a broken fetch. A
    model gone from /api/v1/models is a delisting, not a refusal: the
    run skips it with a notice, its row keeps pricing stored records,
    and it rejoins once relisted. A readable catalog overrides the
    recorded delistings; while it cannot be read, the run skips the ids
    the last committing run recorded as delisted.

  A tracked entry without `vendor_host` has no first-party anchor, so for
  it each per-host refusal above is a notice instead (the refusal text plus
  "the host was left untouched"), not a run refusal: the host's row stays as
  stored, and a host with no row leaves records through it resolving as if
  no host were named. A model-level refusal and a log-join refusal still
  refuse. The provider pass owns such an entry's long-context meter
  (`scripts/ci/refresh_meters.py`): every host it selects this run — in
  region, including one the timing or price-log guards then hold back —
  each list a band set, folded as SV-VENDOR-RATES folds a first-party
  listing's (threshold, input and output factors, and any cache factor
  the band needs). An endpoint of such an entry listing both a weekly
  schedule and a band is an unmodelled host shape, since a window price
  cannot establish the factors: its host is left untouched with a notice.
  When every such host lists the same set, the key's grouped meter becomes
  that set, one group membership per band; when none lists a band, the key
  leaves every group; with no such host the meter stays as stored. Hosts
  listing different sets leave the meter as stored and every host of the
  key untouched, each with a notice naming every host's set. A meter move is
  a move: it bumps `PRICING_VERSION`, shows in the model's report section
  and counts in the commit subject.

  When the refreshed document passes final validation, a refusal blocks
  only itself: every other move is rewritten or appended, tested and
  committed with the bump, then the run exits nonzero, naming each refused
  host. An out-of-step log-backed row is corrected by the log rewrite,
  including when detection is not after its stored newest `from`.
  `provider_rates_fetched` keeps the later of its stored stamp and detection.
  An ordinary sampled move blocked by timing keeps the existing
  untouched-with-notice behaviour. The refreshed document still passes
  final validation before writing.

- A well-formed resolution whose tag is no longer listed is set aside in
  full, including `select` and `ignore`. A NOTICE names the model/host,
  stale tag and listed tags. Selection then runs exactly as unpinned:
  region filter, then automatic rules in their maintained order. A
  successful choice reports rule-resolved past a stale pin, carrying the
  rule's own notice, or states that one price remained without a rule.
  Malformed pins still refuse; residual multi-price ambiguity refuses for
  that ambiguity, rather than the stale tag. No stored pin is rewritten.
- Automatic rules resolve the mechanical multi-price shapes with no
  human decision, beneath an active explicit resolution (which keeps precedence,
  refusals included): an endpoint listed with a non-null `service_tier`
  is set aside, whatever its tag, and the one standard price left is taken;
  with several standard prices left the rules below choose among those
  alone, and when every endpoint is tiered nothing is set aside. A bare
  namespace endpoint beside its service tiers
  takes the bare one; the one quantization endpoint beside throughput
  tiers takes that one; the configured data region takes its own endpoint
  (the region filter, and under `global` the namespace's global endpoint —
  an explicit `<ns>/global`, else the bare `<ns>` — over a region spelling
  the vocabulary does not carry). A base tag beside only its suffix
  extensions at every other price takes the base when each extension
  shares the base's quantization suffixes and `quantization` field,
  whatever context_length, max_completion_tokens and max_prompt_tokens it
  lists. Extensions may use any suffixes, with no tier-name vocabulary. A
  nested service tier is a distinct offering, never a quantization price twin:
  only the quantization and recognized region suffixes, including global,
  belong to that quantization's family. One quantization's price twins take
  the cheaper, ordered by cache read, then input, then output — the twins
  are taken to be one offering priced per region, so the rule compares
  prices and not the identity fields a recorded `cheapest` pin compares
  (that pin's `ignore` exists for a listing artifact, which is why the
  hosts whose twins differ in a limit keep their pin). The rules normally
  fire where no resolve entry exists. After the region filter, their order
  is service tier, bare namespace, unique quantization, tier variant base,
  same quantization, then stored price continuity. That last rule takes the
  first endpoint of exactly one price group matching the stored five
  RATE_FIELDS, rounded to ten decimals; search fees and schedules do not
  affect the match. Without a stored row it never fires. Equal-price tags
  remain interchangeable and are named in the report; the base's own
  equal-price aliases must agree with it in every non-tag identity field and
  carry the same quantization suffixes in their tags. A
  differing quantization, a tag that does not extend the base, or a
  disagreeing alias disqualifies the tier-base rule and falls through to
  continuity or refusal.
  After a tag-only pin narrows to
  multiple prices of one known quantization, the same-quantization rule takes the
  cheapest within that tag, naming the pin and rule in its report. Single
  endpoint pins and other explicit resolutions keep precedence; every
  other ambiguous tag-only pin refuses. Twin-switch rises are reported,
  and ties or flips refuse. The report records every automatic choice as
  rule-resolved. A multi-price
  shape none of them fits still refuses, including a first-seen host with
  unrelated tags at different prices, or a tracked host with no structural
  fit and no stored-price match. Twin ties and flips refuse before the
  continuity rule can run. The rules live in
  `scripts/ci/refresh_selection_rules.py`. The price-log join uses the same
  endpoint selection, including the stale-tag fallback: exactly one selected
  endpoint can stay log-backed when the other join requirements hold.
- The fix is a human decision recorded in
  `openrouter.models.<model>.resolve.<host>`, with a `why`:
  - `{"tag": ...}` narrows to that exact tag, whatever its region. If it
    leaves one endpoint, the pin keeps precedence. If it leaves multiple
    price groups sharing one known quantization suffix, the same-quantization rule takes the
    cheapest within that tag and reports `rule-resolved`, naming the pin
    and rule; possible twin-switch rises are reported, and ties or flips
    still refuse. Every other ambiguous tag-only pin refuses.
  - `{"select": "cheapest"}` takes the cheaper of endpoints identical in
    tag, quantization and limits, comparing cache read, then input,
    then output. Different-region suffixes remain filtered for this
    resolution; the automatic preference for a configured-region endpoint
    over a bare alias applies only without an explicit resolution. A tag
    resolution above selects its exact tag and bypasses the region filter,
    whatever its region. The order survives price moves and breaks only
    when it flips; twins have no identity but price, so a flip is seen when
    the twin still at the row's price is no longer cheaper, and is refused.
    A tracked twin crossing the other between runs is indistinguishable
    from a genuine move and shows as a rise (unless the other fell
    simultaneously), so every rise of a `cheapest` row is appended and
    reported as a "possible twin switch".
  - The two combine, the tag narrowing first, whatever the region. The
    choice may record `"ignore": [fields]`: non-tag identity fields
    (quantization, context_length, max_completion_tokens,
    max_prompt_tokens) that a recorded human decision has found to be
    one offering's listing artifact, so `cheapest` compares the rest;
    the tag, the price order and every flip and tie refusal stay.
    Without the record the artifact refuses like any other difference.
  - A log-backed host resolves through the same shapes: a pin carrying
    active `select`: `cheapest` — alone, with a tag, or with a recorded
    ignore — has no stable endpoint identity and stays sampled; a bare
    tag pin selects by it, and must name exactly one endpoint.

  A resolution is never a price value: a price pin breaks the moment
  the price moves.

## First-party vendor rates refresh from OpenRouter (SV-VENDOR-RATES)

The same hourly run tracks the first-party vendor table and the grouped
`long_context_meters` field, selected by vendor prefix over OpenRouter's
catalog at the vendor's own first-party endpoint (the endpoint whose tag
prefix is the vendor's own namespace), never a third-party host. The prefix
list is config: `openrouter.vendor.prefixes` — the same list the loaders
validate and the bare-id resolution matches through. Dispatch with the optional
`vendor` input adds a namespace before the refresh; malformed, already-tracked,
catalog-absent or unreadable-catalog inputs refuse before any write or push.
Dropping a vendor remains a one-line pricing.json edit. The pass lives in
`scripts/ci/refresh_vendor_rates.py` and runs inside
`refresh_provider_rates.main()`: one report, one commit, refusals block only
their own model. PRICING_VERSION bumps once, one past the file, when either
pass moved.

- **Tracked namespaces use bare keys.** Before fetching the catalog, the
  vendor pass plans separate rename maps for `openrouter.models`, `providers`,
  and vendor resolve pins, preserving catalog ids and provider histories.
  Only `openrouter.models` renames are reported as rekeyed models; provider
  rows mirror tracked keys, and resolve pins rekey by their own bare form.
  Grouped meter members follow only the tracked-model rename map, in every
  group a member sits in, keeping string or multiplier-object form. A top-level `models` key keeps its meter
  whatever other table uses its spelling: that table is never renamed.
  Other members whose tracked keys were not renamed stay untouched.
  A meter collision names both members and
  refuses before mutation. Table and grouped-member shapes are validated
  before traversal, including on the standalone dry-run path.
  Adding a namespace takes the entries already under it to their bare keys
  on the next run, even when the catalog is unreadable. The run that rekeys
  bumps `PRICING_VERSION`, records each renamed model's notices and its
  sampled and vanished entries under the bare key, and announces no notice
  line that only the rename changed. A collision names both source keys and
  refuses the write; a destination still carrying a tracked prefix refuses
  with its source and destination. All rekeys are checked before any
  mutation, then tables and grouped members are rebuilt from their preserved
  values.

- **Only text-output catalog entries are in scope.** The vendor pass considers
  an entry only when `architecture.output_modalities` is exactly `["text"]`.
  Missing `architecture` or `output_modalities`, and any other output modality
  list, are dropped silently before endpoint selection and auto-add.

- **Auto-add joins the tracked set.** A catalog id under a listed prefix
  (with no `:<suffix>` variant suffix) whose derived key is not yet tracked
  is added to `openrouter.models` as `{"id": <catalog id>, "vendor_host":
  <providerName of the selected endpoint>}` — the shape every tracked vendor
  row carries. A model the vendor serves through no first-party endpoint
  (only third-party hosts) is added as `{"id": <catalog id>}`, with no
  `vendor_host` and no `context_length`, and the provider pass prices its
  hosts like any id-only entry's. An already-tracked entry the vendor serves
  through no first-party endpoint stands untouched (with or without
  `vendor_host`), and for such a model no second key is added for an id
  tracked under another key or for a derived key in the models table. The
  pass writes no rates: the provider pass carries the new entry's rows from
  the next hourly run, so a newly added model prices nothing for one run (the one-run
  pickup delay is the design; the loaders admit a tracked entry ahead of
  its provider row, and resolve()'s bare path falls through until the row
  exists).
- **Variants are never entries.** A catalog id with a `:<suffix>` variant
  (a `:batch` discounted tier, a `:free` tier — priced at zero by resolve()
  before any table — or any other suffix) is skipped: the bare id is the
  model.
- **The vendor endpoint.** The bare tag (namespace, no suffix) is the
  first-party price; the vendor's other tags are its own service tiers
  (fast, flex) or quantizations. A `{"tag": ..., "why": ...}` pin recorded
  in `openrouter.vendor.resolve.<derived key>` narrows first when listed.
  A well-formed pin whose tag vanished is set aside with the same NOTICE
  naming the model, stale tag and listed tags as the provider table. The
  bare-tag path, then the service-tier and unique-quantization rules, then
  single-price selection run as unpinned; success reports rule-resolved past
  a stale pin with the rule's notice, or states that one price remained
  without a rule. With no active pin or bare tag, the provider path's
  service-tier rule takes the one standard endpoint left once listed
  `service_tier` endpoints are set aside, and its unique-quantization rule
  then takes the one quantization endpoint beside only service tiers; each
  reports its rule and selected endpoint. Both paths
  call the same rules in `refresh_selection_rules.py`: one rule set with
  two callers. Otherwise the vendor-prefix endpoints must agree on one price
  (equal prices collapse); several prices refuse, naming the resolve key.
  No vendor-prefix endpoint at all means the model is offered only through
  third-party hosts: it is tracked without `vendor_host` (auto-add above),
  silently, and any tracked entry's own state stands.
- **The derived key** is the slug, dot-folded (`openai/gpt-5.5` →
  `gpt-5-5`) — the normalisation resolve() applies to a transcript naming
  the bare first-party id. A transcript id with a tracked vendor prefix
  whose remainder is a tracked bare form folds to that bare form and
  resolves through its provider row; an untracked normalized remainder
  stays unchanged and follows the existing fallback (Claude-family tier
  when matched, otherwise default), never a prefixed vendor row.
- **An already-tracked table entry is never re-added, and its `id` and
  `vendor_host` are never rewritten.** Those fields stand byte for byte.
  The listing of a tracked key is still fetched and selected, for its meter
  bands when it carries `vendor_host`; its model-wide `context_length` is refreshed
  when all vendor-prefix endpoints agree. When they disagree, the pass
  records a NOTICE + skip and the tracked entry stands untouched; when the
  model has no vendor-prefix endpoint, the entry stands untouched silently.
  Entries with no vendor source (a
  models-table key such as bonsai-2-27b, or a tracked entry whose model the
  vendor does not serve first-party — aliases, the delisted) stand untouched,
  and a quiet source
  writes nothing.
- **Every long-context band folds to the meter at its own threshold and
  multipliers.** A listing may carry any number of `min_prompt_tokens`
  overrides at distinct thresholds; each yields its input and output
  factors from the band's fresh input and output prices: the ratio to the
  base price rounded to ten decimal places, or the global factor when base
  and band price are both zero (a nonzero band price over a zero base
  price refuses). Cache prices compare as the
  effective rates `rates_of` reads (an unlisted read is the fresh price, an
  unlisted or zero 5m write the fresh price, an unlisted or zero 1h write
  the 5m write). Each cache price the band lists (a listed 5m write also
  sets the 1h write when the band lists none) gets its own factor,
  `round(band / base, 10)` over those effective rates, written as
  `read_mult`, `create_5m_mult` or `create_1h_mult` only when the band
  price is not the base price times the input factor at ten decimals AND
  the factor differs from the input factor at ten decimals; a band whose
  cache prices the input factor represents writes no cache key. A listed
  cache price whose effective rate is nonzero over a zero base component,
  or whose factor is not a finite positive number, refuses the listing
  with the component, its base price and its band price; an unlisted one
  is never judged. A band contributes no rates:
  a band's own rates never enter anything the pass writes. Each band's
  threshold and factors land in that threshold group's
  `long_context_meters.models` list, so a key sits in one group per band; a
  key is a bare string when its input and output factors equal the global
  defaults and it carries no cache factor, otherwise it is a one-key
  multiplier object. Membership, thresholds, and
  factors follow the listing for keys carrying `vendor_host` (a member
  requires its tracked entry, which the same run adds); the meter of a
  tracked key without `vendor_host` belongs to the provider pass
  (SV-RATE-REFRESH) and the vendor pass leaves it untouched, as it does
  every other key. A band whose threshold moves takes the key to the
  destination group, creating it and deleting the source group if it
  becomes empty. A factor move updates the model entry, and a band that
  disappears removes the key from its group and deletes any group it
  empties.
- **An unmodelled vendor shape refuses the run.** The vendor pass refuses
  a first-party listing it cannot represent, leaving that model untouched.
  This includes scheduled meter bands, unknown override kinds or nonzero pricing
  keys (not the ignored modality prices or an output-priced
  `internal_reasoning`, as in SV-RATE-REFRESH), invalid web-search rates, two bands sharing a threshold, bands that do not restate input
  and output, invalid thresholds, a listed band cache price with no
  finite positive factor (a nonzero effective price over a zero base
  component, or a zero one over a nonzero base), and bands mixed with UTC fields. A catalog the pass
  cannot read is a notice. Malformed pins, residual multi-price ambiguity
  after selection, and broken or unrecognised endpoint fetches still refuse.
- **A web-search price is a provider rate.** A first-party listing's
  `web_search` value participates in endpoint selection and is validated
  as USD per search. The vendor pass keeps the selected `vendor_host` in
  `openrouter.models`; the provider pass writes the search rate to that
  `(key, vendor_host)` history, whose effective rates are `fresh`,
  `create_5m`, `create_1h`, `read`, and `output`. Either cache-write field
  is omitted when it equals `fresh`, and an absent field defaults to
  `fresh` (SV-RATE-DATA). Discount notes stay on provider entries.
- **A weekly schedule is ordinary listing state.** The vendor pass selects
  the first-party endpoint by its usual tags and pins; the provider pass
  stores its schedule losslessly in provider history and appends schedule
  changes as moves. A schedule combined with a `min_prompt_tokens` band
  refuses: a window price cannot establish the meter's factors. A band
  mixed with UTC fields on one override also refuses.
- **The loaders run on the would-be file** before anything is written; a
  failure writes nothing.

## The reprice pass recomputes stored prices in place (SV-REPRICE)

`backend/ingest_reprice.py` recomputes rate-derived stored state for
records whose `pricing_version` differs from `constants.PRICING_VERSION`
(NULL is stale), from stored columns only — the same
`pricing.compute_cost` the parser runs, over each row's own tokens,
`web_search_requests`, and `ts` — so a rate change never refetches R2.
Each long-context row stores its band's factors beside its cost: the
input/output pair and the band's own cache factors (NULL where the band
omits one). The cost, flag, request-fee cleanup, and stored factors move
together in one batch write. Rows update in batched transactions. Each
batch recomputes its rows, writes rows whose cost, flag, request fee or
any stored factor moved in one set-based UPDATE (a cache factor that
moved alone takes this path, never a restamp), and re-stamps the rest with the
current version in one set-based UPDATE — a restamp advances the
staleness marker only, so the pass's count, and every gate that reads
it (full-rebuild promotion, response-cache invalidation, ingest_done),
tracks rows whose rate-derived data actually changed. A stored version
that parses as an int newer than the binary's is skipped, never
overwritten. It runs in `_rebuild_derived_state` between suppression
and the canonical pass; a reparse stamps the current version, so fresh
rows never reprice. An incremental run skips the pass once a pass of the
same process left every row at the binary's version; a full run always
reads. If it changes any row (a cost, flag, request fee or
stored factor moved — a restamp changes none), the run takes a full derived rebuild, since
repricing can move rollups outside the dirty files. No endpoint, panel
or rollup reads `pricing_version`. The recomputed state is `cost_usd`
(token cost plus `web_search_requests * web_search`, SV-RATE-DATA), the
legacy `request_fee_usd` column set to NULL, the stored long-context
factors, and the long-context flag (`records_price.long_context` —
membership-keyed: a member row re-derives whatever its stored flag, so a
refresh fold move converting the pre-fold NULL rows lands exactly what a
reparse stores; a non-member row keeps its stored flag — except a stored
TRUE, which only the Codex path's threshold test can have written,
re-derived so a lapsed member's TRUE unbills). The search count is reused
from the stored record column. The completion marker follows
SV-SCHEMA-AUTOAPPLY.

Pair-qualified staleness: before the keyset loop, the pass classifies
the stale `(model, provider)` pairs with one DISTINCT scan and
SQL-restamps, in one set-based UPDATE, every stale row whose stored
`rate_fingerprint` equals its pair's current fingerprint — the fp
covers every rate input `pricing.resolve()` consults (all three
resolution branches — provider row, models table, tracked vendor row —
with their windows, schedules, tier, default and free shape)
plus the pricing modules' source (`backend/rate_fingerprint.py`), so an
edited entry, a correction, a schedule change or a logic change all
move it while an untouched pair's stands still; the recomputation for
matching rows is the identity by construction and reads zero rows into
Python. A meter multiplier change, cache factors included, moves the
fingerprint, so those rows take the reprice path and an interrupted run
can leave mixed stored factors without collapsing their read-time buckets. The SQL restamp set is exactly `{1-9-digit plain-digit
versions <= V}`, a subset of the keyset path's (Python's `int()`
parses spellings the SQL cast refuses), and the guard still protects
newer-version rows on both paths. NULL fp is the conservative stale
shape (pre-feature rows, older binaries): one recompute, then clean.
An out-of-band mutation of cost-relevant columns sets
`rate_fingerprint` NULL alongside `DELETE FROM ingest_derived_state`.
A PRICING_VERSION bump that moved no pair's data restamps only.

## Rates may be keyed by serving host (SV-PROVIDER-RATES)

An OpenRouter record names its serving host in `message.provider`,
stored as `records.provider`. `pricing.resolve(model, ts, provider)`
uses `PROVIDER_RATES[(normalised model, provider)]` when that row
exists (a dated permaslug such as `-20260731` folds to its `-0731`
slug), at every timestamp, else the model alone. A record with no provider (every other
lane) always prices by the model alone: z.ai's GLM must never take an
OpenRouter host's rate. Free ids (`:free`, `stealth/`, `local/`) stay zero ahead
of both.

A Codex record's `provider` is instead the service tier it was requested at,
NULL at the standard one; a Claude request that names no host and ran in fast
mode (`usage.speed`) has `fast`. `service_tiers` in `src/pricing.json` gives each
tier's factor per model key, one factor over all five token rates of the model
at the record's `ts`; the web-search rate and the long-context meter stay the
model's own. A tier may list no model, and a model it does not list is priced
at standard and flagged as an estimate (SV-RATE-ESTIMATES). The factors are
the vendors' published ratios, corrected by hand with a `PRICING_VERSION` bump; the
refresh leaves them untouched.

Provider rows follow SV-DATED-RATES: windows in `PROVIDER_DATED_RATES`,
window ends joining `RATE_EPOCHS`, and every re-deriving fold groups by
provider as well as epoch. Both sides read them from `src/pricing.json`
(`window.providerRates` in the browser).

## Model resolution flags estimates (SV-RATE-ESTIMATES)

`pricing.resolve()` returns `kind`: `exact` | `tier` | `default`.

- Ids are normalised first: provider/region prefixes stripped
  (`us.anthropic.`, `anthropic/`) and `.` → `-`, so `claude-opus-4.8`
  resolves like `claude-opus-4-8`.
- Exact allows only a dated-snapshot (`-20250514`) or bracket (`[1m]`)
  suffix after a key. A short version suffix must not match a shorter
  key (billing `claude-opus-4-9` at a shorter key's retired rate is a
  silent 3x overcount).
- Unmatched Claude models fall back to their family's
  current-generation list rates as `tier`; anything else is `default`.
  Non-exact results surface in the API, as `estimated_rate` in
  `/api/cache` and as `estimated_models` and `estimated` rows in
  `/api/dashboard`, so a guess is never presented as fact.

Never invent a rate for an unpriced variant (e.g. `-fast`): let it fall
back and be flagged.
