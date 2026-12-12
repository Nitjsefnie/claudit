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
      .catch(err => console.error('context-impact fetch failed', err)));
  }, [project, range, nonce]);

  const files = (body && body.rows) || [];
  const tokens = v => window.humanFmt(v);
  const parts = r => [
    ['read token-requests', tokens(r.read), IMPACT_READ],
    ['instruction token-requests', tokens(r.instruction), IMPACT_INSTRUCTION],
    ['total token-requests', tokens(r.value)],
  ];
  const bars = files.map(f => {
    const row = {
      label: body.project ? f.path : `${f.project_name}: ${f.path}`,
      value: f.total_token_requests,
      read: f.read_token_requests,
      instruction: f.instruction_token_requests,
      clipStart: true,
    };
    const [read, instruction, total] = parts(row);
    row.tip = [
      ['project', f.project_name],
      ['read calls', f.read_calls.toLocaleString('en-US')],
      ['characters read', Math.round(f.read_chars).toLocaleString('en-US')],
      read,
      ['requests that loaded it', f.instruction_requests.toLocaleString('en-US')],
      instruction, total,
    ];
    return row;
  });
  const cap = maxVisible => window.agentListCaps.capAgentRows(bars, maxVisible, body ? {
    noun: 'files', count: body.n_files, sums: {
      value: body.read_token_requests + body.instruction_token_requests,
      read: body.read_token_requests,
      instruction: body.instruction_token_requests,
    },
  } : {});
  const collapsed = cap(IMPACT_VISIBLE);
  const rows = (expanded ? cap(Infinity) : collapsed).rows.map(r => ({
    ...r, tip: r.tip || parts(r), color: r.value > 0 ? undefined : 'var(--muted)',
    segments: [{ value: r.read, color: IMPACT_READ }, { value: r.instruction, color: IMPACT_INSTRUCTION }]
      .filter(s => s.value > 0),
  }));
  const share = v => (body.input_tokens > 0 ? v / body.input_tokens * 100 : 0).toFixed(1);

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
        <span style={{ flex: '1 1 260px', minWidth: 0 }}>
          token-requests = characters / 3.5 × requests carrying them, an estimate · range in whole days
          · images and PDFs excluded · no instruction rows from transcripts without an instructions attachment
          · a transcript begun before the range counts its instruction files, not its earlier reads
        </span>
        {collapsed.hiddenCount > 0 && (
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
          fmt={r => `${tokens(r.value)} (${share(r.value)}%)`} />
        {body && !files.length && (
          <div style={{ padding: 16, color: 'var(--muted)', fontFamily: 'var(--mono)', fontSize: 12 }}>
            no reads or instruction files in this range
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
