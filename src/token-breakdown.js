// The Token Breakdown decomposition (SV-COST-SPLIT): a pure fold over
// dashboard events, priced per record exactly as pricing.compute_cost
// stores it, so the panel's bars always sum to the stored totals they
// decompose. Mirrors backend/api_common.py's fold, which prices the
// server's rows (`cost_split`). `priced` is false until the rate tables
// that any other event needs have arrived: every cost is 0 then.
window.computeTokenBreakdown = function computeTokenBreakdown(events, priced = true) {
  const t = { input: 0, output: 0, cc: 0, cr: 0, eph5: 0, eph1h: 0 };
  for (const e of events) {
    t.input += e.input_tokens; t.output += e.output_tokens;
    t.cc += e.cache_create; t.cr += e.cache_read;
    t.eph5 += e.ephemeral_5m; t.eph1h += e.ephemeral_1h;
  }
  const tokenTotal = t.input + t.output + t.cc + t.cr;
  const ccUnsplit = Math.max(0, t.cc - t.eph5 - t.eph1h);

  const c = { input: 0, output: 0, eph5: 0, eph1h: 0, ccUnsplit: 0, cr: 0 };
  let searchRequests = 0;
  let searchCost = 0;
  let tokenCost = 0;
  if (priced) {
    for (const e of events) {
      const unsplit = Math.max(0, (e.cache_create || 0) - (e.ephemeral_5m || 0) - (e.ephemeral_1h || 0));
      if (e.cost_split) {
        const [fresh, c5, c1h, read, out] = e.cost_split.map(usd => usd * 1_000_000);
        const open = unsplit / (unsplit + (e.ephemeral_1h || 0) || 1); // both at the 1h rate
        c.input += fresh; c.eph5 += c5; c.eph1h += c1h * (1 - open); c.ccUnsplit += c1h * open; c.cr += read; c.output += out;
        continue;
      }
      // An event without its raw id is priced by the name it still carries (a Claude short name resolves to its family tier — an estimate); one without either lands on the default row.
      const res = window.resolveModelRate(e.model_id || e.model, e.ts, e.provider);
      const r = res.rates;
      // Hourly rows price at stored factors; one record at its band.
      const [lcIn, lc5m, lc1h, lcRead, lcOut] = !e.long_context ? [1.0, 1.0, 1.0, 1.0, 1.0] : e.lc_factors
        || window.longContextFactorsFor(e.model_id || e.model,
          e.ctx ?? (e.input_tokens || 0) + (e.cache_create || 0) + (e.cache_read || 0));
      c.input     += (e.input_tokens   || 0) * r.fresh * lcIn;
      c.output    += (e.output_tokens  || 0) * r.out * lcOut;
      c.eph5      += (e.ephemeral_5m   || 0) * r.c5 * lc5m;
      c.eph1h     += (e.ephemeral_1h   || 0) * r.c1h * lc1h;
      c.ccUnsplit += unsplit                  * r.c1h * lc1h; // unsplit at 1h rate
      c.cr        += (e.cache_read     || 0) * r.read * lcRead;
      const searches = e.web_search_requests || 0;
      searchRequests += searches;
      searchCost += searches * (r.search || 0);
    }
    for (const k of Object.keys(c)) c[k] = c[k] / 1_000_000;
    tokenCost = c.input + c.output + c.eph5 + c.eph1h + c.ccUnsplit + c.cr;
  }
  const costTotal = tokenCost + searchCost;

  const rows = [
    { label: 'Input',             value: t.input,  cost: c.input,     color: window.dashboardCol.inputTokens },
    { label: 'Output',            value: t.output, cost: c.output,    color: window.dashboardCol.outputTokens },
    { label: 'Cache Create (5m)', value: t.eph5,   cost: c.eph5,      color: window.dashboardCol.cacheCreateTokens },
    { label: 'Cache Create (1h)', value: t.eph1h,  cost: c.eph1h,     color: '#d488ff' },
    ...(ccUnsplit > 0
      ? [{ label: 'Cache Create (unsplit)', value: ccUnsplit, cost: c.ccUnsplit, color: '#7733aa' }]
      : []),
    { label: 'Cache Read',        value: t.cr,     cost: c.cr,        color: window.dashboardCol.cacheReadTokens },
  ].filter(r => r.value > 0).sort((a, b) => b.cost - a.cost);

  const costRows = [...rows];
  if (searchRequests > 0) {
    costRows.push({
      label: 'Web Search', value: searchRequests, cost: searchCost,
      color: window.dashboardCol.costUSD,
    });
  }
  costRows.sort((a, b) => b.cost - a.cost);

  return { rows, costRows, tokenTotal: tokenTotal || 1,
           costTotal: costTotal || 1, searchRequests };
};
