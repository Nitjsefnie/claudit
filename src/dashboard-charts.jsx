// CSS-var resolver so the chart theme follows the stylesheet.
// Evaluated once at module-load — sufficient for a single-theme app.
const cssVar = (name, fallback) => {
  if (typeof window === 'undefined') return fallback;
  const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return v || fallback;
};

const TH = {
  bgDark:  cssVar('--bg',       '#0a0b10'),
  bgAxes:  cssVar('--bg-card',  '#12141d'),
  border:  cssVar('--border',   '#1f2230'),
  text:    cssVar('--fg',       '#e7e9f2'),
  textDim: cssVar('--muted',    '#7a81a8'),
  grid:    'rgba(255,255,255,0.05)',
};

// Series colors — kept as literals so the chart palette is tunable
// independently of the surface tokens.
const COL = {
  inputTokens:       cssVar('--accent', '#00d4aa'),
  outputTokens:      '#ff9c5a',
  // Thinking is a subset of output, so it keeps output's hue at lower
  // chroma rather than claiming a colour of its own — the panels read
  // as one family, which is what the nesting is.
  thinkingTokens:    'oklch(0.70 0.09 55)',
  cacheCreateTokens: 'oklch(0.72 0.14 305)',
  cacheReadTokens:   'oklch(0.72 0.14 25)',
  totalTokens:       'oklch(0.78 0.14 245)',
  costUSD:           cssVar('--gold', 'oklch(0.85 0.14 90)'),
  linesAdded:        'oklch(0.75 0.16 155)',
  linesDeleted:      'oklch(0.68 0.19 15)',   // red — deletions (positive series)
};

// --- Model colours
// Hand-picked colours, keyed on the canonical name shortModelName produces
// (vendor prefix included). Unknown models need distinct fallback colours
// so a new lane or generation does not collapse into one grey series.
const MODEL_COLOR_TABLE = {
  'claude-fable-5-1':   'oklch(0.84 0.12 318)',
  'claude-fable-5':     'oklch(0.78 0.17 330)',
  'claude-opus-5':      'oklch(0.72 0.18 350)',
  'claude-opus-4-8':    'oklch(0.70 0.17 5)',
  'claude-opus-4-7':    'oklch(0.72 0.16 25)',
  'claude-opus-4-6':    'oklch(0.78 0.14 55)',
  'claude-opus-4-5':    'oklch(0.85 0.14 90)',
  'claude-sonnet-5':    'oklch(0.75 0.15 275)',
  'claude-sonnet-4-6':  'oklch(0.78 0.14 245)',
  'claude-sonnet-4-5':  'oklch(0.72 0.16 305)',
  'claude-haiku-4-5':   'oklch(0.90 0.10 175)',
  '<synthetic>':        'oklch(0.65 0.02 260)',
};

// FNV-1a over the key: cheap, deterministic, and spreads adjacent ids
// ("opus-4-7" / "opus-4-8") far apart, which a sum of char codes does not.
function hashModelKey(key) {
  let h = 0x811c9dc5;
  for (let i = 0; i < key.length; i++) {
    h ^= key.charCodeAt(i);
    h = Math.imul(h, 0x01000193) >>> 0;
  }
  return h;
}

// Degrees of hue kept clear on either side of every hand-picked hue, so a
// generated colour cannot impersonate Opus or Sonnet at a glance.
const MODEL_HUE_GUARD = 10;
const MODEL_FIXED_HUES = Object.values(MODEL_COLOR_TABLE)
  .map(c => parseFloat(c.split(' ')[2]));

function hueDistance(a, b) {
  const d = Math.abs(a - b) % 360;
  return d > 180 ? 360 - d : d;
}

// A colour derived from the key alone: same key, same colour, on every
// panel and every reload. The hue starts at the hash and steps by a
// coprime stride until it is outside every guard band; L and C match the
// hand-picked entries so the derived swatches sit in the same palette.
function derivedModelColor(key) {
  let hue = hashModelKey(key) % 360;
  for (let i = 0; i < 360; i++) {
    if (MODEL_FIXED_HUES.every(f => hueDistance(hue, f) >= MODEL_HUE_GUARD)) break;
    hue = (hue + 37) % 360;
  }
  return `oklch(0.76 0.14 ${hue})`;
}

// Shared palette: listed keys use hand-picked colours; other strings get
// memoised derived colours (one hash/model/page). Non-string keys, e.g.
// Symbol.iterator from spread/JSON, pass through to avoid colouring reflection.
const derivedModelColors = {};
const MODEL_COLORS = new Proxy(MODEL_COLOR_TABLE, {
  get(table, key) {
    if (typeof key !== 'string') return table[key];
    if (Object.prototype.hasOwnProperty.call(table, key)) return table[key];
    if (!derivedModelColors[key]) derivedModelColors[key] = derivedModelColor(key);
    return derivedModelColors[key];
  },
});
// --- End model colours

function humanFmt(v, isCurrency) {
  return window.humanFormat.fmt(v, isCurrency);
}

function humanCurrency(v) {
  return window.humanFormat.currency(v);
}

// Adaptive x-axis ticks on the page's clock: months when the span is wide, day starts
// for medium spans, hours for narrow ones so short ranges keep labels.
// Returns [{ts, label}], thinned until the labels stand apart on plotW pixels.
function timeTicks(start, end, plotW = Infinity) {
  const HOUR = 3600_000, DAY = 24 * HOUR;
  const span = Math.max(1, end - start), from = window.wall(start);
  const ticks = [];
  // An hour the clock skips falls on the next one, which has its tick already.
  const add = (w, opts) => {
    const ts = window.fromWall(w);
    if (ts >= start && ts <= end && ts !== ticks.at(-1)?.ts) ticks.push({ ts, label: window.fmtDate(ts, opts) });
    return ts <= end;
  };
  if (span >= 80 * DAY) {
    const d = new Date(from), y = d.getUTCFullYear(), m = d.getUTCMonth();
    const months = [];
    for (let i = 1; i < 60 && window.fromWall(Date.UTC(y, m + i, 1)) <= end; i++) months.push(Date.UTC(y, m + i, 1));
    const step = Math.max(1, Math.ceil(months.length / 12));
    for (let i = 0; i < months.length; i += step) add(months[i], { month: true });
  } else if (span >= 3 * DAY) {
    const stepDays = span > 50 * DAY ? 7 : span > 25 * DAY ? 4 : span > 12 * DAY ? 2 : 1;
    for (let w = (Math.floor(from / DAY) + stepDays) * DAY; add(w, { day: true, year: false }); w += stepDays * DAY);
  } else {
    const stepH = span > 36 * HOUR ? 6 : span > 18 * HOUR ? 3 : span > 8 * HOUR ? 2 : 1;
    for (let w = Math.ceil(from / (stepH * HOUR)) * stepH * HOUR; add(w, { clock: true }); w += stepH * HOUR);
  }
  const closest = Math.min(...ticks.slice(1).map((t, i) => t.ts - ticks[i].ts)) / span * plotW;
  const every = Math.ceil((Math.max(0, ...ticks.map(t => t.label.length)) * window.monoAdvancePx(9) + 8) / closest);
  return ticks.filter((_, i) => i % Math.max(1, every) === 0);
}

// The pointer's place in `el`, in the lengths its SVG and CSS use: what the browser measures is scaled by app.css's zoom.
function pointerIn(e, el) {
  const rect = el.getBoundingClientRect(), zoom = el.currentCSSZoom || 1;
  return { x: (e.clientX - rect.left) / zoom, y: (e.clientY - rect.top) / zoom };
}

// --- Tooltip primitive (positioned in container, follows the cursor) ---
// Flips left/up when it would overflow the viewport right/bottom edges;
// moves by `transform: translate`, never left/top — a transform move is
// outside Layout Instability, so following the cursor shifts nothing.
function Tooltip({ tip }) {
  const ref = React.useRef(null);
  const [pos, setPos] = React.useState({ x: 0, y: 0, ready: false });
  React.useLayoutEffect(() => {
    if (!tip || !ref.current) return;
    const el = ref.current;
    const w = el.offsetWidth, h = el.offsetHeight;
    const parentRect = el.offsetParent ? el.offsetParent.getBoundingClientRect() : { left: 0, top: 0 };
    const zoom = el.currentCSSZoom || 1, left = parentRect.left / zoom, top = parentRect.top / zoom;
    const margin = 8;
    let x = tip.x + 12, y = tip.y + 12;
    const absRight  = left + x + w, absBottom = top + y + h;
    if (absRight  > window.innerWidth / zoom - margin) x = tip.x - w - 12;
    if (absBottom > window.innerHeight / zoom - margin) y = tip.y - h - 12;
    const minLeft = -left + margin;
    const minTop  = -top + margin;
    if (x < minLeft) x = minLeft;
    if (y < minTop)  y = minTop;
    setPos({ x, y, ready: true });
  }, [tip]);

  if (!tip) return null;
  const style = {
    position: 'absolute',
    left: 0, top: 0,
    transform: `translate(${pos.x}px, ${pos.y}px)`,
    visibility: pos.ready ? 'visible' : 'hidden',
    borderColor: tip.accent || undefined,
    pointerEvents: 'none',
    zIndex: 5,
  };
  return (
    <div ref={ref} className="chart-tooltip" style={style}>
      <div key={tip.title + ':' + (tip.lines || []).join(';')}>
        {/* remounts per row — reflowing the old rows would shift */}
        {tip.title && (
          <div className="chart-tooltip-title" style={{ color: tip.accent || undefined }}>
            {tip.title}
          </div>
        )}
        {(tip.lines || []).map((l, i) => (
          <div key={i} className="chart-tooltip-row">
            <span className="chart-tooltip-key">{l[0]}</span>
            <span className="chart-tooltip-val" style={{ color: l[2] || undefined }}>{l[1]}</span>
          </div>
        ))}
      </div>
    </div>
  );
}

function niceTicks(maxV, n = 4) {
  if (maxV <= 0) return [0];
  const step0 = maxV / n;
  const exp = Math.pow(10, Math.floor(Math.log10(step0)));
  const norm = step0 / exp;
  const niceStep = (norm < 1.5 ? 1 : norm < 3 ? 2 : norm < 7 ? 5 : 10) * exp;
  const arr = [];
  for (let v = 0; v <= maxV; v += niceStep) arr.push(v);
  return arr;
}

function boundedTimeIntervals(range, binMs) {
  if (!Number.isFinite(range.start) || !Number.isFinite(range.end)
      || range.end <= range.start || !Number.isFinite(binMs) || binMs <= 0) {
    throw new TypeError('Invalid time-series range or bin width');
  }
  const bins = [];
  for (let start = range.start; start < range.end;) {
    const end = Math.min(binMs > 3600_000 ? window.bucketEnd(window.bucketStart(start, binMs), binMs) : start + binMs, range.end);
    bins.push({ start, end });
    start = end;
  }
  return bins;
}

function buildTimeSeriesData(events, range, binMs, valueOf) {
  const bins = [];
  let eventIndex = 0;
  for (const interval of boundedTimeIntervals(range, binMs)) {
    let sum = 0;
    let count = 0;
    while (eventIndex < events.length && events[eventIndex].ts < interval.end) {
      sum += valueOf(events[eventIndex]);
      count += events[eventIndex].requests ?? 1;
      eventIndex++;
    }
    bins.push({ ...interval, sum, count });
  }

  const cumPts = [{ ts: range.start, v: 0, binIdx: -1 }];
  let cumulativeIndex = 0;
  let total = 0;
  for (let binIndex = 0; binIndex < bins.length; binIndex++) {
    const end = bins[binIndex].end;
    while (cumulativeIndex < events.length && events[cumulativeIndex].ts < end) {
      total += valueOf(events[cumulativeIndex]);
      cumulativeIndex++;
    }
    cumPts.push({ ts: end, v: total, binIdx: binIndex });
  }
  return { bins, cumPts, total };
}

function timeX(ts, range, padL, plotW) {
  return padL + ((ts - range.start) / (range.end - range.start)) * plotW;
}

function timeBarRect(bin, range, padL, plotW) {
  const x = timeX(bin.start, range, padL, plotW);
  const endX = timeX(bin.end, range, padL, plotW);
  return { x, width: Math.max(0, (endX - x) * 0.9) };
}

function timeBinIndexAtX(bins, range, padL, plotW, x) {
  if (!bins.length || x < padL || x > padL + plotW) return -1;
  const ts = range.start + ((x - padL) / plotW) * (range.end - range.start);
  return bins.findIndex((bin, index) =>
    ts >= bin.start && (ts < bin.end
      || (index === bins.length - 1 && ts === bin.end)));
}

// --- Accessible chart names ---
// A chart panel svg is an IMAGE to assistive technology: role="img",
// named with the panel title plus a one-line summary of the data it
// shows. Where a data alternative adds value (a top-series list the DOM
// does not carry as text), a visually-hidden element BESIDE the svg
// holds it and the svg's aria-describedby points at it.
// useChartA11y returns { label, descId, descText }. Call sites write
// role="img" aria-label={a11y.label} aria-describedby={a11y.descId} on
// the svg (React omits the describedby attribute when descId is
// undefined) and, when descText is set, a
// <span className="sr-only" id={a11y.descId}>{a11y.descText}</span>
// next to it. The id comes from React.useId(), never the title:
// TimeSeriesPanel/HBar mount once per metric and a panel family can
// mount two instances of itself, so title-derived ids collide.
function useChartA11y(title, summary, description) {
  const id = React.useId();
  return {
    title, label: `${title}, ${summary}`,
    descId: description ? id : undefined,
    descText: description || null,
  };
}

function TimeSeriesPanel({ title, events, valueKey, color, isCurrency, range, binMs }) {
  const ref = React.useRef(null), svgRef = React.useRef(null);
  const [size, setSize] = React.useState({ w: 600, h: 280 });
  const [tip, setTip] = React.useState(null);
  const [yLabelPx, setYLabelPx] = React.useState(0);

  // Same reasoning as HBar: measure the rendered labels rather than predict
  // them from a font metric. Runs before paint, so the corrected padding is
  // never a visible reflow.
  React.useLayoutEffect(() => {
    if (!ref.current) return;
    let m = 0;
    ref.current.querySelectorAll('text[data-yl-label]').forEach(t => {
      const len = t.getComputedTextLength ? t.getComputedTextLength() : 0;
      if (len > m) m = len;
    });
    if (m > 0 && Math.abs(m - yLabelPx) > 0.5) setYLabelPx(m);
  });

  React.useEffect(() => {
    if (!ref.current) return;
    const ro = new ResizeObserver(es => {
      const r = es[0].contentRect;
      setSize({ w: r.width, h: r.height });
    });
    ro.observe(ref.current);
    return () => ro.disconnect();
  }, []);

  const { w, h } = size;
  // Fit right-axis labels between the plot and rotated cumulative title.
  const padR = 70, padT = 28, padB = 28;
  // On the left, padL - 6 - label width must stay >= 26 to leave a 6px
  // gap from the rotated caption. Use rendered widths, as HBar does.
  const padL = Math.min(
    Math.max(60, w * 0.25),
    Math.max(50, Math.ceil(yLabelPx) + 32)
  );
  const plotW = Math.max(10, w - padL - padR);
  const plotH = Math.max(10, h - padT - padB);

  const { bins, cumPts, total } = buildTimeSeriesData(
    events, range, binMs, event => event[valueKey] || 0);

  const unread = b => range.readAt && b.end > range.readAt;
  const maxBin = Math.max(1, ...bins.map(b => b.sum));
  // Cumulative line — start anchored at (range.start, 0) so the line
  // visually originates at the left edge of the plot, not at the end
  // of the first bin, which would leave a leading gap.
  const maxCum = Math.max(1, total);

  const xScale = ts => timeX(ts, range, padL, plotW);
  const yBar = v => padT + plotH - (v / maxBin) * plotH;
  const yCum = v => padT + plotH - (v / maxCum) * plotH;

  const ticks = timeTicks(range.start, range.end, plotW);

  const yTicksL = niceTicks(maxBin);
  const yTicksR = niceTicks(maxCum);
  const peak = bins.reduce((a, b) => (b.sum > a.sum ? b : a));
  const a11y = useChartA11y(
    title,
    `time series, ${bins.length} bins, total ${humanFmt(total, isCurrency)}`,
    `One bar per ${window.binMsLabel(binMs)} bucket, the line is the running `
    + `total. Peak bucket ${humanFmt(peak.sum, isCurrency)}, ${window.fmtDateRange(peak.start, peak.end, {full:true})}.`);

  // Hit-tests in the svg's frame, places the tip in the container's: a 1px
  // border lies between them.
  function onMouseMove(e) {
    const { x: mx, y: my } = window.pointerIn(e, ref.current), { x: sx, y: sy } = window.pointerIn(e, svgRef.current);
    if (sy < padT || sy > padT + plotH) { setTip(null); return; }
    const idx = timeBinIndexAtX(bins, range, padL, plotW, sx);
    if (idx < 0) { setTip(null); return; }
    const b = bins[idx];
    const cum = cumPts[idx + 1];
    const bar = timeBarRect(b, range, padL, plotW);
    setTip({
      x: mx, y: my, idx, cx: bar.x + bar.width / 2,
      title: `${window.fmtDateRange(b.start, b.end, {full:true})}`,
      accent: color,
      lines: [
        ...(unread(b) ? [['not complete', `read to ${window.fmtDate(range.readAt, { time: true })}`]] : []),
        ['period',     humanFmt(b.sum, isCurrency)],
        ['cumulative', humanFmt(cum ? cum.v : 0, isCurrency)],
        ['requests',   String(b.count)],
        ['% of total', total > 0 ? ((b.sum / total) * 100).toFixed(2) + '%' : '0%'],
      ],
    });
  }

  return (
    <div ref={ref} style={{
      background: TH.bgAxes, border: `1px solid ${TH.border}`,
      borderRadius: 4, padding: 0, position: 'relative', minHeight: 220,
    }}
    onMouseMove={onMouseMove}
    onMouseLeave={() => setTip(null)}>
      <svg ref={svgRef} role="img" aria-label={a11y.label} aria-describedby={a11y.descId}
        data-panel={title} width={w} height={h} style={{ display: 'block' }}>
        <pattern id={`${a11y.descId}-part`} width="4" height="4" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="2" height="4" fill={color} /></pattern>
        {yTicksL.map((v, idx) => (
          <line data-plot-boundary="" key={'g'+idx} x1={padL} x2={w - padR}
            y1={yBar(v)} y2={yBar(v)}
            stroke={TH.grid} strokeOpacity="0.3" strokeWidth="1" />
        ))}
        {bins.map((b, idx) => {
          const { x, width } = timeBarRect(b, range, padL, plotW);
          const y = yBar(b.sum);
          const isHover = tip && tip.idx === idx;
          return (
            <rect data-time-bar="" data-hover-target="" key={idx} x={x} y={y}
              width={width} height={Math.max(0, padT + plotH - y)}
              fill={unread(b) ? `url(#${a11y.descId}-part)` : color} fillOpacity={isHover ? 0.85 : 0.3} stroke={b.sum > 0 ? color : 'none'} />
          );
        })}
        <polygon points={
          [`${padL},${padT + plotH}`,
           ...cumPts.map(p => `${xScale(p.ts)},${yCum(p.v)}`),
           `${xScale(range.end)},${padT + plotH}`].join(' ')
        } fill={color} fillOpacity="0.04" />
        <polyline points={cumPts.map(p => `${xScale(p.ts)},${yCum(p.v)}`).join(' ')}
          stroke="#fff" strokeOpacity="0.15" strokeWidth="4" fill="none" />
        <polyline data-cumulative-line=""
          points={cumPts.map(p => `${xScale(p.ts)},${yCum(p.v)}`).join(' ')}
          stroke={color} strokeWidth="2" fill="none" />

        {/* Hover crosshair, snapped to the hovered bucket's centre. */}
        {tip && (
          <line x1={tip.cx} x2={tip.cx} y1={padT} y2={padT + plotH}
            stroke={color} strokeOpacity="0.4" strokeWidth="1" strokeDasharray="2,3" />
        )}

        <rect data-role="plot" data-times={`${range.start} ${range.end} ${binMs}`} x={padL} y={padT} width={plotW} height={plotH} fill="none" /><g data-role="axis">{yTicksL.map((v, idx) => (
          <text data-yl-label="" key={'yl'+idx} x={padL - 6} y={yBar(v) + 4}
            fontSize="9" fill={TH.textDim} textAnchor="end" fontFamily="monospace">
            {humanFmt(v, isCurrency)}
          </text>
        ))}</g>
        {/* Start-anchored so labels grow rightward into the gutter. The gutter
            (padR wide) has to fit the widest label plus the rotated
            "cumulative" title at x 849; padR is sized for that. */}
        <g data-role="axis">{yTicksR.map((v, idx) => (
          <text key={'yr'+idx} x={w - padR + 6} y={yCum(v) + 4}
            fontSize="9" fill={TH.textDim} textAnchor="start" fontFamily="monospace">
            {humanFmt(v, isCurrency)}
          </text>
        ))}</g>
        <g data-role="axis">{ticks.map((t, idx) => (
          <text key={'x'+idx} x={xScale(t.ts)} y={h - padB + 14}
            fontSize="9" fill={TH.textDim} textAnchor="middle" fontFamily="monospace">
            {t.label}
          </text>
        ))}</g>

        <text data-role="title" x={w/2} y={18} fontSize="13" fontWeight="bold" fill={TH.text}
          textAnchor="middle" fontFamily="monospace">{title}</text>

        {/* x=17 not 12: at 12 the rotated caption's box started 3px from the
            panel edge. 17 puts it at 8px, matching the margin the y labels
            get on the other side of it. */}
        <text data-role="axis" x={17} y={padT + plotH/2} fontSize="9" fill={TH.textDim}
          textAnchor="middle" fontFamily="monospace"
          transform={`rotate(-90 17 ${padT + plotH/2})`}>per {window.binMsLabel(binMs)}</text>
        <text data-role="axis" x={w - 12} y={padT + plotH/2} fontSize="9" fill={TH.textDim}
          textAnchor="middle" fontFamily="monospace"
          transform={`rotate(-90 ${w - 12} ${padT + plotH/2})`}>cumulative</text>

        {(() => {
          const totalStr = `Total: ${humanFmt(total, isCurrency)}`;
          const boxW = Math.ceil(totalStr.length * window.monoAdvancePx(11)) + 16;
          // The cumulative line is lowest at the left, so its badge
          // belongs in the plot's top-left corner to minimise collisions.
          const boxX = padL + 6;
          return (
            <g>
              <rect data-total-badge="" x={boxX} y={padT + 2} width={boxW} height={20} rx={4}
                fill={TH.bgAxes} stroke={color} strokeOpacity="0.8" />
              <text x={boxX + boxW / 2} y={padT + 16} fontSize="11" fontWeight="bold"
                fill={color} textAnchor="middle" fontFamily="monospace">
                {totalStr}
              </text>
            </g>
          );
        })()}
      </svg>
      {a11y.descText && (
        <span className="sr-only" id={a11y.descId}>{a11y.descText}</span>
      )}
      <window.ChartKeys title={a11y.title} />
      <Tooltip tip={tip} />
    </div>
  );
}

function HBar({ title, rows, totalForPct, fmt, partFmt, fixedColors, embedded, listPanel = false, groupByModel, tipMore }) {
  const ref = React.useRef(null);
  const [w, setW] = React.useState(600);
  const [hover, setHover] = React.useState(null);
  const [open, setOpen] = React.useState(false);
  const [mouse, setMouse] = React.useState({ x: 0, y: 0 });
  const [labelPx, setLabelPx] = React.useState(0);

  // Measure rendered labels: detached probes miss the dashboard's CSS
  // letter-spacing. Run before paint to avoid a visible padding reflow
  // and remeasure when the font or CSS changes.
  React.useLayoutEffect(() => {
    if (!ref.current) return;
    let m = 0;
    ref.current.querySelectorAll('text[data-hbar-label]').forEach(t => {
      const len = t.getComputedTextLength ? t.getComputedTextLength() : 0;
      if (len > m) m = len;
    });
    if (m > 0 && Math.abs(m - labelPx) > 0.5) setLabelPx(m);
  });

  React.useEffect(() => {
    if (!ref.current) return;
    const ro = new ResizeObserver(es => setW(es[0].contentRect.width));
    ro.observe(ref.current);
    return () => ro.disconnect();
  }, []);

  // a groupByModel mount passes ONE row per model (app.jsx grouped
  // them); its single header checkbox swaps the whole panel for today's
  // per-host rows, and a collapsed row's hover lists each host's share of
  // the model total. Every other mount passes its rows through untouched.
  const shown = groupByModel ? window.modelGroup.shown(rows, open) : rows;

  const h = 32 + shown.length * 36 + 18;
  // Left pad fits the widest label. Labels are end-anchored at padL - 8, so
  // +20 buys that 8px plus a 12px margin to the panel edge. labelPx is the
  // measured width from the layout effect above; the font-metric estimate
  // only seeds the very first paint, before anything exists to measure.
  const estLabelPx = window.monoAdvancePx(11) *
    shown.reduce((m, r) => Math.max(m, (r.label || '').length), 0);
  const padL = Math.min(Math.max(60, w * 0.45), Math.ceil(Math.max(labelPx, estLabelPx)) + 20);
  const labMax = Math.floor((padL - 16) / window.monoAdvancePx(11)); const padR = 60, padT = 32;
  const plotW = Math.max(10, w - padL - padR);
  const clip = ({ label, clipStart }) => label.length <= labMax ? label : clipStart
    ? '\u2026' + label.slice(-Math.max(1, labMax - 1)) : label.slice(0, Math.max(1, labMax - 1)) + '\u2026';
  const max = Math.max(1, ...shown.map(r => r.value));
  const valueText = r => `${fmt ? fmt(r) : humanFmt(r.value)}${totalForPct ? ` (${(r.value / totalForPct * 100).toFixed(1)}%)` : ''}`;
  // The scale at which every bar leaves room for the value behind it.
  const perUnit = Math.min(plotW / (max * 1.4), ...shown.map(r =>
    Math.max(10, w - padL - 12 - valueText(r).length * window.monoAdvancePx(11)) / r.value));
  const drawnPx = v => Math.max(2, v * perUnit);
  const total = shown.reduce((a, r) => a + r.value, 0);
  const a11y = useChartA11y(
    title,
    `horizontal bars, ${shown.length} rows`,
    shown.length
      ? `Bar values: ${shown.slice(0, 3)
        .map(r => `${r.label} ${fmt ? fmt(r) : humanFmt(r.value)}`).join('; ')}.`
      : null);

  function rowTip(r) {
    const c = (fixedColors && fixedColors[r.label]) || r.color || COL.inputTokens;
    return {
      x: mouse.x, y: mouse.y, title: r.label, accent: c,
      lines: r.tip || [
        ...window.modelGroup.hostLines(r, partFmt || humanFmt),
        ['value',    fmt ? fmt(r) : humanFmt(r.value)],
        ['share',    total > 0 ? ((r.value / total) * 100).toFixed(2) + '%' : '0%'],
        ...(totalForPct ? [['% of total', ((r.value / totalForPct) * 100).toFixed(2) + '%']] : []),
        ...(tipMore ? tipMore(r) : []),
      ],
    };
  }

  return (
    <div ref={ref} style={{
      background: embedded ? 'transparent' : TH.bgAxes,
      border: embedded ? 'none' : `1px solid ${TH.border}`,
      borderRadius: 4, padding: 0, position: 'relative',
    }}
    onMouseMove={e => setMouse(pointerIn(e, ref.current))}
    onMouseLeave={() => setHover(null)}>
      <svg role="img" aria-label={a11y.label} aria-describedby={a11y.descId}
        data-panel={title} data-list-panel={listPanel ? '' : undefined} width={w} height={h} style={{ display: 'block' }}>
        <text data-role="title" x={w/2} y={20} fontSize="13" fontWeight="bold" fill={TH.text}
          textAnchor="middle" fontFamily="monospace">{title}</text>
        <rect data-role="plot" x={padL} y={padT} width={plotW} height={shown.length * 36} fill="none" />{shown.map((r, idx) => {
          const y = padT + idx * 36;
          const c = (fixedColors && fixedColors[r.label]) || r.color || COL.inputTokens;
          const isHover = hover === idx;
          return (
            <g key={idx}
              onMouseEnter={() => setHover(idx)}
              style={{ cursor: 'pointer' }}>
              <rect x={0} y={y} width={w} height={32} fill="transparent" />
              <text data-hbar-label="" x={padL - 8} y={y + 18} fontSize="11" fill={TH.text}
                textAnchor="end" fontFamily="monospace">{clip(r)}<title>{r.label}</title></text>
              {(r.segments?.length ? r.segments : [{ value: r.value, color: c }]).map((s, i, a) => (
                <rect key={i} data-hover-target="" x={a.slice(0, i).reduce((x, p) => x + drawnPx(p.value), padL)}
                  y={y + 4} width={drawnPx(s.value)} height={26} fill={s.color} fillOpacity={isHover ? 0.85 : 0.3} stroke={s.color} />
              ))}
              <text x={padL + r.value * perUnit + 8} y={y + 22} fontSize="11" fontWeight="bold"
                fill={TH.text} fontFamily="monospace">
                {valueText(r)}
              </text>
            </g>
          );
        })}
      </svg>
      {/* ONE control per panel, parked over the header band's right
          edge (the title is centred). Gated on groupByModel AND on there
          being a model to split, so single-host panels need no control. */}
      {groupByModel && rows.some(r => r.parts) && (
        <label data-model-group-toggle="" style={{
          position: 'absolute', top: 5, right: 8, display: 'flex',
          alignItems: 'center', gap: 4, fontFamily: 'monospace',
          fontSize: 11, color: TH.text, cursor: 'pointer',
        }} title="Show each model's rows split by serving host">
          <input type="checkbox" checked={open}
            onChange={e => { setHover(null); setOpen(e.target.checked); }} />
          per provider
        </label>
      )}
      {a11y.descText && (
        <span className="sr-only" id={a11y.descId}>{a11y.descText}</span>
      )}
      <window.ChartKeys title={a11y.title} />
      {shown[hover] && <Tooltip tip={rowTip(shown[hover])} />}
    </div>
  );
}

// --- Rotated axis-label geometry (Cost by Project) ---
// VBar's x labels are end-anchored and rotated -VBAR_LABEL_ANGLE°, so a
// label extends down-and-to-the-left from its anchor. A line of pixel
// length L sitting on wrapped line k (0-based, dy = k * lineH) reaches
//   depth = k * lineH * cos(A) + L * sin(A)
// below the anchor — the dy step is rotated with the text, so each extra
// line costs lineH*cos(A) vertically and shifts the line start RIGHT by
// lineH*sin(A). padB is derived from the deepest wrapped label through
// these helpers instead of being fixed, so long names are never clipped
// and short names get no empty gutter. Pure functions (no DOM) so the
// node-driven tests can drive them.
const VBAR_LABEL_ANGLE = 35;  // degrees; matches rotate(-35 ...) below
const VBAR_LABEL_FS = 10;     // px; matches the label <text> fontSize
const VBAR_LABEL_LINE_H = VBAR_LABEL_FS * 1.2;
const VBAR_LABEL_Y = 10;

// Hard-wrap into lines of at most maxChars — wrapping, never truncation:
// every character of the label survives on some line. Separator-aware:
// paths/identifiers split blindly every N chars land mid-token (e.g.
// "-root-robot-isla" / "nds"), so each line takes the longest prefix that
// is <= maxChars and ends on a break char ('/', '-', '_'), keeping the
// break at the END of the line. Falls back to a hard cut at exactly
// maxChars when no break char appears in that window (e.g. a long hash).
function wrapAxisLabel(label, maxChars) {
  const s = String(label);
  const n = Math.max(1, Math.floor(maxChars));
  const isBreak = (ch) => ch === '/' || ch === '-' || ch === '_';
  const lines = [];
  let rest = s;
  while (rest.length > n) {
    let cut = -1;
    for (let i = Math.min(n, rest.length) - 1; i >= 0; i--) {
      if (isBreak(rest[i])) { cut = i + 1; break; }
    }
    if (cut === -1) cut = n;
    lines.push(rest.slice(0, cut));
    rest = rest.slice(cut);
  }
  lines.push(rest);
  return lines;
}

function axisLabelDepthPx(lines, charPx, lineH, angleDeg) {
  const rad = angleDeg * Math.PI / 180;
  const sin = Math.sin(rad), cos = Math.cos(rad);
  let depth = 0;
  for (let k = 0; k < lines.length; k++) {
    depth = Math.max(depth, k * lineH * cos + lines[k].length * charPx * sin);
  }
  return depth;
}

// Chars per wrapped line: cap a line's horizontal projection (L*cos(A))
// at the bar slot so neighbours don't overlap, and at padL + slot/2 so
// the leftmost label — anchored only slot/2 + padL from the SVG's left
// edge — cannot cross it.
function axisLabelMaxChars(slot, padL, charPx, angleDeg) {
  const cos = Math.cos(angleDeg * Math.PI / 180);
  const capPx = Math.min(slot, padL + slot / 2) / cos;
  return Math.max(1, Math.floor(capPx / charPx));
}

function vbarPadB(rows, slot, padL, charPx) {
  const maxChars = axisLabelMaxChars(slot, padL, charPx, VBAR_LABEL_ANGLE);
  let depth = 0;
  for (const r of rows) {
    depth = Math.max(depth, axisLabelDepthPx(
      wrapAxisLabel(r.label, maxChars), charPx, VBAR_LABEL_LINE_H,
      VBAR_LABEL_ANGLE));
  }
  return { padB: VBAR_LABEL_Y + depth + VBAR_LABEL_LINE_H, maxChars };
}

// --- Vertical bar chart (column) ---
// The transpose of HBar, for Cost by Project: with ~11 short-valued
// categories the horizontal form wasted most of its width on a label
// gutter and gave each row a 26px sliver. Columns put the width into the
// bars and the length into the labels, which are long path-ish ids.
function VBar({ title, rows, fmt, fixedColors, embedded, tipMore }) {
  const ref = React.useRef(null);
  const [w, setW] = React.useState(800);
  const [hover, setHover] = React.useState(null);
  const [mouse, setMouse] = React.useState({ x: 0, y: 0 });

  React.useEffect(() => {
    if (!ref.current) return;
    const ro = new ResizeObserver(es => setW(es[0].contentRect.width));
    ro.observe(ref.current);
    return () => ro.disconnect();
  }, []);

  const padL = 12, padR = 12;
  const plotH = 210;
  const plotW = Math.max(10, w - padL - padR);
  const n = Math.max(1, rows.length);
  const slot = plotW / n;
  const total = rows.reduce((a, r) => a + r.value, 0);
  const marks = rows.map(r => [fmt ? fmt(r) : humanFmt(r.value), `(${total > 0 ? (r.value / total * 100).toFixed(1) : '0.0'}%)`]);
  // Value and share stand above the bar, upright where the slots are too narrow.
  const markPx = Math.max(0, ...marks.flat().map(t => t.length)) * window.monoAdvancePx(11);
  const upright = markPx > slot;
  const padT = upright ? Math.max(44, Math.max(...marks.map(m => m.join(' ').length)) * window.monoAdvancePx(11) + 2) : 44;
  // padB fits the tallest wrapped axis label (helpers above): long rotated
  // names are never clipped and short ones leave no empty gutter.
  const charPx = window.monoAdvancePx(VBAR_LABEL_FS);
  const { padB, maxChars } = vbarPadB(rows, slot, padL, charPx);
  const wrappedLabels = rows.map(r => wrapAxisLabel(r.label, maxChars));
  const h = padT + plotH + padB;
  // Cap the bar so a 3-project range doesn't render three slabs; otherwise
  // take most of the slot — "bars can be wider" is the whole point of the
  // transpose.
  const barW = Math.max(6, Math.min(96, slot * 0.72));
  const max = Math.max(1, ...rows.map(r => r.value));
  // Headroom for the two-line value label sitting above the tallest bar.
  const yMax = max * 1.18;
  const a11y = useChartA11y(
    title,
    `vertical bars, ${rows.length} rows`,
    rows.length
      ? `Bar values: ${rows.slice(0, 3)
        .map(r => `${r.label} ${fmt ? fmt(r) : humanFmt(r.value)}`).join('; ')}.`
      : null);

  function rowTip(r) {
    const c = (fixedColors && fixedColors[r.label]) || r.color || COL.inputTokens;
    return {
      x: mouse.x, y: mouse.y, title: r.label, accent: c,
      lines: [
        ['value', fmt ? fmt(r) : humanFmt(r.value)],
        ['share', total > 0 ? ((r.value / total) * 100).toFixed(2) + '%' : '0%'],
        ...(tipMore ? tipMore(r) : []),
      ],
    };
  }

  return (
    <div ref={ref} style={{
      background: embedded ? 'transparent' : TH.bgAxes,
      border: embedded ? 'none' : `1px solid ${TH.border}`,
      borderRadius: 4, padding: 0, position: 'relative',
    }}
    onMouseMove={e => setMouse(pointerIn(e, ref.current))}
    onMouseLeave={() => setHover(null)}>
      <svg role="img" aria-label={a11y.label} aria-describedby={a11y.descId}
        data-panel={title} width={w} height={h} style={{ display: 'block' }}>
        <text data-role="title" x={w/2} y={20} fontSize="13" fontWeight="bold" fill={TH.text}
          textAnchor="middle" fontFamily="monospace">{title}</text>
        <line data-role="axis" x1={padL} x2={w - padR} y1={padT + plotH} y2={padT + plotH}
          stroke={TH.border} strokeWidth="1" />
        <rect data-role="plot" x={padL} y={padT} width={plotW} height={plotH} fill="none" />{rows.map((r, idx) => {
          const cx = padL + idx * slot + slot / 2;
          const barH = Math.max(2, (r.value / yMax) * plotH);
          const y = padT + plotH - barH;
          const c = (fixedColors && fixedColors[r.label]) || r.color || COL.inputTokens;
          const isHover = hover === idx;
          return (
            <g key={idx}
              onMouseEnter={() => setHover(idx)}
              style={{ cursor: 'pointer' }}>
              <rect x={cx - slot / 2} y={padT} width={slot} height={plotH + padB}
                fill="transparent" />
              <rect data-hover-target="" x={cx - barW / 2} y={y} width={barW}
                height={barH} fill={c} fillOpacity={isHover ? 0.85 : 0.3} stroke={c} />
              {upright ? (
                <text fontSize="11" fontWeight="bold" fill={TH.text} fontFamily="monospace" transform={`translate(${cx + 4} ${y - 4}) rotate(-90)`}>{marks[idx].join(' ')}</text>
              ) : (<>
                <text x={cx} y={y - 16} fontSize="11" fontWeight="bold" fill={TH.text}
                  textAnchor="middle" fontFamily="monospace">{marks[idx][0]}</text>
                <text x={cx} y={y - 4} fontSize="10" fill={TH.text}
                  textAnchor="middle" fontFamily="monospace">{marks[idx][1]}</text>
              </>)}
              <text x={cx} y={padT + plotH + VBAR_LABEL_Y} fontSize={VBAR_LABEL_FS}
                fill={TH.text} textAnchor="end" fontFamily="monospace"
                transform={`rotate(-${VBAR_LABEL_ANGLE} ${cx} ${padT + plotH + VBAR_LABEL_Y})`}>
                {wrappedLabels[idx].map((ln, li) => (
                  <tspan key={li} x={cx} dy={li === 0 ? 0 : VBAR_LABEL_LINE_H}>{ln}</tspan>
                ))}
              </text>
            </g>
          );
        })}
      </svg>
      {a11y.descText && (
        <span className="sr-only" id={a11y.descId}>{a11y.descText}</span>
      )}
      <window.ChartKeys title={a11y.title} />
      {rows[hover] && <Tooltip tip={rowTip(rows[hover])} />}
    </div>
  );
}

window.TimeSeriesPanel = TimeSeriesPanel;
window.HBar = HBar;
window.VBar = VBar;
window.niceTicks = niceTicks;
window.Tooltip = Tooltip;
window.useChartA11y = useChartA11y;
window.dashboardTheme = TH;
window.dashboardCol = COL;
window.modelColors = MODEL_COLORS;
window.humanFmt = humanFmt;
window.humanCurrency = humanCurrency;
window.timeTicks = timeTicks;
window.pointerIn = pointerIn;
