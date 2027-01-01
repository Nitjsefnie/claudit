// The pricing.json loader (SV-RATE-DATA): the browser half of
// backend/pricing_load.py. Refuses a rule-breaking file, naming the row:
// with no valid rates there is no honest price, so nothing resolves over
// nothing. Node reads the file beside this module; the browser fetches the
// URL the page names on this script tag (data-pricing, which the backend
// cache-busts like every /src asset), else the file beside this script,
// revalidating either way, and installs the tables over several tasks.
// The download starts with the first window.loadPricing() call, so a view
// that prices nothing never waits for it; the promise it returns resolves
// once the tables exist.
// Exposes the derived token and web-search rate tables, dated boundaries,
// provider schedules, and the weekly schedule lookup used by src/rates.js.

const _pricingError = (detail) => new Error(`pricing.json: ${detail}`);

// The schedule spelling scanner lives in src/hhmm-spelling.js — the
// browser loads it ahead of this script (index.html's tag order) and node
// requires it from here.
/* eslint-disable no-undef */
const _checkHhmmSpelling =
  typeof module !== 'undefined' && typeof module.exports !== 'undefined'
    ? require('./hhmm-spelling.js').checkHhmmSpelling
    : window.checkHhmmSpelling;
/* eslint-enable no-undef */

/* eslint-disable no-undef */
const _pricingRows = typeof module !== 'undefined' && typeof module.exports !== 'undefined'
  ? require('./pricing-rows.js') : window;
/* eslint-enable no-undef */

// The STORED document's shape (SV-RATE-DATA): a cache-write rate is
// stored only when it differs from fresh; called only at raw-ingest so the
// shared validation below stays shape-agnostic for expanded documents.
function checkCompactShape(raw, decoded = null) {
  const doc = decoded || _pricingRows.decodePricingDoc(raw);
  const rows = [];
  for (const [key, entries] of Object.entries((doc || {}).models || {})) {
    rows.push([key, entries]);
  }
  for (const [model, hosts] of Object.entries((doc || {}).providers || {})) {
    for (const [host, entries] of Object.entries(hosts || {})) {
      rows.push([`${model} via ${host}`, entries]);
    }
  }
  const refuse = (spot, rates) => {
    for (const field of ['create_5m', 'create_1h']) {
      if (field in rates && 'fresh' in rates
          && rates[field] === rates.fresh) {
        throw _pricingError(
          `${spot}: ${field} is present and equals fresh; it is present `
          + 'only when it differs');
      }
    }
  };
  for (const [where, entries] of rows) {
    if (!Array.isArray(entries)) continue;
    entries.forEach((entry, i) => {
      if (entry === null || typeof entry !== 'object') return;
      const at = `${where}[${i}]`;
      refuse(at, entry);
      if (Array.isArray(entry.schedule)) {
        entry.schedule.forEach((window, j) => {
          if (window && typeof window === 'object' && window.rates
              && typeof window.rates === 'object') {
            refuse(`${at}.schedule[${j}]`, window.rates);
          }
        });
      }
    });
  }
}

function _readPricing(text) {
  const fetched = text !== undefined;
  if (!fetched) {
    try {
      /* eslint-disable no-undef */
      text = require('fs').readFileSync(
        require('path').join(__dirname, 'pricing.json'), 'utf8');
      /* eslint-enable no-undef */
    } catch (e) {
      throw _pricingError(e.message);
    }
  }
  _checkHhmmSpelling(text);
  try {
    return JSON.parse(text);
  } catch (e) {
    throw _pricingError(fetched ? `not JSON (${e.message})` : e.message);
  }
}

const _RATE_FIELDS = { fresh: 'fresh', c5: 'create_5m', c1h: 'create_1h', read: 'read', out: 'output' };
const _ratesOf = (entry, mayHaveSearch = false) => ({
  ...Object.fromEntries(
    Object.entries(_RATE_FIELDS).map(([js, field]) => [
      js, entry[field] === undefined && ['create_5m', 'create_1h'].includes(field)
        ? entry.fresh : entry[field]])),
  ...(mayHaveSearch && Object.prototype.hasOwnProperty.call(entry, 'web_search')
    ? { search: entry.web_search } : {}),
});
// The one timestamp spelling both loaders accept, every field in range.
// Mirrors pricing._INSTANT. The instant is computed here, never by
// Date.parse, which rolls 24:00 and 02-30 over where Python refuses them.
const _INSTANT = /^([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})(?:Z|([+-])([0-9]{2}):([0-9]{2}))$/;
const _instants = new Map();
function _instantMs(stamp) {
  let ms = _instants.get(stamp);
  if (ms === undefined) _instants.set(stamp, ms = _readInstant(stamp));
  return ms;
}
function _readInstant(stamp) {
  const m = typeof stamp === 'string' ? _INSTANT.exec(stamp) : null;
  if (!m) return NaN;
  const [y, mo, d, h, mi, s] = m.slice(1, 7).map(Number);
  const [oh, om] = [Number(m[8] || 0), Number(m[9] || 0)];
  const wall = new Date(0);
  wall.setUTCFullYear(y, mo - 1, d);
  wall.setUTCHours(h, mi, s, 0);
  const inRange = y >= 1 && oh < 24 && om < 60
    && wall.getUTCFullYear() === y && wall.getUTCMonth() === mo - 1 && wall.getUTCDate() === d
    && wall.getUTCHours() === h && wall.getUTCMinutes() === mi && wall.getUTCSeconds() === s;
  return inRange ? wall.getTime() - (m[7] === '-' ? -1 : 1) * (oh * 60 + om) * 60000 : NaN;
}
const _isRate = (v) => typeof v === 'number' && Number.isFinite(v) && v >= 0;

const _stable = (v) => (Array.isArray(v)
  ? `[${v.map(_stable).join(',')}]`
  : (v !== null && typeof v === 'object'
      ? `{${Object.keys(v).sort().map(
        (k) => `${JSON.stringify(k)}:${_stable(v[k])}`).join(',')}}`
      : JSON.stringify(v)));
const _withoutFrom = (entry) => Object.fromEntries(
  Object.entries(entry).filter(([k]) => k !== 'from'));

// Refuses what pricing._history refuses, naming the row the same way.
// A provider entry's weekly UTC schedule, checked and read into windows of
// { days (Set or null), start, end (HHMM or null), rates }. Mirrors
// pricing._schedule, whose docstring states the rules.
const _DAYS = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday'];
const _isHhmm = (v) => Number.isInteger(v) && v >= 0 && v <= 2359 && v % 100 < 60;
function _checkSchedule(schedule, at) {
  if (!Array.isArray(schedule) || !schedule.length) {
    throw _pricingError(`${at}: schedule is not a non-empty list of windows`);
  }
  return schedule.map((window, j) => {
    const w = `${at}.schedule[${j}]`;
    if (window === null || typeof window !== 'object' || Array.isArray(window) || !('rates' in window)
        || Object.keys(window).some((k) => !['days', 'start', 'end', 'rates'].includes(k))) {
      throw _pricingError(`${w}: a window is {days?, start?, end?, rates}`);
    }
    const { rates, days } = window;
    const required = Object.values(_RATE_FIELDS)
      .filter((f) => !['create_5m', 'create_1h'].includes(f));
    if (rates === null || typeof rates !== 'object'
        || required.some((f) => !Object.prototype.hasOwnProperty.call(rates, f))
        || Object.keys(rates).some((f) => !Object.values(_RATE_FIELDS).includes(f))
        || !Object.values(_ratesOf(rates)).every((v) => _isRate(v))) {
      throw _pricingError(`${w}: rates are not the five finite non-negative rates`);
    }
    if (days !== undefined && !(Array.isArray(days) && days.length
        && days.every((d) => _DAYS.includes(d)) && new Set(days).size === days.length)) {
      throw _pricingError(`${w}: days ${JSON.stringify(days)} are not distinct weekday names`);
    }
    if (('start' in window) !== ('end' in window)) {
      throw _pricingError(`${w}: start and end come together`);
    }
    if ('start' in window && !(_isHhmm(window.start) && _isHhmm(window.end))) {
      throw _pricingError(`${w}: start and end are not HHMM times from 0 to 2359`);
    }
    if ('start' in window && window.start === window.end) {
      throw _pricingError(`${w}: start equals end`);
    }
    return { days: days ? new Set(days) : null,
             start: 'start' in window ? window.start : null,
             end: 'end' in window ? window.end : null, rates: _ratesOf(rates) };
  });
}

// The first window a millisecond instant falls in, by UTC weekday and
// HHMM, or null. Mirrors pricing._scheduled.
function _scheduledRates(schedule, t) {
  const at = new Date(t);
  const day = _DAYS[(at.getUTCDay() + 6) % 7];
  const hhmm = at.getUTCHours() * 100 + at.getUTCMinutes();
  for (const { days, start, end, rates } of schedule) {
    if (days && !days.has(day)) continue;
    if (start === null || (start < end ? start <= hhmm && hhmm < end : hhmm >= start || hhmm < end)) {
      return rates;
    }
  }
  return null;
}

function _checkFields(entry, at, mayBegin) {
  const fields = Object.keys(entry).filter((k) => !['from', 'note', 'schedule', 'context_length'].includes(k));
  if ('context_length' in entry && (!mayBegin
      || !Number.isSafeInteger(entry.context_length) || entry.context_length <= 0)) {
    throw _pricingError(`${at}: context_length is not a positive integer on a provider entry`);
  }
  const hasSearchRate = fields.includes('web_search');
  const tokenFields = fields.filter((k) => k !== 'web_search');
  const required = Object.values(_RATE_FIELDS)
    .filter((f) => !['create_5m', 'create_1h'].includes(f));
  if (required.some((f) => !tokenFields.includes(f))
      || tokenFields.some((f) => !Object.values(_RATE_FIELDS).includes(f))
      || (hasSearchRate && !mayBegin)) {
    throw _pricingError(`${at}: fields ${Object.keys(entry).sort()}`);
  }
  let schedule = null;
  if ('schedule' in entry) {
    if (!mayBegin) throw _pricingError(`${at}: only a provider row carries a schedule`);
    schedule = _checkSchedule(entry.schedule, at);
  }
  const bad = Object.entries(_ratesOf(entry))
    .filter(([, value]) => !_isRate(value)).map(([js]) => js);
  if (hasSearchRate && !_isRate(entry.web_search)) bad.push('web_search');
  if (bad.length) throw _pricingError(`${at}: ${bad} not a finite non-negative number`);
  if ('note' in entry && typeof entry.note !== 'string') {
    throw _pricingError(`${at}: 'note' is not a string`);
  }
  return schedule;
}

function _checkHistory(entries, where, mayBegin, fetchedMs, owners) {
  if (!entries.length) throw _pricingError(`${where}: empty history`);
  let previous = null;
  const schedules = {};
  // A row's entries differ in 'from'.
  const checked = new Map();
  const same = new Map();
  const content = (i) => {
    if (!same.has(owners[i])) same.set(owners[i], _stable(_withoutFrom(entries[i])));
    return same.get(owners[i]);
  };
  entries.forEach((entry, i) => {
    const at = `${where}[${owners[i]}]`;
    if (!checked.has(owners[i])) checked.set(owners[i], _checkFields(entry, at, mayBegin));
    if (checked.get(owners[i])) schedules[i] = checked.get(owners[i]);
    if (!Object.prototype.hasOwnProperty.call(entry, 'from') || entry.from === null) {
      if (i > 0) throw _pricingError(`${at}: only the first entry has no 'from'`);
      return;
    }
    if (i === 0 && !mayBegin) {
      throw _pricingError(`${at}: this row cannot begin at a time; 'from' must be null`);
    }
    const start = _instantMs(entry.from);
    if (Number.isNaN(start)) {
      throw _pricingError(`${at}: ${JSON.stringify(entry.from)} is not YYYY-MM-DDTHH:MM:SS with Z or ±HH:MM`);
    }
    if (previous !== null && start <= previous) {
      throw _pricingError(`${at}: 'from' is not after the previous entry's`);
    }
    if (start > fetchedMs) {
      throw _pricingError(
        `${at}: 'from' ${JSON.stringify(entry.from)} is after `
        + `provider_rates_fetched ${JSON.stringify(new Date(fetchedMs).toISOString())}`);
    }
    previous = start;
    if (i > 0 && owners[i] !== owners[i - 1] && content(i) === content(i - 1)) {
      throw _pricingError(`${at}: equal to the previous entry except 'from'`);
    }
  });
  return { schedules };
}

// A row's append-only history, oldest first: the newest entry is the list
// price, and each earlier one a window ending where its successor starts.
// A provider row may begin at a time (start); before it, it does not exist.
// Mirrors pricing._history.
function _history(entries, where, mayBegin = false, fetchedMs = NaN,
  flat = { entries, owners: entries.map((_, i) => i) }) {
  entries = flat.entries;
  const { schedules } = _checkHistory(entries, where, mayBegin, fetchedMs, flat.owners);
  const rateState = (entry) => _stable([
    _ratesOf(entry), entry.web_search ?? null, entry.note ?? null, entry.schedule || null]);
  const { owners } = flat;
  const priced = entries.map((_, i) => i).filter((i) => i === 0
    || owners[i] === owners[i - 1]
    || entries[i].context_length === entries[i - 1].context_length
    || rateState(entries[i]) !== rateState(entries[i - 1]));
  const pricedSchedules = {};
  priced.forEach((i, index) => { if (schedules[i]) pricedSchedules[index] = schedules[i]; });
  const rates = new Map();
  const ratesAt = (i) => {
    if (!rates.has(owners[i])) rates.set(owners[i], _ratesOf(entries[i], mayBegin));
    return rates.get(owners[i]);
  };
  return {
    schedules: pricedSchedules,
    list: ratesAt(priced.at(-1)),
    windows: priced.slice(0, -1).map((i, index) => (
      { endExclusive: _instantMs(entries[priced[index + 1]].from), rates: ratesAt(i) })),
    start: !Object.prototype.hasOwnProperty.call(entries[0], 'from')
      || entries[0].from === null ? null : _instantMs(entries[0].from),
  };
}

// The vendor tables (SV-RATE-DATA): built by src/vendor-tables.js — the
// browser loads it ahead of this script (index.html's tag order; it also
// installs keyListRates there) and node requires it from here. Mirrors
// pricing_load._vendor_tables.
/* eslint-disable no-undef */
const _vendorTables = (typeof module !== 'undefined'
                       && typeof module.exports !== 'undefined')
  ? require('./vendor-tables.js')
  : window;
const _buildVendorTables = _vendorTables.buildVendorTables;
/* eslint-enable no-undef */

// One step per yield: node runs them at once, the browser one task each.
// A provider row costs about its history's length.
const _ENTRIES_PER_TASK = 1000;
function* _installPricing(read, fetched) {
  const _RAW_PRICING = read();
  yield;
  const _PRICING = _pricingRows.decodePricingDoc(_RAW_PRICING);
  if (fetched) checkCompactShape(_RAW_PRICING, _PRICING);
  const _fetchedMs = _instantMs(_PRICING.provider_rates_fetched);
  if (Number.isNaN(_fetchedMs)) {
    throw _pricingError(`provider_rates_fetched: ${JSON.stringify(_PRICING.provider_rates_fetched)} is not YYYY-MM-DDTHH:MM:SS with Z or ±HH:MM`);
  }
  yield;
  window.modelRates = {};
  window.datedRates = {};
  for (const [key, entries] of Object.entries(_PRICING.models)) {
    if (!key) {
      throw _pricingError(
        `models key ${JSON.stringify(key)} is not a non-empty string`);
    }
    const { list, windows } = _history(entries, key, false, _fetchedMs);
    window.modelRates[key] = list;
    if (windows.length) window.datedRates[key] = windows;
  }
  window.providerRates = {};
  window.providerContextLengths = {};
  window.providerDatedRates = {};
  window.providerStarts = {};
  window.providerSchedules = {};
  let work = _ENTRIES_PER_TASK;
  for (const [model, hosts] of Object.entries(_PRICING.providers)) {
    for (const [host, entries] of Object.entries(hosts)) {
      if (work >= _ENTRIES_PER_TASK) {
        work = 0;
        yield;
      }
      const flat = _pricingRows.flattenPricingHistory(entries, `${model} via ${host}`, _instantMs);
      work += flat.entries.length;
      const newest = flat.entries.at(-1);
      if ('context_length' in newest) {
        (window.providerContextLengths[model] = window.providerContextLengths[model] || {})[host] = newest.context_length;
      }
      const { list, windows, start, schedules } = _history(
        entries, `${model} via ${host}`, true, _fetchedMs, flat);
      if (Object.keys(schedules).length) {
        (window.providerSchedules[model] = window.providerSchedules[model] || {})[host] = schedules;
      }
      (window.providerRates[model] = window.providerRates[model] || {})[host] = list;
      if (windows.length) {
        (window.providerDatedRates[model] = window.providerDatedRates[model] || {})[host] = windows;
      }
      if (start !== null) {
        (window.providerStarts[model] = window.providerStarts[model] || {})[host] = start;
      }
    }
  }
  _instants.clear();
  yield;
  window.rateEpochs = [...new Set([
    ...[...Object.values(window.datedRates),
        ...Object.values(window.providerDatedRates).flatMap(Object.values)]
      .flat().map((w) => w.endExclusive),
    ...Object.values(window.providerStarts).flatMap(Object.values),
  ])].sort((a, b) => a - b);

  window.vendorBare = {};
  window.vendorHosts = {};
  _buildVendorTables(_PRICING, window.modelRates, window.vendorBare,
                     window.vendorHosts);
  window.trackedModels = _PRICING.openrouter.models;
  window.vendorPrefixes = [..._PRICING.openrouter.vendor.prefixes];
  window.vendorBareForms = Object.keys(window.vendorBare);
  window.keyListRates = _vendorTables.keyListRates;

  // The default estimate needs its row the moment the first unknown id
  // resolves, so a document naming no claude-opus-4-7 row in either table
  // refuses at load — the mirror of the backend loader's own refusal. A
  // tracked-but-rowless claude-opus-4-7 refuses the same way: the row the
  // bare path would read does not exist, and keyListRates would otherwise
  // throw a raw TypeError at resolve time.
  const _defaultTracked = window.vendorBare['claude-opus-4-7'];
  const _defaultRow = window.modelRates['claude-opus-4-7']
    ?? (_defaultTracked === undefined || window.vendorHosts[_defaultTracked] === undefined
        ? undefined
        : (window.providerRates[_defaultTracked] || {})[
             window.vendorHosts[_defaultTracked]]);
  if (_defaultRow === undefined) {
    throw _pricingError('no claude-opus-4-7 row prices the default estimate');
  }

  // Every rate a free model carries: zero. Returned for any id _isFreeModel
  // (src/rates.js) matches.
  // Deliberately NOT a window.modelRates row, so it is not enumerable as an
  // exact key.
  window.FREE_RATES = Object.fromEntries(Object.keys(_RATE_FIELDS).map((k) => [k, 0]));
  window.scheduleRatesAt = _scheduledRates;

  // A key's groups are its bands. Fold them to ascending per-model bands
  // for rates.js; mirrors backend/meter_tables.py.
  if (Object.prototype.hasOwnProperty.call(_PRICING, 'long_context_models'))
    throw _pricingError('long_context_models is removed; use long_context_meters');
  if (!Object.prototype.hasOwnProperty.call(_PRICING, 'long_context_meters'))
    throw _pricingError('long_context_meters is missing');
  const _lcGroups = _PRICING.long_context_meters;
  if (!Array.isArray(_lcGroups))
    throw _pricingError('long_context_meters: not a list of groups');
  // Meter membership includes every tracked key, including keys without a
  // vendor_host and prefixed keys; vendorBare is only the resolvable bare subset.
  const _trackedMeterModels = _PRICING.openrouter.models;

  const _lcFactors = ['input_mult', 'output_mult', 'create_5m_mult', 'create_1h_mult', 'read_mult'];
  window.longContextMeters = {};
  const _lcThresholds = new Set();
  for (const [i, group] of _lcGroups.entries()) {
    const at = `long_context_meters[${i}]`;
    if (group === null || typeof group !== 'object' || Array.isArray(group))
      throw _pricingError(`${at}: group is not an object`);
    const unknown = Object.keys(group).filter((field) =>
      !['threshold', 'models'].includes(field));
    if (unknown.length) throw _pricingError(`${at}: unknown field ${unknown[0]}`);
    if (!Number.isInteger(group.threshold) || group.threshold <= 0)
      throw _pricingError(`${at}: no positive integer threshold`);
    if (_lcThresholds.has(group.threshold))
      throw _pricingError(`long_context_meters: duplicate threshold ${group.threshold}`);
    _lcThresholds.add(group.threshold);
    if (!Array.isArray(group.models) || !group.models.length)
      throw _pricingError(`${at}: models is empty or not a list`);

    const inGroup = new Set();
    for (const entry of group.models) {
      let key;
      let factors;
      if (typeof entry === 'string') {
        key = entry;
        factors = {};
      } else if (entry !== null && typeof entry === 'object'
                 && !Array.isArray(entry) && Object.keys(entry).length === 1) {
        [key, factors] = Object.entries(entry)[0];
        if (!factors || typeof factors !== 'object' || Array.isArray(factors))
          throw _pricingError(`long_context_meters: ${key} multipliers are not an object`);
        const unknownFactors = Object.keys(factors).filter((field) => !_lcFactors.includes(field));
        if (unknownFactors.length)
          throw _pricingError(`long_context_meters: ${key} unknown field ${unknownFactors[0]}`);
      } else {
        throw _pricingError(`${at}: each model is a key or a one-key multiplier object`);
      }
      if (!key)
        throw _pricingError(`${at}: models entries need non-empty model keys`);
      if (inGroup.has(key))
        throw _pricingError(`long_context_meters: ${key} appears more than once in a group`);
      inGroup.add(key);
      if (!Object.prototype.hasOwnProperty.call(window.modelRates, key)
          && !Object.prototype.hasOwnProperty.call(_trackedMeterModels, key))
        throw _pricingError(`long_context_meters: ${key} names no models-table or tracked key`);

      const band = { threshold: group.threshold };
      for (const field of _lcFactors) {
        if (!Object.prototype.hasOwnProperty.call(factors, field)) continue;
        if (typeof factors[field] !== 'number' || !Number.isFinite(factors[field])
            || factors[field] <= 0)
          throw _pricingError(`long_context_meters: ${key} has invalid ${field}; expected a positive finite number`);
        band[field] = factors[field];
      }
      if (!Object.prototype.hasOwnProperty.call(window.longContextMeters, key))
        window.longContextMeters[key] = [];
      window.longContextMeters[key].push(band);
    }
  }
  for (const bands of Object.values(window.longContextMeters))
    bands.sort((a, b) => a.threshold - b.threshold);
  window.longContextModels = Object.keys(window.longContextMeters);
  window.serviceTiers = _vendorTables.buildServiceTiers(_PRICING);
}

if (typeof document === 'undefined') {
  const steps = _installPricing(() => _readPricing(), false);
  while (!steps.next().done);
} else {
  const script = document.currentScript;
  const url = new URL(script.dataset.pricing || 'pricing.json', script.src).href;
  let loading = null;
  window.loadPricing = () => (loading = loading || window.fetchPricing(
    url, _pricingError, (text) => _installPricing(() => _readPricing(text), true)));
}

/* eslint-disable no-undef */
if (typeof module !== 'undefined' && typeof module.exports !== 'undefined') {
  module.exports = { checkCompactShape, decodePricingDoc: _pricingRows.decodePricingDoc };
}
/* eslint-enable no-undef */
