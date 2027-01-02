// The browser's half of SV-CANONICAL-FLAG, for files parsed through one `seenUuids`.
//
// `seen` maps a uuid to its standing copy's rank, LOWER WINS, as recompute_canonical
// orders by <replay-last>, <unattributed-last>, <subagent-last>, file_key, line_num.
// Arrival order stands in for the files' ranks, so a tie keeps the standing copy. A copy whose rank loses
// to the final verdict is masked: `retract` drops those of its own parse, and a
// caller that joins several files' outputs calls `dropMasked` for the rest.
(function () {
  'use strict';
  function isAttributed(model) {
    return typeof model === 'string' && model
      && model !== 'unknown' && model !== '(unknown)'
      && model !== '<synthetic>';
  }
  function modelOf(obj) {
    const msg = obj.message;
    if (msg && typeof msg === 'object' && typeof msg.model === 'string') {
      return msg.model;
    }
    return typeof obj.model === 'string' ? obj.model : null;
  }

  // _REPLAY_LAST, then _UNATTRIBUTED, of ingest_rollup_state.py.
  function rankOf(obj) {
    return (obj.isReplay === true ? 2 : 0) + (isAttributed(modelOf(obj)) ? 0 : 1);
  }

  window.recordDedup = {
    decide: function (seen, obj, line, stamps) {
      if (!seen || typeof obj.uuid !== 'string' || !obj.uuid) return 'keep';
      const prev = seen.get(obj.uuid);
      const rank = rankOf(obj);
      if (prev !== undefined && rank >= prev) return 'skip';
      seen.set(obj.uuid, rank);
      if (stamps) {
        const msg = obj.message;
        const mid = (msg && typeof msg === 'object'
                     && typeof msg.id === 'string' && msg.id) ? msg.id : '';
        stamps.set(line, { uuid: obj.uuid, model: modelOf(obj),
          isReplay: obj.isReplay === true,
          // parser.js's merge key
          req: obj.requestId || (mid ? 'msg:' + mid : '') });
      }
      return 'keep';
    },

    // Drops the masked entries and stamps the others with their line's uuid and model:
    // after concatenation a line number no longer names one line.
    retract: function (events, meta, stamps, seen) {
      for (const list of [events, meta]) {
        for (let k = list.length - 1; k >= 0; k--) {
          const e = list[k];
          if (!e) continue;
          let s = stamps.get(e.line);
          if (e.type === 'assistant_usage' && maskedBy(seen, s) && s.req) {
            // A requestId merge put a surviving line's usage into this entry: it moves to a
            // surviving line of the same key, its own uuid's first, and is never dropped.
            let same = null, any = null;
            for (const [L, t] of stamps) {
              if (L <= e.line || t.req !== s.req || maskedBy(seen, t)) {
                continue;
              }
              if (t.uuid === s.uuid) same = L;
              any = L;
            }
            const to = same !== null ? same : any;
            if (to !== null) {
              const t = stamps.get(to);
              e.line = to; e.uuid = t.uuid; e.model = t.model; s = t;
            }
          }
          if (maskedBy(seen, s)) { list.splice(k, 1); continue; }
          // meta keeps its own model, which may be the fallback's
          if (s) { if (e.uuid === undefined) e.uuid = s.uuid;
                   if (e.model === undefined) e.model = s.model; }
        }
      }
    },

    // An entry without a uuid, or whose uuid `seen` lacks, was never deduped and stays.
    dropMasked: function (list, seen) {
      for (let k = list.length - 1; k >= 0; k--) {
        const e = list[k];
        if (e && maskedBy(seen, e)) list.splice(k, 1);
      }
      return list;
    },

    // A compaction sidecar replays the main file's tool_use blocks under new line uuids,
    // so the id decides. Claude marks no replays and tool events carry no model: every
    // copy ties and the first loaded wins. A tool_use id is unique within a transcript,
    // so the splice never meets the id's winner.
    dedupToolCalls: function (events, seen) {
      const masked = new Set();
      for (const e of events) {
        if ((e.type === 'tool_call' || e.type === 'agent_spawn')
            && this.decideTool(seen, e) === 'skip') masked.add(e.tool_use_id);
      }
      for (let k = events.length - 1; k >= 0; k--) {
        const e = events[k];
        if (e && masked.has(e.tool_use_id)) events.splice(k, 1);
      }
      return events;
    },

    // As ingest_rollup_state.py's PARTITION BY tool_use_id. Only a call decides: its
    // result goes by the same id, in dropMaskedTools.
    decideTool: function (seen, obj) {
      if (!seen) return 'keep';
      const id = obj.tool_use_id;
      if (typeof id !== 'string' || !id) return 'keep';
      const prev = seen.get(id);
      const rank = rankOf(obj);
      if (prev !== undefined && rank >= prev) return 'skip';
      seen.set(id, rank);
      return 'keep';
    },

    // Tool events carry no model, so only the replay flag separates two copies.
    dropMaskedTools: function (list, seen) {
      for (let k = list.length - 1; k >= 0; k--) {
        const e = list[k];
        if (e && typeof e.tool_use_id === 'string' && e.tool_use_id
            && seen.get(e.tool_use_id) !== undefined
            && rankOf(e) > seen.get(e.tool_use_id)) list.splice(k, 1);
      }
      return list;
    },
  };

  function maskedBy(seen, e) {
    return !!e && !!e.uuid && seen.get(e.uuid) !== undefined
      && rankOf(e) > seen.get(e.uuid);
  }
})();
