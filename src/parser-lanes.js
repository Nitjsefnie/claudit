// Format sniffing and the helpers of parser-codex.js and parser-kimi.js, in lockstep
// with the backend (SV-PARSER-SPEC).
// Codex's long-context meter; a model's own bands replace it.
window.LONG_CONTEXT_THRESHOLD = 272000;
window.LONG_CONTEXT_INPUT_MULT = 2.0;
window.LONG_CONTEXT_OUTPUT_MULT = 1.5;
function _longContextBandsFor(model) {
  return (window.longContextMeters || {})[window.meterKeyFor(model)]
    || [{ threshold: window.LONG_CONTEXT_THRESHOLD }];
}

window.longContextThresholdFor = function (model) {
  return _longContextBandsFor(model)[0].threshold;
};
// Mirrors pricing.long_context_factors: [fresh, 5m write, 1h write, read, output].
window.longContextFactorsFor = function (model, billedInput) {
  const bands = _longContextBandsFor(model);
  let band = bands[0];
  for (const higher of bands.slice(1)) {
    if (!(billedInput > higher.threshold)) break;
    band = higher;
  }
  const fresh = band.input_mult ?? window.LONG_CONTEXT_INPUT_MULT;
  return [fresh, band.create_5m_mult ?? fresh, band.create_1h_mult ?? fresh,
    band.read_mult ?? fresh, band.output_mult ?? window.LONG_CONTEXT_OUTPUT_MULT];
};

// backend.constants.MAX_PLAUSIBLE_CTX: a context above it is a cumulative counter.
window.MAX_PLAUSIBLE_CTX = 2000000;

// This file loads before the parsers that read these.
window.laneIsPlainObject = window.laneIsPlainObject || laneIsPlainObject;
window.laneInt = window.laneInt || laneInt;
window.laneStampUtc = window.laneStampUtc || laneStampUtc;
window.laneToIso = window.laneToIso || laneToIso;
window.laneMsToIso = window.laneMsToIso || laneMsToIso;
window.laneUsageMeta = window.laneUsageMeta || laneUsageMeta;
window.lanePairToolEvents = window.lanePairToolEvents || lanePairToolEvents;
window.laneCodexCommand = window.laneCodexCommand || laneCodexCommand;

function laneIsPlainObject(v) {
  return v !== null && typeof v === 'object' && !Array.isArray(v);
}

// An offset-less ISO string is UTC: unstamped, Date.parse reads the viewer's zone.
function laneStampUtc(ts) {
  return /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?$/.test(ts) ? ts + 'Z' : ts;
}

// As parse_common._to_dt: '' for what is no time. Numbers are epoch SECONDS.
function laneToIso(ts) {
  if (!ts) return '';
  if (typeof ts !== 'string') return laneMsToIso(ts, 1000);
  return laneMsToIso(Date.parse(laneStampUtc(ts)));
}

// `ms` is in units of `scale` milliseconds.
function laneMsToIso(ms, scale = 1) {
  const date = new Date(typeof ms === 'number' ? ms * scale : NaN);
  const year = date.getUTCFullYear();
  return year > 1 && year < 9999 ? date.toISOString() : '';
}

// As the backend's int(payload.get(key) or 0): never NaN or undefined.
function laneInt(v) {
  const n = Number(v);
  return Number.isFinite(n) ? Math.trunc(n) : 0;
}

// In the Claude parser's meta shape; `uuid` is the backend's records.uuid.
function laneUsageMeta(line, tsIso, uuid, model, fresh, create, read, output,
                       longContext, webSearchRequests = null) {
  return {
    line,
    type: 'assistant_usage',
    ts: tsIso,
    model,
    requestId: '',
    uuid: uuid || '',
    sessionId: '',
    usage: {
      input_tokens: fresh,
      cache_creation_input_tokens: create,
      cache_read_input_tokens: read,
      output_tokens: output,
    },
    long_context: !!longContext,
    web_search_requests: webSearchRequests,
  };
}

function lanePairToolEvents(events) {
  const callMap = new Map();
  for (const e of events) {
    if (e.type === 'tool_call' && e.tool_use_id) callMap.set(e.tool_use_id, e);
  }
  for (const e of events) {
    if (e.type === 'tool_result' && e.tool_use_id) {
      const call = callMap.get(e.tool_use_id);
      if (call) {
        e.paired_call = call;
        call.paired_result = e;
      }
    }
  }
}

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

// backend/parse_lanes.sniff_format, rung for rung
const LANE_CODEX_RECORD_TYPES = {
  session_meta: true,
  turn_context: true,
  event_msg: true,
  response_item: true,
  world_state: true,
  compacted: true,
  inter_agent_communication_metadata: true,
  token_usage_record: true,
};
const LANE_KIMI_CODE_TYPES = [
  'context.append_message', 'context.append_loop_event',
  'usage.record', 'turn.prompt', 'turn.steer',
];
const LANE_LEGACY_MSG_TYPES = ['StatusUpdate', 'TurnBegin', 'ToolCall', 'ContentPart'];
const LANE_CLAUDE_UNKEYED_TYPES = ['file-history-snapshot', 'file-history-delta'];

window.sniffTranscriptFormat = function sniffTranscriptFormat(blob) {
  const lines = String(blob).split(/\r?\n/);
  for (const line of lines) {
    if (!line.trim()) continue;
    let obj;
    try { obj = JSON.parse(line); } catch { continue; }
    if (!laneIsPlainObject(obj)) continue;
    // Codex first: a later rung must not claim its records.
    if (LANE_CODEX_RECORD_TYPES[obj.type] && laneIsPlainObject(obj.payload)) return 'codex';
    if (obj.type === 'metadata') {
      // a null created_at still names kimi-code
      return 'created_at' in obj ? 'kimi-code' : 'legacy';
    }
    if (LANE_KIMI_CODE_TYPES.includes(obj.type)) return 'kimi-code';
    // kimi-code's llm.error and some Claude lines carry a string message.
    if (laneIsPlainObject(obj.message)
        && LANE_LEGACY_MSG_TYPES.includes(obj.message.type)) return 'legacy';
    if (LANE_CLAUDE_UNKEYED_TYPES.includes(obj.type)
        || typeof obj.sessionId === 'string') return 'claude';
  }
  return 'claude';
};

window.parseTranscriptLanes = function parseTranscriptLanes(blob, opts) {
  const fmt = window.sniffTranscriptFormat(blob);
  if (fmt === 'codex') return window.parseLaneCodex(blob, opts);
  if (fmt === 'kimi-code') return window.parseLaneKimiCode(blob, opts);
  if (fmt === 'legacy') return window.parseLaneLegacy(blob);
  return { events: [], meta: [] }; // claude — caller handles that itself
};
