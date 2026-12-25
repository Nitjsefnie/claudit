"""The browser lane parser stores the same web-search count as the backend."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from backend import parse
from tests.test_parser_js_lanes import (
    CODEX_JS, LANES_JS, LOADER_JS, PARSER_JS, RATES_JS, _backend_records,
    _browser_records,
)
from tests.node_run import BOUNDED_PRICING, run_node

ROOT = Path(__file__).resolve().parents[1]
CLAUDE_FIXTURE = ROOT / "fixtures" / "parser" / "web_search.jsonl"


@pytest.mark.parametrize("name", ["kimi_single_turn.jsonl", "kimi_code_min.jsonl", "kimi_legacy_min.jsonl"])
def test_no_kimi_wire_carries_a_search_count(name):
    for records in (_backend_records(name), _browser_records(name)):
        assert {record["web_search_requests"] for record in records} == {None}


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_claude_server_search_count_matches_backend():
    blob = CLAUDE_FIXTURE.read_bytes()
    backend_counts = [record["web_search_requests"] for record in
                      parse.parse_file("claude/search.jsonl", blob)["records"]]
    script = f"""
      {BOUNDED_PRICING}global.window = {{}};
      require({str(LANES_JS)!r});
      require({str(CODEX_JS)!r});
      require({str(LOADER_JS)!r});
      require({str(RATES_JS)!r});
      require({str(PARSER_JS)!r});
      const text = {json.dumps(blob.decode('utf-8'))};
      const {{ meta }} = window.parseTranscript(text);
      const records = meta.filter((item) => item.type === 'assistant_usage');
      console.log(JSON.stringify(records.map((record) =>
        record.web_search_requests ?? null)));
    """
    proc = run_node(["node", "-e", script], capture_output=True,
                    text=True, timeout=60, check=False)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == backend_counts
