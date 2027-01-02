"""GET /api/tool-error-rate: the failed calls by tool and message, and what a guest gets of them."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import api, db, ingest, tool_failures
from tests.test_api_errors_ingest import _put
from tests.plan_capture import explain, walk, watch_statements
from tests.test_ingest import (  # noqa: F401  # pylint: disable=unused-import
    _fresh_db_fixture, _mini_r2_env_fixture,
)

NOW = datetime.now(timezone.utc).replace(microsecond=0)


def _calls(prefix: str, *calls: tuple) -> list[dict]:
    """A request and its result per (tool, failure text or None, minutes ago)."""
    rows = []
    for i, (tool, text, ago) in enumerate(calls):
        at, call = (NOW - timedelta(minutes=ago)).isoformat(), f'toolu_{prefix}{i}'
        rows += [
            {'type': 'assistant', 'uuid': f'{prefix}a{i}', 'timestamp': at, 'requestId': f'{prefix}r{i}', 'message': {
                'id': f'{prefix}m{i}', 'role': 'assistant', 'model': 'claude-haiku-4-5', 'usage': {'input_tokens': 1, 'output_tokens': 1},
                'content': [{'type': 'tool_use', 'id': call, 'name': tool, 'input': {}}]}},
            {'type': 'user', 'uuid': f'{prefix}u{i}', 'timestamp': at, 'message': {'role': 'user', 'content': [
                {'type': 'tool_result', 'tool_use_id': call, 'is_error': text is not None, 'content': text or 'fine'}]}}]
    return rows


@pytest.fixture(name='serve')
def _serve_fixture(fresh_db, mini_r2_env):
    def serve(guest=False, **files):
        for name, rows in files.items():
            _put(mini_r2_env, f'tf-{name.replace("_", "/")}', *rows)
        assert ingest.run_ingest('manual')['error'] is None
        app = FastAPI()

        @app.middleware('http')
        async def _who(request, call_next):
            request.state.is_guest = guest
            return await call_next(request)
        app.include_router(api.router)
        client = TestClient(app)
        return lambda **params: client.get('/api/tool-error-rate', params=params).json()
    return serve


def test_calls_that_failed_alike_are_one_group(serve):
    get = serve(
        p_s=_calls('s', ('Bash', 'PreToolUse:Bash hook error: [/opt/a.py]: wait  12 s', 50), ('Bash', 'PreToolUse:Bash hook error: [~/b/c.sh]: wait\n7 s', 40),
                   ('Bash', None, 35), ('Read', 'hook error: […]: wait N s', 30), ('Bash', "no file '/srv/x y", 20), ('Bash', 'and/or 1.5' + ' long' * 30, 10)),
        q_t=_calls('t', ('Bash', "no file './z y", 5), ('Edit', 'stopped', 4)))
    with db.viz_conn() as conn:  # as stored with CLAUDIT_COLLECT_ERROR_TEXT=0
        conn.execute("UPDATE tool_uses SET error_text = NULL WHERE error_text = 'stopped'")
        conn.commit()
    everything = [
        ('Bash', "no file '… y", 2, 5), ('Bash', 'hook error: […]: wait N s', 2, 40), ('Edit', 'failed', 1, 4),
        ('Bash', ('and/or N.N' + ' long' * 30)[:80].strip(), 1, 10), ('Read', 'hook error: […]: wait N s', 1, 30)]
    for rng in ('100h', '99h'):  # from the rollup's hours, then from the calls
        for project, expected in ((None, everything), ('tf-q', [('Edit', 'failed', 1, 4), ('Bash', "no file '… y", 1, 5)]), ('nowhere', [])):
            body = get(range=rng, **({'project': project} if project else {}))
            assert [(g['tool'], g['message'], g['n'], (NOW - datetime.fromisoformat(g['last_ts'])).seconds // 60)
                    for g in body['failures']] == expected, (rng, project)
            assert sum(g['n'] for g in body['failures']) == sum(b['n_error'] for b in body['buckets'])
            assert body['failures_omitted'] == 0
    assert get(range='99h', model='claude-opus-4-8')['failures'] == []


def test_the_rest_is_counted_and_a_guest_gets_no_message(serve, monkeypatch):
    monkeypatch.setattr(tool_failures, 'MAX_GROUPS', 1)
    rows = _calls('s', ('Bash', 'one', 9), ('Bash', 'one', 8), ('Bash', 'two', 7), ('Bash', 'three', 6))
    body = serve(p_s=rows)(range='30d')
    assert ([g['message'] for g in body['failures']], body['failures_omitted']) == (['one'], 2)
    served = serve(guest=True)(range='30d')
    assert served == {k: v for k, v in body.items() if not k.startswith('failures')}


def test_only_the_failed_calls_of_the_range_are_read(serve, monkeypatch):
    get = serve(p_s=_calls('s', *[('Bash', None, 9)] * 20, ('Bash', 'one', 8), ('Bash', 'old', 9000)))
    read = []

    def watch(conn, statement, params):
        if 'error_text' in statement:
            conn.execute('SET LOCAL enable_seqscan = off')  # so small a table is otherwise read whole
            read.extend(node['Actual Rows'] + node.get('Rows Removed by Filter', 0) + node.get('Rows Removed by Index Recheck', 0)
                        for node in walk(explain(conn, statement, params)['Plan']) if node.get('Relation Name') == 'tool_uses')
    watch_statements(monkeypatch, watch)
    assert [g['message'] for g in get(range='99h')['failures']] == ['one']
    assert read == [1]
