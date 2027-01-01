var { useState, useMemo, useEffect } = React;

const SESSION_ROWS = 80;

function SessionsList({ synth: demo, onOpen, backendOn, project, range, nonce }) {
  const [sort, setSort] = useState('recent');
  const [data, setData] = useState(null);
  const [err, setErr] = useState(null);

  // Not on `nonce`: a live refresh keeps the rows until the new ones arrive.
  useEffect(() => { setData(null); }, [project, range, sort]);
  // The answer holds the first sessions of a range in one order, so each order asks anew.
  useEffect(() => {
    if (!backendOn) return;
    setErr(null);
    const q = new URLSearchParams({ range, sort });
    if (project) q.set('project', project);
    return window.dashboardFetch.ifCurrent(window.dashboardFetch.getJson(`/api/dashboard?${q}`), setData, e => setErr(e.message));
  }, [backendOn, project, range, sort, nonce]);
  const synth = useMemo(() => (backendOn ? data && window.backendDashToShape(data) : demo) || { events: [] }, [backendOn, data, demo]);

  const rows = useMemo(() => {
    let arr;
    // Backend mode: use real per-session rows (with REAL session_ids).
    // The `sessionsOverride` array carries cost/tokens already summed
    // across main + sub-agent files via the deduped CTE, so cost-sort
    // matches the user's mental model.
    if (synth.sessionsOverride && synth.sessionsOverride.length) {
      arr = synth.sessionsOverride.map(s => {
        const ev = (s.events && s.events[0]) || {};
        const total = (ev.input_tokens || 0) + (ev.output_tokens || 0)
                    + (ev.cache_create || 0) + (ev.cache_read || 0);
        return {
          id: s.session_id,
          start: s.start, end: s.end,
          durMin: (s.end - s.start) / 60000,
          reqs: s.requests != null ? s.requests : (ev.requests || 0),
          cost: ev.cost_usd || 0, estimated: s.estimated,
          total,
          primary: window.shortModelName ? window.shortModelName(ev.model) : (ev.model || 'unknown'),
        };
      });
    } else {
      const { sessions } = window.computeSessions(synth.events);
      arr = sessions.map((s, i) => {
        const sums = { input: 0, output: 0, cc: 0, cr: 0, cost: 0 };
        const models = {};
        for (const e of s.events) {
          sums.input += e.input_tokens; sums.output += e.output_tokens;
          sums.cc += e.cache_create; sums.cr += e.cache_read;
          sums.cost += e.cost_usd;
          models[e.model] = (models[e.model] || 0) + 1;
        }
        let primary = 'opus-4-6', max = 0;
        for (const [m, c] of Object.entries(models)) if (c > max) { max = c; primary = m; }
        return {
          id: 'S' + String(i + 1).padStart(4, '0'),
          start: s.start, end: s.end,
          durMin: (s.end - s.start) / 60000,
          reqs: s.events.length,
          cost: sums.cost,
          total: sums.input + sums.output + sums.cc + sums.cr,
          primary,
        };
      });
    }
    if (sort === 'recent') arr.sort((a, b) => b.start - a.start);
    else if (sort === 'cost') arr.sort((a, b) => b.cost - a.cost);
    else if (sort === 'tokens') arr.sort((a, b) => b.total - a.total);
    return arr;
  }, [synth, sort]);
  const ready = !err && (!backendOn || data !== null);
  const drawn = Math.min(rows.length, SESSION_ROWS);
  const total = Math.max(rows.length, synth.totalSessions || 0);
  const count = (drawn < total ? `${drawn} of ${total.toLocaleString()}` : drawn) + ' sessions';

  return (
    <div className="sessions-page">
      <div className="page-head">
        <h1>Sessions</h1>
        <div className="sort-row">
          <span className="muted">sort:</span>
          {['recent', 'cost', 'tokens'].map(k =>
            <button key={k} aria-pressed={sort === k} className={'chip ' + (sort === k ? 'on' : '')} onClick={() => setSort(k)}>{k}</button>
          )}
          <span className="muted right">{ready && `showing ${count}`}</span>
        </div>
      </div>
      {err ? <div className="err">sessions fetch failed: {err}</div> : !ready && <div className="loading">loading…</div>}
      {ready && <>
      <window.EstimateNote estimates={synth.estimates} total={synth.events.reduce((sum, e) => sum + e.cost_usd, 0)} />
      <div className="sessions-table">
        <div className="srow shead">
          <div>id</div><div>started</div><div>duration</div><div>model</div>
          <div className="num">requests</div><div className="num">tokens</div><div className="num">cost</div>{window.featureOn('inspector') && <div></div>}
        </div>
        {rows.slice(0, SESSION_ROWS).map(r => (
          <div key={r.id} className="srow">
            <div className="mono" title={r.id} style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
              {r.id.length > 10 ? r.id.slice(0, 8) + '…' : r.id}
            </div>
            <div>{window.fmtDate(r.start, { full: true })}</div>
            <div className="mono">{r.durMin < 60 ? r.durMin.toFixed(0)+'m' : (r.durMin/60).toFixed(1)+'h'}</div>
            <div>
              <span className="model-dot" style={{ background: window.modelColors[r.primary] || '#888' }}></span>
              <span className="mono">{r.primary}</span>
            </div>
            <div className="num mono">{r.reqs}</div>
            <div className="num mono">{window.humanFmt(r.total)}</div>
            <div className="num mono">{r.estimated ? '~' : ''}{window.humanCurrency(r.cost)}</div>
            {window.featureOn('inspector') && <div className="num"><button className="open-btn" onClick={() => onOpen(r.id)}>open ›</button></div>}
          </div>
        ))}
      </div>
      {window.featureOn('inspector') && <div className="page-foot muted">List of {drawn} sessions reconstructed from <code>usage_events</code> via 30-minute gap rule. Click <em>open</em> to drop a real .jsonl into the inspector.</div>}
      </>}
    </div>
  );
}

window.SessionsList = SessionsList;
