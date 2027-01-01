// Claude usage normalization shared by the browser parser.
// Mirrors backend/usage_calls.py and backend/parse.py's _merge_usage_max.
window.parserUsage = (() => {
  function asRecord(value) {
    return value && typeof value === 'object' && !Array.isArray(value)
      ? value : {};
  }

  const BILLED_DECLINES = ['bio', 'frontier_llm', 'reasoning_extraction'];

  // The summed usage of the request's own calls, and the calls of other
  // models: an advisor's, or those of one that declined.
  function ownUsage(usage, model) {
    const calls = usage && Array.isArray(usage.iterations)
      ? usage.iterations.filter((item) => item
        && typeof item === 'object' && !Array.isArray(item)) : [];
    if (calls.length === 0) return { usage, others: [] };
    const other = (call) => typeof call.model === 'string'
      && call.model !== '' && call.model !== model;
    const others = calls.filter(other);
    const iterations = calls.filter((call) => !other(call));
    const out = { ...usage, iterations };
    if (iterations.length === 0) return { usage: out, others };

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
    return { usage: out, others };
  }

  // usage_calls.add_searches
  function addSearches(asked, events) {
    const counts = new Map(events.filter((e) => e.type === 'tool_result')
      .map((e) => [e.tool_use_id, asRecord(e.toolUseResult).searchCount]));
    for (const [id, ev] of asked) {
      const count = counts.get(id);
      if (Number.isInteger(count) && count > 0) ev.web_search_requests = (ev.web_search_requests || 0) + count;
    }
  }

  // usage_calls.note_others
  function noteOthers(noted, key, ev, calls, content) {
    const { asked, billed } = noted.get(key) || { asked: { ...ev }, billed: new Set() };
    for (const block of Array.isArray(content) ? content : []) {
      const { type, trigger, from } = asRecord(block);
      if (type === 'fallback' && BILLED_DECLINES.includes(asRecord(trigger).category)) {
        billed.add(asRecord(from).model);
      }
    }
    noted.set(key, { asked, calls, billed });
  }

  // One usage entry per billed call of another model, on the first line from its own that no
  // other entry holds; ctxTurn null: its context is not the session's.
  function otherEntries(noted, taken) {
    const entries = [];
    for (const { asked, calls, billed } of noted.values()) {
      let { line } = asked;
      const answered = new Set(calls.filter((c) => c.output_tokens).map((c) => c.model));
      calls.forEach((usage, i) => {
        if (usage.type !== 'advisor_message' && !answered.has(usage.model)
            && !billed.has(usage.model)) return;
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

  return { ownUsage, addSearches, noteOthers, otherEntries, mergeUsageMax, searchRequests };
})();
