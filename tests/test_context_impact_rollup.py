"""The per-day context-impact rollup: hand-computed rows, and incremental = full."""
from __future__ import annotations

import pytest

from backend.target_paths import relative_key


@pytest.mark.parametrize('path,start,key', [
    ('/repo/src/a.py', '/repo', 'src/a.py'),
    ('/repo/src/a.py', '/repo/', 'src/a.py'),
    ('/repo/a/../b.py', '/repo', 'b.py'),
    ('/repo/../x', '/repo', '/repo/../x'),
    ('/repo2/x', '/repo', '/repo2/x'),
    ('/repo/Src', '/Repo', '/repo/Src'),
    ('/repo/', '/repo', '.'),
    ('/etc/x', '/', 'etc/x'),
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
