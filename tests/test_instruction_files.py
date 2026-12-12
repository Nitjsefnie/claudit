"""Instruction-file intervals and the start directory, per transcript."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend import parse
from backend.flag_registry import COLLECTION_SPECS
from backend.flags import CollectionPolicy

FIELDS = ('instruction_lines', 'instruction_paths', 'instruction_chars', 'instruction_until')


def _att(*files, changed=None, **extra):
    """An instructions attachment; 'A3' lists /A with a 3-character content."""
    items = [{'path': '/' + f[0], 'content': 'c' * int(f[1:])} if isinstance(f, str) else f for f in files]
    return {'type': 'attachment', 'attachment': {
        'type': 'instructions', 'files': items, **({} if changed is None else {'changed': changed}), **extra}}


def _blob(*rows) -> bytes:
    return b'\n'.join(r if isinstance(r, bytes) else json.dumps(r).encode() for r in rows)


def _fields(blob: bytes, *disabled: str) -> tuple:
    out = parse.parse_file('p/s/s.jsonl', blob, collection=CollectionPolicy(frozenset(disabled), COLLECTION_SPECS))
    return tuple(out[name] for name in FIELDS)


def test_fixture_records_start_directory_and_intervals():
    out = parse.parse_file('p/s/s.jsonl', (Path(__file__).parents[1] / 'fixtures/parser/context_impact.jsonl').read_bytes())
    assert out['start_cwd'] == '/w'
    assert [out[name] for name in FIELDS] == [
        [1, 1, 5], ['/w/A', '/w/B', '/w/A'], [7, 7, 14], [5, None, None]]
    assert [(t['line_num'], t['result_chars'], t['is_reread']) for t in out['tool_uses']] == [(2, 7, False), (2, 7, True)]


@pytest.mark.parametrize('rows,expected', [
    pytest.param([_att('A3', 'B4'), _att('A3')], ([1, 1, 2], ['/A', '/B', '/A'], [3, 4, 3], [2, 2, None]), id='full-relist-drops-unlisted'),
    pytest.param([_att('A3', 'B4'), _att('A5', changed=True)], ([1, 1, 2], ['/A', '/B', '/A'], [3, 4, 5], [2, None, None]), id='changed-keeps-unlisted'),
    pytest.param([_att('A3', 'B4'), _att('A5', changed=False)], ([1, 1, 2], ['/A', '/B', '/A'], [3, 4, 5], [2, 2, None]), id='changed-false-is-full'),
    pytest.param([_att('A3'), _att('B4', changed=True)], ([1, 2], ['/A', '/B'], [3, 4], [None, None]), id='changed-adds-file'),
    pytest.param([_att('A3', 'B4'), _att()], ([1, 1], ['/A', '/B'], [3, 4], [2, 2]), id='empty-full-ends-all'),
    pytest.param([_att('A3'), _att(changed=True)], ([1], ['/A'], [3], [None]), id='empty-changed-keeps'),
    pytest.param([_att('A3', 'A5')], ([1], ['/A'], [5], [None]), id='duplicate-path-last-wins'),
    pytest.param([_att('A3'), {'type': 'attachment', 'attachment': {'type': 'instructions', 'files': 'x'}}],
                 ([1], ['/A'], [3], [None]), id='files-not-a-list-changes-nothing'),
    pytest.param([_att({'path': 1, 'content': 'c'}, {'path': '/A'}, {'path': '/B', 'content': 2}, 7, {'path': '/C', 'content': 'cc'})],
                 ([1], ['/C'], [2], [None]), id='malformed-items-skipped'),
    pytest.param([_att('A3'), _att({'path': '/A'})], ([1], ['/A'], [3], [2]), id='all-malformed-full-ends-all'),
    pytest.param([_att('A3'), {'type': 'attachment', 'attachment': {'type': 'date_change', 'files': []}}, {'type': 'attachment', 'attachment': 'x'}],
                 ([1], ['/A'], [3], [None]), id='other-attachments-ignored'),
    pytest.param([{'type': 'user', 'message': {'role': 'user', 'content': 'go'}}], (None,) * 4, id='no-attachment'),
])
def test_interval_rules(rows, expected):
    assert _fields(_blob(*rows)) == expected


def test_content_never_reaches_the_output_and_collection_off_stores_nothing():
    blob = _blob({'type': 'user', 'cwd': '/w', 'message': {'role': 'user', 'content': 'go'}}, _att('A3'))
    out = parse.parse_file('p/s/s.jsonl', blob)
    assert 'ccc' not in repr(out)
    off = parse.parse_file('p/s/s.jsonl', blob, collection=CollectionPolicy(frozenset({'context_intake'}), COLLECTION_SPECS))
    assert (off['start_cwd'], *(off[name] for name in FIELDS)) == (None,) * 5


@pytest.mark.parametrize('rows,expected', [
    ([{'cwd': '/a'}, {'cwd': '/b'}], '/a'),
    ([{'type': 'user', 'message': {'cwd': '/n'}}, {'cwd': '/b'}], '/b'),
    ([{'cwd': ''}, {'cwd': 7}, {'cwd': '/c'}], '/c'),
    ([b'{"cwd": "/x" garbage', {'cwd': '/d'}], '/d'),
    ([{'type': 'user'}, b'{"cwd": "/g"}'], '/g'),
    ([b'{"type": "user"}\r{"x": 1}\r\n{"cwd": "/h"}\r{"cwd": "/i"}'], '/h'),
    ([{'type': 'user', 'message': {'content': 'no directory'}}], None),
])
def test_start_cwd_is_the_first_top_level_directory(rows, expected):
    assert parse.parse_file('p/s/s.jsonl', _blob(*rows))['start_cwd'] == expected
