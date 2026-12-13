"""API errors stored one row each, counted once across files, and rolled up per (hour, project, kind)."""
from __future__ import annotations

import json

import pytest

from test_ingest import (  # pylint: disable=unused-import
    _fresh_db_fixture as ingest_fresh_db_fixture,
    _mini_r2_env_fixture as ingest_mini_r2_env,
)
from test_ingest_incremental import _derived_snapshot, _force_full_and_compare, _run_and_assert_scope
from backend import db, ingest, timing


def _lost(uuid, hour: int | None = 10, **kw) -> dict:
    return {'type': 'assistant', 'uuid': uuid, 'timestamp': hour and f'2026-01-01T{hour}:30:00Z', 'isApiErrorMessage': True,
            'error': 'server_error', 'apiError': 'connection_failed', 'message': {'role': 'assistant', 'content': []}} | kw


def _failed(uuid, hour=10, **error) -> dict:
    return {'type': 'system', 'subtype': 'api_error', 'uuid': uuid, 'timestamp': f'2026-01-01T{hour}:30:00Z', 'error': error}


def _put(bucket, name, *rows):
    """Write <project>/<session>, or a subagent transcript when the name goes deeper."""
    path = bucket / (f'{name}.jsonl' if name.count('/') > 1 else f'{name}/{name.split("/")[1]}.jsonl')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('\n'.join(map(json.dumps, rows)), encoding='utf-8', newline='\n')
    return path


def _rollup() -> list[tuple]:
    with db.viz_conn() as conn:
        return conn.execute(
            "SELECT project_id, extract(hour FROM hour AT TIME ZONE 'UTC')::int, value, n FROM api_error_rollup "
            "JOIN projects USING (proj_id) JOIN dim_api_error_kind ON id = api_error_kind_id ORDER BY 1, 2, 3").fetchall()


def _counted() -> list[tuple]:
    """(file, line) of every stored error that counts."""
    with db.viz_conn() as conn:
        return [(key.rsplit('/', 1)[1].removesuffix('.jsonl'), line) for key, line in conn.execute(
            "SELECT file_key, line_num FROM api_errors JOIN files USING (file_id) WHERE is_canonical ORDER BY 1, 2").fetchall()]


@pytest.fixture(name='step')
def _step_fixture(monkeypatch, caplog):
    """Ingest once in the expected scope; an incremental run must leave what a full rebuild leaves."""
    monkeypatch.setattr(timing, 'TIMING_ON', True)

    def step(scope='incremental') -> list[tuple]:
        caplog.clear()
        _run_and_assert_scope(caplog, scope)
        rows = _rollup()
        _force_full_and_compare(caplog, _derived_snapshot())
        return rows
    return step


def test_a_copied_error_counts_once_for_the_lowest_file_key(fresh_db, mini_r2_env, step):
    """A forked session's main file copies its parent's records, in the same project or another."""
    copied = [_failed('e1', message='Connection error.'), _lost('e2')]
    _put(mini_r2_env, 'ae-p/fork', *copied, _lost('own', 12))
    _put(mini_r2_env, 'ae-q/other', *copied)
    owner = _put(mini_r2_env, 'ae-p/first', *copied, _lost('e2'), _lost(None, 11), _lost(None, 11))
    original = owner.read_bytes()
    whole = [('ae-p', 10, 'connection_error', 1), ('ae-p', 10, 'connection_lost', 1),
             ('ae-p', 11, 'connection_lost', 2), ('ae-p', 12, 'connection_lost', 1)]
    assert step('full') == whole
    assert _counted() == [('first', 1), ('first', 2), ('first', 4), ('first', 5), ('fork', 3)]
    owner.unlink()
    assert step() == [row for row in whole if row[1] != 11]
    assert _counted() == [('fork', 1), ('fork', 2), ('fork', 3)]
    (owner.parents[1] / 'fork/fork.jsonl').unlink()
    assert step() == [('ae-q', *row[1:]) for row in whole[:2]]
    owner.parent.mkdir(exist_ok=True)
    owner.write_bytes(original)  # the standing winner is in a file this run does not touch
    assert step() == whole[:3]
    assert _counted() == [('first', 1), ('first', 2), ('first', 4), ('first', 5)]


def test_an_hour_of_errors_alone_is_rolled_up_and_dropped_in_the_same_ingest(fresh_db, mini_r2_env, step):
    with db.viz_conn() as conn:
        conn.execute("INSERT INTO project_aliases (pattern, project_id) VALUES ('ae-tree-%', 'ae-p')")
        conn.commit()
    assert step('full') == []
    path = _put(mini_r2_env, 'ae-p/s/subagents/agent-a1', _lost('e1'))
    assert step() == [('ae-p', 10, 'connection_lost', 1)]
    _put(mini_r2_env, 'ae-p/s/subagents/agent-a1', _lost('e2', 11), _lost('e3', 11), _lost('undated', None))
    assert step() == [('ae-p', 11, 'connection_lost', 2)]
    folded = _put(mini_r2_env, 'ae-tree-1/t', _lost('e4', 12))
    assert step() == [('ae-p', 11, 'connection_lost', 2), ('ae-p', 12, 'connection_lost', 1)]
    path.unlink()
    assert step() == [('ae-p', 12, 'connection_lost', 1)]
    folded.unlink()
    assert step() == []


def test_every_column_is_stored_and_hostile_text_is_safe(fresh_db, mini_r2_env):
    long = 'x' * 300
    _put(mini_r2_env, 'ae-p/s',
         _lost('a\x00b', timestamp='2026-01-02T06:30:00+20:00', error='new\x00', apiError='kind', apiErrorStatus=402, apiErrorType='billing', message={'content': [{'type': 'text', 'text': long}]}),
         _failed('\x00', status=529, type='overloaded', message=long), _failed('\x00', message='Connection error.'), _lost(long, 11))
    assert ingest.run_ingest('manual')['error'] is None
    with db.viz_conn() as conn:
        rows = conn.execute(
            "SELECT line_num, value, uuid, error, api_error, api_error_status, api_error_type, error_text, is_system, is_canonical, "
            "ts = '2026-01-01T10:30Z' FROM api_errors JOIN dim_api_error_kind ON id = api_error_kind_id ORDER BY 1").fetchall()
    assert rows == [
        (1, 'unknown', 'ab', 'new', 'kind', '402', 'billing', long[:200], False, True, True),
        (2, 'unknown', None, None, None, '529', 'overloaded', long[:200], True, True, True),
        (3, 'connection_error', None, None, None, None, None, None, True, True, True),
        (4, 'connection_lost', long, None, None, None, None, None, False, True, False)]


def test_the_canonical_pass_counts_the_rows_it_flips(fresh_db, mini_r2_env):
    _put(mini_r2_env, 'ae-p/s', _lost('e1'), _lost('e1'), _lost(None))
    assert ingest.run_ingest('manual')['error'] is None
    assert ingest.recompute_canonical() == 0
    with db.viz_conn() as conn:
        conn.execute('UPDATE api_errors SET is_canonical = NOT is_canonical')
        conn.commit()
    assert ingest.recompute_canonical() == 3
    assert _counted() == [('s', 1), ('s', 3)]
