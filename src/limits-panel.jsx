// The share of each account's subscription limits that is used, against an even pace, and its course: /api/limits.
var TH_X = window.dashboardTheme;

const LIMIT_STALE_MS = 3600_000, LIMIT_REFETCH_MS = 60_000;
const LIMIT_REST = '#868c9b';
const LIMIT_DAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
const LIMIT_CELL = { padding: '3px 8px', textAlign: 'right', fontFamily: 'var(--mono)', fontSize: 11 };
const LIMIT_HEAD = { ...LIMIT_CELL, color: 'var(--muted)', fontWeight: 600 };

const limitPercent = v => (v == null ? '—' : `${Math.round(v)}%`);
// The weekday names a day of the next six.
const limitTime = ts => (ts - Date.now() < 6 * 864e5 ? `${LIMIT_DAYS[new Date(window.wall(ts)).getUTCDay()]} ${window.fmtDate(ts, { clock: true })}` : window.fmtDate(ts, { full: true }));

// Both shares of the window hold at the time of the reading. `out` is when the limit is used up at this pace, where that comes before the reset.
function limitRow({ account, window_s, used_percent: used, resets_at, read_at, course }, now) {
  const length = window_s * 1000, read = Date.parse(read_at), resets = resets_at ? Date.parse(resets_at) : null;
  const row = { account, used, read, resets, course, stale: now - read > LIMIT_STALE_MS, past: resets != null && resets <= now, even: null, pace: null, out: null };
  const gone = resets == null ? 0 : Math.min(length, read - (resets - length));
  if (row.past || gone <= 0) return row;
  const pace = used / (gone / length);
  return { ...row, even: gone / length * 100, pace: Math.min(100, pace),
    out: pace > 100 && used < 100 ? resets - length + gone * 100 / used : null };
}

// [{ name, rows }], the longest window first. `all` is the mean of several accounts: a column one of them lacks has none.
function limitGroups(limits, now) {
  return [...new Set(limits.map(l => l.window_s))].sort((a, b) => b - a).map(width => {
    const rows = limits.filter(l => l.window_s === width).map(l => limitRow(l, now));
    const mean = key => (rows.some(r => r[key] == null) ? null : rows.reduce((sum, r) => sum + r[key], 0) / rows.length);
    return { name: width === 604800 ? 'Weekly limits' : `${window.binMsLabel(width * 1000)} limits`, rows,
      all: rows.length > 1 && !rows.some(r => r.past) ? { account: 'all', used: mean('used'), even: mean('even'), pace: mean('pace'), stale: rows.some(r => r.stale) } : null };
  });
}

function LimitRow({ row, color }) {
  const old = row.stale || row.past, late = row.out != null ? `, used up ${limitTime(row.out)}` : '';
  return (
    <tr style={old ? { opacity: 0.55 } : undefined}>
      <th scope="row" style={{ ...LIMIT_HEAD, width: '45%', textAlign: 'left', color: 'var(--fg)' }}>
        <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '3px 12px' }}>
          <span style={{ flex: '1 1 110px', overflowWrap: 'anywhere' }}>
            {color && <span style={{ display: 'inline-block', width: 8, height: 8, marginRight: 6, background: color, forcedColorAdjust: 'none' }} />}
            {row.account}{old && row.read && <span style={{ color: 'var(--muted)', fontWeight: 400 }}> · read {window.fmtAgo(Date.now() - row.read)}</span>}
          </span>
          <div aria-hidden="true" style={{ flex: '4 1 120px', position: 'relative', height: 10, border: '1px solid var(--muted)', borderRadius: 2, forcedColorAdjust: 'none' }}>
            <div style={{ width: `${Math.min(100, row.used)}%`, height: '100%', background: color || LIMIT_REST }} />
            {row.even != null && <div style={{ position: 'absolute', left: `${row.even}%`, top: -3, bottom: -3, width: 2, background: 'var(--fg)' }} />}
          </div>
        </div>
      </th>
      <td style={{ ...LIMIT_CELL, color: 'var(--fg)', fontWeight: 600 }}>{limitPercent(row.used)}</td>
      <td style={LIMIT_CELL}>{limitPercent(row.even)}</td>
      <td style={LIMIT_CELL}>{row.past ? 'reset since' : row.resets ? limitTime(row.resets) : ''}</td>
      <td style={LIMIT_CELL}>{row.used >= 100 && !row.past ? 'used up' : limitPercent(row.pace) + late}</td>
    </tr>
  );
}

function LimitCourse({ title, rows, colors }) {
  const ref = React.useRef(null);
  const [w, setW] = React.useState(1200);
  const [tip, setTip] = React.useState(null);
  React.useEffect(() => {
    const ro = new ResizeObserver(es => setW(es[0].contentRect.width));
    ro.observe(ref.current);
    return () => ro.disconnect();
  }, []);
  React.useEffect(() => { setTip(null); }, [rows.map(r => r.course.length).join()]);

  const points = rows.flatMap(r => r.course.map(([at, used]) => ({ account: r.account, t: Date.parse(at), used })));
  const h = 170, padL = 44, padR = 24, padT = 12, padB = 26;
  const plotW = Math.max(10, w - padL - padR), plotH = h - padT - padB;
  const tMin = Math.min(...points.map(p => p.t)), tMax = Math.max(...points.map(p => p.t)), top = Math.max(100, ...points.map(p => p.used));
  const xs = t => padL + (t - tMin) / Math.max(1, tMax - tMin) * plotW, ys = v => padT + plotH - v / top * plotH;
  const a11y = window.useChartA11y(`${title} over time`, `share used, ${rows.length} account${rows.length === 1 ? '' : 's'}`);

  function onMove(e) {
    const { x, y } = window.pointerIn(e, e.currentTarget), away = p => Math.hypot(xs(p.t) - x, ys(p.used) - y);
    const least = Math.min(...points.map(away));
    if (least > 24) { setTip(null); return; }
    const near = points.findLast(p => away(p) <= least + 1);  // of points on one spot, the one drawn on top
    setTip({ x, y, at: near, accent: colors[near.account] || LIMIT_REST, title: near.account,
      lines: [['used', limitPercent(near.used)], ['when', window.fmtDate(near.t, { full: true })]] });
  }

  return (
    <div ref={ref} style={{ position: 'relative' }} onMouseMove={onMove} onMouseLeave={() => setTip(null)}>
      <svg role="img" aria-label={a11y.label} aria-describedby={a11y.descId} data-panel="Limits" width={w} height={h} style={{ display: 'block' }}>
        <rect data-role="plot" x={padL} y={padT} width={plotW} height={plotH} fill="none" />
        {[0, 50, 100].map(v => <line key={v} x1={padL} x2={w - padR} y1={ys(v)} y2={ys(v)} stroke={TH_X.grid} />)}
        <g data-role="axis">{[0, 50, 100].map(v => (
          <text key={v} x={padL - 6} y={ys(v) + 3} fontSize="9" fill={TH_X.textDim} textAnchor="end" fontFamily="monospace">{v}%</text>
        ))}</g>
        <g data-role="axis">{window.timeTicks(tMin, tMax, plotW).map(t => (
          <text key={t.ts} x={xs(t.ts)} y={h - padB + 14} fontSize="9" fill={TH_X.textDim} textAnchor="middle" fontFamily="monospace">{t.label}</text>
        ))}</g>
        {rows.map(r => (
          <polyline key={r.account} fill="none" stroke={colors[r.account] || LIMIT_REST} strokeWidth="1.8"
            points={r.course.map(([at, used]) => `${xs(Date.parse(at))},${ys(used)}`).join(' ')} />
        ))}
        {points.map(p => (
          <circle key={p.account + p.t} data-hover-target="" cx={xs(p.t)} cy={ys(p.used)} r="3" fill={colors[p.account] || LIMIT_REST}
            fillOpacity={tip && tip.at.account === p.account && tip.at.t === p.t ? 1 : 0} />
        ))}
      </svg>
      {a11y.descText && <span className="sr-only" id={a11y.descId}>{a11y.descText}</span>}
      <window.ChartKeys title={a11y.title} />
      {tip && <window.DashTooltip tip={tip} />}
    </div>
  );
}

function LimitsPanel({ range, nonce, onKnown }) {
  const [limits, setLimits] = React.useState(null);
  const [tick, setTick] = React.useState(0);
  const shown = React.useRef(null);
  React.useEffect(() => {
    const timer = setInterval(() => { if (!document.hidden) setTick(n => n + 1); }, LIMIT_REFETCH_MS);
    return () => clearInterval(timer);
  }, []);
  React.useEffect(() => {
    return window.dashboardFetch.loadPanel(shown, `/api/limits?range=${range || 'all'}`, b => { setLimits(b.limits || null); onKnown(); });
  }, [range, nonce, tick]);

  if (!limits) return null;
  const now = Date.now(), groups = limitGroups(limits, now);
  const names = [...new Set(limits.map(l => l.account))], colors = window.projectColors(names.map(project => ({ project })), []);
  return (
    <section aria-label="Limits" style={{ background: TH_X.bgAxes, border: `1px solid ${TH_X.border}`, borderRadius: 4, marginBottom: 12, padding: '0 6px 10px' }}>
      {!groups.length && <div role="status" style={{ padding: '12px 8px 2px', color: TH_X.textDim, fontFamily: 'monospace', fontSize: 12 }}>no reading of the limits yet</div>}
      {groups.map(({ name, rows, all }) => (
        <div key={name}>
          <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', gap: 8, padding: '12px 8px 6px', fontFamily: 'monospace' }}>
            <span style={{ color: TH_X.text, fontWeight: 700, fontSize: 14 }}>{name}</span>
            <span style={{ color: TH_X.textDim, fontSize: 11 }}>read {window.fmtAgo(now - Math.max(...rows.map(r => r.read)))}</span>
          </div>
          <div role="region" aria-label={`${name}, table`} tabIndex={0} style={{ overflowX: 'auto' }}>
            <table style={{ width: '100%', borderCollapse: 'collapse' }}>
              <thead><tr>
                <th scope="col" style={{ ...LIMIT_HEAD, textAlign: 'left' }}>account</th>
                {['used', 'even pace', 'resets', 'at this pace'].map(head => <th key={head} scope="col" style={LIMIT_HEAD}>{head}</th>)}
              </tr></thead>
              <tbody>
                {rows.map(row => <LimitRow key={row.account} row={row} color={colors[row.account] || LIMIT_REST} />)}
                {all && <LimitRow row={all} />}
              </tbody>
            </table>
          </div>
          {rows.some(r => r.course.length > 1) && <LimitCourse title={name} rows={rows} colors={colors} />}
        </div>
      ))}
    </section>
  );
}

Object.assign(window, { LimitsPanel, limitGroups });
