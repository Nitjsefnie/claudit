// Claude usage normalization shared by the browser parser.
// Mirrors backend/usage_calls.py and backend/parse.py's _merge_usage_max.
window.parserUsage = (() => {
  function asRecord(value) {
    return value && typeof value === 'object' && !Array.isArray(value)
      ? value : {};
  }

  // The summed usage of the request's own calls, and the calls another model
  // answered as its advisor.
  function ownUsage(usage, model) {
    const calls = usage && Array.isArray(usage.iterations)
      ? usage.iterations.filter((item) => item
        && typeof item === 'object' && !Array.isArray(item)) : [];
    if (calls.length === 0) return { usage, advisors: [] };
    const advised = (call) => call.type === 'advisor_message'
      && typeof call.model === 'string' && call.model !== '' && call.model !== model;
    const advisors = calls.filter(advised);
    const iterations = calls.filter((call) => !advised(call));
    const out = { ...usage, iterations };
    if (iterations.length === 0) return { usage: out, advisors };

    for (const key of [
      'input_tokens', 'cache_creation_input_tokens',
      'cache_read_input_tokens', 'output_tokens',
    ]) {
      out[key] = iterations.reduce(
        (total, iteration) => total + (iteration[key] || 0), 0);
    }
    for (const key of ['cache_creation', 'server_tool_use']) {
      const merged = {};
      for (const iteration of iterations) {
        for (const [name, value] of Object.entries(asRecord(iteration[key]))) {
          if (!Number.isInteger(value) && typeof value !== 'boolean') continue;
          merged[name] = (merged[name] || 0) + Number(value);
        }
      }
      if (Object.keys(merged).length) out[key] = merged;
    }
    return { usage: out, advisors };
  }

  // One usage entry per advisor call, on the first line from its own that no
  // other entry holds; ctxTurn null: its context is not the session's.
  function advisorEntries(advised, taken) {
    const entries = [];
    for (const { asked, calls } of advised.values()) {
      let { line } = asked;
      calls.forEach((usage, i) => {
        while (taken.has(line)) line++;
        taken.add(line);
        entries.push({
          ...asked, line, model: usage.model, usage, ctxTurn: null,
          uuid: asked.uuid ? `${asked.uuid}:${i + 1}` : '',
          long_context: window.longContextFlagFor(usage.model, usage),
          web_search_requests: searchRequests(usage),
          cache_write: usage.cache_creation_input_tokens || 0,
        });
      });
    }
    return entries;
  }

  function mergeUsageMax(existing, incoming) {
    if (existing == null) return incoming;
    if (incoming == null) return existing;
    if (typeof existing === 'number' && typeof incoming === 'number') {
      return Math.max(existing, incoming);
    }
    if (typeof existing === 'object' && typeof incoming === 'object'
        && !Array.isArray(existing) && !Array.isArray(incoming)) {
      const out = { ...existing };
      for (const key of Object.keys(incoming)) {
        out[key] = (key in out)
          ? mergeUsageMax(out[key], incoming[key]) : incoming[key];
      }
      return out;
    }
    return existing;
  }

  function searchRequests(usage) {
    const iterations = Array.isArray(usage.iterations)
      ? usage.iterations.filter((item) => item && typeof item === 'object'
        && !Array.isArray(item)) : [];
    let nestedServerUsage = false;
    let total = 0;
    let found = false;
    for (const source of iterations) {
      const server = source.server_tool_use;
      if (!server || typeof server !== 'object' || Array.isArray(server)) {
        continue;
      }
      for (const [key, value] of Object.entries(server)) {
        if (!Number.isInteger(value) && typeof value !== 'boolean') continue;
        nestedServerUsage = true;
        if (key === 'web_search_requests') {
          total += typeof value === 'boolean' ? Number(value) : value;
          found = true;
        }
      }
    }
    if (iterations.length && nestedServerUsage) {
      return found && total >= 0 ? total : null;
    }
    const server = usage.server_tool_use;
    const count = server && typeof server === 'object'
      ? server.web_search_requests : null;
    if (Number.isInteger(count) && count >= 0) return count;
    return found ? total : null;
  }

  return { ownUsage, advisorEntries, mergeUsageMax, searchRequests };
})();
