// Browser parser for the Codex rollout lane (backend/parse_codex.py), split
// out of src/parser-lanes.js, in SV-PARSER-SPEC lockstep. It emits the lane
// shapes parser-lanes.js documents, plus isReplay: true on a fork's replayed
// prefix, which src/record-dedup.js ranks below the parent's originals.

// The shared lane helpers, bound off window (parser-lanes.js loads first).
// Top-level var, NOT const: classic scripts share one global scope, where a
// const/let named like parser-lanes.js's function declarations is a
// SyntaxError that kills this file before its first statement runs.
// Guarded by tests/test_classic_script_scope.py.
var laneIsPlainObject = window.laneIsPlainObject;
var laneInt = window.laneInt;
var laneToIso = window.laneToIso;
var laneUsageMeta = window.laneUsageMeta;
var lanePairToolEvents = window.lanePairToolEvents;

// `exec` is the only custom tool; the api it calls is the useful name.
const LANE_CODEX_API_RE = /tools\.([A-Za-z_][A-Za-z_0-9]*)\s*\(/g;
// The cumulative counter's fields; all six are differenced so a duplicate
// snapshot is recognised by ALL of them failing to advance.
const LANE_CODEX_USAGE_KEYS = [
  'input_tokens', 'cached_input_tokens', 'cache_write_input_tokens',
  'output_tokens', 'reasoning_output_tokens', 'total_tokens',
];
const LANE_CODEX_FAILURE_HEADS = ['Script failed', 'collab spawn failed'];
// Injected context, not a prompt: a tagged block or AGENTS.md.
const LANE_CODEX_INJECTED_RE = /^\s*(?:<[A-Za-z][\w-]*[\s/>]|# AGENTS\.md instructions)/;

// A record keeps the model id the transcript names — the
// relabelling map and flagship fallback are gone (backend _codex_model):
// the only rewrites are spelling: lower case and the missing separator
// (gpt5.6-sol -> gpt-5.6-sol); an unpriced id surfaces as estimated_rate.
// A transcript naming no model keeps null — the backend refuses such a
// file outright; the browser has no ingest to fail loudly.
function laneCodexModel(raw) {
  const lowered = String(raw || '').trim().toLowerCase();
  if (!lowered) return null;
  return lowered.replace(/^gpt(?=[0-9.])/, 'gpt-');
}

// Flatten a *_call_output payload into one string (backend _codex_output_text).
function laneCodexOutputText(payload) {
  const out = payload.output;
  if (typeof out === 'string') return out;
  if (Array.isArray(out)) {
    const parts = [];
    for (const chunk of out) {
      if (laneIsPlainObject(chunk) && chunk.text) parts.push(String(chunk.text));
      else if (typeof chunk === 'string') parts.push(chunk);
    }
    return parts.join('\n');
  }
  return '';
}

// The text of a message's or item's `content` chunks.
function laneCodexContentText(content) {
  return (Array.isArray(content) ? content : [])
    .filter(chunk => laneIsPlainObject(chunk) && chunk.text)
    .map(chunk => String(chunk.text)).join('\n');
}

// Fill in the open turn's prompt: all its typed text, else the first
// response_item text that is not injected context.
function laneCodexPromptText(turn, text, typed) {
  if (!turn || !text.trim()) return;
  if (typed) turn.typed.push(text);
  else if (!turn.opener && !LANE_CODEX_INJECTED_RE.test(text)) turn.opener = text;
  turn.event.detail = turn.typed.join('\n\n') || turn.opener || turn.event.detail;
}

function parseLaneCodex(blob, opts) {
  const text = String(blob);
  const lines = text.split(/\r?\n/);
  const events = [];
  const meta = [];
  const fileKey = (opts && opts.fileKey) || '';

  // Cheap pre-scan (backend codex_fork.head_scan): the FIRST model this
  // file declares, in line order — the model in force where a fork cut,
  // the inherited settings, attributing the replayed prefix;
  // a file declaring none keeps null and the backend refuses it. Beside
  // it: whether the first session_meta names a parent thread
  // (forked_from_id — a forked rollout), and that first declaration's
  // line, the replay boundary — a fork's leading lines are its parent's
  // history journalled here, marked isReplay below.
  let firstDeclaredModel = null;
  let firstDeclaredLine = null;
  let isFork = false;
  let threadId = null;
  // One needle search keeps the per-line session_meta check off the
  // common non-fork path (backend codex_fork.head_scan).
  let forkSettled = !text.includes('"forked_from_id"');
  for (let ln = 0; ln < lines.length; ln++) {
    const line = lines[ln];
    if (!forkSettled && line.includes('"session_meta"')) {
      let sm = null;
      try { sm = JSON.parse(line); } catch { sm = null; }
      if (laneIsPlainObject(sm) && sm.type === 'session_meta') {
        // The FIRST session_meta decides (the parse loop's own head
        // rule); a non-meta line mentioning the needle just advances.
        const ffid = laneIsPlainObject(sm.payload) ? sm.payload.forked_from_id : null;
        // Mirrors backend _nonempty_str: any non-empty string, no trim.
        isFork = typeof ffid === 'string' && ffid !== '';
        if (isFork) threadId = sm.payload.id;
        forkSettled = true;
      }
    }
    if (firstDeclaredLine !== null) continue;
    if (!line.includes('"turn_context"') && !line.includes('"thread_settings_applied"')) continue;
    let obj;
    try { obj = JSON.parse(line); } catch { continue; }
    if (!laneIsPlainObject(obj)) continue;
    const payload = laneIsPlainObject(obj.payload) ? obj.payload : {};
    let name = null;
    if (obj.type === 'turn_context') name = payload.model;
    else if (payload.type === 'thread_settings_applied') {
      name = (laneIsPlainObject(payload.thread_settings) ? payload.thread_settings : {}).model;
    }
    if (name && firstDeclaredModel === null) {
      firstDeclaredModel = String(name);
      firstDeclaredLine = ln + 1;
    }
  }
  const st = {
    prevUsage: null,      // previous cumulative snapshot, for differencing
    searches: [], // { line, id } of each search since the last usage row
    forkLine: isFork && firstDeclaredLine !== null ? firstDeclaredLine : 0,
    threadId,
    webRunCalls: new Set(), // call_ids of booked web.run function calls
    // Model in force: opened as the file's first declared model (the
    // replayed fork prefix's attribution), then the latest
    // declaration wins.
    model: firstDeclaredModel,
    sessionId: null,
    lastRlKind: null,
    usageRecord: null,
    lastRecord: null,
    turnSeq: 0,
    openTurn: null,
  };

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (!line) continue;
    let obj;
    try { obj = JSON.parse(line); } catch { continue; }
    if (!laneIsPlainObject(obj)) continue;
    const payload = laneIsPlainObject(obj.payload) ? obj.payload : {};
    const tsIso = laneToIso(obj.timestamp);
    const lineNum = i + 1;

    const rtype = obj.type || '';
    if (rtype === 'event_msg') {
      const ptype = payload.type || '';
      if (ptype === 'token_count') {
        laneCodexRateLimit(st, meta, lineNum, tsIso, payload);
        laneCodexTokenCount(st, meta, fileKey, lineNum, tsIso, payload);
      } else if (ptype === 'task_started') {
        // Never blank: the turn views skip a blank prompt.
        const event = { line: lineNum, type: 'user_message', ts: tsIso, detail: '(no prompt text)' };
        events.push(event);
        st.openTurn = { seq: ++st.turnSeq, event, typed: [], opener: '' };
      } else if (ptype === 'task_complete' || ptype === 'turn_aborted') {
        st.openTurn = null;
      } else if (ptype === 'user_message') {
        laneCodexPromptText(st.openTurn, String(payload.message || ''), true);
      } else if (ptype === 'agent_message') {
        events.push({ line: lineNum, type: 'assistant_text', ts: tsIso, detail: String(payload.message || '') });
      } else if (ptype === 'thread_settings_applied') {
        // A settings-only model switch (backend _codex_rare_event).
        const settings = laneIsPlainObject(payload.thread_settings)
          ? payload.thread_settings : {};
        if (settings.model) st.model = String(settings.model);
      } else if (ptype === 'item_completed') {
        const item = laneIsPlainObject(payload.item) ? payload.item : {};
        if (item.type === 'AgentMessage') {
          events.push({ line: lineNum, type: 'assistant_text', ts: tsIso, detail: laneCodexContentText(item.content) });
        } else if (item.type === 'UserMessage') {
          laneCodexPromptText(st.openTurn, laneCodexContentText(item.content), true);
        }
      } else if (ptype === 'web_search_end') {
        // A standalone web.run search: counted when its id is a code-mode
        // exec- id or a booked web.run call's (backend _codex_rare_event).
        const callId = String(payload.call_id || '');
        if (callId.startsWith('exec-') || st.webRunCalls.has(callId)) laneCodexSearch(st, lineNum, callId);
      }
    } else if (rtype === 'response_item') {
      const ptype = payload.type || '';
      if (ptype === 'web_search_call') {
        laneCodexSearch(st, lineNum, payload.id);
      }
      if (ptype === 'custom_tool_call' || ptype === 'function_call') {
        let name;
        let toolInput;
        if (ptype === 'custom_tool_call') {
          const program = String(payload.input || '');
          LANE_CODEX_API_RE.lastIndex = 0;
          const apis = [];
          let m;
          while ((m = LANE_CODEX_API_RE.exec(program)) !== null) apis.push(m[1]);
          name = apis.length ? apis[0] : String(payload.name || '');
          toolInput = { _raw: program };
        } else {
          name = String(payload.name || '');
          if (payload.call_id && payload.namespace === 'web' && name === 'run') {
            st.webRunCalls.add(String(payload.call_id));
          }
          toolInput = laneIsPlainObject(payload.input) ? payload.input
            : (payload.input == null ? {} : { _raw: payload.input });
        }
        events.push({
          line: lineNum, type: 'tool_call', ts: tsIso,
          tool_name: name,
          tool_input: toolInput,
          tool_use_id: String(payload.call_id || ''),
        });
      } else if (ptype === 'custom_tool_call_output' || ptype === 'function_call_output') {
        const text = laneCodexOutputText(payload);
        const head = text ? text.split('\n', 1)[0] : '';
        events.push({
          line: lineNum, type: 'tool_result', ts: tsIso,
          tool_use_id: String(payload.call_id || ''),
          // No status field: failure is announced in the output's first line.
          is_error: LANE_CODEX_FAILURE_HEADS.some(h => head.startsWith(h)),
          detail: text,
        });
      } else if (ptype === 'agent_message' || (ptype === 'message' && payload.role === 'user')) {
        laneCodexPromptText(st.openTurn, laneCodexContentText(payload.content), false);
      }
    } else if (rtype === 'turn_context') {
      if (payload.model) st.model = String(payload.model);
    } else if (rtype === 'session_meta') {
      // First one wins: a rollout declares its own thread once, at the head.
      if (st.sessionId === null && payload.session_id) st.sessionId = String(payload.session_id);
    } else if (rtype === 'token_usage_record') {
      st.usageRecord = { lineNum, tsIso, payload };
    } else if (rtype === 'compacted' && st.usageRecord && st.usageRecord.lineNum === lineNum - 1) {
      laneCodexCompaction(st, meta, fileKey);
    }
  }

  // The replayed prefix: the fork's leading lines, before
  // its own first declaration, are the parent's history — isReplay marks
  // them, mirroring backend codex_fork.mark_replay, for the canonical
  // rank record-dedup.js applies in the multi-load mode.
  if (st.forkLine) {
    for (const e of meta) e.isReplay = e.line < st.forkLine;
    for (const e of events) e.isReplay = e.line < st.forkLine;
  }

  // The provider-neutral cache-write split, over this file's
  // assistant_usage entries in order — mirrors the backend's
  // resolve_cache_writes (SV-PARSER-SPEC). Applied BEFORE the cross-file
  // dedup below, since the backend derives per file.
  if (window.resolveCacheWrites) window.resolveCacheWrites(meta);

  // Cross-file record dedup: the lane's derived record
  // identities join the shared seenUuids map the way parser.js feeds the
  // Claude path's line uuids — decide per assistant_usage entry, then
  // this call's retraction drops the copies a standing winner outranks.
  // Without it a parent and its fork loaded together keep BOTH copies of
  // every replayed record and the Inspector double-counts replayed
  // history. The winner's model adoption itself stays DB-side: a lone
  // fork file has no parent to read, so its parse keeps the
  // fallback.
  const seenUuids = (opts && opts.seenUuids) || null;
  if (seenUuids && window.recordDedup) {
    const stamps = new Map();
    for (const m of meta) {
      if (m.type !== 'assistant_usage' || !m.uuid) continue;
      window.recordDedup.decide(seenUuids,
        { uuid: m.uuid, model: m.model, isReplay: m.isReplay === true },
        m.line, stamps);
    }
    window.recordDedup.retract(events, meta, stamps, seenUuids);
  }

  // Tool-call dedup: the replayed prefix replays the
  // parent's call_ids, so the same winner rule joins a shared seenToolIds
  // map keyed on tool_use_id — decide per tool_call (the call owns the
  // identity; results settle onto it in the DB), then this call's drop
  // splices the copies the standing winner outranks, tool_call and
  // tool_result events together, before lanePairToolEvents pairs the
  // survivors.
  const seenToolIds = (opts && opts.seenToolIds) || null;
  if (seenToolIds && window.recordDedup) {
    for (const e of events) {
      if (e.type === 'tool_call') window.recordDedup.decideTool(seenToolIds, e);
    }
    window.recordDedup.dropMaskedTools(events, seenToolIds);
  }

  lanePairToolEvents(events);
  return { events, meta };
}

// Book ONE billing record per real request (backend _codex_token_count,
// traps 1-4).
function laneCodexTokenCount(st, meta, fileKey, lineNum, tsIso, payload) {
  const info = laneIsPlainObject(payload.info) ? payload.info : {};
  const total = laneIsPlainObject(info.total_token_usage) ? info.total_token_usage : {};
  if (Object.keys(total).length === 0) return;
  const cumulative = {};
  for (const k of LANE_CODEX_USAGE_KEYS) cumulative[k] = laneInt(total[k]);
  if (st.prevUsage === null) {
    // Trap 1: the inherited baseline is the first snapshot minus the
    // request that produced it, so the parent's millions never enter.
    const last = laneIsPlainObject(info.last_token_usage) ? info.last_token_usage : {};
    st.prevUsage = {};
    for (const k of LANE_CODEX_USAGE_KEYS) {
      st.prevUsage[k] = cumulative[k] - laneInt(last[k]);
    }
  }
  const delta = {};
  for (const k of LANE_CODEX_USAGE_KEYS) delta[k] = cumulative[k] - st.prevUsage[k];
  st.prevUsage = cumulative;
  const repeated = LANE_CODEX_USAGE_KEYS.every(k => delta[k] <= 0);
  if (st.searches.length && st.forkLine && lineNum > st.forkLine) laneCodexSettleInheritedSearches(st, meta);
  if (repeated && !st.searches.length) return;
  const uuid = st.sessionId ? `${st.sessionId}:${cumulative.total_tokens}` : `${fileKey}:${lineNum}`;
  if (repeated) {
    laneCodexBillSearches(st, meta, lineNum, tsIso, uuid, delta);
  } else {
    laneCodexBook(st, meta, lineNum, tsIso, uuid, delta, st.searches.length || null);
  }
  st.searches = [];
}

function laneCodexSearch(st, line, searchId) {
  const own = st.forkLine && line > st.forkLine ? `${st.threadId}:${line}` : '';
  st.searches.push({ line, id: String(searchId || own) });
}

// Leave the parent's searches to its file (backend _codex_settle_inherited_searches).
function laneCodexSettleInheritedSearches(st, meta) {
  const own = st.searches.filter(search => search.line > st.forkLine);
  const inherited = st.searches.length - own.length;
  if (!inherited) return;
  const replayed = meta.filter(m => m.type === 'assistant_usage' && m.line < st.forkLine).pop();
  if (replayed) replayed.web_search_requests = (replayed.web_search_requests || 0) + inherited;
  st.searches = own;
}

// Bill searches no request followed (backend _codex_bill_searches).
function laneCodexBillSearches(st, meta, lineNum, tsIso, uuid, usage) {
  const joins = st.openTurn && st.lastRecord && st.forkLine
    && !(st.lastRecord.line < st.forkLine && lineNum > st.forkLine);
  const cut = joins ? st.openTurn.event.line : 0;
  for (const { line, id } of st.searches) {
    if (id && line > cut) {
      laneCodexBook(st, meta, line, tsIso, `${uuid}:${id}`, usage, 1);
      st.lastRecord.ctxTurn = null; // no context either
    } else if (st.lastRecord) {
      st.lastRecord.web_search_requests = (st.lastRecord.web_search_requests || 0) + 1;
    } else {
      laneCodexBook(st, meta, lineNum, tsIso, uuid, usage, 1);
    }
  }
}

// A compaction's own request (backend _codex_compaction).
function laneCodexCompaction(st, meta, fileKey) {
  const { lineNum, tsIso, payload } = st.usageRecord;
  const raw = laneIsPlainObject(payload.usage) ? payload.usage : {};
  if (Object.keys(raw).length === 0) return;
  const usage = {};
  for (const k of LANE_CODEX_USAGE_KEYS) usage[k] = laneInt(raw[k]);
  const responseId = payload.response_id;
  laneCodexBook(st, meta, lineNum, tsIso,
    st.sessionId && responseId ? `${st.sessionId}:${responseId}` : `${fileKey}:${lineNum}`,
    usage, null);
}

function laneCodexBook(st, meta, lineNum, tsIso, uuid, usage, webSearchRequests) {
  // Trap 3: cached and cache-write inputs are SUBSETS of input_tokens.
  const totalIn = Math.max(0, usage.input_tokens);
  const read = Math.max(0, usage.cached_input_tokens);
  const create = Math.max(0, usage.cache_write_input_tokens);
  const fresh = Math.max(0, totalIn - read - create);
  const output = Math.max(0, usage.output_tokens);
  const reasoning = Math.max(0, usage.reasoning_output_tokens);

  // The long-context meter is a property of the model's rate card, not of
  // the plan that served the request — every record is billed as if it
  // were an API call, so a subscription rollout above the
  // threshold bills the meter exactly as an API-key one does.
  const record = laneUsageMeta(
    lineNum, tsIso, uuid,
    laneCodexModel(st.model),
    fresh, create, read, output,
    totalIn > window.longContextThresholdFor(st.model),
    webSearchRequests,
  );
  record.thinking_tokens = reasoning;
  record.ctxTurn = st.openTurn ? st.openTurn.seq : null;
  meta.push(record);
  st.lastRecord = record;
}

// Book a rate-limit hit, if this token_count reports one (backend
// _codex_rate_limit). A condition spans many token_count events; only the
// first of a run books one.
function laneCodexRateLimit(st, meta, lineNum, tsIso, payload) {
  const rl = laneIsPlainObject(payload.rate_limits) ? payload.rate_limits : {};
  const kind = rl.rate_limit_reached_type;
  if (!kind && !rl.spend_control_reached) {
    st.lastRlKind = null;
    return;
  }
  const key = kind ? String(kind) : 'spend_control_reached';
  if (key === st.lastRlKind) return;
  st.lastRlKind = key;
  const primary = laneIsPlainObject(rl.primary) ? rl.primary : {};
  meta.push({
    line: lineNum, type: 'rate_limit', ts: tsIso,
    content: (
      `${key} (plan=${rl.plan_type}, `
      + `primary ${primary.used_percent}% of ${primary.window_minutes}m window)`
    ).slice(0, 500),
  });
}

window.parseLaneCodex = parseLaneCodex;
