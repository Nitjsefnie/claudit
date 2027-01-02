// Browser parser for Codex rollouts, in lockstep with backend/parse_codex.py
// (SV-PARSER-SPEC). isReplay marks what a fork repeats; src/record-dedup.js ranks
// it below the parent's originals.

// var, not const: classic scripts share one scope, where a const named like a
// function of parser-lanes.js, which loads first, is a SyntaxError.
var laneIsPlainObject = window.laneIsPlainObject;
var laneInt = window.laneInt;
var laneToIso = window.laneToIso;
var laneUsageMeta = window.laneUsageMeta;
var lanePairToolEvents = window.lanePairToolEvents;

// `exec` is the only custom tool; the api it calls is the useful name.
const LANE_CODEX_API_RE = /tools\.([A-Za-z_][A-Za-z_0-9]*)\s*\(/g;
// total_tokens last (backend _CODEX_USAGE_KEYS)
const LANE_CODEX_USAGE_KEYS = [
  'input_tokens', 'cached_input_tokens', 'cache_write_input_tokens',
  'output_tokens', 'reasoning_output_tokens', 'total_tokens',
];
const LANE_CODEX_FAILURE_HEADS = ['Script failed', 'collab spawn failed'];
// Injected context, not a prompt: a tagged block or AGENTS.md.
const LANE_CODEX_INJECTED_RE = /^\s*(?:<[A-Za-z][\w-]*[\s/>]|# AGENTS\.md instructions)/;

// Only the spelling changes (gpt5.6-sol -> gpt-5.6-sol), as in the backend's
// _codex_model. Without a model it is null; the backend refuses such a file.
function laneCodexModel(raw) {
  const lowered = String(raw || '').trim().toLowerCase();
  if (!lowered) return null;
  return lowered.replace(/^gpt(?=[0-9.])/, 'gpt-');
}

// Backend _codex_output_text.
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

function laneCodexContentText(content) {
  return (Array.isArray(content) ? content : [])
    .filter(chunk => laneIsPlainObject(chunk) && chunk.text)
    .map(chunk => String(chunk.text)).join('\n');
}

// The prompt is all typed text, else the first response_item text that is not injected.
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

  // Records before the first declaration take its model (backend codex_fork.head_scan).
  let firstDeclaredModel = null;
  for (const line of lines) {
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
    if (name) {
      firstDeclaredModel = String(name);
      break;
    }
  }
  const st = {
    prevUsage: null,      // previous cumulative snapshot, for differencing
    searches: [], // { line, id } of each search since the last usage row
    threadSeen: false,
    threadId: '',
    based: false, // names a history_base
    recordsUsage: false, // its Codex writes a token_usage_record per answered request
    owner: '', // the thread whose requests the lines hold
    lineage: [], // { created, id } of a fork's threads yet to start, youngest first
    forkLine: 0, // a fork's first own line, Infinity until it comes
    undated: !text.includes('"started_at"'),
    webRunCalls: new Set(), // call_ids of booked web.run function calls
    calls: new Map(), // by id: { program, since, until: null while it waits for its output, failed, result }
    model: firstDeclaredModel,
    serviceTier: null, // null at the standard rate
    sessionId: null,
    lastRlKind: null,
    usageRecord: null,
    cut: [], // usages booked without a token_count since the last one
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
        laneCodexTokenCount(st, meta, fileKey, lineNum, tsIso, payload, lines);
      } else if (ptype === 'task_started') {
        laneCodexBookCut(st, meta, fileKey);
        laneCodexNoteTask(st, lineNum, payload.started_at);
        for (const call of st.calls.values()) call.until ??= (Date.parse(tsIso) || 0);
        // Never blank: the turn views skip a blank prompt.
        const event = { line: lineNum, type: 'user_message', ts: tsIso, detail: '(no prompt text)' };
        events.push(event);
        st.openTurn = { seq: ++st.turnSeq, event, typed: [], opener: '' };
      } else if (ptype === 'task_complete' || ptype === 'turn_aborted') {
        laneCodexBookCut(st, meta, fileKey);
        st.openTurn = null;
      } else if (ptype === 'user_message') {
        laneCodexPromptText(st.openTurn, String(payload.message || ''), true);
      } else if (ptype === 'agent_message') {
        events.push({ line: lineNum, type: 'assistant_text', ts: tsIso, detail: String(payload.message || '') });
      } else if (ptype === 'thread_settings_applied') {
        // a model switch without a turn_context (backend _codex_rare_event)
        const settings = laneIsPlainObject(payload.thread_settings) ? payload.thread_settings : {};
        const tier = laneCodexString(settings.service_tier);
        st.serviceTier = tier && tier !== 'default' ? tier : null;
        laneCodexDeclaredModel(st, lineNum, settings.model);
      } else if (ptype === 'item_completed') {
        const item = laneIsPlainObject(payload.item) ? payload.item : {};
        if (item.type === 'CommandExecution') {
          laneCodexCommand(st, item, payload.started_at_ms);
        } else if (item.type === 'AgentMessage') {
          events.push({ line: lineNum, type: 'assistant_text', ts: tsIso, detail: laneCodexContentText(item.content) });
        } else if (item.type === 'UserMessage') {
          laneCodexPromptText(st.openTurn, laneCodexContentText(item.content), true);
        }
      } else if (ptype === 'web_search_end') {
        // A standalone web.run search has a code-mode exec- id or a booked web.run call's.
        const callId = String(payload.call_id || '');
        if (callId.startsWith('exec-') || st.webRunCalls.has(callId)) laneCodexSearch(st, lineNum, callId, payload.action);
      }
    } else if (rtype === 'response_item') {
      const ptype = payload.type || '';
      if (ptype === 'web_search_call') {
        laneCodexSearch(st, lineNum, payload.id, payload.action);
      }
      if (ptype === 'custom_tool_call' || ptype === 'function_call') {
        let name, toolInput;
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
          if (payload.call_id && payload.namespace === 'web' && name === 'run') st.webRunCalls.add(String(payload.call_id));
          toolInput = laneIsPlainObject(payload.input) ? payload.input : (payload.input == null ? {} : { _raw: payload.input });
        }
        st.calls.set(String(payload.call_id || ''), {
          program: String((ptype === 'custom_tool_call' ? payload.input : payload.arguments) || ''), since: (Date.parse(tsIso) || 0), until: null });
        events.push({
          line: lineNum, type: 'tool_call', ts: tsIso,
          tool_name: name,
          tool_input: toolInput,
          tool_use_id: String(payload.call_id || ''),
        });
      } else if (ptype === 'custom_tool_call_output' || ptype === 'function_call_output') {
        const text = laneCodexOutputText(payload), callId = String(payload.call_id || '');
        const head = text ? text.split('\n', 1)[0] : '';
        const call = st.calls.get(callId) || {};
        call.until ??= (Date.parse(tsIso) || 0);
        call.result = {
          line: lineNum, type: 'tool_result', ts: tsIso,
          tool_use_id: callId,
          // No status field: a failure is in the output's first line or a command's item.
          is_error: !!call.failed || LANE_CODEX_FAILURE_HEADS.some(h => head.startsWith(h)),
          detail: text,
        };
        events.push(call.result);
      } else if (ptype === 'agent_message' || (ptype === 'message' && payload.role === 'user')) {
        laneCodexPromptText(st.openTurn, laneCodexContentText(payload.content), false);
      }
    } else if (rtype === 'turn_context') {
      laneCodexDeclaredModel(st, lineNum, payload.model);
    } else if (rtype === 'session_meta') {
      // First one wins: a later one belongs to a replayed ancestor.
      if (st.sessionId === null && payload.session_id) st.sessionId = String(payload.session_id);
      laneCodexNoteThread(st, payload);
    } else if (rtype === 'token_usage_record') {
      laneCodexBookCut(st, meta, fileKey);
      st.usageRecord = { lineNum, tsIso, payload, model: st.model, serviceTier: st.serviceTier };
    } else if (rtype === 'compacted' && st.usageRecord && st.usageRecord.lineNum === lineNum - 1) {
      laneCodexBookUsageRecord(st, meta, fileKey, null);
    }
  }
  laneCodexBookCut(st, meta, fileKey);

  // Backend codex_fork.mark_replay: record-dedup.js ranks these copies last.
  if (st.forkLine) {
    for (const e of meta) e.isReplay = e.line < st.forkLine;
    for (const e of events) e.isReplay = e.line < st.forkLine && e !== st.ownPrompt;
  }

  // Before the dedup below: the backend splits cache writes per file.
  if (window.resolveCacheWrites) window.resolveCacheWrites(meta);

  // Without it a parent and its fork loaded together count the replayed history
  // twice. A fork loaded alone keeps the models it was parsed with.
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

  // The replayed prefix repeats the parent's call_ids. This runs before the pairing.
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

const laneCodexString = v => (typeof v === 'string' ? v : '');

// Backend _codex_command.
function laneCodexCommand(st, item, started) {
  if (!item.exit_code) return;
  let ranIn = [...st.calls.values()].filter(call => (typeof started === 'number'
    ? call.since <= started && (call.until === null || started <= call.until) : call.until === null));
  if (ranIn.length > 1) {
    const command = String((Array.isArray(item.command) && item.command.at(-1)) || '');
    const quoted = JSON.stringify(command).slice(1, -1);
    ranIn = ranIn.filter(({ program }) => program.includes(command) || program.includes(quoted));
  }
  if (ranIn.length !== 1) return;
  ranIn[0].failed = true;
  if (ranIn[0].result) ranIn[0].result.is_error = true;
}

// Backend codex_fork.note_thread.
function laneCodexNoteThread(st, payload) {
  const id = laneCodexString(payload.id);
  if (!st.threadSeen) {
    st.threadSeen = true;
    st.threadId = id;
    st.based = payload.history_base != null;
    const [, major, minor] = /^(\d+)\.(\d+)/.exec(payload.cli_version) || [];
    st.recordsUsage = major > 0 || minor >= 153;
  } else if (!st.lineage.length) {
    return;
  }
  const parent = laneCodexString(payload.forked_from_id);
  st.owner = parent || id;
  if (parent) {
    // Whole seconds, as started_at has; a thread without a time never starts.
    st.lineage.push({ created: laneToIso(payload.timestamp).slice(0, 19) || '~', id });
    st.forkLine = Infinity;
  }
}

// Backend codex_fork.note_task: each thread created by the time a turn started has begun.
function laneCodexNoteTask(st, lineNum, startedAt) {
  const started = laneToIso(startedAt).slice(0, 19);
  while (st.lineage.length && st.lineage.at(-1).created <= started) {
    st.owner = st.lineage.pop().id;
    if (!st.lineage.length) st.forkLine = lineNum;
    laneCodexSettleInheritedSearches(st);
  }
  if (!started && st.lineage.length) laneCodexSettleInheritedSearches(st);
}

function laneCodexDeclaredModel(st, lineNum, model) {
  if (!model) return;
  st.model = String(model);
  if (st.undated && st.lineage.length) { // backend codex_fork.begin_own_history
    st.lineage = [];
    st.forkLine = lineNum;
    st.ownPrompt = st.openTurn?.event; // the open turn is the fork's (backend own_turns)
    laneCodexSettleInheritedSearches(st);
  }
}

// Backend codex_fork._SENT, _record, _turn_answered and first_usage less _base_total.
const LANE_CODEX_SENT = new Set(['agent_message', 'function_call_output', 'custom_tool_call_output',
  'tool_search_output', 'additional_tools', 'configuration_update']);

function laneCodexRecord(line) {
  let obj = null;
  try { obj = JSON.parse(line); } catch { /* no record */ }
  if (!laneIsPlainObject(obj)) return [null, {}];
  return [obj.type, laneIsPlainObject(obj.payload) ? obj.payload : {}];
}

function laneCodexTurnAnswered(lines, lineNum, last) {
  for (let at = lineNum - 2; at >= 0; at--) {
    const [rtype, payload] = laneCodexRecord(lines[at]);
    if (rtype === 'response_item' && (payload.type === 'message'
      ? payload.role === 'assistant' : !LANE_CODEX_SENT.has(payload.type))) return true;
    if (rtype === 'event_msg' && payload.type === 'task_started') break;
  }
  const [rtype, payload] = laneCodexRecord(lines[lineNum]);
  return rtype === 'event_msg' && payload.type === 'task_complete' && !payload.error && !!last.output_tokens;
}

function laneCodexFirstUsage(st, lines, lineNum, last) {
  if (st.usageRecord) {
    const { usage } = st.usageRecord.payload;
    return laneIsPlainObject(usage) ? usage : {};
  }
  if (!st.based) return last;
  return !st.recordsUsage && laneCodexTurnAnswered(lines, lineNum, last) ? last : {};
}

function laneCodexUsage(raw) {
  const usage = laneIsPlainObject(raw) ? raw : {};
  return Object.fromEntries(LANE_CODEX_USAGE_KEYS.map(k => [k, laneInt(usage[k])]));
}

// Backend _codex_counter_restarted.
function laneCodexCounterRestarted(st, total, last) {
  const equals = usage => LANE_CODEX_USAGE_KEYS.every(k => usage[k] === total[k]);
  if (!total.input_tokens || equals(st.prevUsage)) return false;
  if (LANE_CODEX_USAGE_KEYS.some(k => last[k])) return equals(last);
  return LANE_CODEX_USAGE_KEYS.some(k => total[k] < st.prevUsage[k])
    || (st.usageRecord !== null && equals(laneCodexUsage(st.usageRecord.payload.usage)));
}

// Backend _codex_less_cut.
function laneCodexLessCut(st, delta, last) {
  const own = st.usageRecord ? laneCodexUsage(st.usageRecord.payload.usage) : last;
  let rest = delta;
  for (const usage of [...st.cut].reverse()) {
    const before = rest;
    rest = Object.fromEntries(LANE_CODEX_USAGE_KEYS.map(k => [k, before[k] - usage[k]]));
    if (LANE_CODEX_USAGE_KEYS.every(k => rest[k] === own[k])
      || (!st.usageRecord && LANE_CODEX_USAGE_KEYS.every(k => !rest[k]))) return rest;
  }
  return delta;
}

// One record per real request (backend _codex_token_count, traps 1-4).
function laneCodexTokenCount(st, meta, fileKey, lineNum, tsIso, payload, lines) {
  const info = laneIsPlainObject(payload.info) ? payload.info : {};
  const total = laneIsPlainObject(info.total_token_usage) ? info.total_token_usage : {};
  if (Object.keys(total).length === 0) return;
  const cumulative = laneCodexUsage(total);
  if (st.prevUsage === null) {
    // Trap 1: the counter starts at the parent's millions, so the baseline is the first
    // snapshot less its own request.
    let last = laneIsPlainObject(info.last_token_usage) ? info.last_token_usage : {};
    if (st.based || LANE_CODEX_USAGE_KEYS.every(k => !laneInt(last[k]))) {
      last = laneCodexFirstUsage(st, lines, lineNum, last);
    }
    st.prevUsage = {};
    for (const k of LANE_CODEX_USAGE_KEYS) {
      st.prevUsage[k] = cumulative[k] - laneInt(last[k]);
    }
  } else if (laneCodexCounterRestarted(st, cumulative, laneCodexUsage(info.last_token_usage))) {
    st.prevUsage = laneCodexUsage(null);
  }
  let delta = {};
  for (const k of LANE_CODEX_USAGE_KEYS) delta[k] = cumulative[k] - st.prevUsage[k];
  st.prevUsage = cumulative;
  delta = laneCodexLessCut(st, delta, laneCodexUsage(info.last_token_usage));
  const repeated = LANE_CODEX_USAGE_KEYS.slice(0, -1).every(k => delta[k] <= 0);
  if (repeated && !st.searches.length) return;
  const uuid = laneCodexUuid(st, fileKey, cumulative.total_tokens, lineNum);
  if (repeated) {
    laneCodexBillSearches(st, meta, lineNum, tsIso, uuid, delta);
  } else {
    st.usageRecord = null;
    st.cut = [];
    laneCodexBook(st, meta, lineNum, tsIso, uuid, delta, st.searches.length || null);
  }
  st.searches = [];
}

// Backend _codex_record_uuid.
function laneCodexUuid(st, fileKey, request, lineNum) {
  return st.sessionId ? `${st.owner || st.sessionId}:${request}` : `${fileKey}:${lineNum}`;
}

function laneCodexSearch(st, line, searchId, action) {
  if (laneIsPlainObject(action) && action.type != null && action.type !== 'search') return;
  const own = st.forkLine && line > st.forkLine ? `${st.threadId}:${line}` : '';
  st.searches.push({ line, id: String(searchId || own) });
}

// Backend _codex_settle_inherited_searches.
function laneCodexSettleInheritedSearches(st) {
  if (st.searches.length && st.lastRecord) laneCodexFoldSearches(st.lastRecord, st.searches.length);
  st.searches = [];
}

function laneCodexFoldSearches(record, count) {
  record.web_search_requests = (record.web_search_requests || 0) + count;
}

// Searches that no request followed (backend _codex_bill_searches).
function laneCodexBillSearches(st, meta, lineNum, tsIso, uuid, usage) {
  for (const { line, id } of st.searches) {
    if (id) {
      laneCodexBook(st, meta, line, tsIso, `${uuid}:${id}`, usage, 1);
      st.lastRecord.ctxTurn = null; // no context either
    } else if (st.lastRecord) {
      laneCodexFoldSearches(st.lastRecord, 1);
    } else {
      laneCodexBook(st, meta, lineNum, tsIso, uuid, usage, 1);
    }
  }
}

// Backend _codex_book_usage_record.
function laneCodexBookUsageRecord(st, meta, fileKey, searches) {
  const { lineNum, tsIso, payload, model, serviceTier } = st.usageRecord;
  st.usageRecord = null;
  const usage = laneCodexUsage(payload.usage);
  if (LANE_CODEX_USAGE_KEYS.every(k => !usage[k])) return;
  const responseId = payload.response_id;
  const current = { model: st.model, serviceTier: st.serviceTier };
  Object.assign(st, { model, serviceTier });
  laneCodexBook(st, meta, lineNum, tsIso,
    responseId ? laneCodexUuid(st, fileKey, responseId, lineNum) : `${fileKey}:${lineNum}`,
    usage, searches);
  Object.assign(st, current);
}

// Backend _codex_book_cut.
function laneCodexBookCut(st, meta, fileKey) {
  if (!st.usageRecord) return;
  st.cut.push(laneCodexUsage(st.usageRecord.payload.usage));
  laneCodexBookUsageRecord(st, meta, fileKey, st.searches.length || null);
  st.searches = [];
}

function laneCodexBook(st, meta, lineNum, tsIso, uuid, usage, webSearchRequests) {
  // Trap 3: cached and cache-write inputs are SUBSETS of input_tokens.
  const totalIn = Math.max(0, usage.input_tokens);
  const read = Math.max(0, usage.cached_input_tokens);
  const create = Math.max(0, usage.cache_write_input_tokens);
  const fresh = Math.max(0, totalIn - read - create);
  const output = Math.max(0, usage.output_tokens);
  const reasoning = Math.max(0, usage.reasoning_output_tokens);

  // A subscription's requests take the long-context meter too: every record is priced
  // as an API call.
  const record = laneUsageMeta(
    lineNum, tsIso, uuid,
    laneCodexModel(st.model),
    fresh, create, read, output,
    totalIn > window.longContextThresholdFor(st.model),
    webSearchRequests,
  );
  record.thinking_tokens = reasoning;
  record.provider = st.serviceTier;
  record.ctxTurn = st.openTurn ? st.openTurn.seq : null;
  meta.push(record);
  st.lastRecord = record;
}

// Backend _codex_rate_limit: a condition spans many token_count events, and only the
// first books a hit.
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
