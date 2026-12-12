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

  window.costByContext = { fetch: fetchCostByContext };
})();
