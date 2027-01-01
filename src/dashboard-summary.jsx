// The Overview's status block — everything the summary shows when it is
// not showing numbers.
//   kind 'loading' → the placeholder, while the request is in flight
//   kind 'empty'   → "no usage data in range", the wording every other
//                    panel already uses for a range with no rows
//   kind 'error'   → the status plus the detail naming it
//   kind 'data'    → not rendered UNLESS the request failed over data an
//                    earlier response left on screen: those numbers are
//                    stale, and saying so beats showing them as current
// Stat is app.jsx's and arrives as a prop, so neither module has to load
// before the other.
//
function OverviewStatus({ summary, activeRange, Stat }) {
  if (summary.kind !== 'data') {
    return (
      <div className="dash-summary" data-perf-region="summary_strip">
        <Stat label="status" value={summary.text} warn={summary.kind === 'error'} />
        <Stat label="range" value={window.viewRange.label(activeRange)} />
        {summary.detail && <Stat label="detail" value={summary.detail} />}
      </div>
    );
  }
  if (!summary.error) return null;
  return (
    <div className="dash-summary" data-perf-region="summary_strip">
      <Stat label="status" value="error" warn />
      <Stat label="detail" value={summary.detail} />
    </div>
  );
}

function EstimateNote({ estimates, total }) {
  if (!estimates || !estimates.length) return null;
  const cost = estimates.reduce((sum, e) => sum + e.cost, 0);
  return (
    <div className="muted" style={{ fontFamily: 'var(--mono)', fontSize: 11, overflowWrap: 'anywhere' }}>
      ~ marks a cost with a guessed price: {window.humanCurrency(cost)} ({(cost / total * 100).toFixed(1)}%)
      of the total is for models without a listed price ({[...new Set(estimates.map(e => e.model))].join(', ')})
    </div>
  );
}

// What the time of the same length before the range came to; null while unknown, for `all`, and where the history starts later.
function usePeriodBefore(live, project, range, nonce) {
  const [body, setBody] = React.useState(null);
  const shown = React.useRef(null);
  const wanted = live && range !== 'all';
  React.useEffect(() => {
    if (!wanted) return undefined;
    return window.dashboardFetch.loadPanel(shown, `/api/period-before?range=${range}${project ? `&project=${encodeURIComponent(project)}` : ''}`,
      b => setBody(b.before ? { ...b, project } : null));
  }, [wanted, project, range, nonce]);
  const before = React.useMemo(() => {
    if (!body) return null;
    const hours = Math.max(1, Math.round(body.before.seconds / 3600)), models = {};
    body.models.forEach(m => {
      const label = window.modelProviderLabel(window.shortModelName(m.model), m.provider);
      models[label] = (models[label] || 0) + m.cost_usd;
    });
    return { ...body.before, label: `${hours <= 48 ? `${hours}h` : `${Math.round(hours / 24)}d`} before`, models,
      projects: Object.fromEntries((body.projects || []).map(p => [p.project, p.cost_usd])) };
  }, [body]);
  // An answer for another selection says nothing about the figures on screen.
  return { wanted, before: wanted && body && body.range === range && body.project === project ? before : null };
}

const signed = (v, digits, unit) => `${v.toFixed(digits) > 0 ? '+' : ''}${(Number(v.toFixed(digits)) || 0).toLocaleString('en-US')}${unit}`;
const changeText = (now, was) => was > 0 ? signed((now / was - 1) * 100, 0, '%') : '';

// The tooltip line of a bar: what its `labels` cost before.
function costBefore(before, costs, labels, now) {
  if (!before) return [];
  const was = labels.reduce((sum, label) => sum + (costs[label] || 0), 0), change = changeText(now, was);
  return [[before.label, window.humanCurrency(was) + (change && ` (${change})`)]];
}

const perRequest = f => ({ ...f, cost_per: f.cost_usd / f.requests, input_per: f.input_tokens / f.requests, cached: f.cache_read_tokens / f.input_tokens * 100 });

function OverviewTiles({ Stat, span, counts, totals, requests, estimated, limits, comparison: { wanted, before } }) {
  const now = perRequest({ requests, cost_usd: totals.cost, input_tokens: totals.input + totals.cc + totals.cr, cache_read_tokens: totals.cr, total: totals.total });
  const was = before && perRequest({ ...before, total: before.input_tokens + before.output_tokens });
  const count = window.humanFmt, money = window.humanCurrency, tilde = estimated ? '~' : '';
  const percent = v => `${v.toFixed(1)}%`;
  // A line is kept free for a change still to come, so nothing moves when it does.
  const compared = (key, show, more) => {
    if (!wanted) return {};
    if (!was || !(was[key] > 0)) return { note: '\u00a0' };
    return { note: (key === 'cached' ? signed(now[key] - was[key], 1, ' pt') : changeText(now[key], was[key])) + (more || ''),
      title: `${before.label} (${window.fmtDateRange(before.from, before.until, { full: true })}): ${show(was[key])}` };
  };
  const { mainWUsage: main, mainEmpty: empty, subagentFiles: subs, subagentOnlySessions: only, totalPrompts: prompts, totalTurns: turns } = counts;
  const rest = [[empty, 'empty'], [only, 'subagent-only'], [empty == null && subs == null ? null : (main || 0) + (empty || 0) + (subs || 0), 'in all']];
  return (
    <div className="dash-summary" data-perf-region="summary_strip">
      <Stat label="window" value={<span style={{ whiteSpace: 'normal' }}>{span}</span>} />
      <Stat label={subs == null ? 'main sessions' : 'main sessions · subagents'} value={<span style={{ whiteSpace: 'normal' }}>{count(counts.main) + (subs == null ? '' : ` · ${count(subs)}`)}</span>}
        note={rest.filter(([n]) => n != null).map(([n, name]) => `${count(n)} ${name}`).join(' · ')} />
      {prompts != null && <Stat label="prompts" value={count(prompts)} />}
      {turns != null && <Stat label="turns" value={count(turns)} />}
      <Stat label="requests" value={count(requests)} {...compared('requests', count, before && ` vs ${before.label}`)} />
      <Stat label="total tokens" value={count(totals.total)} {...compared('total', count)} />
      {totals.cost > 0 && <Stat label="total cost" value={tilde + money(totals.cost)} highlight {...compared('cost_usd', money)} />}
      {totals.cost > 0 && requests > 0 && <Stat label="cost / request" value={tilde + money(now.cost_per)} {...compared('cost_per', money)} />}
      {requests > 0 && <Stat label="input / request" value={count(now.input_per)} {...compared('input_per', count)} />}
      {now.input_tokens > 0 && <Stat label="from cache" value={percent(now.cached)} {...compared('cached', percent)} />}
      {window.featureOn('line_churn') && <Stat label="lines added / deleted" value={
        <span style={{ whiteSpace: 'normal' }}>
          <span style={{ color: window.dashboardCol.linesAdded, display: 'inline-block' }}>+{count(totals.linesAdded)}</span>
          <span style={{ color: 'var(--muted-2)' }}> / </span>
          <span style={{ color: window.dashboardCol.linesDeleted, display: 'inline-block' }}>−{count(totals.linesDeleted)}</span>
        </span>
      } />}
      {limits != null && <Stat label="rate-limit hits" value={limits.toLocaleString()} warn={limits > 0} />}
    </div>
  );
}

Object.assign(window, { OverviewStatus, EstimateNote, OverviewTiles, usePeriodBefore, costBefore });
