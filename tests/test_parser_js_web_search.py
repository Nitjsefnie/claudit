"""The browser lane parser stores the same web-search count as the backend."""
from __future__ import annotations

import pytest

from tests.test_parser_js_lanes import _backend_records, _browser_records


@pytest.mark.parametrize("name", ["kimi_single_turn.jsonl", "kimi_code_min.jsonl", "kimi_legacy_min.jsonl"])
def test_no_kimi_wire_carries_a_search_count(name):
    for records in (_backend_records(name), _browser_records(name)):
        assert {record["web_search_requests"] for record in records} == {None}
