// Both side-by-side panel variants share one endpoint response: the first
// caller of a refresh starts the fetch and the second joins it.
// Read `fetch` at call time, never at load.
(function () {
  const pending = new Map();

  function fetchCostByContext(url, nonce) {
    const key = nonce + '|' + url;
    let p = pending.get(key);
    if (!p) {
      p = window.dashboardFetch.getJson(url);
      pending.set(key, p);
      // Drop the entry once settled: a later refetch (a range or model
      // change) must re-request, not read a stale body.
      const drop = () => { if (pending.get(key) === p) pending.delete(key); };
      p.then(drop, drop);
    }
    return p;
  }

  // The share of the spend beyond the edge next to its middle.
  function half(bars, width) {
    const i = bars.findIndex(b => b.cum >= 0.5);
    if (i < 0) return null;
    return i ? { share: 1 - bars[i - 1].cum, side: 'above', edge: bars[i].edge } : { share: bars[0].cum, side: 'below', edge: width };
  }

  window.costByContext = { fetch: fetchCostByContext, half };
})();
