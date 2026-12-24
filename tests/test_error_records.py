"""API error records: the kind of each, the fields an unknown one keeps, and the rate-limit hits they leave alone."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from backend import error_records, parse

FIX = Path(__file__).resolve().parents[1] / 'fixtures/parser'
_TS = datetime(2026, 6, 23, 10, 0, tzinfo=timezone.utc)
_STUB = 'No field tells the kind of this error'


def _blob(*rows) -> bytes:
    return b'\n'.join(json.dumps(r).encode() for r in rows)


def _asst(text='', **kw) -> dict:
    return {'type': 'assistant', 'uuid': 'u', 'timestamp': '2026-06-23T10:00:00Z', 'isApiErrorMessage': True,
            'message': {'role': 'assistant', 'content': [{'type': 'text', 'text': text}]}} | kw


def _sys(error, **kw) -> dict:
    return {'type': 'system', 'subtype': 'api_error', 'uuid': 'u', 'timestamp': '2026-06-23T10:00:00Z', 'error': error} | kw


def _errors(*rows) -> list[dict]:
    return parse.parse_file('p/s/s.jsonl', _blob(*rows))['api_errors']


def _fixture(name, key='p/s/s.jsonl') -> list[dict]:
    return parse.parse_file(key, (FIX / f'api_errors_{name}.jsonl').read_bytes())['api_errors']


@pytest.mark.parametrize('name,expected', [
    ('connection', [('assistant', 'connection_lost'), ('assistant', 'connection_lost'), ('system', 'connection_error')]),
    ('rate_limit', [('assistant', 'rate_limit'), ('assistant', 'rate_limit_transient')]),
    ('refusals', [('assistant', 'prompt_too_long'), ('assistant', 'prompt_too_long'), ('assistant', 'account_mismatch')]),
    ('safeguard', [('assistant', 'safeguard'), ('assistant', 'safeguard')]), ('unknown_assistant', [('assistant', 'unknown')]), ('unknown_system', [('system', 'unknown')]),
    ('status_system', [('system', 'rate_limit_transient'), ('system', 'overloaded'), ('system', 'server_error'), ('system', 'auth')]),
    ('status_assistant', [('assistant', 'overloaded'), ('assistant', 'server_error')]), ('account', [('assistant', 'auth'), ('assistant', 'org_access_disabled')]),
    ('response', [('assistant', 'malformed_response'), ('assistant', 'max_output_tokens')]),
    ('server_error_text', [('assistant', 'connection_error'), ('assistant', 'connection_lost'), ('assistant', 'connection_lost')]),
])
@pytest.mark.parametrize('key', ['p/s/s.jsonl', 'p/s/subagents/agent-a1.jsonl'])
def test_fixture_error_kinds(name, expected, key):
    rows = _fixture(name, key)
    assert [('system' if r['is_system'] else 'assistant', r['kind']) for r in rows] == expected
    assert [r['line_num'] for r in rows] == list(range(1, len(rows) + 1))
    assert all(r['uuid'] and r['ts'] == _TS for r in rows)


def test_unknown_errors_keep_their_fields_and_known_ones_none():
    fields = ('error', 'api_error', 'api_error_status', 'api_error_type', 'error_text')
    got = [tuple(r[f] for f in fields) for name in ('unknown_assistant', 'unknown_system') for r in _fixture(name)]
    assert got == [
        ('unknown', None, '402', 'billing_error', 'API Error: 402 This request would exceed your available credits'),
        (None, None, None, None, 'Request timed out.'),
    ]
    for name in ('connection', 'rate_limit', 'refusals', 'safeguard', 'status_system', 'status_assistant', 'account', 'response', 'server_error_text'):
        assert all(r[f] is None for r in _fixture(name) for f in fields), name


_CAPS = ["You've hit your weekly limit", 'Limit reached, resets 10pm', '']
_TRANSIENT = ['API Error: Request rejected (429) . ', "API Error: Server is temporarily limiting requests (not your usage limit)",
              'The model is Currently Unavailable, try later']


@pytest.mark.parametrize('text,cap', [(t, True) for t in _CAPS] + [(t, False) for t in _TRANSIENT])
def test_rate_limit_hits_agree_with_the_kind(text, cap):
    out = parse.parse_file('p/s/s.jsonl', _blob(_asst(text, error='rate_limit')))
    assert [h['content'] for h in out['rate_limit_hits']] == ([text] if cap else [])
    assert [r['kind'] for r in out['api_errors']] == ['rate_limit' if cap else 'rate_limit_transient']
    assert error_records.is_account_cap(text) is cap


@pytest.mark.parametrize('stamp,ts', [('9999-12-31T23:59:59Z', ''), ({'a': 1}, ''), ('2026-06-23T10:00:00+16:00', '2026-06-22T18:00:00Z')])
def test_a_rate_limit_hit_carries_a_time_postgres_can_cast(stamp, ts):
    out = parse.parse_file('p/s/s.jsonl', _blob(_asst(_CAPS[0], error='rate_limit', timestamp=stamp)))
    assert [h['ts'] for h in out['rate_limit_hits']] == [ts]


def test_other_errors_are_no_rate_limit_hits():
    out = parse.parse_file('p/s/s.jsonl', _blob(_asst('Prompt is too long', error='invalid_request'), _sys({'message': 'Connection error.'})))
    assert out['rate_limit_hits'] == [] and len(out['api_errors']) == 2


@pytest.mark.parametrize('text,kw,kind', [
    ('PROMPT IS TOO LONG', {'error': 'invalid_request'}, 'prompt_too_long'),
    ('Prompt is too long', {'error': 'invalid_request', 'apiError': 'other'}, 'unknown'),
    ("The model's safeguards flagged it", {'error': 'invalid_request', 'apiError': 'other'}, 'unknown'),
    ('Connection lost mid-response', {'error': 'server_error', 'apiError': 'other'}, 'unknown'),
    (_STUB, {'error': 'invalid_request', 'refusingModel': 'm'}, 'safeguard'),
    (_STUB, {'error': 'invalid_request'}, 'unknown'), (_STUB, {'error': 'server_error'}, 'unknown'),
    (_STUB, {'error': 'server_error', 'refusingModel': 'm'}, 'unknown'), ("Can't reach the API server", {'error': 'server_error', 'apiErrorStatus': 400}, 'unknown'),
    ('Connection lost mid-response', {'error': 'server_error'}, 'connection_lost'),
    ('Prompt is too long', {'error': 'unknown'}, 'unknown'), ('Prompt is too long', {'error': 'rate_limit', 'apiError': 'prompt_too_long'}, 'rate_limit'),
    ('The response stopped arriving', {'error': 'server_error', 'apiError': 'other'}, 'unknown'), ('Rate limited', {'error': 'rate_limit', 'apiErrorStatus': 529}, 'rate_limit'),
    ("API Error: Can\u2019t reach the API server", {'error': 'server_error'}, 'connection_error'), ("Can't reach the API server", {'error': 'server_error', 'apiError': 'other'}, 'unknown'),
    ("Can't reach the API server", {'error': 'server_error', 'apiErrorStatus': 503}, 'server_error'), ('API returned an empty or malformed response', {'error': 'server_error'}, 'unknown'),
    *(('API returned an empty or malformed response', {'error': 'unknown'} | kw, 'unknown') for kw in ({'apiError': 'other'}, {'apiErrorStatus': 400})),
])
def test_text_rows_bind_to_an_absent_api_error(text, kw, kind):
    assert [r['kind'] for r in _errors(_asst(text, **kw))] == [kind]


@pytest.mark.parametrize('status,asst_kind,sys_kind', [*((s, 'server_error', 'server_error') for s in (500, 599, '502')), (529, 'overloaded', 'overloaded'), ('529', 'overloaded', 'overloaded'),
                                                       (429, 'unknown', 'rate_limit_transient'), (401, 'unknown', 'auth'), pytest.param('9' * 5000, 'unknown', 'unknown', id='digits-past-the-int-limit'),
                                                       *((s, 'unknown', 'unknown') for s in (499, 600, 502.0, 429.0, ' 502', '\uff15\uff10\uff12', [502], None, True))])
def test_a_status_matches_as_a_number_or_a_digit_string(status, asst_kind, sys_kind):
    assert [r['kind'] for r in _errors(_asst(_STUB, apiErrorStatus=status), _sys({'status': status}))] == [asst_kind, sys_kind]
    assert status is not True or not error_records.Status(1, 1).matches(status)  # no row takes status 1, so only the matcher shows a bool is none


def test_only_assistant_errors_and_api_error_system_records_count():
    rows = [{'type': 'user', 'isApiErrorMessage': True, 'message': {'role': 'user', 'content': 'x'}}, _asst(isApiErrorMessage=False),
            _asst(isApiErrorMessage='true'), {'type': 'system', 'subtype': 'compact_boundary', 'error': {}}, _asst('API Error: x', error='unknown')]
    assert [(r['line_num'], r['kind']) for r in _errors(*rows)] == [(5, 'unknown')]
    assert parse.parse_file('p/s/s.jsonl', b'')['api_errors'] == []


def test_stored_text_is_cut_at_200_and_a_known_kind_stores_none():
    long = 'x' * 300
    a, s, known = _errors(_asst(long, error=long, apiError=long), _sys({'message': long}), _asst(long, apiError='prompt_too_long'))
    assert [len(a[f]) for f in ('error', 'api_error', 'error_text')] == [200] * 3
    assert len(s['error_text']) == 200 and known['error_text'] is None


@pytest.mark.parametrize('rec,expected', [
    pytest.param(_asst(_STUB, message='x'), {'kind': 'unknown', 'error_text': None}, id='message-not-a-dict'),
    pytest.param(_asst(error='rate_limit') | {'message': {'content': 'a string'}}, {'kind': 'rate_limit', 'error_text': None}, id='content-a-string'),
    pytest.param(_asst(_STUB, error=[1, {'a': 2}]), {'error': '[1, {"a": 2}]'}, id='error-a-list'), pytest.param(_asst(_STUB, apiError={'a': 1}), {'kind': 'unknown', 'api_error': '{"a": 1}'}, id='apierror-a-dict'),
    pytest.param(_asst(_STUB, apiErrorStatus='429', apiErrorType=7), {'api_error_status': '429', 'api_error_type': '7'}, id='status-a-string'), pytest.param(_asst(_STUB, apiErrorStatus=429.5), {'api_error_status': '429.5'}, id='status-a-float'),
    pytest.param({k: v for k, v in _asst(_STUB).items() if k != 'uuid'}, {'uuid': None}, id='no-uuid'), *(pytest.param(_asst(_STUB, uuid=u), {'uuid': None}, id=f'uuid-{i}') for i, u in (('not-a-string', 5), ('empty', ''))),
    pytest.param({k: v for k, v in _asst(_STUB).items() if k != 'timestamp'}, {'ts': None}, id='no-timestamp'),
    *(pytest.param(_asst(_STUB, timestamp=t), {'ts': None}, id=i) for i, t in (('malformed-timestamp', 'nope'), ('timestamp-a-list', [1]), ('timestamp-a-huge-number', 1e30), ('timestamp-the-earliest', '0001-01-01T00:00:00Z'), ('timestamp-past-the-latest', '9999-12-31T23:59:59-12:00'))),
    pytest.param(_asst('a\x00b', error='c\x00d'), {'error': 'cd', 'error_text': 'ab'}, id='nul-stripped'),
    pytest.param(_asst(error='rate_limit') | {'message': {'content': [3, {'type': 'text', 'text': 4}, {'type': 'tool_use'}]}}, {'kind': 'rate_limit'}, id='odd-blocks'),
    pytest.param(_asst() | {'message': {'content': [{'type': 'text', 'text': t} for t in 'ab']}}, {'error_text': 'a b'}, id='blocks-joined-by-a-space'),
    pytest.param(_sys('boom'), {'kind': 'unknown', 'api_error_status': None, 'error_text': None}, id='system-error-a-string'), pytest.param(_sys(None), {'kind': 'unknown'}, id='system-error-null'), pytest.param(_sys([1]), {'kind': 'unknown'}, id='system-error-a-list'),
    pytest.param(_sys({'message': {'a': 1}, 'status': [2], 'type': 3}), {'api_error_status': '[2]', 'api_error_type': '3', 'error_text': '{"a": 1}'}, id='system-fields-odd'),
    pytest.param(_sys({'message': 'Connection error.', 'status': 0}), {'kind': 'unknown', 'api_error_status': '0'}, id='status-zero-is-a-status'),
    pytest.param(_sys({'message': 'own', 'type': 'own_type', 'error': {'error': {'message': 'nested', 'type': 'nested_type'}}}), {'error_text': 'own', 'api_error_type': 'own_type'}, id='own-fields-before-the-nested-answer'),
    pytest.param(_sys({'status': 413, 'error': {'error': 'x'}}), {'kind': 'unknown', 'api_error_type': None, 'error_text': None}, id='nested-answer-not-a-dict'), pytest.param(_sys({'message': 'Connection error.', 'status': None}), {'kind': 'connection_error'}, id='null-status-is-none'),
])
def test_hostile_values_parse_into_a_row(rec, expected):
    (row,) = _errors(rec)
    assert {k: row[k] for k in expected} == expected


_KC_FIELDS = ('kind', 'error', 'api_error', 'api_error_status', 'api_error_type', 'error_text')


def test_kimi_code_errors_are_rows_and_the_other_lanes_have_none():
    out = {name: parse.parse_file(f'p/s/{name}.jsonl', (FIX / f'{name}.jsonl').read_bytes()) for name in ('codex_min', 'empty_usage_legacy_kimi', 'kimi_code_min', 'kimi_code_llm_errors')}
    rows = out.pop('kimi_code_llm_errors')
    assert [o['api_errors'] for o in out.values()] == [None, None, []] and rows['rate_limit_hits'] == []
    assert [(r['line_num'], r['uuid'], r['ts'], r['is_system']) for r in rows['api_errors']] == [(n, None, datetime.fromtimestamp(t, timezone.utc), False) for n, t in ((4, 1785000001.5), (5, 1785000002.5), (6, 1785000003))]
    assert [tuple(r[f] for f in _KC_FIELDS) for r in rows['api_errors']] == [('rate_limit_transient', *[None] * 5), ('server_error', *[None] * 5), ('unknown', 'other', None, None, 'APIError', 'connection reset')]


@pytest.mark.parametrize('kind,expected', [('quota_exhausted', 'rate_limit'), ('rate_limit', 'rate_limit_transient'), ('overloaded', 'overloaded'), ('5xx_server', 'server_error'), ('auth', 'auth'), ('context_overflow', 'prompt_too_long'),
                                           ('empty_response', 'malformed_response'), *((k, 'unknown') for k in ('network', 'timeout', '4xx_client', 'other', 'a later kind', ['auth']))])
def test_a_kimi_code_kind_maps_to_a_claudit_kind(kind, expected):
    error = {'type': 'llm.error', 'kind': kind, 'statusCode': 503, 'errorName': 'E', 'message': 'm' * 300, 'time': 1785000001000}
    out = parse.parse_file('p/s/w.jsonl', _blob({'type': 'metadata', 'created_at': 1785000000000}, error))
    (row,) = out['api_errors']
    assert (row['kind'], row['ts'], len(out['rate_limit_hits'])) == (expected, datetime.fromtimestamp(1785000001, timezone.utc), int(kind == 'quota_exhausted'))
    unknown = (kind if isinstance(kind, str) else json.dumps(kind), None, '503', 'E', 'm' * 200)
    assert tuple(row[f] for f in _KC_FIELDS[1:]) == (unknown if expected == 'unknown' else (None,) * 5)
