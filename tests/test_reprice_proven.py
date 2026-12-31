"""An incremental run looks for stale prices once per process and version."""
from dataclasses import replace

from test_ingest import _fresh_db_fixture  # noqa: F401  # pylint: disable=unused-import
from tests.reprice_fixture_builders import seed_record
from backend import constants, db, ingest_reprice
from backend.ingest_scope import Scope


def _stale() -> int:
    with db.viz_conn() as c:
        return c.execute("SELECT count(*) FROM records_price rp LEFT JOIN dim_pricing_version v "
                         "ON v.id = rp.pricing_version_id WHERE v.value IS DISTINCT FROM %s",
                         (constants.PRICING_VERSION,)).fetchall()[0][0]


def test_a_priced_table_is_read_again_by_a_full_run_or_a_new_version(fresh_db, monkeypatch):
    scope = Scope(full=False, fingerprint="", dirty_limit=1)
    monkeypatch.setattr(ingest_reprice, "current_scope", lambda: scope)
    monkeypatch.setattr(ingest_reprice, "_all_priced_at", None)
    with db.viz_conn() as c:
        seed_record(c, "b/reprice-test/s.jsonl", 1)
        c.commit()
    ingest_reprice.reprice_stale()
    assert _stale() == 0, "the first run of a process reads the table"

    with db.viz_conn() as c:
        c.execute("UPDATE records_price SET pricing_version_id = NULL")
        c.commit()
    ingest_reprice.reprice_stale()
    assert _stale() == 1, "a later incremental run does not"
    monkeypatch.setattr(ingest_reprice, "current_scope", lambda: replace(scope, full=True))
    ingest_reprice.reprice_stale()
    assert _stale() == 0
    monkeypatch.setattr(ingest_reprice, "current_scope", lambda: scope)
    monkeypatch.setattr(constants, "PRICING_VERSION", str(int(constants.PRICING_VERSION) + 1))
    ingest_reprice.reprice_stale()
    assert _stale() == 0
