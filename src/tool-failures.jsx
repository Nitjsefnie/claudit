// The failed calls under the Tool Error Rate chart, by tool and message. A guest's answer has none.
function ToolFailures({ body }) {
  const TH = window.dashboardTheme;
  if (!body || !body.failures || !body.failures.length) return null;
  const sum = key => body.buckets.reduce((n, b) => n + b[key], 0).toLocaleString('en-US');
  const cell = { padding: '4px 8px 4px 0', textAlign: 'left', verticalAlign: 'top', fontWeight: 400, overflowWrap: 'anywhere', borderTop: `1px solid ${TH.border}` };
  const widths = [52, 76, 'auto', 76];
  return (
    <div style={{ padding: '10px 14px', borderTop: `1px solid ${TH.border}`, order: 100, fontFamily: 'monospace', fontSize: 11, color: TH.text }}>
      <div style={{ marginBottom: 6 }}>failed calls: {sum('n_error')} of {sum('n_total')}</div>
      <table aria-label="Failed tool calls" style={{ width: '100%', tableLayout: 'fixed', borderCollapse: 'collapse' }}>
        <thead>
          <tr style={{ color: TH.textDim }}>
            {['n', 'tool', 'message', 'last'].map((name, i) => (
              <th key={name} scope="col" style={{ ...cell, width: widths[i], borderTop: 0 }}>{name}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {body.failures.map((f, i) => (
            <tr key={i}>
              <td style={cell}>{f.n.toLocaleString('en-US')}</td>
              <td style={cell}>{f.tool}</td>
              <td style={cell}>{f.message || 'no message stored'}</td>
              <td style={cell} title={window.fmtDate(f.last_ts, { full: true })}>{window.fmtAgo(Date.now() - Date.parse(f.last_ts))}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {body.failures_omitted > 0 && (
        <div style={{ color: TH.textDim, marginTop: 6 }}>{body.failures_omitted.toLocaleString('en-US')} more failed calls with other messages</div>
      )}
    </div>
  );
}

window.ToolFailures = ToolFailures;
