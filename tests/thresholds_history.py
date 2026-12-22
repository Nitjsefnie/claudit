"""Bounded git responses for tests of the judged range's readers."""
from __future__ import annotations

import json
import subprocess


def stub_history(monkeypatch, module, root, message, base):
    def read_range(argv, **kwargs):
        assert kwargs == {'capture_output': True, 'check': False, 'timeout': 10}
        log = ['git', '-C', str(root), 'log', '--format=%B', 'base..HEAD']
        if argv == log:
            payload = message.encode()
        elif argv == [part.replace('%B', '%s') for part in log]:
            payload = message.partition('\n')[0].encode()
        else:
            assert argv == ['git', '-C', str(root), 'show',
                            'base:.github/ci-thresholds.json']
            payload = json.dumps(base).encode()
        return subprocess.CompletedProcess(argv, 0, payload)
    monkeypatch.setattr(module.subprocess, 'run', read_range)
