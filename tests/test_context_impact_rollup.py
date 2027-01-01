"""The per-day context-impact rollup: hand-computed rows, and incremental = full."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from test_ingest import (  # pylint: disable=unused-import
    _fresh_db_fixture as ingest_fresh_db_fixture,
    _mini_r2_env_fixture as ingest_mini_r2_env,
)
from test_ingest_incremental import _derived_snapshot, _force_full_and_compare, _run_and_assert_scope
from backend import db, ingest, timing
from backend.target_paths import relative_key

_FIXTURE = Path(__file__).parents[1] / 'fixtures/parser/context_impact.jsonl'


def _req(day, tokens, uuid=None, **tools):
    """One request; each tool is a Read of a path, or a Bash command when it holds a space."""
    return {'type': 'assistant', 'uuid': uuid, 'timestamp': day and f'2026-01-0{day}T12:00:00Z', 'message': {
        'role': 'assistant', 'model': 'm', 'usage': {'input_tokens': tokens}, 'content': [
            {'type': 'tool_use', 'id': tid, 'name': 'Bash', 'input': {'command': arg}} if ' ' in arg else
            {'type': 'tool_use', 'id': tid, 'name': 'Read', 'input': {'file_path': arg}} for tid, arg in tools.items()]}}


def _res(failed=(), **chars):
    return {'type': 'user', 'message': {'role': 'user', 'content': [
        {'type': 'tool_result', 'tool_use_id': tid, 'content': 'x' * n, 'is_error': tid in failed}
        for tid, n in chars.items()]}}


def _put(bucket, name, *rows, cwd='/w', loaded=()):
    """Write <project>/<session>; line 1 starts it in `cwd` with the (path, chars) files loaded."""
    first = {'type': 'attachment', 'cwd': cwd, 'attachment': {
        'type': 'instructions', 'files': [{'path': p, 'content': 'x' * n} for p, n in loaded]}}
    path = bucket / name / f'{name.split("/")[1]}.jsonl'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('\n'.join(map(json.dumps, (first, *rows))), encoding='utf-8', newline='\n')
    return path


def _impact() -> list[tuple]:
    """(project, day of January, key, calls, chars, char-requests, requests loaded, their char-requests)."""
    with db.viz_conn() as conn:
        return [(*row[:4], *map(float, row[4:6]), *row[6:]) for row in conn.execute(
            "SELECT project_id, extract(day FROM day)::int, path_key, read_calls, read_chars, read_char_requests, "
            "instruction_requests, instruction_char_requests FROM context_impact_rollup JOIN projects USING (proj_id) "
            "WHERE project_id LIKE 'ci-%' AND day > '-infinity' ORDER BY 1, 2, 3").fetchall()]


def test_fixture_transcript_rolls_up_to_hand_computed_rows(fresh_db, mini_r2_env):
    path = _put(mini_r2_env, 'ci-p/s')
    path.write_bytes(_FIXTURE.read_bytes())
    assert ingest.run_ingest('manual')['error'] is None
    assert _impact() == [
        ('ci-p', 1, 'A', 0, 0, 0, 3, 28),  # 7 chars at lines 2 and 4, then 14 at line 6
        ('ci-p', 1, 'B', 0, 0, 0, 3, 21),  # 7 chars at lines 2, 4 and 6
        ('ci-p', 1, 'x', 2, 14, 14, 0, 0),  # two reads of 7, each carried by line 4 only
    ]


def test_each_read_rule(fresh_db, mini_r2_env):
    rows = [
        _req(1, 100, 'u1', many='cat /w/a /w/b /w/pic.PNG', bad='/w/bad', part='sed -n 1,3p /w/part', none='/w/none'),
        _res(failed=('bad',), many=9, bad=9, part=4, none=0),
        _req(1, 110, 'u2'), _req(2, 120, 'u3'),
        _req(None, 300, 'u4', undated='/w/undated'), _res(undated=5),
        _req(2, 140, 'u5', late='/w/late'), _res(late=5),
        _req(2, 70, 'u6', last='/w/last'), _res(last=3)]
    _put(mini_r2_env, 'ci-p/s', *rows)
    _put(mini_r2_env, 'ci-q/t', *rows)  # replays every request and read: never canonical
    assert ingest.run_ingest('manual')['error'] is None
    assert _impact() == [
        # u2 and u3 carry the first reads; u4 has no day; u5 is under half of u4, so it compacts; u6 at half does not
        ('ci-p', 1, 'a', 1, 3, 6, 0, 0),  # 9 chars over three targets, the picture included
        ('ci-p', 1, 'b', 1, 3, 6, 0, 0),
        ('ci-p', 1, 'part', 1, 4, 8, 0, 0),
        ('ci-p', 2, 'last', 1, 3, 0, 0, 0),  # no request follows
        ('ci-p', 2, 'late', 1, 5, 5, 0, 0),  # read by the compaction itself, carried by u6
    ]


def test_worktrees_folded_into_one_project_share_the_file_row(fresh_db, mini_r2_env):
    with db.viz_conn() as conn:
        conn.execute("INSERT INTO project_aliases (pattern, project_id) VALUES ('ci-tree-%', 'ci-p')")
        conn.commit()
    for name, cwd, tool in (('ci-p/s', '/repo', 'r1'), ('ci-tree-1/t', '/trees/1', 'r2')):
        _put(mini_r2_env, name, _req(1, 10, **{tool: f'{cwd}/src/f.py'}), _res(**{tool: 4}), _req(1, 11),
             cwd=cwd, loaded=[(f'{cwd}/A', 2)])
    assert ingest.run_ingest('manual')['error'] is None
    assert _impact() == [('ci-p', 1, 'A', 0, 0, 0, 4, 8), ('ci-p', 1, 'src/f.py', 2, 8, 8, 0, 0)]


def test_growth_rederives_earlier_reads(fresh_db, mini_r2_env, monkeypatch, caplog):
    monkeypatch.setattr(timing, 'TIMING_ON', True)
    rows = [_req(1, 10, r='/w/x'), _res(r=6), _req(1, 20)]
    _put(mini_r2_env, 'ci-p/s', *rows, loaded=[('/w/A', 3)])
    # A quiet transcript with a read on the same day, carried on a later one.
    _put(mini_r2_env, 'ci-p/quiet', _req(1, 10, q='/w/quiet'), _res(q=5), _req(4, 12))
    _run_and_assert_scope(caplog, 'full')
    quiet = ('ci-p', 1, 'quiet', 1, 5, 5, 0, 0)
    day1 = [('ci-p', 1, 'A', 0, 0, 0, 2, 6), quiet]
    assert _impact() == [*day1, ('ci-p', 1, 'x', 1, 6, 6, 0, 0)]

    for more, loaded_day3 in (([_req(2, 100), _req(3, 90)], 1), ([_req(3, 40), _req(3, 50)], 3)):
        rows += more  # the second batch opens with a compaction, so x stays at three carriers
        _put(mini_r2_env, 'ci-p/s', *rows, loaded=[('/w/A', 3)])
        caplog.clear()
        _run_and_assert_scope(caplog, 'incremental')
        assert _impact() == [*day1, ('ci-p', 1, 'x', 1, 6, 18, 0, 0), ('ci-p', 2, 'A', 0, 0, 0, 1, 3),
                             ('ci-p', 3, 'A', 0, 0, 0, loaded_day3, 3 * loaded_day3)]
    _force_full_and_compare(caplog, _derived_snapshot())


def test_a_flipped_request_rederives_a_clean_transcript(fresh_db, mini_r2_env, monkeypatch, caplog):
    """The shared request counts in ci-a while that file exists, else in ci-b, whose read is on another day."""
    monkeypatch.setattr(timing, 'TIMING_ON', True)
    _put(mini_r2_env, 'ci-b/b', _req(1, 10, r='/w/x'), _res(r=6), _req(2, 100, 'shared'), _req(3, 40), _req(3, 45))
    owner = _put(mini_r2_env, 'ci-a/a', _req(2, 100, 'shared'))
    original = owner.read_bytes()
    _run_and_assert_scope(caplog, 'full')
    assert _impact() == [('ci-b', 1, 'x', 1, 6, 12, 0, 0)]  # the two requests of day 3
    for change, carried in ((owner.unlink, 6), (lambda: owner.write_bytes(original), 12)):
        change()  # counted in ci-b, the shared request makes 40 a compaction
        caplog.clear()
        _run_and_assert_scope(caplog, 'incremental')
        assert _impact() == [('ci-b', 1, 'x', 1, 6, carried, 0, 0)]
        _force_full_and_compare(caplog, _derived_snapshot())


@pytest.mark.parametrize('path,start,key', [
    ('/repo/src/a.py', '/repo', 'src/a.py'),
    ('/repo/src/a.py', '/repo/', 'src/a.py'),
    ('/repo/a/../b.py', '/repo', 'b.py'),
    ('/repo/../x', '/repo', '/repo/../x'),
    ('/repo2/x', '/repo', '/repo2/x'),
    ('/repo/Src', '/Repo', '/repo/Src'),
    ('/repo/', '/repo', '.'),
    ('/etc/x', '/', 'etc/x'),
    ('//a/b', '/', 'a/b'),
    ('//', '/', '.'),
    ('/repo/x', None, '/repo/x'),
    ('/repo/x', '', '/repo/x'),
    ('./x', '/repo', './x'),
    ('x', 'C:\\w', 'x'),
    ('c:/w/sub/../a.py', 'C:\\w', 'a.py'),
    ('C:\\W\\a.py', 'C:\\w', 'C:\\W\\a.py'),
    ('c:/w', 'C:\\w\\', '.'),
    ('C:\\a.py', 'c:/', 'a.py'),
    ('c:/other/a.py', 'C:\\w', 'C:\\other\\a.py'),
    ('c:/w/a.py', None, 'C:\\w\\a.py'),
    ('\\\\srv\\share\\w\\a', '\\\\srv\\share\\w', 'a'),
    ('\\\\?\\C:\\w\\..\\a', '\\\\?\\C:\\w', '..\\a'),
    ('\\\\?\\C:\\w\\a', 'C:\\w', '\\\\?\\C:\\w\\a'),
    ('/c/w/a', 'C:\\w', '/c/w/a'),
    ('C:\\w\\a', '/c/w', 'C:\\w\\a'),
])
def test_relative_key(path, start, key):
    assert relative_key(path, start) == key
