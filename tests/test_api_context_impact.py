"""GET /api/context-impact over the rollup of ingested transcripts."""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from test_ingest import (  # pylint: disable=unused-import
    _fresh_db_fixture as ingest_fresh_db_fixture,
    _mini_r2_env_fixture as ingest_mini_r2_env,
    _scalar,
)
from test_context_impact_rollup import _FIXTURE, _put, _req, _res
from backend import api, db, ingest


@pytest.fixture(name="impact")
def _impact_fixture(fresh_db, mini_r2_env):
    """The fixture transcript in ci-p (3 requests, inputs 10, 11, 5) and a two-request read in ci-q."""
    _put(mini_r2_env, 'ci-p/s').write_bytes(_FIXTURE.read_bytes())
    _put(mini_r2_env, 'ci-q/t', _req(1, 10, r='/w/q'), _res(r=7), _req(1, 11))
    assert ingest.run_ingest('manual')['error'] is None
    app = FastAPI()
    app.include_router(api.router)
    client = TestClient(app)
    return lambda **params: client.get('/api/context-impact', params=params)


def _row(project, path, calls, chars, read, requests, instruction):
    return {'project': project, 'project_name': project, 'path': path, 'read_calls': calls, 'read_chars': chars,
            'read_token_requests': read, 'instruction_requests': requests, 'instruction_token_requests': instruction,
            'total_token_requests': read + instruction}


def test_payload_is_the_rollup_over_the_window(impact):
    body = impact(range='all', project='ci-p').json()
    with db.viz_conn() as conn:
        epoch = _scalar(conn, "SELECT 'epoch'::timestamptz::date")
    assert body == {  # character-requests / 3.5: A 28, B 21, x 14; the requests carry inputs 10 + 11 + 5
        'range': 'all', 'project': 'ci-p', 'since': epoch.isoformat(), 'requests': 3, 'input_tokens': 26,
        'read_token_requests': 4.0, 'instruction_token_requests': 14.0, 'n_files': 3,
        'rows': [_row('ci-p', 'A', 0, 0.0, 0.0, 3, 8.0), _row('ci-p', 'B', 0, 0.0, 0.0, 3, 6.0),
                 _row('ci-p', 'x', 2, 14.0, 4.0, 0, 0.0)]}
    both = impact(range='all').json()
    assert [r['project'] for r in both['rows'] if r['project'].startswith('ci-')] == ['ci-p', 'ci-p', 'ci-p', 'ci-q']
    assert [r for r in both['rows'] if r['project'] == 'ci-q'] == [_row('ci-q', 'q', 1, 7.0, 2.0, 0, 0.0)]
    with db.viz_conn() as conn:
        requests, tokens = conn.execute(
            'SELECT sum(requests), sum(fresh_tokens + cache_creation_tokens + cache_read_tokens) FROM usage_rollup'
        ).fetchall()[0]
        n_files = _scalar(conn, 'SELECT count(*) FROM (SELECT DISTINCT proj_id, path_key FROM context_impact_rollup) d')
    assert (both['requests'], both['input_tokens'], both['n_files']) == (requests, tokens, n_files)


def test_range_and_project_select_whole_days_of_one_project(impact):
    with db.viz_conn() as conn:
        conn.execute("INSERT INTO context_impact_rollup SELECT current_date - d, proj_id, 'new', 1, 7, 7, 0, 0 "
                     "FROM projects, (VALUES (0), (40)) AS days(d) WHERE project_id = 'ci-q'")
        conn.commit()
        since = _scalar(conn, "SELECT current_date - 30")
    body = impact(range='30d', project='ci-q').json()
    assert (body['since'], body['n_files'], [r['path'] for r in body['rows']]) == (since.isoformat(), 1, ['new'])
    assert impact(range='all', project='ci-q').json()['n_files'] == 2
    empty = impact(range='30d', project='nowhere').json()
    assert (empty['rows'], empty['n_files'], empty['requests'], empty['read_token_requests']) == ([], 0, 0, 0.0)


def test_the_row_cap_leaves_the_totals_over_every_file(impact):
    with db.viz_conn() as conn:
        conn.execute("INSERT INTO context_impact_rollup SELECT current_date, proj_id, 'p' || lpad(i::text, 3, '0'), "
                     "0, 0, 0, 1, 7 * (i % 100 + 1) FROM projects, generate_series(0, 249) AS i "
                     "WHERE project_id = 'ci-q'")
        conn.commit()
    body = impact(range='all', project='ci-q').json()
    totals = sorted(((-7 * (i % 100 + 1), f'p{i:03d}') for i in range(250)))[:200]
    assert [(-r['instruction_token_requests'] * 3.5, r['path']) for r in body['rows']] == totals
    assert body['n_files'] == 251
    assert body['instruction_token_requests'] == sum(7 * (i % 100 + 1) for i in range(250)) / 3.5
