// Cost and Tokens by Project: the range's totals, or the projects' columns over time from /api/project-course.
var TH_X = window.dashboardTheme;

// Neighbours stay apart for red-green blind readers too.
const PROJECT_COLORS = ['#0076bb', '#dcad3e', '#1f975a', '#b39ef0', '#987100', '#53cdb1', '#905ea9', '#3aa9dd', '#839204', '#b072df'];
const PROJECT_REST = '#868c9b';
const LED_NAMED = 5;
const COURSE_UNITS = { 3600: 'hour', 86400: 'day', 604800: 'week' };

// One colour per project in both panels: by rank in `cost`, then the colours `tokens` has left.
function projectColors(cost, tokens) {
  const named = rows => rows.slice(0, PROJECT_COLORS.length).map(r => r.project);
  const colors = Object.fromEntries(named(cost).map((project, i) => [project, PROJECT_COLORS[i]]));
  const taken = named(tokens).map(project => colors[project]);
  const left = PROJECT_COLORS.filter(color => !taken.includes(color));
  return Object.fromEntries([...Object.entries(colors),
    ...named(tokens).filter(project => !colors[project]).map((project, i) => [project, left[i]])]);
}

function ledText({ led, bucket_s: width }) {
  const times = n => `${n.toLocaleString('en-US')} ${COURSE_UNITS[width]}${n === 1 ? '' : 's'}`;
  const rest = led.slice(LED_NAMED);
  return [...led.slice(0, LED_NAMED).map(row => `${row.project} ${times(row.n)}`),
    ...(rest.length ? [`${rest.length} more ${times(rest.reduce((sum, row) => sum + row.n, 0))}`] : [])].join(' · ');
}

function CourseChart({ title, body, colors, measure, show }) {
  const ref = React.useRef(null);
  const [w, setW] = React.useState(1200);
  const [tip, setTip] = React.useState(null);
  React.useEffect(() => {
    const ro = new ResizeObserver(es => setW(es[0].contentRect.width));
    ro.observe(ref.current);
    return () => ro.disconnect();
  }, []);
  React.useEffect(() => { setTip(null); }, [body]);

  const unit = COURSE_UNITS[body.bucket_s], bucketMs = body.bucket_s * 1000;
  const per = body.rolling ? 'the 7 days up to each day' : `per ${unit}`;
  const series = [...body.projects.map(name => ({ name, color: colors[name] || PROJECT_REST })),
    ...(body.others ? [{ name: `Other (${body.others} project${body.others === 1 ? '' : 's'})`, color: PROJECT_REST }] : [])];
  const columns = body.columns.map(c => {
    let total = 0;
    const parts = series.map((s, i) => ({ ...s, value: i < c.parts.length ? c.parts[i] : c.other, base: 0 })).filter(p => p.value > 0);
    parts.forEach(p => { p.base = total; total += p.value; });
    return { t: Date.parse(c.ts), parts, total };
  });

  const h = 292, padL = 64, padR = 24, padT = 44, padB = 26;
  const plotW = Math.max(10, w - padL - padR), plotH = h - padT - padB;
  const [tMin, tMax] = window.bucketSpan(body.columns, body, bucketMs);
  const yMax = Math.max(...columns.map(c => c.total));
  const xs = t => padL + (t - tMin) / (tMax - tMin) * plotW, ys = v => padT + plotH - v / yMax * plotH;
  const bucketW = bucketMs / (tMax - tMin) * plotW, barW = Math.max(2, bucketW * 0.9), hitW = Math.max(2, bucketW);
  const a11y = window.useChartA11y(title, `stacked bars, ${per}, ${columns.length} ${unit}s`, `Led on: ${ledText(body)}`);

  function onMove(e) {
    const { x, y } = window.pointerIn(e, e.currentTarget), away = c => Math.abs(xs(c.t) - x);
    const c = columns.reduce((a, b) => away(b) < away(a) ? b : a);
    if (away(c) > Math.max(hitW / 2, 8) || x < padL || x > w - padR || y < padT || y > padT + plotH) { setTip(null); return; }
    const start = window.bucketStart(c.t, bucketMs);
    setTip({
      x, y, t: c.t, accent: '#ddd',
      title: body.rolling ? `7 days up to ${window.fmtDate(c.t, { day: true })}`
        : window.fmtDateRange(start, window.bucketEnd(start, bucketMs), { full: true }),
      lines: [...c.parts.map(p => [p.name, show(p.value)]), ['total', show(c.total)]],
    });
  }

  return (
    <div>
      <div ref={ref} style={{ position: 'relative' }} onMouseMove={onMove} onMouseLeave={() => setTip(null)}>
        <svg role="img" aria-label={a11y.label} aria-describedby={a11y.descId} data-panel={title} width={w} height={h} style={{ display: 'block' }}>
          <text data-role="title" x={w / 2} y={20} fontSize="13" fontWeight="bold" fill={TH_X.text} textAnchor="middle" fontFamily="monospace">{title}</text>
          <rect data-role="plot" data-times={`${tMin} ${tMax} ${bucketMs}`} x={padL} y={padT} width={plotW} height={plotH} fill="none" />
          {window.niceTicks(yMax).map(v => <line key={v} x1={padL} x2={w - padR} y1={ys(v)} y2={ys(v)} stroke={TH_X.grid} />)}
          {/* Painted from the top down: the 2px floor of a small part covers the one above it. */}
          {columns.map(c => [...c.parts].reverse().map(p => {
            const partH = Math.max(2, p.value / yMax * plotH);
            return <rect key={c.t + p.name} data-project={p.name} x={xs(c.t) - barW / 2} y={ys(p.base) - partH} width={barW} height={partH} fill={p.color} fillOpacity="0.85" />;
          }))}
          <g data-role="axis">{window.niceTicks(yMax).map(v => (
            <text key={v} x={padL - 6} y={ys(v) + 3} fontSize="9" fill={TH_X.textDim} textAnchor="end" fontFamily="monospace">{window.humanFmt(v, measure === 'cost')}</text>
          ))}</g>
          <text data-role="axis" x={14} y={padT + plotH / 2} fontSize="9" fill={TH_X.textDim} textAnchor="middle" fontFamily="monospace"
            transform={`rotate(-90 14 ${padT + plotH / 2})`}>{measure}, {per}</text>
          <g data-role="axis">{window.timeTicks(tMin, tMax, plotW).map(t => (
            <text key={t.ts} x={xs(t.ts)} y={h - padB + 14} fontSize="9" fill={TH_X.textDim} textAnchor="middle" fontFamily="monospace">{t.label}</text>
          ))}</g>
          {columns.map(c => (
            <rect key={'hit' + c.t} data-hover-target="" x={xs(c.t) - hitW / 2} y={padT} width={hitW} height={plotH} fill="#fff" fillOpacity={tip && tip.t === c.t ? 0.12 : 0} />
          ))}
        </svg>
        {a11y.descText && <span className="sr-only" id={a11y.descId}>{a11y.descText}</span>}
        <window.ChartKeys title={a11y.title} />
        {tip && <window.DashTooltip tip={tip} />}
      </div>
      <div data-role="legend" style={{ padding: '8px 14px', borderTop: `1px solid ${TH_X.border}`, display: 'flex', flexWrap: 'wrap', gap: '6px 14px', fontFamily: 'monospace', fontSize: 11, color: TH_X.text }}>
        {series.map(s => (
          <span key={s.name} style={{ display: 'inline-flex', alignItems: 'center', gap: 5, overflowWrap: 'anywhere' }}>
            <span style={{ flex: 'none', width: 10, height: 10, background: s.color, forcedColorAdjust: 'none' }} />{s.name}
          </span>
        ))}
      </div>
      <div style={{ padding: '0 14px 10px', fontFamily: 'monospace', fontSize: 11, color: TH_X.textDim, overflowWrap: 'anywhere' }}>led on: {ledText(body)}</div>
    </div>
  );
}

function ProjectPanel({ title, measure, rows, colors, show, tipMore, range, bucketS, nonce }) {
  const [mode, setMode] = React.useState('total');
  const [body, setBody] = React.useState(null);
  const shown = React.useRef(null);
  // As the endpoint chooses its columns.
  const unit = bucketS === 604800 ? 'week' : bucketS < 1800 ? 'hour' : 'day';
  const modes = [['total', 'total'], ['course', `per ${unit}`], ...(unit === 'day' ? [['rolling', 'rolling 7 days']] : [])];
  const active = modes.some(([id]) => id === mode) ? mode : 'course';
  React.useEffect(() => {
    if (active === 'total') return undefined;
    return window.dashboardFetch.loadPanel(shown, `/api/project-course?range=${range || 'all'}&measure=${measure}${active === 'rolling' ? '&rolling=true' : ''}`,
      b => setBody(b.columns ? { ...b, at: Date.now() } : { columns: [], failed: true }));
  }, [active, measure, range, nonce]);

  return (
    <div style={{ background: TH_X.bgAxes, border: `1px solid ${TH_X.border}`, borderRadius: 4, position: 'relative' }}>
      <div role="group" aria-label={`${title}: total or course`} style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'flex-end', gap: 6, padding: '8px 14px 0' }}>
        {modes.map(([id, label]) => (
          <button key={id} type="button" aria-pressed={active === id} onClick={() => setMode(id)} style={{
            background: 'transparent', color: active === id ? TH_X.text : TH_X.textDim, border: `1px solid ${active === id ? TH_X.text : TH_X.border}`,
            borderRadius: 3, padding: '2px 8px', fontFamily: 'monospace', fontSize: 11, cursor: 'pointer',
          }}>{label}</button>
        ))}
      </div>
      {active === 'total' ? <window.VBar embedded title={title} rows={rows.map(r => ({ ...r, color: PROJECT_REST }))} fixedColors={colors} fmt={r => (r.estimated ? '~' : '') + show(r.value)} tipMore={tipMore} />
        : body && body.columns.length ? <CourseChart title={title} body={body} colors={colors} measure={measure} show={show} />
          : <div role="status" style={{ padding: 16, color: TH_X.textDim, fontFamily: 'monospace', fontSize: 12 }}>
            {!body ? 'loading…' : body.failed ? 'no data loaded' : `no ${measure} in range`}</div>}
    </div>
  );
}

Object.assign(window, { ProjectPanel, projectColors });
