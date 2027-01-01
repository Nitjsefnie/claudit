"""Which range presets an ingest warms."""
from test_ingest import _fresh_db_fixture  # noqa: F401  # pylint: disable=unused-import
from backend import cache, db, ingest_warm


def test_only_a_range_opened_lately_is_warmed(fresh_db, monkeypatch):
    warmed = []
    monkeypatch.setenv("CLAUDIT_WARM_CACHE", "1")
    monkeypatch.setattr(cache, "warm", lambda _fn, rng=None, **_kw: warmed.append(rng))
    monkeypatch.setattr(cache, "opened_ranges", dict.fromkeys(ingest_warm.WARM_RANGES, False))
    ingest_warm.warm_common()
    assert set(warmed) == {None, *ingest_warm.WARM_RANGES}, "a new deployment warms every preset"

    with db.viz_conn() as c:
        c.execute("UPDATE opened_range SET opened_at = now() - interval '15 days' WHERE rng <> 'all'")
        c.commit()
    cache.cache_response(lambda rng: {})(rng="90d")
    cache.cache_response(lambda rng: {})(rng="3d")
    for _ in range(2):  # the second reads the opening from the table, as after a restart
        warmed.clear()
        ingest_warm.warm_common()
        assert set(warmed) == {None, "all", "90d"}
        assert not any(cache.opened_ranges.values())
