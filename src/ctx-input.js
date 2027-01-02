// Per-call context-window size. Mirrors backend/ctx_input.py.
// When usage.iterations has >1 entries (advisor()/sub-agent fan-out), the
// top-level fresh+create+read is the BILLING sum across iterations, not
// the peak single-call window.
// For context-growth views we want the peak: max-of-iteration-totals.
// Lives in its own file (loaded by public/index.html) so every consumer —
// the dashboard projection and the Inspector's turn stats — reaches it
// regardless of which parse path produced the trace.
function usageCtxInput(u) {
  if (!u) return 0;
  const raw = u.iterations;
  // Mirror backend json_shape.dict_list: only object entries count, so a
  // malformed entry (null, array, scalar) is skipped rather than thrown on.
  const iters = Array.isArray(raw)
    ? raw.filter((it) => it && typeof it === 'object' && !Array.isArray(it))
    : [];
  if (iters.length > 1) {
    let peak = 0;
    for (const it of iters) {
      const t = (it.input_tokens || 0)
              + (it.cache_creation_input_tokens || 0)
              + (it.cache_read_input_tokens || 0);
      if (t > peak) peak = t;
    }
    return peak;
  }
  return (u.input_tokens || 0)
       + (u.cache_creation_input_tokens || 0)
       + (u.cache_read_input_tokens || 0);
}
window.usageCtxInput = usageCtxInput;

// Turn-stats algorithm (the ctx_turns rule of SV-PARSER-SPEC):
//   1. Walk user-text boundaries and usage records in line order.
//   2. Non-empty user text is a turn boundary (tool_result-only messages
//      don't count), as is a change of a lane usage's ctxTurn; a null
//      ctxTurn is in no turn.
//   3. Usage before the first boundary forms a leading turn.
//   4. A turn's context size is its LAST assistant_usage record's
//      input + cache_create + cache_read.
//   5. Skip a fork's copies; drop turns with zero or implausible context (API refusals / interrupts
//      or cumulative counters above MAX_PLAUSIBLE_CTX).

function computeTurnStats(tx) {
  const allLines = [];
  // One line-ordered list of user-text boundaries and usage records.
  for (const e of tx.events) {
    if (e.type === 'user_message' && !e.isReplay && typeof e.detail === 'string' && e.detail.trim()) {
      // Skip likely tool_result-passthrough wrappers — those come through
      // pushUserContent as type:tool_result, not user_message, so a
      // user_message here always represents a prompt.
      allLines.push({ kind: 'user_text', line: e.line, ts: e.ts });
    }
  }
  for (const m of tx.meta) {
    if (m.type === 'assistant_usage' && !m.isReplay) {
      allLines.push({
        kind: 'usage',
        line: m.line,
        ts: m.ts,
        usage: m.usage,
        model: m.model,
        ctxTurn: m.ctxTurn,
      });
    }
  }
  allLines.sort((a, b) => a.line - b.line);

  const turns = [];
  // Usage before the first user prompt belongs to a leading turn. Leaving an
  // empty turn here has no effect when the file starts with a user prompt.
  let cur = { startLine: null, startTs: null, usages: [] };
  for (const item of allLines) {
    if (item.kind === 'user_text') {
      if (cur && cur.usages.length) turns.push(cur);
      cur = { startLine: item.line, startTs: item.ts, usages: [] };
    } else if (item.kind === 'usage' && item.ctxTurn !== null) {
      const prev = cur.usages[cur.usages.length - 1];
      if (prev && item.ctxTurn !== prev.ctxTurn) {
        turns.push(cur);
        cur = { startLine: item.line, startTs: item.ts, usages: [] };
      }
      cur.usages.push(item);
    }
  }
  if (cur && cur.usages.length) turns.push(cur);

  const rows = [];
  let prevInput = null;
  for (let i = 0; i < turns.length; i++) {
    const t = turns[i];
    const last = t.usages[t.usages.length - 1];
    const u = last.usage || {};
    const inp = u.input_tokens || 0;
    const cc = u.cache_creation_input_tokens || 0;
    const cr = u.cache_read_input_tokens || 0;
    const out = u.output_tokens || 0;
    // Peak per-call context — max-of-iteration-totals when the turn
    // fanned out via advisor()/sub-agent; otherwise the top-level sum.
    // Top-level inp/cc/cr stay as billing sums for the breakdown columns.
    const ctx = window.usageCtxInput(u);
    if (ctx <= 0 || ctx > window.MAX_PLAUSIBLE_CTX) continue;
    const delta = prevInput !== null ? ctx - prevInput : null;
    rows.push({
      turnNum: rows.length + 1,
      line: last.line,
      ts: last.ts,
      model: last.model,
      input: inp,
      cacheCreate: cc,
      cacheRead: cr,
      output: out,
      ctx,
      delta,
    });
    prevInput = ctx;
  }
  return rows;
}

window.computeTurnStats = computeTurnStats;
