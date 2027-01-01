// API errors over time by kind, and the unrecognised ones as a list: /api/api-errors.
var TH_X = window.dashboardTheme;

// In stacking order, from the baseline up. A lost response alone is saturated.
const ERROR_KINDS = [
  { id: 'connection_lost', label: 'lost response', color: 'var(--err)' },
  { id: 'connection_error', label: 'connection error', color: '#987100' },
  { id: 'rate_limit', label: 'account rate limit', color: '#0076bb' },
  { id: 'rate_limit_transient', label: 'transient rate limit', color: '#dcad3e' },
  { id: 'prompt_too_long', label: 'prompt too long', color: '#1f975a' },
  { id: 'safeguard', label: 'safeguard refusal', color: '#b39ef0' },
  { id: 'account_mismatch', label: 'account mismatch', color: '#53cdb1' },
  { id: 'overloaded', label: 'overloaded', color: '#1d999e' },
  { id: 'server_error', label: 'server error', color: '#839204' },
  { id: 'auth', label: 'auth failure', color: '#3aa9dd' },
  { id: 'org_access_disabled', label: 'org access disabled', color: '#905ea9' },
  { id: 'malformed_response', label: 'malformed response', color: '#5a7a00' },
  { id: 'max_output_tokens', label: 'output token limit', color: '#b072df' },
  { id: 'unknown', label: 'unknown', color: '#868c9b' },
];
const UNKNOWN_VISIBLE = 8;

const errorNoun = (n, noun) => `${n.toLocaleString('en-US')} ${noun}${n === 1 ? '' : 's'}`;

// The kinds present, a kind the server names and this table does not among them.
function errorKinds(buckets) {
  const totals = new Map();
  for (const b of buckets) totals.set(b.kind, (totals.get(b.kind) || 0) + b.n);
  const unlisted = [...totals.keys()].filter(id => !ERROR_KINDS.some(k => k.id === id));
  return [...ERROR_KINDS, ...unlisted.map(id => ({ id, label: id.replace(/_/g, ' '), color: 'var(--fg-2)' }))]
    .filter(k => totals.has(k.id)).map(k => ({ ...k, n: totals.get(k.id) }));
}

// One column per bucket that holds a ticked kind, its parts from the baseline up.
function errorColumns(buckets, kinds) {
  const byTime = new Map();
  for (const b of buckets) {
    const t = Date.parse(b.ts);
    if (!byTime.has(t)) byTime.set(t, new Map());
    byTime.get(t).set(b.kind, b.n);
  }
  return [...byTime].sort((a, b) => a[0] - b[0]).map(([t, counts]) => {
    let total = 0;
    const parts = kinds.filter(k => counts.has(k.id)).map(k => {
      const n = counts.get(k.id);
      total += n;
      return { ...k, n, base: total - n };
    });
    return { t, parts, total };
  }).filter(c => c.parts.length);
}

// A bounded range is drawn whole, so a lone burst sits at its time; `all` starts at its first error.
function bucketSpan(rows, body, bucketMs) {
  const times = rows.map(b => Date.parse(b.ts));
  const first = Math.min(...times) - bucketMs / 2, last = Math.max(...times) + bucketMs / 2;
  const [, count, unit] = /^(\d+)([dh])$/.exec(body.range) || [];
  const [from, to] = window.viewRange.ends(body.range) || [];
  if (from) return [from, Math.min(to || Infinity, Math.max(last, body.at))];
  if (!count) return [first, last];
  return [Math.min(first, body.at - count * (unit === 'd' ? 24 : 1) * 3600_000), Math.max(last, body.at)];
}

function countTicks(max) {
  const raw = max / 4, power = 10 ** Math.floor(Math.log10(raw));
  const step = Math.max(1, [1, 2, 5, 10].find(m => m * power >= raw) * power);
  return Array.from({ length: Math.floor(max / step) + 1 }, (_, i) => i * step);
}

function UnknownErrors({ groups, omitted, narrow, onOpen }) {
  const [expanded, setExpanded] = React.useState(false);
  const visible = expanded ? groups : groups.slice(0, UNKNOWN_VISIBLE);
  const left = groups.length - visible.length + omitted;
  const widths = narrow ? [36, 36, 36, 'auto', 68] : [110, 110, 60, 'auto', 170];
  const cell = { padding: '6px 4px 6px 0', textAlign: 'left', verticalAlign: 'top', fontWeight: 400, overflowWrap: 'anywhere', borderTop: `1px solid ${TH_X.border}` };
  const time = ts => <td style={cell} title={ts}>{window.fmtDate(ts, { full: true })}</td>;
  const id = g => g.session_id.length > 10 ? g.session_id.slice(0, 8) + '…' : g.session_id;
  const fields = g => [['error', g.error], ['apiError', g.api_error], ['status', g.api_error_status], ['type', g.api_error_type]]
    .filter(([, value]) => value != null).map(([name, value]) => ` · ${name} ${value}`).join('');
  return (
    <div style={{ padding: '10px 14px', borderTop: `1px solid ${TH_X.border}`, fontFamily: 'monospace', fontSize: narrow ? 10 : 11, color: TH_X.text }}>
      <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', justifyContent: 'space-between', gap: '6px 14px', marginBottom: 6 }}>
        <span>unknown errors, newest first</span>
        {groups.length > UNKNOWN_VISIBLE && (
          <button onClick={() => setExpanded(x => !x)} style={{
            background: 'var(--panel-2)', color: 'var(--fg)',
            border: '1px solid var(--border)', borderRadius: 4,
            padding: '3px 6px', fontFamily: 'var(--mono)', fontSize: 11, cursor: 'pointer',
          }}>
            {expanded ? 'show fewer' : `show ${omitted ? 'newest' : 'all'} ${groups.length}`}
          </button>
        )}
      </div>
      <table aria-label="Unknown API errors" style={{ width: '100%', tableLayout: 'fixed', borderCollapse: 'collapse' }}>
        <thead>
          <tr style={{ color: TH_X.textDim }}>
            {['last', 'first', 'count', 'error', 'session'].map((name, i) => (
              <th key={name} scope="col" style={{ ...cell, width: widths[i], borderTop: 0 }}>{name}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {visible.map((g, i) => (
            <tr key={i}>
              {time(g.last_ts)}
              {time(g.first_ts)}
              <td style={cell}>{g.n.toLocaleString('en-US')}</td>
              <td style={cell}>
                <div style={{ color: TH_X.textDim }}>{g.record}{fields(g)}</div>
                {g.text != null && <div>{g.text}</div>}
              </td>
              <td style={cell}>
                <div title={g.project}>{g.project_name}</div>
                {window.featureOn('inspector')
                  ? <button className="open-btn" title={`open ${g.session_id}`} onClick={() => onOpen(g.session_id)}
                      style={{ padding: narrow ? '2px 3px' : '2px 6px', fontSize: 'inherit', letterSpacing: 0, marginTop: 3, maxWidth: '100%', overflowWrap: 'anywhere' }}>{id(g)}</button>
                  : <span title={g.session_id}>{id(g)}</span>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {left > 0 && <div style={{ color: TH_X.textDim, marginTop: 6 }}>{left} more {left === 1 ? 'kind' : 'kinds'} of error not shown</div>}
    </div>
  );
}

function ApiErrorsPanel({ project, range, nonce, onOpen }) {
  const ref = React.useRef(null);
  const [w, setW] = React.useState(1200);
  const [body, setBody] = React.useState(null);
  const [tip, setTip] = React.useState(null);
  const [off, setOff] = React.useState({});
  const shown = React.useRef(null);

  React.useEffect(() => {
    if (!ref.current) return;
    const ro = new ResizeObserver(es => setW(es[0].contentRect.width));
    ro.observe(ref.current);
    return () => ro.disconnect();
  }, []);

  React.useEffect(() => {
    const q = project ? `&project=${encodeURIComponent(project)}` : '';
    return window.dashboardFetch.loadPanel(shown, `/api/api-errors?range=${range || 'all'}${q}`, b => {
      setTip(null);
      setBody(b.buckets ? { ...b, at: Date.now() } : null);
    });
  }, [project, range, nonce]);
  React.useEffect(() => { setTip(null); }, [off]);

  const buckets = (body && body.buckets) || [];
  const kinds = errorKinds(buckets);
  const columns = errorColumns(buckets, kinds.filter(k => !off[k.id]));
  const total = kinds.reduce((sum, k) => sum + k.n, 0);
  const lost = kinds.filter(k => k.id === 'connection_lost').reduce((sum, k) => sum + k.n, 0);

  const h = 240, padL = 56, padR = 24, padT = 12, padB = 26;
  const plotW = Math.max(10, w - padL - padR), plotH = h - padT - padB;
  const bucketMs = body ? body.bucket_s * 1000 : 1;
  const [tMin, tMax] = buckets.length ? bucketSpan(buckets, body, bucketMs) : [0, 1];
  const yMax = Math.max(1, ...columns.map(c => c.total));
  const xs = t => padL + (t - tMin) / (tMax - tMin) * plotW;
  const ys = v => padT + plotH - v / yMax * plotH;
  const bucketW = bucketMs / (tMax - tMin) * plotW;
  const ticks = window.timeTicks(tMin, tMax, plotW);
  const barW = Math.max(2, bucketW * 0.9), hitW = Math.max(2, bucketW);

  const a11y = window.useChartA11y(
    'API Errors',
    `stacked bars, ${errorNoun(total, 'error')}, ${errorNoun(lost, 'lost response')}`,
    kinds.length ? kinds.map(k => `${k.label}: ${k.n}`).join(', ') : null);

  function onMove(e) {
    const { x: mx, y: my } = window.pointerIn(e, e.currentTarget);
    const near = columns.filter(c => Math.abs(xs(c.t) - mx) <= Math.max(hitW / 2, 8));
    if (!near.length || mx < padL || mx > w - padR || my < padT || my > padT + plotH) {
      setTip(null); return;
    }
    const c = near.reduce((a, b) => Math.abs(xs(b.t) - mx) < Math.abs(xs(a.t) - mx) ? b : a);
    setTip({
      x: mx, y: my, t: c.t,
      title: `${window.fmtDateRange(c.t - bucketMs / 2, window.bucketEnd(c.t - bucketMs / 2, bucketMs), { full: true })}`,
      accent: '#ddd',
      lines: [...c.parts.map(p => [p.label, p.n.toLocaleString('en-US')]),
        [kinds.some(k => off[k.id]) ? 'total ticked' : 'total', c.total.toLocaleString('en-US')]],
    });
  }

  return (
    <div ref={ref} style={{
      background: TH_X.bgAxes, border: `1px solid ${TH_X.border}`,
      borderRadius: 4, padding: 0, position: 'relative',
      display: 'flex', flexDirection: 'column',
    }}>
      <div style={{ padding: '10px 14px 4px', borderBottom: `1px solid ${TH_X.border}` }}>
        <div style={{ color: TH_X.text, fontFamily: 'monospace', fontWeight: 700, fontSize: 14 }}>API Errors</div>
        {total > 0 && (
          <div style={{ color: TH_X.text, fontFamily: 'monospace', fontSize: 11, marginTop: 2 }}>
            {errorNoun(total, 'error')} · {errorNoun(lost, 'lost response')}
          </div>
        )}
        <div style={{ color: TH_X.textDim, fontFamily: 'monospace', fontSize: 11, marginTop: 2 }}>
          failed requests in Claude Code and kimi-code transcripts · a lost response broke off mid-answer, so the request is sent again
        </div>
      </div>

      {!buckets.length && !(body && body.unknown && body.unknown.length > 0) && (
        <div style={{ padding: 16, color: TH_X.textDim, fontFamily: 'monospace', fontSize: 12 }}>
          {shown.current ? 'no API errors in range' : 'no data loaded'}
        </div>
      )}

      {buckets.length > 0 && (
        <div style={{ position: 'relative' }} onMouseMove={onMove} onMouseLeave={() => setTip(null)}>
          <svg role="img" aria-label={a11y.label} aria-describedby={a11y.descId}
            data-panel="API Errors" width={w} height={h} style={{ display: 'block' }}>
            <rect data-role="plot" data-times={`${tMin} ${tMax} ${bucketMs}`} x={padL} y={padT} width={plotW} height={plotH} fill="none" />
            {countTicks(yMax).map(v => (
              <line key={'g' + v} x1={padL} x2={w - padR} y1={ys(v)} y2={ys(v)} stroke={TH_X.grid} />
            ))}

            {/* Painted from the top down: the 2px floor of a small part covers the one above it. */}
            {columns.map(c => [...c.parts].reverse().map(p => {
              const partH = Math.max(2, p.n / yMax * plotH);
              return (
                <rect key={c.t + p.id} data-error-kind={p.id} x={xs(c.t) - barW / 2} y={ys(p.base) - partH}
                  width={barW} height={partH} fill={p.color} fillOpacity="0.85" />
              );
            }))}

            <g data-role="axis">{countTicks(yMax).map(v => (
              <text key={'y' + v} x={padL - 6} y={ys(v) + 3} fontSize="9" fill={TH_X.textDim}
                textAnchor="end" fontFamily="monospace">{window.humanFmt(v)}</text>
            ))}</g>
            <text data-role="axis" x={14} y={padT + plotH / 2} fontSize="9" fill={TH_X.textDim}
              textAnchor="middle" fontFamily="monospace"
              transform={`rotate(-90 14 ${padT + plotH / 2})`}>errors per {window.binMsLabel(bucketMs)}</text>
            <g data-role="axis">{ticks.map(t => (
              <text key={'x' + t.ts} x={xs(t.ts)} y={h - padB + 14} fontSize="9" fill={TH_X.textDim}
                textAnchor="middle" fontFamily="monospace">{t.label}</text>
            ))}</g>

            {columns.map(c => (
              <rect key={'hit' + c.t} data-hover-target="" x={xs(c.t) - hitW / 2} y={padT}
                width={hitW} height={plotH} fill="#fff" fillOpacity={tip && tip.t === c.t ? 0.12 : 0} />
            ))}
          </svg>
          {a11y.descText && <span className="sr-only" id={a11y.descId}>{a11y.descText}</span>}
          <window.ChartKeys title={a11y.title} />
          {tip && <window.DashTooltip tip={tip} />}
        </div>
      )}

      {buckets.length > 0 && (
        <div data-role="legend" style={{
          padding: '8px 14px', borderTop: `1px solid ${TH_X.border}`,
          display: 'flex', flexWrap: 'wrap', gap: '14px 14px',
          fontFamily: 'monospace', fontSize: 11, color: TH_X.textDim,
        }}>
          {kinds.map(k => (
            <window.LegendCheckboxRow key={k.id} id={k.id} color={k.color} checked={!off[k.id]}
              onToggle={id => setOff(prev => ({ ...prev, [id]: !prev[id] }))}
              name={k.label} count={k.n.toLocaleString('en-US')} />
          ))}
        </div>
      )}

      {body && body.unknown && body.unknown.length > 0 && (
        <UnknownErrors groups={body.unknown} omitted={body.unknown_omitted} narrow={w < 600} onOpen={onOpen} />
      )}
    </div>
  );
}

Object.assign(window, { ApiErrorsPanel, bucketSpan });
