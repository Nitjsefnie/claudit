// The browser's rate resolution — the pricing half of src/parser.js,
// moved out so the parser file stays under its committed size entry (the
// ratchet's "code moves out first"). Holds resolution logic only and reads
// the tables of src/pricing.json (SV-RATE-DATA) through window.modelRates
// and its siblings, which src/pricing-loader.js installs, in the browser
// after this script runs: the tier-fallback table below is built from them
// at first use. resolveModelRate is pricing.resolve's
// mirror — 'exact' | 'tier' | 'default', anything but exact an estimate —
// and rateForModel its rates-only shorthand. computeSessionStats
// (parser.js) and the Token Breakdown panel (app.jsx, token-breakdown.js)
// price every record through them, exactly as pricing.compute_cost does,
// so the Inspector and the database agree.

// Every rate lives in src/pricing.json (SV-RATE-DATA), the same file
// backend/pricing.py loads; this file holds resolution logic only. The
// rate tables are read and validated by src/pricing-loader.js, which
// exposes window.modelRates, provider rates, window.FREE_RATES and
// window.scheduleRatesAt.

// Family fallbacks for unrecognised Claude models — current-generation
// list rates for the tier, never a dated promotion. The generation is the
// highest-versioned key of the family in the MERGED view (models-table
// keys and tracked vendor bare keys — the claude families live in the
// tracked table), so a new model row moves its
// family's fallback with no second edit. Ties keep table order. Mirrors
// pricing._latest.
const _VERSIONED_KEY = /^claude-([a-z]+)-(\d+(?:-\d+)*)$/;
const _latestKey = (families) => {
  let best = null;
  let bestVersion = [];
  for (const key of [...Object.keys(window.modelRates),
                     ...Object.keys(window.vendorBare)]) {
    const m = _VERSIONED_KEY.exec(key);
    if (!m || !families.includes(m[1])) continue;
    // A tracked key with no vendor row, as in the auto-add's pickup delay,
    // names no rates and is skipped, as pricing._latest skips it.
    if (window.keyListRates(key) === undefined) continue;
    const version = m[2].split('-').map(Number);
    let cmp = 0;
    for (let i = 0; i < Math.max(version.length, bestVersion.length) && !cmp; i++) {
      cmp = (version[i] ?? -1) - (bestVersion[i] ?? -1);
    }
    if (cmp > 0) { best = key; bestVersion = version; }
  }
  return best;
};
let _tierTable = null;
const _tierFallbacks = () => _tierTable || (_tierTable = [
  [/fable|mythos/, _latestKey(['fable', 'mythos'])],
  [/opus/, _latestKey(['opus'])],
  [/sonnet/, _latestKey(['sonnet'])],
  [/haiku/, _latestKey(['haiku'])],
].filter(([, key]) => key !== null));
// A dated snapshot suffix ('-YYYYMMDD') is the same model; a short version
// suffix ('-9') or mode suffix ('-fast') is a DIFFERENT model.
const _SNAPSHOT_SUFFIX = /^-?\d{6,8}$/;

function _normaliseModel(model) {
  let m = String(model || '').trim().toLowerCase();
  if (!m) return '';
  const i = m.indexOf('claude');
  if (i > 0) m = m.slice(i);
  return m.replace(/\./g, '-');
}

// OpenRouter's :free tier, stealth/ previews and local/ models are $0; matched
// on the id's shape (the list churns weekly), on the raw id AND the
// normalised one, because _normaliseModel strips everything before
// 'claude' — a 'stealth/claude-…' id loses its prefix there. Mirrors
// backend/pricing.py `_is_free` (SV-PARSER-SPEC).
function _isFreeModel(model, norm) {
  const raw = String(model || '').trim().toLowerCase();
  return [raw, norm].some((m) => m.endsWith(':free')
      || m.startsWith('stealth/') || m.startsWith('local/'));
}

// The LONGEST key norm names, whatever the table order. Mirrors
// pricing._match_key.
function _matchRateKey(norm) {
  let best = null;
  for (const k of Object.keys(window.modelRates)) {
    if (!norm.startsWith(k) || (best && k.length <= best.length)) continue;
    const rest = norm.slice(k.length);
    if (rest === '' || rest[0] === '[' || rest[0] === '@' || _SNAPSHOT_SUFFIX.test(rest)) best = k;
  }
  return best;
}

// The tracked key whose vendor bare form norm names, by the models
// table's own longest-match and suffix rules (empty rest, '[', '@', a
// snapshot suffix). resolveModelRate folds a tracked namespace prefix
// before reaching this bare-form lookup. Mirrors pricing._vendor_match.
function _matchVendorKey(norm) {
  let best = null;
  for (const form of Object.keys(window.vendorBare)) {
    if (!norm.startsWith(form) || (best && form.length <= best.length)) continue;
    const rest = norm.slice(form.length);
    if (rest === '' || rest[0] === '[' || rest[0] === '@' || _SNAPSHOT_SUFFIX.test(rest)) {
      best = form;
    }
  }
  return best === null ? null : window.vendorBare[best];
}

function _foldVendorPrefix(norm) {
  for (const prefix of [...window.vendorPrefixes].sort((a, b) => b.length - a.length)) {
    const namespace = `${prefix}/`;
    if (!norm.startsWith(namespace)) continue;
    const bare = norm.slice(namespace.length);
    if (_matchVendorKey(bare) !== null) return bare;
  }
  return norm;
}

function _toMillis(ts) {
  if (ts == null) return null;
  const t = typeof ts === 'number' ? ts : Date.parse(ts);
  return Number.isNaN(t) ? null : t;
}

function _inWindow(windows, ts, listRates) {
  const t = _toMillis(ts);
  if (windows && t != null) {
    for (const w of windows) {
      if (t < w.endExclusive) return w.rates;
    }
  }
  return listRates;
}

// Provider spellings map to their tracked key before row lookup:
// exact id, permaslug slug, then one variant suffix (':nitro', ':floor').
// Exact match only, never _SNAPSHOT_SUFFIX: a permaslug is not the undated model.
// Only ':free' changes price (zero), and resolveModelRate prices it
// before this lookup — it never folds. The exact id is tried first, so a
// table row spelled with the suffix still wins over the fold. A row that
// begins at a time does not exist for a record before it. Mirrors
// pricing._provider_key.
const _PERMASLUG_DATE = /-20\d{2}(\d{4})$/;
const _VARIANT_SUFFIX = /:([^:]*)$/;
function _providerModelKey(norm, provider, ts) {
  const t = _toMillis(ts);
  const variant = _VARIANT_SUFFIX.exec(norm);
  const bare = variant && variant[1].toLowerCase() !== 'free'
    ? norm.slice(0, variant.index) : norm;
  for (const candidate of [norm, norm.replace(_PERMASLUG_DATE, '-$1'), bare]) {
    const m = Object.prototype.hasOwnProperty.call(window.vendorBare, candidate) ? window.vendorBare[candidate] : candidate;
    const hosts = window.providerRates[m];
    if (hosts && Object.prototype.hasOwnProperty.call(hosts, provider)) {
      const start = (window.providerStarts[m] || {})[provider];
      return start !== undefined && t != null && t < start ? null : m;
    }
  }
  return null;
}

// Mirrors pricing._at_tier.
function _atTier(res, factors) {
  if (!Object.prototype.hasOwnProperty.call(factors, res.key)) {
    return res.rates === window.FREE_RATES || res.kind !== 'exact' ? res : { ...res, kind: 'tier' };
  }
  return { ...res, rates: Object.fromEntries(Object.entries(res.rates).map(
    ([name, rate]) => [name, name === 'search' ? rate : rate * factors[res.key]])) };
}

// Resolve a model id to rates, reporting how confident the match is:
// 'exact' | 'tier' | 'default'. Anything but 'exact' is an estimate.
// `provider` is the record's serving host (or a Codex request's service tier,
// a factor on the model's rates): a (model, provider) row wins,
// otherwise (and always without one) the model alone decides.
window.resolveModelRate = function resolveModelRate(model, ts, provider) {
  if (provider && Object.prototype.hasOwnProperty.call(window.serviceTiers, provider)) {
    return _atTier(window.resolveModelRate(model, ts), window.serviceTiers[provider]);
  }
  let norm = _normaliseModel(model);
  if (_isFreeModel(model, norm)) {
    return { rates: window.FREE_RATES, kind: 'exact', key: norm };
  }
  norm = _foldVendorPrefix(norm);
  const pkey = provider ? _providerModelKey(norm, provider, ts) : null;
  if (pkey) {
    const windows = (window.providerDatedRates[pkey] || {})[provider];
    const rates = _inWindow(windows, ts, window.providerRates[pkey][provider]);
    const t = _toMillis(ts);
    const entry = (windows || []).filter((w) => w.endExclusive <= t).length;
    const schedule = t == null ? null : ((window.providerSchedules[pkey] || {})[provider] || {})[entry];
    if (!schedule) return { rates, kind: 'exact', key: pkey };
    return { rates: { ...rates, ...(window.scheduleRatesAt(schedule, t) || {}) },
             kind: 'exact', key: pkey };
  }
  const key = _matchRateKey(norm);
  if (key) {
    const windows = window.datedRates[key];
    return { rates: _inWindow(windows, ts, window.modelRates[key]),
             kind: 'exact', key };
  }
  // The vendor bare path: the tracked key the bare form names prices the
  // id from its own (tracked key, host) row's dated windows. A host's
  // schedule remains host-specific; a bare id names no serving host. A row
  // that begins at a time does not exist for a record before it: fall
  // through, exactly as a rowless model does. Mirrors the vendor branch
  // of pricing.resolve.
  const vkey = _matchVendorKey(norm);
  if (vkey) {
    const host = window.vendorHosts[vkey];
    const hosts = window.providerRates[vkey] || {};
    if (host !== undefined && Object.prototype.hasOwnProperty.call(hosts, host)) {
      const start = (window.providerStarts[vkey] || {})[host];
      const t = _toMillis(ts);
      if (!(start !== undefined && t != null && t < start)) {
        const windows = (window.providerDatedRates[vkey] || {})[host];
        return { rates: _inWindow(windows, ts, hosts[host]),
                 kind: 'exact', key: vkey };
      }
    }
  }
  for (const [re, tierKey] of _tierFallbacks()) {
    if (re.test(norm)) return { rates: window.keyListRates(tierKey), kind: 'tier', key: null };
  }
  return { rates: window.keyListRates('claude-opus-4-7'), kind: 'default', key: null };
};

window.rateForModel = function rateForModel(model, ts, provider) {
  return window.resolveModelRate(model, ts, provider).rates;
};

// ─── the long-context meter ────────────────────────────────
// Per-model membership and bands: pricing.json's long_context_meters, set
// by pricing-loader.js; a member without bands keeps the meter's global
// default (window.LONG_CONTEXT_THRESHOLD, parser-lanes.js, whose
// longContextThresholdFor is the lane seam). Mirrors pricing.meter_flag,
// normalising the way resolveModelRate normalises.
window.longContextFlagFor = function longContextFlagFor(model, usage) {
  const key = _normaliseModel(model);
  if (!(window.longContextModels || []).includes(key)) return null;
  const u = usage || {};
  const inWindow = (u.input_tokens || 0) + (u.cache_creation_input_tokens || 0)
      + (u.cache_read_input_tokens || 0);
  return inWindow > window.longContextThresholdFor(model);
};
