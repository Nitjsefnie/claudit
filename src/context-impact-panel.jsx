// Which files cost the most context: /api/context-impact's largest rows,
// each bar split into what reading the file cost and what loading it as
// an instruction file cost.
const IMPACT_READ = 'oklch(0.70 0.17 250)';
const IMPACT_INSTRUCTION = 'oklch(0.80 0.16 70)';
const IMPACT_VISIBLE = 8;
// The figure CostByAgentPanel declares: HBar's svg at the cap, plus headroom.
const IMPACT_MAX_H = 50 + IMPACT_VISIBLE * 36 + 26;

function ContextImpactPanel({ project, range, nonce }) {
  const [body, setBody] = React.useState(null);
  const [expanded, setExpanded] = React.useState(false);

  React.useEffect(() => {
    const q = project ? `&project=${encodeURIComponent(project)}` : '';
    return window.dashboardFetch.whenSettled(() => fetch(`/api/context-impact?range=${range || 'all'}${q}`, { credentials: 'same-origin' })
      .then(r => { if (!r.ok) throw new Error(`HTTP ${r.status}`); return r.json(); })
      .then(setBody)
      .catch(err => { setBody(null); console.error('context-impact fetch failed', err); }));
  }, [project, range, nonce]);

  const files = (body && body.rows) || [];
  const shown = files.slice(0, expanded ? files.length : IMPACT_VISIBLE);
  const tokens = v => window.humanFmt(v);
  const count = v => Math.round(v).toLocaleString('en-US');
  const percent = (part, whole) => `${(part / whole * 100).toFixed(part / whole < 0.1 ? 2 : 1)}%`;
  const withShare = v => tokens(v) + (body.input_tokens > 0 ? ` ${percent(v, body.input_tokens)}` : '');
  const rows = shown.map(f => ({
    label: body.project ? f.path : `${f.project_name}: ${f.path}`,
    value: f.total_token_requests,
    clipStart: true,
    color: !f.total_token_requests ? 'var(--muted)'
      : f.read_token_requests < f.instruction_token_requests ? IMPACT_INSTRUCTION : IMPACT_READ,
    segments: [
      { value: f.read_token_requests, color: IMPACT_READ },
      { value: f.instruction_token_requests, color: IMPACT_INSTRUCTION },
    ].filter(s => s.value > 0),
    tip: [
      ['project', f.project_name],
      ['read calls', count(f.read_calls)],
      ['characters read', count(f.read_chars)],
      ['read token-requests', tokens(f.read_token_requests), IMPACT_READ],
      ['requests that loaded it', count(f.instruction_requests)],
      ['instruction token-requests', tokens(f.instruction_token_requests), IMPACT_INSTRUCTION],
      ['total token-requests', withShare(f.total_token_requests)],
    ],
  }));

  const facts = [];
  if (files.length) {
    const { n_files: n, input_tokens: input, read_token_requests: read, instruction_token_requests: instruction } = body;
    const top = n > rows.length;
    const every = n === 1 ? '1 file' : `all ${top ? '' : `${count(n)} `}files`;
    if (top) {
      facts.push(`top ${rows.length} of ${count(n)} files` + (read + instruction > 0
        ? ` carry ${percent(rows.reduce((a, r) => a + r.value, 0), read + instruction)} of the impact` : ''));
    }
    if (input > 0) {
      facts.push(`${every}: reads ${percent(read, input)}, instruction files ${percent(instruction, input)} of input`);
    } else if (!top) facts.push(every);
  }

  return (
    <div data-max-h={IMPACT_MAX_H} style={{
      background: 'var(--bg-card)', border: '1px solid var(--border)',
      borderRadius: 4, display: 'flex', flexDirection: 'column',
    }}>
      <div style={{
        display: 'flex', flexWrap: 'wrap', alignItems: 'center', justifyContent: 'space-between',
        gap: 8, padding: '8px 14px 0',
        fontFamily: 'var(--mono)', fontSize: 11, color: 'var(--muted)',
      }}>
        <div style={{ flex: '1 1 260px', minWidth: 0 }}>
          {facts.length > 0 && <div style={{ color: 'var(--fg)', marginBottom: 2 }}>{facts.join(' · ')}</div>}
          token-requests = characters / 3.5 × requests carrying them, an estimate · range in whole days
          · only Claude Code transcripts are counted, shares are of all input · images and PDFs excluded
          · no instruction rows from transcripts without an instructions attachment
          · a transcript begun before the range counts its instruction files, not its earlier reads
        </div>
        {files.length > IMPACT_VISIBLE && (
          <button onClick={() => setExpanded(x => !x)} style={{
            background: 'var(--panel-2)', color: 'var(--fg)',
            border: '1px solid var(--border)', borderRadius: 4,
            padding: '3px 6px', fontFamily: 'var(--mono)', fontSize: 11,
            cursor: 'pointer',
          }}>
            {expanded ? 'show fewer' : `${body.n_files > files.length ? 'top' : 'all'} ${files.length} files`}
          </button>
        )}
      </div>
      <div style={{ padding: '0 8px 8px' }}>
        <window.HBar
          embedded
          title="Context Impact by File"
          rows={rows}
          fmt={r => withShare(r.value)} />
        {body && !files.length && (
          <div style={{ padding: 16, color: 'var(--muted)', fontFamily: 'var(--mono)', fontSize: 12 }}>
            no reads or instruction files in this range · only Claude Code transcripts are counted
          </div>
        )}
      </div>
      {files.length > 0 && (
        <div data-role="legend" style={{
          padding: '8px 14px', borderTop: '1px solid var(--border)',
          display: 'flex', flexWrap: 'wrap', gap: '4px 14px',
          fontFamily: 'var(--mono)', fontSize: 11, color: 'var(--fg)',
        }}>
          {[['read', IMPACT_READ], ['loaded as an instruction file', IMPACT_INSTRUCTION]].map(([name, color]) => (
            <span key={name} style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
              <span style={{ width: 10, height: 10, background: color, opacity: 0.85 }} />
              {name}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}

window.ContextImpactPanel = ContextImpactPanel;
