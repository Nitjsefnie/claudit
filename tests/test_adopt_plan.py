"""Keep adopt_original_models on a hashable join of the split uuid identity.
IS NOT DISTINCT FROM over the three parts cannot hash or merge, forcing a
nested loop whose inner side scans records once per replayed copy. Equality
on rebuilt identity text permits a hash join; equal texts imply equal parts
because uuid_split and schema CHECKs enforce disjoint component encodings.
Seed a balanced winner/replay population, EXPLAIN the actual captured adoption
statement and reject Nested Loop, then verify every replay adopts its winner's model."""
from __future__ import annotations

import re
from typing import Any

import pytest

from test_ingest import _fresh_db_fixture as ingest_fresh_db_fixture  # pylint: disable=unused-import
from test_adoption_rate_state import _seed_many
from backend import db, ingest_reprice, ingest_rollup_state
from backend.ingest_abort import IngestAborted
from backend.ingest_scope import Scope
from tests import dims_seed, plan_capture

_PAIRS = 1500  # 3,000 records: a nested loop inner-scan runs millions of tuple checks


def _identity_join(plan: dict[str, Any]) -> dict[str, Any]:
    joins = []
    for node in plan_capture.walk(plan):
        condition = " ".join(node.get(key, "") for key in
                             ("Join Filter", "Hash Cond", "Merge Cond"))
        aliases = set(re.findall(r"\b(\w+)\.(?:uuid_col|fallback)\b", condition))
        if len(aliases) == 2:
            joins.append(node)
    assert len(joins) == 1, "identify the UUID join, excluding UPDATE and sidecar joins"
    return joins[0]


def _assert_identity_join(plan: dict[str, Any]) -> None:
    node = _identity_join(plan)
    assert node["Node Type"] in ("Hash Join", "Merge Join"), (
        "UUID join cross-scans originals for every replay (including "
        f"Materialize over an index-fed scan): {node['Node Type']}")


def _explaining(plans: list[dict[str, Any]], guard_prices: bool = False):
    """EXPLAIN the records-adopt statements before they run."""
    def watch(conn: Any, statement: str, params: Any) -> None:
        # Reissue after every commit; bound EXPLAIN and real batch execution.
        conn.execute("SET LOCAL statement_timeout = '30s'")
        identity = re.search(r"records r JOIN winners w", statement)
        price = guard_prices and "FROM records r JOIN records_price rp" in statement
        if price or ("adopt AS" in statement and (identity or "FROM model_adoption_candidates" in statement)):
            # Plain EXPLAIN: reject a pathological plan unexecuted.
            plans.append(plan_capture.explain(conn, statement, params, "FORMAT JSON"))
            if identity:
                _assert_identity_join(plans[-1]["Plan"])
            assert not price, "reuse the UPDATE's returned rate state instead of rereading records"
    return watch


def _seed(rollout: str | None = None) -> tuple[int, int]:
    """Winner/replay copies sharing every identity; return the model ids.

    With `rollout`, the identities are that uuid's counters and no statistics exist."""
    with db.viz_conn() as conn:
        dims_seed.seed_project(conn, "q")
        conn.execute(
            "INSERT INTO files (file_key, project_id, session_id, is_main, "
            "r2_etag, r2_size_bytes, r2_last_modified, parsed_at, "
            "parser_version) VALUES "
            "('win', 'q', 's', TRUE, 'e', 1, now(), now(), 'v'), "
            "('rep', 'q', 's', FALSE, 'e', 1, now(), now(), 'v')"
        )
        winner_model = dims_seed.dim_id(conn, "dim_model", "winner-model")
        replay_model = dims_seed.dim_id(conn, "dim_model", "replay-model")
        for key, model, replay in (("win", winner_model, False), ("rep", replay_model, True)):
            conn.execute(
                "INSERT INTO records (file_id, line_num, uuid_col, seq, fallback, ts, "
                "model_id, is_canonical, is_replay) "
                "SELECT f.file_id, i, rollout, CASE WHEN rollout IS NOT NULL THEN i END, "
                "       CASE WHEN rollout IS NULL THEN 'ident-' || i END, "
                "       '2026-01-01T00:00Z'::timestamptz + i * interval '1 minute', "
                "       %s, %s, %s "
                "  FROM generate_series(1, %s) i "
                "  JOIN files f ON f.file_key = %s CROSS JOIN (SELECT %s::uuid AS rollout) u",
                (model, not replay, replay, _PAIRS, key, rollout),
            )
        if rollout is None:
            conn.execute("ANALYZE records")
        conn.commit()
    return winner_model, replay_model


def test_records_adopts_on_a_hashable_join_not_a_nested_loop(
        fresh_db, monkeypatch: pytest.MonkeyPatch) -> None:
    """No Nested Loop in the actual plan; every replay adopts its winner."""
    winner_model, replay_model = _seed()
    plans: list[dict] = []
    plan_capture.watch_statements(monkeypatch, _explaining(plans))
    assert ingest_rollup_state.adopt_original_models(Scope(True, "t", 1e9)) == _PAIRS

    assert plans, "the records-adopt statement was never executed"
    nodes = list(plan_capture.walk(plans[0]["Plan"]))
    print("join nodes:",
          sorted({n["Node Type"] for n in nodes if "Join" in n["Node Type"]
                  or n["Node Type"] == "Nested Loop"}))
    for node in nodes:
        print(node["Node Type"], node.get("Relation Name"),
              node.get("Join Type"), "rows", node.get("Plan Rows"))

    _assert_identity_join(plans[0]["Plan"])

    with db.viz_conn() as conn:
        row = conn.execute(
            "SELECT count(*) FILTER (WHERE model_id = %s), "
            "       count(*) FILTER (WHERE model_id <> %s) "
            "  FROM records WHERE is_replay",
            (winner_model, winner_model),
        ).fetchone()
        assert row is not None
        adopted, still = row
        row = conn.execute(
            "SELECT models FROM files WHERE file_key = 'rep'"
        ).fetchone()
        assert row is not None
        models = row[0]
    assert adopted == _PAIRS, f"{adopted} copies adopted, {_PAIRS} expected"
    assert still == 0, (
        f"{still} replayed copies kept a model other than the winner's "
        f"(winner {winner_model}, fork {replay_model})")
    assert "winner-model" in models


def test_scoped_adoption_reads_a_fork_the_statistics_miss_once(
        fresh_db, monkeypatch: pytest.MonkeyPatch) -> None:
    """Estimated at a few rows, a join would pair every replay with every original."""
    rollout = "018f0000-0000-7000-8000-000000000001"
    _seed(rollout)
    scope = Scope(False, "t", 1e9)
    scope.affected_uuids = {f"{rollout}:{i}" for i in range(1, _PAIRS + 1)}
    rows: list[int] = []

    def watch(conn: Any, statement: str, params: Any) -> None:
        if "TEMP TABLE model_adoption_candidates" in statement:
            plan = plan_capture.explain(conn, statement, params)["Plan"]
            rows.extend(node["Actual Loops"] * node["Actual Rows"] for node in plan_capture.walk(plan))

    plan_capture.watch_statements(monkeypatch, watch)
    assert ingest_rollup_state.adopt_original_models(scope) == _PAIRS
    assert rows and max(rows) <= 2 * _PAIRS, rows


def test_identity_join_above_default_batch_and_in_later_batch(fresh_db, monkeypatch):
    # 80,002 replays at the production limit: this reaches the ordered LIMIT
    # plan cliff that the small no-sidecar fixture cannot expose.
    _seed_many(2 * ingest_reprice.REPRICE_BATCH + 1)
    with db.viz_conn() as conn:
        conn.execute("ANALYZE records")
        conn.execute("ANALYZE records_price")
        conn.commit()
    plans = []

    def batch_plans():
        return [plan for plan in plans if any(
            n.get("Relation Name") == "model_adoption_candidates"
            for n in plan_capture.walk(plan["Plan"]))]

    plan_capture.watch_statements(monkeypatch, _explaining(plans, guard_prices=True))
    with pytest.raises(IngestAborted):
        ingest_rollup_state.adopt_original_models(should_stop=lambda: len(batch_plans()) >= 2)
    assert len(plans) == 3, "one identity join and two batches; no duplicate rate reads"
    _assert_identity_join(plans[0]["Plan"])
    for plan in batch_plans():
        nodes = list(plan_capture.walk(plan["Plan"]))
        assert any(node.get("Relation Name") == "model_adoption_candidates"
                   and node["Node Type"] == "Index Scan" for node in nodes)
        assert not any("uuid_col" in node.get("Join Filter", "") for node in nodes), (
            "later batches read staged keys instead of repeating the identity join")
    with db.viz_conn() as conn:
        row = conn.execute(
            "SELECT count(*) FROM records r JOIN dim_model dm ON dm.id=r.model_id "
            "WHERE r.is_replay AND dm.value='gpt-5.6-sol'").fetchone()
        assert row is not None
        assert row[0] == 2 * ingest_reprice.REPRICE_BATCH
