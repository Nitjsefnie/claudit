from __future__ import annotations

import json
import os
import shutil
from datetime import UTC, datetime

import pytest

from backend import parse
from backend.parse_common import _to_dt
from tests.test_parser_js_lanes import CODEX_JS, KIMI_JS, LANES_JS, LOADER_JS, PARSER_JS, RATES_JS, _NAIVE_LANE_BLOB
from tests.node_run import BOUNDED_PRICING, run_node

_COUNT = '"payload":{"type":"token_count","info":{"total_token_usage":{"input_tokens":%d,"output_tokens":0}}}}'
# Per format: how the transcript opens, then one usage line for the timestamp %s and the number %d.
_FORMATS = {
    "claude": ('{"type":"user","sessionId":"s","timestamp":{"a":1},"message":{"role":"user","content":"hi"}}',
               '{"type":"assistant","timestamp":%s,"requestId":"r%d","message":{"role":"assistant","model":"m","usage":{"input_tokens":1,"output_tokens":1}}}'),
    "codex": ('{"type":"turn_context","timestamp":[1],"payload":{"model":"gpt-5.6-sol"}}\n{"type":"event_msg",' + _COUNT % 1,
              '{"type":"event_msg","timestamp":%s,' + _COUNT),
    "legacy": ('{"type":"metadata"}', '{"timestamp":%s,"message":{"type":"StatusUpdate","payload":{"message_id":"m%d","token_usage":{"input_other":10,"output":2}}}}'),
    "kimi-code": ('{"type":"metadata","created_at":1e30}', '{"type":"usage.record","time":%s,"usage":{"inputOther":%d,"output":1}}'),
}
_NO_TIME = ['{"a":1}', "[1]", "true", "1e30", "-1e30", '"nope"', '"0001-01-01T00:00:00Z"', '"9999-12-31T23:59:59-12:00"']
_STAMPS = [*_NO_TIME, "-62135596800", "253402300799", '"2026-09-10T00:30:00+16:00"']
_MS_STAMPS = [*_NO_TIME, '"2026-09-10T00:30:00Z"', "-62135596800000", "253402300799000", "1789029000001"]


def _browser_usage(blob: str) -> list[list]:
    """The [line, ts, model] of the transcript's usage entries, parsed outside UTC."""
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    script = f"""
      {BOUNDED_PRICING}global.window = {{}};
      for (const f of {json.dumps([str(p) for p in (LANES_JS, KIMI_JS, CODEX_JS, LOADER_JS, RATES_JS, PARSER_JS)])}) require(f);
      console.log(JSON.stringify(window.parseTranscript({json.dumps(blob)}).meta
        .filter(m => m.type === 'assistant_usage').map(m => [m.line, m.ts, m.model])));
    """
    proc = run_node(["node", "-e", script], capture_output=True, text=True, timeout=60, env={**os.environ, "TZ": "Europe/Berlin"}, check=False)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_lane_parser_reads_an_offset_less_timestamp_as_utc():
    """A legacy Kimi timestamp without an offset resolves as UTC."""
    out = parse.parse_file("sessions/p/s/naive.jsonl", _NAIVE_LANE_BLOB)
    assert [r["ts"] for r in out["records"]] == [datetime(2026, 9, 10, 0, 30, tzinfo=UTC)]
    assert [ts for _, ts, _ in _browser_usage(_NAIVE_LANE_BLOB.decode())] == ["2026-09-10T00:30:00.000Z"]


@pytest.mark.parametrize("fmt", _FORMATS)
def test_an_unusable_timestamp_is_a_missing_one_in_both_parsers(fmt):
    head, usage = _FORMATS[fmt]
    stamps = _MS_STAMPS if fmt == "kimi-code" else _STAMPS
    blob = "\n".join([head, *(usage % (stamp, n) for n, stamp in enumerate(stamps, 2))])
    records = parse.parse_file("sessions/p/s/wire.jsonl", blob.encode())["records"]
    last = datetime(2026, 9, 10, 8, 30, 0, 1000, UTC) if fmt == "kimi-code" else datetime(2026, 9, 9, 8, 30, tzinfo=UTC)
    assert [r["ts"] for r in records] == [None] * (len(stamps) - 1) + [last]
    assert records[-1]["ts"].tzinfo is UTC
    browser = _browser_usage(blob)
    assert [(line, bool(ts), model) for line, ts, model in browser] == [(r["line_num"], r["ts"] is not None, r["model"]) for r in records]
    assert datetime.fromisoformat(browser[-1][1]) == last


@pytest.mark.parametrize("value,expected", [(float("nan"), None), (float("inf"), None), (10 ** 400, None), (0, None), ("2026-09-10Z", datetime(2026, 9, 10, tzinfo=UTC)),
                                            (1789029000.5, datetime(2026, 9, 10, 8, 30, 0, 500000, UTC))])
def test_the_shared_conversion_of_values_no_json_line_shows(value, expected):
    assert _to_dt(value) == expected
