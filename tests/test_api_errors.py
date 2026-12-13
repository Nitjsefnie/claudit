"""GET /api/api-errors: buckets by kind, the unrecognised errors as a list, and what a guest gets of them."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from test_api_errors_ingest import _failed, _lost, _put
from test_ingest import (  # pylint: disable=unused-import
    _fresh_db_fixture as ingest_fresh_db_fixture,
    _mini_r2_env_fixture as ingest_mini_r2_env,
)
from backend import api, api_errors, cache, db, ingest, session
from backend.app import app as whole_app

NOW = datetime(2026, 1, 31, 12, 34, 56, tzinfo=timezone.utc)
_FIELDS = ('record', 'error', 'api_error', 'api_error_status', 'api_error_type', 'text')


def _unknown(uuid, at: datetime | None = NOW, text: str | None = 'boom', **kw) -> dict:
    """An error no row of the kind table matches."""
    return _lost(uuid, timestamp=at and at.isoformat(), **{'error': 'new', 'apiError': None, 'message': {'content': [{'type': 'text', 'text': text}]}} | kw)


def _at(text) -> datetime:
    return datetime.fromisoformat(text).astimezone(timezone.utc)


@pytest.fixture(name='serve')
def _serve_fixture(fresh_db, mini_r2_env, monkeypatch):
    """Ingest the transcripts, then read the endpoint as of NOW."""
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW
    monkeypatch.setattr(api_errors, 'datetime', Clock)
    app = FastAPI()
    app.include_router(api.router)
    client = TestClient(app)

    def serve(**files):
        for name, rows in files.items():
            _put(mini_r2_env, f'ae-{name.replace("_", "/")}', *rows)
        assert ingest.run_ingest('manual')['error'] is None
        with db.viz_conn() as conn:
            conn.execute("UPDATE projects SET display_name = upper(project_id) WHERE project_id LIKE 'ae-%'")
            conn.commit()
        return lambda **params: client.get('/api/api-errors', params=params).json()
    return serve


def test_the_rollup_and_the_live_count_agree(serve):
    early, late = NOW - timedelta(hours=30), NOW - timedelta(hours=2)
    shared = [_lost('a', timestamp=early.isoformat()), _lost('b', timestamp=early.isoformat()), _unknown('c', late),
              _failed('d', message='Connection error.') | {'timestamp': late.isoformat()}]
    get = serve(p_s=shared, p_fork=shared, q_t=[_lost('e', timestamp=late.isoformat())])
    whole = {(early.hour, 'connection_lost'): 2, (late.hour, 'connection_lost'): 1,
             (late.hour, 'connection_error'): 1, (late.hour, 'unknown'): 1}
    for rng, bucket_s in (('100h', 3600), ('99h', 1800)):
        for project, expected in ((None, whole), ('ae-q', {(late.hour, 'connection_lost'): 1}), ('nowhere', {})):
            body = get(range=rng, **({'project': project} if project else {}))
            assert (body['range'], body['project'], body['bucket_s']) == (rng, project, bucket_s)
            counts: Counter = Counter()
            for row in body['buckets']:
                counts[_at(row['ts']).hour, row['kind']] += row['n']
            assert counts == expected, (rng, project)
            assert [(g['n'], g['project']) for g in body['unknown']] == ([(1, 'ae-p')] if project is None else [])
    assert [(_at(b['ts']), b['kind'], b['n']) for b in get(range='30d')['buckets']] == [  # the middle of six hours
        (datetime(2026, 1, 30, 9, tzinfo=timezone.utc), 'connection_lost', 2),
        *((datetime(2026, 1, 31, 9, tzinfo=timezone.utc), kind, 1) for kind in ('connection_error', 'connection_lost', 'unknown'))]


def test_the_list_opens_where_the_buckets_do(serve):
    """An hourly range opens at its whole first hour (08:00), a finer one at the second (09:34:56)."""
    day = datetime(2026, 1, 27, tzinfo=timezone.utc)
    times = {'out': (7, 59, 59), 'hour': (8, 0, 0), 'before': (9, 34, 55), 'second': (9, 34, 56)}
    get = serve(p_s=[_unknown(text, day.replace(hour=h, minute=m, second=s), text) for text, (h, m, s) in times.items()]
                + [_unknown('undated', None)])
    for rng, inside in (('100h', ['second', 'before', 'hour']), ('99h', ['second'])):
        body = get(range=rng)
        assert [g['text'] for g in body['unknown']] == inside
        assert sum(b['n'] for b in body['buckets']) == len(inside)


def test_unknown_errors_group_by_every_stored_field(serve):
    """Newest first, named after the newest record; one time is settled by file, then line."""
    old, new = NOW - timedelta(hours=9), NOW - timedelta(hours=1)
    wire = {'error': None, 'apiErrorStatus': 402, 'apiErrorType': 'billing'}
    get = serve(
        p_s=[_unknown('a1', old, **wire), _unknown('a2', new, **wire), _lost('known', timestamp=new.isoformat()),
             _failed('sys', status=402, type='billing', message='boom') | {'timestamp': new.isoformat()},
             _unknown('b', new, **wire | {'error': 'z'}), _unknown('c', new, **wire | {'apiError': 'y'}),
             _unknown('d', new, **wire | {'apiErrorStatus': '401'}), _unknown('e', new, **wire | {'apiErrorType': None}), _unknown('f', new, 'aaa', **wire),
             _unknown('c2', new, **wire | {'apiError': 'y'})],
        q_t=[_unknown('g', new, 'bbb', **wire), _unknown('a3', new, **wire), _unknown('a4', NOW, **wire | {'error': 'z'})])
    with db.viz_conn() as conn:  # the first of c's two lines now comes last in the heap
        conn.execute("UPDATE api_errors SET uuid = uuid WHERE uuid = 'c'")
        conn.commit()
    body = get(range='30d')
    assert [tuple(g[f] for f in _FIELDS) + (g['n'], g['session_id']) for g in body['unknown']] == [
        ('assistant', 'z', None, '402', 'billing', 'boom', 2, 't'), ('assistant', None, None, '402', 'billing', 'boom', 3, 's'),
        ('system', None, None, '402', 'billing', 'boom', 1, 's'), ('assistant', None, 'y', '402', 'billing', 'boom', 2, 's'),
        ('assistant', None, None, '401', 'billing', 'boom', 1, 's'), ('assistant', None, None, '402', None, 'boom', 1, 's'),
        ('assistant', None, None, '402', 'billing', 'aaa', 1, 's'), ('assistant', None, None, '402', 'billing', 'bbb', 1, 't')]
    newest, second = body['unknown'][:2]
    assert (newest['project'], newest['project_name'], _at(newest['first_ts']), _at(newest['last_ts'])) == ('ae-q', 'AE-Q', new, NOW)
    assert (second['project'], second['project_name'], _at(second['first_ts']), _at(second['last_ts'])) == ('ae-p', 'AE-P', old, new)
    assert body['unknown_omitted'] == 0
    assert sum(g['n'] for g in body['unknown']) == sum(b['n'] for b in body['buckets'] if b['kind'] == 'unknown') == 12


def test_the_list_stops_at_fifty_groups(serve):
    get = serve(p_s=[_unknown(f'{i}', NOW - timedelta(minutes=i), f'{i % 53}') for i in range(60)])
    body = get(range='30d')
    assert [g['text'] for g in body['unknown']] == [f'{i}' for i in range(50)]
    assert (body['unknown_omitted'], sum(g['n'] for g in body['unknown']), sum(b['n'] for b in body['buckets'])) == (3, 57, 60)


def test_a_guest_never_gets_the_list(serve, monkeypatch):
    """Through the whole app, whoever filled the cache and however old or broken it is."""
    serve(p_s=[_unknown('a', text='private words'), _lost('b', timestamp=NOW.isoformat())])
    config = {'web_password_hash': 'h', 'web_password_salt': 's'}
    monkeypatch.setattr(session, '_cached_user_config', lambda user_id: config)
    secret, generation = session.get_or_create_session_row(7, session.credential_fingerprint(config))
    monkeypatch.setattr(cache, '_refresh_pool', SimpleNamespace(submit=lambda run: run()))  # refresh and warm inline
    guest, user = (TestClient(whole_app, cookies={session.SESSION_COOKIE_NAME: token}, raise_server_exceptions=False)
                   for token in (session.make_guest_session_token(), session.make_session_token(7, secret, generation)))
    url, store = '/api/api-errors?range=7d', cache.response_cache

    def broken():
        raise RuntimeError('private words')

    def check(order):
        for client in order:
            answer = client.get(url)
            keys = {'range', 'project', 'bucket_s', 'buckets'}
            assert answer.json().keys() == (keys if client is guest else keys | {'unknown', 'unknown_omitted'})
            assert ('private words' in answer.text) is (client is user)
            assert {b['kind'] for b in answer.json()['buckets']} == {'unknown', 'connection_lost'}

    check([guest, user, guest])
    store.invalidate()
    check([guest, user, guest])  # stale, then refreshed
    store.clear()
    cache.warm(api_errors.api_errors, rng='7d')
    assert store.outcomes()['warm_run'] >= 1
    check([guest, user, guest])
    assert guest.get(url + '&project=ae-p').status_code == 403
    assert user.get(url + '&project=ae-p').json()['unknown']
    monkeypatch.setattr(api_errors.db, 'viz_conn', broken)
    monkeypatch.setattr(session, 'load_session_row', lambda user_id: (secret, generation, session.credential_fingerprint(config)))
    store.invalidate()
    check([guest, user, guest])  # the refresh fails, the stale entry stays
    store.clear()
    failed = guest.get(url)
    assert (failed.status_code, 'private' in failed.text) == (500, False)
