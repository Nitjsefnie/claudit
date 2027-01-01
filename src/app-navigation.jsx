var { useState, useEffect } = React;
const BRAND = window.BRAND || {};

window.RANGE_LABELS = { '1d': '24h', '7d': '7d', '30d': '30d', '90d': '90d', '365d': '1y', all: 'all' };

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
  if (!f) return <span className="freshness">{zone}</span>;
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

function RangePicker({ active, onChange, freshness }) {
  return (
    <div className="project-picker" data-perf-region="range_picker" style={{ borderTop: '1px solid #2a2a4a' }}>
      <span style={{ color: '#9090b0', fontFamily: 'monospace', fontSize: 11, marginRight: 8 }}>range:</span>
      {Object.entries(window.RANGE_LABELS).map(([value, label]) => (
        <button
          key={value} aria-pressed={active === value}
          className={'pp-btn ' + (active === value ? 'on' : '')}
          onClick={() => onChange(value)}
        >{label}</button>
      ))}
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
      a.download = `${(BRAND.name || 'export')}_${project || 'all'}_${range}.png`;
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
