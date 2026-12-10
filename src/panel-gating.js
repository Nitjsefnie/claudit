(function () {
  // Which of the four token panels to draw.
  // A panel whose series is zero in every bucket is noise: it occupies a
  // grid cell to say nothing. The backend already decided this and sent
  // `token_types`, so mirror that when it is present rather than
  // second-guessing it; the synthetic preview has no such list, so fall
  // back to summing the events.
  function tokenPanels(events, tokenTypes) {
    const live = tokenTypes
      ? new Set(tokenTypes)
      : new Set(['input_tokens', 'output_tokens', 'thinking_tokens', 'cache_5m_tokens',
                 'cache_1h_tokens', 'cache_unsplit_tokens', 'cache_read_tokens']
        .filter(f => {
          if (f === 'cache_unsplit_tokens') {
            return events.some(e => (e.cache_create || 0) - (e.ephemeral_5m || 0) - (e.ephemeral_1h || 0) > 0);
          }
          const key = { input_tokens: 'input_tokens', output_tokens: 'output_tokens',
                        thinking_tokens: 'thinking_tokens',
                        cache_5m_tokens: 'ephemeral_5m', cache_1h_tokens: 'ephemeral_1h',
                        cache_read_tokens: 'cache_read' }[f];
          return events.some(e => (e[key] || 0) !== 0);
        }));
    return {
      input: live.has('input_tokens'),
      output: live.has('output_tokens'),
      // Subset of output: its own panel, never part of `any` arithmetic
      // beyond deciding whether to draw it.
      thinking: live.has('thinking_tokens'),
      cacheCreate: ['cache_5m_tokens', 'cache_1h_tokens', 'cache_unsplit_tokens'].some(f => live.has(f)),
      // CacheTTLPanel plots only the 5m/1h halves, so unsplit writes stay off it.
      cacheTtl: live.has('cache_5m_tokens') || live.has('cache_1h_tokens'),
      cacheRead: live.has('cache_read_tokens'),
      any: live.size > 0,
    };
  }

  // Non-token series (churn, cost) carry no backend declaration, so the
  // same "all zero across the range" rule is applied here. A project that
  // never edits a file otherwise gets two permanently flat churn panels.
  function hasSeries(events, key) {
    return events.some(e => (e[key] || 0) !== 0);
  }

  // 30-min gap = new session; 5-hour gap = window boundary.
  function computeSessions(events) {
    if (!events.length) return { sessions: [], windowBoundaries: [] };
    const sorted = events.slice().sort((a, b) => a.ts - b.ts);
    const sessions = [];
    const windowBoundaries = [];
    let cur = { start: sorted[0].ts, end: sorted[0].ts, events: [sorted[0]] };
    for (let i = 1; i < sorted.length; i++) {
      const gap = sorted[i].ts - sorted[i - 1].ts;
      if (gap > 30 * 60 * 1000) {
        cur.end = sorted[i - 1].ts;
        sessions.push(cur);
        if (gap > 5 * 60 * 60 * 1000) {
          windowBoundaries.push((sorted[i].ts + sorted[i - 1].ts) / 2);
        }
        cur = { start: sorted[i].ts, end: sorted[i].ts, events: [sorted[i]] };
      } else {
        cur.events.push(sorted[i]);
        cur.end = sorted[i].ts;
      }
    }
    sessions.push(cur);
    return { sessions, windowBoundaries };
  }

  window.tokenPanels = tokenPanels;
  window.hasSeries = hasSeries;
  window.computeSessions = computeSessions;
})();