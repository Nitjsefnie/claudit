var { useState, useEffect } = React;
const BRAND = window.BRAND || {};

// Up to when the stored data reaches, asked every minute and after each live refresh.
function useFreshness(on, nonce) {
  const [held, setHeld] = useState(null);
  useEffect(() => {
    if (!on) return undefined;
    let live = true;
    const ask = () => window.dashboardFetch.getJson('/api/freshness').then(
      b => { if (live) setHeld({ ...b, clockLag: Date.parse(b.now) - Date.now(), seen: Date.now() }); },
      () => { if (live) setHeld(h => h && { ...h, seen: Date.now() }); });
    ask();
    const timer = setInterval(ask, 60_000);
    return () => { live = false; clearInterval(timer); };
  }, [on, nonce]);
  return held;
}

function FreshnessLine({ freshness: f }) {
  const zone = `times in ${window.TIME_ZONE || 'UTC'}`;
  // Keyed, so the answered line is a new element and its longer text no layout shift.
  if (!f) return <span key="zone" className="freshness">{zone}</span>;
  const clock = iso => window.fmtDate(Date.parse(iso), { time: true });
  const age = f.read_at ? f.seen + f.clockLag - Date.parse(f.read_at) : null;
  const late = age === null ? f.last_failed : age > 2 * f.interval_s * 1000;
  const parts = [
    f.read_at ? `read ${window.fmtAgo(age)} (${clock(f.read_at)})` : 'nothing read yet',
    late && f.last_failed && 'the last read failed',
    f.newest_request && `newest request ${clock(f.newest_request)}`,
    f.next_read && `next read about ${clock(f.next_read)}`,
    zone,
  ];
  return <span className={'freshness' + (late ? ' late' : '')}>{parts.filter(Boolean).join(' · ')}</span>;
}

// Two instants on the page's clock. A day without a time begins at midnight; as the end it is counted whole.
function ChosenRange({ active, onChange }) {
  const [from, to] = window.viewRange.ends(active) || [];
  const [open, setOpen] = useState(false);
  const [error, setError] = useState('');
  const parts = ts => ts ? new Date(window.wall(ts)).toISOString().split('T') : ['', ''];
  const submit = e => {
    e.preventDefault();
    const field = name => e.target.elements[name].value;
    const at = (day, time) => window.fromWall(Date.parse(`${day}T${time || '00:00'}Z`));
    const start = at(field('from'), field('from time'));
    const end = !field('to') ? null : field('to time') ? at(field('to'), field('to time')) : window.bucketEnd(at(field('to')), 86_400_000);
    if (start >= Math.min(end || Infinity, Date.now())) { setError(end && end <= start ? '"to" is not after "from"' : '"from" has not come yet'); return; }
    onChange(window.viewRange.between(start, end));
  };
  const fields = (name, ts) => (
    <span className="range-end">
      <label htmlFor={`range-${name}`}>{name}</label>
      <input id={`range-${name}`} name={name} type="date" required={name === 'from'} defaultValue={parts(ts)[0]} />
      <input name={`${name} time`} type="time" aria-label={`${name}, time`} defaultValue={parts(ts)[1].slice(0, 5)} />
    </span>
  );
  return (<>
    <button className={'pp-btn ' + (from ? 'on' : '')} aria-expanded={open} aria-controls="range-form" onClick={() => setOpen(!open)}>
      {from ? window.viewRange.label(active) : 'from … to'}</button>
    {open && (
      <form id="range-form" className="range-form" onSubmit={submit}>
        {fields('from', from)}{fields('to', to)}
        <button className="pp-btn">show</button>
        <span role="alert">{error}</span>
        <span>an empty "to" is now · longer than four days: whole hours</span>
      </form>
    )}
  </>);
}

function RangePicker({ active, onChange, freshness }) {
  return (
    <div className="project-picker" data-perf-region="range_picker" style={{ borderTop: '1px solid #2a2a4a' }}>
      <span style={{ color: '#9090b0', fontFamily: 'monospace', fontSize: 11, marginRight: 8 }}>range:</span>
      {Object.entries(window.viewRange.LABELS).map(([value, label]) => (
        <button
          key={value} aria-pressed={active === value}
          className={'pp-btn ' + (active === value ? 'on' : '')}
          onClick={() => onChange(value)}
        >{label}</button>
      ))}
      <ChosenRange key={active} active={active} onChange={onChange} />
      <FreshnessLine freshness={freshness} />
    </div>
  );
}

function ExportButton({ range, project }) {
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const onClick = async () => {
    if (busy) return;
    setBusy(true);
    setErr('');
    const url = `/api/export?range=${encodeURIComponent(range)}` +
      (project ? `&project=${encodeURIComponent(project)}` : '');
    try {
      const res = await fetch(url, { credentials: 'same-origin' });
      if (!res.ok) {
        let msg = `export failed (${res.status})`;
        try { const j = await res.json(); if (j && j.detail) msg = j.detail; } catch (_) {}
        setErr(msg);
        return;
      }
      const blob = await res.blob();
      const objUrl = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = objUrl;
      a.download = `${(BRAND.name || 'export')}_${project || 'all'}_${range.replace(/[^\w.-]/g, '-')}.png`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(objUrl);
    } catch (e) {
      setErr('export failed');
    } finally {
      setBusy(false);
    }
  };
  return (
    <span style={{ display: 'inline-flex', alignItems: 'center' }}>
      <button
        className="pp-btn"
        style={{ marginLeft: 12, opacity: busy ? 0.5 : 1 }}
        onClick={onClick}
        disabled={busy}
        title="Download a PNG of this dashboard for the current filters"
      >{busy ? 'rendering…' : 'Export PNG'}</button>
      {err && <span style={{ color: '#ff6b6b', fontSize: 11, marginLeft: 8 }}>{err}</span>}
    </span>
  );
}

// Navigation intersects startup features with guest/backend permissions.
function TopBar({ route, setRoute, isGuest, backendOn, range, project }) {
  return (
    <header className="topbar" data-perf-region="topbar">
      <div className="topbar-left">
        <div className="logo">
          <span className="logo-mark">{'>'}</span>
          <span className="logo-text">{(BRAND.name || '').toUpperCase()}</span>
          <span className="logo-sub">token usage audit{isGuest ? ' · guest' : ''}</span>
        </div>
      </div>
      <nav className="topnav">
        <button aria-current={route === 'dashboard' ? 'page' : undefined} className={'navbtn ' + (route === 'dashboard' ? 'on' : '')} onClick={() => setRoute('dashboard')}>Overview</button>
        {!isGuest && window.featureOn('sessions') && (
          <button aria-current={route === 'sessions' ? 'page' : undefined} className={'navbtn ' + (route === 'sessions' ? 'on' : '')} onClick={() => setRoute('sessions')}>Sessions</button>
        )}
        {backendOn && window.featureOn('cache') && (
          <button aria-current={route === 'cache' ? 'page' : undefined} className={'navbtn ' + (route === 'cache' ? 'on' : '')} onClick={() => setRoute('cache')}>Cache</button>
        )}
        {!isGuest && window.featureOn('inspector') && (
          <button aria-current={route === 'session' ? 'page' : undefined} className={'navbtn ' + (route === 'session' ? 'on' : '')} onClick={() => setRoute('session')}>Inspector</button>
        )}
      </nav>
      <div className="topbar-right">
        {backendOn && !isGuest && window.featureOn('export_png') && (
          <ExportButton range={range} project={project} />
        )}
        <a className="loadbtn logout-btn" href="/logout">Logout</a>
      </div>
    </header>
  );
}

window.ExportButton = ExportButton;
window.TopBar = TopBar;
window.RangePicker = RangePicker;
window.useFreshness = useFreshness;

window.inspectorEmptyGuidance = () => window.featureOn('sessions')
  ? 'Pick a session from the Sessions list to inspect its timeline, tool calls, and context growth.'
  : 'No transcript is currently open.';
