"""The smoke server environment sets no PARSER_VERSION.

Nothing reads it: consumers read the code constant
parser_version.PARSER_VERSION (SV-PARSER-VERSION — no env-var override
exists, and tests/test_ingest.py pins that it stays absent). A
PARSER_VERSION entry in the environment scripts/ci/smoke.py gives the
server it boots would be an inert suggestion of a switch that does not
exist. The guard fails if the entry returns.
"""
from __future__ import annotations

from scripts.ci import smoke as ci_smoke


def test_server_env_sets_no_parser_version(monkeypatch):
    """server_env() adds no PARSER_VERSION to the server's environment.

    monkeypatch scrubs any inherited PARSER_VERSION first, so the
    assertion is about what smoke.py itself adds, not about whatever the
    calling shell happened to export.
    """
    monkeypatch.delenv("PARSER_VERSION", raising=False)
    env = ci_smoke.server_env(0)
    assert "PARSER_VERSION" not in env
