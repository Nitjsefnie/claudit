"""A reparse writes only the fact rows that differ from the stored ones."""
from __future__ import annotations

from copy import deepcopy

import pytest
from test_ingest import _fresh_db_fixture  # noqa: F401  pylint: disable=unused-import

from backend import constants, db
from backend.ingest_persist import _persist
from tests.persist_fact_fixture import persist_fact_fixture

_TABLES = ("records", "records_price", "tool_uses")


def _versions() -> dict[str, list]:
    """Each stored row's key and version: a rewritten row has a new version."""
    with db.viz_conn() as c:
        return {table: c.execute(f"SELECT line_num, t.xmin::text, t.ctid::text FROM {table} t JOIN files USING (file_id) "
                                 "WHERE project_id = 'copy-project' ORDER BY 1").fetchall() for table in _TABLES}


@pytest.mark.parametrize("change, rewritten", [
    ({}, ()),
    ({"tool_uses": {"lines_added": 14}}, ("tool_uses",)),
    ({"tool_uses": {"read_targets": ["/tmp/other"]}}, ("tool_uses",)),
    ({"records": {"cost_usd": 0.5}}, ("records_price",)),
    ({"records": {"reply_latency_s": 1.126}}, ("records", "records_price")),
], ids=["same", "tool churn", "tool target", "cost", "latency"])
def test_a_reparse_rewrites_only_what_changed(fresh_db, monkeypatch, change, rewritten):
    obj, proj, parsed, _expected = persist_fact_fixture(monkeypatch)
    again = deepcopy(parsed)
    for name, values in change.items():
        again[name][0].update(values)
    _persist(obj, proj, parsed, "1")
    before = _versions()
    _persist(obj, proj, again, "2")
    after = _versions()
    assert tuple(table for table in _TABLES if before[table] != after[table]) == rewritten
    with db.viz_conn() as c:
        assert c.execute("SELECT parser_version FROM files WHERE project_id = 'copy-project'").fetchall() == [("2",)]
    assert [len(rows) for rows in after.values()] == [10, 10, 3]


def test_rows_lost_or_gone_are_put_right(fresh_db, monkeypatch):
    """The comparison reads the stored rows, so what a schema change emptied
    comes back, and what a transcript no longer holds goes."""
    obj, proj, parsed, _expected = persist_fact_fixture(monkeypatch)
    again, fewer = deepcopy(parsed), deepcopy(parsed)
    _persist(obj, proj, parsed, "1")
    with db.viz_conn() as c:
        c.execute("DELETE FROM records_price")
        c.execute("DELETE FROM tool_uses")
        c.commit()
    _persist(obj, proj, again, "2")
    assert [len(rows) for rows in _versions().values()] == [10, 10, 3]
    _persist(obj, proj, {**fewer, "records": [], "tool_uses": fewer["tool_uses"][:1]}, "3")
    assert [len(rows) for rows in _versions().values()] == [0, 0, 1]


def test_an_unchanged_price_keeps_its_stamp_for_the_reprice(fresh_db, monkeypatch):
    obj, proj, parsed, _expected = persist_fact_fixture(monkeypatch)
    again = deepcopy(parsed)
    _persist(obj, proj, parsed, "1")
    monkeypatch.setattr(constants, "PRICING_VERSION", str(int(constants.PRICING_VERSION) + 1))
    before = _versions()
    _persist(obj, proj, again, "2")
    assert _versions() == before
