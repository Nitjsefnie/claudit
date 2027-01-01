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
        <Stat label="range" value={activeRange} />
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

// Names what the "~" before a cost means, and how much of the total it covers.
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

window.OverviewStatus = OverviewStatus;
window.EstimateNote = EstimateNote;
