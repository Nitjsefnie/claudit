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
    ('safeguard', [('assistant', 'safeguard'), ('assistant', 'safeguard')]),
    ('unknown_assistant', [('assistant', 'unknown'), ('assistant', 'unknown')]),
    ('unknown_system', [('system', 'unknown'), ('system', 'unknown')]),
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
        ('max_output_tokens', 'max_output_tokens', None, None, 'API Error: The response exceeded the output limit'),
        (None, None, '503', None, '503 credential validation failed'),
        (None, None, '529', 'overloaded_error', 'Overloaded'),
    ]
    for name in ('connection', 'rate_limit', 'refusals', 'safeguard'):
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


def test_other_errors_are_no_rate_limit_hits():
    out = parse.parse_file('p/s/s.jsonl', _blob(_asst('Prompt is too long', error='invalid_request'), _sys({'message': 'Connection error.'})))
    assert out['rate_limit_hits'] == [] and len(out['api_errors']) == 2


@pytest.mark.parametrize('text,kw,kind', [
    ('PROMPT IS TOO LONG', {'error': 'invalid_request'}, 'prompt_too_long'),
    ('Prompt is too long', {'error': 'invalid_request', 'apiError': 'other'}, 'unknown'),
    ("The model's safeguards flagged it", {'error': 'invalid_request', 'apiError': 'other'}, 'unknown'),
    ('Connection lost mid-response', {'error': 'server_error', 'apiError': 'other'}, 'unknown'),
    (_STUB, {'error': 'invalid_request', 'refusingModel': 'm'}, 'safeguard'),
    (_STUB, {'error': 'invalid_request'}, 'unknown'),
    (_STUB, {'error': 'server_error'}, 'unknown'),
    (_STUB, {'error': 'server_error', 'refusingModel': 'm'}, 'unknown'),
    ('Connection lost mid-response', {'error': 'server_error'}, 'connection_lost'),
    ('Prompt is too long', {'error': 'unknown'}, 'unknown'),
    ('Prompt is too long', {'error': 'rate_limit', 'apiError': 'prompt_too_long'}, 'rate_limit'),
])
def test_text_rows_bind_to_an_absent_api_error(text, kw, kind):
    assert [r['kind'] for r in _errors(_asst(text, **kw))] == [kind]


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
    pytest.param(_asst(_STUB, error=[1, {'a': 2}]), {'error': '[1, {"a": 2}]'}, id='error-a-list'),
    pytest.param(_asst(_STUB, apiError={'a': 1}), {'kind': 'unknown', 'api_error': '{"a": 1}'}, id='apierror-a-dict'),
    pytest.param(_asst(_STUB, apiErrorStatus='429', apiErrorType=7), {'api_error_status': '429', 'api_error_type': '7'}, id='status-a-string'),
    pytest.param(_asst(_STUB, apiErrorStatus=429.5), {'api_error_status': '429.5'}, id='status-a-float'),
    pytest.param({k: v for k, v in _asst(_STUB).items() if k != 'uuid'}, {'uuid': None}, id='no-uuid'),
    pytest.param(_asst(_STUB, uuid=5), {'uuid': None}, id='uuid-not-a-string'),
    pytest.param(_asst(_STUB, uuid=''), {'uuid': None}, id='uuid-empty'),
    pytest.param({k: v for k, v in _asst(_STUB).items() if k != 'timestamp'}, {'ts': None}, id='no-timestamp'),
    pytest.param(_asst(_STUB, timestamp='nope'), {'ts': None}, id='malformed-timestamp'),
    pytest.param(_asst(_STUB, timestamp=[1]), {'ts': None}, id='timestamp-a-list'),
    pytest.param(_asst(_STUB, timestamp=1e30), {'ts': None}, id='timestamp-a-huge-number'),
    pytest.param(_asst(_STUB, timestamp='0001-01-01T00:00:00Z'), {'ts': None}, id='timestamp-the-earliest'),
    pytest.param(_asst(_STUB, timestamp='9999-12-31T23:59:59-12:00'), {'ts': None}, id='timestamp-past-the-latest'),
    pytest.param(_asst('a\x00b', error='c\x00d'), {'error': 'cd', 'error_text': 'ab'}, id='nul-stripped'),
    pytest.param(_asst(error='rate_limit') | {'message': {'content': [3, {'type': 'text', 'text': 4}, {'type': 'tool_use'}]}}, {'kind': 'rate_limit'}, id='odd-blocks'),
    pytest.param(_asst() | {'message': {'content': [{'type': 'text', 'text': t} for t in 'ab']}}, {'error_text': 'a b'}, id='blocks-joined-by-a-space'),
    pytest.param(_sys('boom'), {'kind': 'unknown', 'api_error_status': None, 'error_text': None}, id='system-error-a-string'),
    pytest.param(_sys(None), {'kind': 'unknown'}, id='system-error-null'),
    pytest.param(_sys([1]), {'kind': 'unknown'}, id='system-error-a-list'),
    pytest.param(_sys({'message': {'a': 1}, 'status': [2], 'type': 3}), {'api_error_status': '[2]', 'api_error_type': '3', 'error_text': '{"a": 1}'}, id='system-fields-odd'),
    pytest.param(_sys({'message': 'Connection error.', 'status': 0}), {'kind': 'unknown', 'api_error_status': '0'}, id='status-zero-is-a-status'),
    pytest.param(_sys({'message': 'own', 'type': 'own_type', 'error': {'error': {'message': 'nested', 'type': 'nested_type'}}}),
                 {'error_text': 'own', 'api_error_type': 'own_type'}, id='own-fields-before-the-nested-answer'),
    pytest.param(_sys({'status': 500, 'error': {'error': 'x'}}), {'api_error_type': None, 'error_text': None}, id='nested-answer-not-a-dict'),
    pytest.param(_sys({'message': 'Connection error.', 'status': None}), {'kind': 'connection_error'}, id='null-status-is-none'),
])
def test_hostile_values_parse_into_a_row(rec, expected):
    (row,) = _errors(rec)
    assert {k: row[k] for k in expected} == expected


def test_the_other_formats_have_no_api_errors():
    for name in ('codex_min', 'kimi_code_min', 'empty_usage_legacy_kimi'):
        assert parse.parse_file(f'p/s/{name}.jsonl', (FIX / f'{name}.jsonl').read_bytes())['api_errors'] is None, name
