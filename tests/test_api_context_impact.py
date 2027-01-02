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
from backend import api, buckets, db, ingest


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
        buckets.page_days(conn)
        start = _scalar(conn, "SELECT date_trunc('day', now() - interval '720 hours')")  # the endpoint's first day
        conn.execute("CREATE TEMP TABLE hours ON COMMIT DROP AS SELECT u.* FROM usage_rollup u "
                     "JOIN projects USING (proj_id) WHERE project_id = 'ci-q'")
        conn.execute("UPDATE usage_rollup u SET hour = %s FROM projects p WHERE p.proj_id = u.proj_id "
                     "AND p.project_id = 'ci-q'", [start])
        conn.execute("UPDATE hours SET hour = %s - interval '1 hour'", [start])
        conn.execute("INSERT INTO usage_rollup SELECT * FROM hours")
        # (project, days after the first day, path, calls, chars, read, instruction requests, instruction)
        for project, day, *row in (('ci-q', 0, 'new', 1, 7, 28, 0, 0), ('ci-q', -1, 'new', 1, 7, 700, 0, 0),
                                   ('ci-q', 0, 'instr', 0, 0, 0, 1, 14), ('ci-p', 0, 'z', 1, 7, 14, 0, 0)):
            conn.execute("INSERT INTO context_impact_rollup SELECT %s::date + %s::int, proj_id, %s, %s, %s, %s, %s, %s "
                         "FROM projects WHERE project_id = %s", [start, day, *row, project])
        conn.execute("DELETE FROM context_impact_rollup WHERE day = '-infinity'")  # as an older rebuild left it
        conn.commit()
    # totals 8.0, 4.0 and 4.0: a read outranks an instruction file, and a tie goes to the project first
    mixed = impact(range='30d').json()
    assert [(r['project'], r['path']) for r in mixed['rows']] == [('ci-q', 'new'), ('ci-p', 'z'), ('ci-q', 'instr')]
    body = impact(range='30d', project='ci-q').json()  # the day before is out of the rollup and usage_rollup alike
    assert (body['since'], body['requests'], body['input_tokens'], body['n_files']) == (start.date().isoformat(), 2, 21, 2)
    assert [(r['path'], r['read_chars']) for r in body['rows']] == [('new', 7.0), ('instr', 0.0)]
    assert impact(range='28d', project='ci-q').json()['requests'] == 0
    assert impact(range='all', project='ci-q').json()['n_files'] == 3
    empty = impact(range='30d', project='nowhere').json()
    assert (empty['rows'], empty['n_files'], empty['requests'], empty['read_token_requests']) == ([], 0, 0, 0.0)


def test_the_row_cap_leaves_the_totals_over_every_file(impact):
    with db.viz_conn() as conn:
        conn.execute("INSERT INTO context_impact_rollup SELECT day, proj_id, 'p' || lpad(i::text, 3, '0'), "
                     "0, 0, 0, 1, 7 * (i % 100 + 1) FROM projects, generate_series(0, 249) AS i, "
                     "unnest('{today,-infinity}'::date[]) AS day WHERE project_id = 'ci-q'")
        conn.commit()
    body = impact(range='all', project='ci-q').json()
    totals = sorted(((-7 * (i % 100 + 1), f'p{i:03d}') for i in range(250)))[:200]
    assert [(-r['instruction_token_requests'] * 3.5, r['path']) for r in body['rows']] == totals
    assert body['n_files'] == 251
    assert body['instruction_token_requests'] == sum(7 * (i % 100 + 1) for i in range(250)) / 3.5


@pytest.mark.parametrize("zone", ["America/Los_Angeles", "Pacific/Auckland"])
def test_a_day_of_the_page_holds_its_own_files_in_any_database_zone(fresh_db, mini_r2_env, monkeypatch, zone):
    monkeypatch.setenv("PGTZ", zone)
    db.reset_viz_pool()
    for day in (1, 2):  # noon in UTC
        _put(mini_r2_env, f'ci-z/s{day}', _req(day, 10, **{f'r{day}': f'/w/day{day}'}), _res(**{f'r{day}': 7}), _req(day, 11))
    assert ingest.run_ingest('manual')['error'] is None
    app = FastAPI()
    app.include_router(api.router)
    span = '2026-01-02T00:00:00Z..2026-01-03T00:00:00Z'
    body = TestClient(app).get('/api/context-impact', params={'range': span, 'project': 'ci-z'}).json()
    assert ([row['path'] for row in body['rows']], body['since'], body['requests']) == (['day2'], '2026-01-02', 2)
