// The rows are (re)sorted biggest-value-first: the fold must keep the
// true top of the list, never the first-arriving rows.
// `count` and `sums` state the whole when `rows` is only its top.
window.agentListCaps = {
  capAgentRows(rows, maxVisible, { noun = 'roles', count = rows.length, sums = {} } = {}) {
    const sorted = [...rows].sort((a, b) => b.value - a.value);
    if (count <= Math.min(maxVisible, sorted.length)) {
      return { rows: sorted, hiddenCount: 0 };
    }
    const kept = sorted.slice(0, maxVisible - 1);
    const sum = (list, key) => list.reduce((a, r) => a + (r[key] || 0), 0);
    const hidden = sorted.slice(kept.length);
    const other = {
      label: `other (${count - kept.length} ${noun})`,
      value: sum(hidden, 'value'),
      requests: sum(hidden, 'requests'),
      isOther: true,
    };
    for (const key of Object.keys(sums)) {
      other[key] = Math.max(0, sums[key] - sum(kept, key));
    }
    return { rows: kept.concat([other]), hiddenCount: count - kept.length };
  },
};
