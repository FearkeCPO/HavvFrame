"""LedgerX upgrade ranks: storage, snapshot diffs, rank-aware events and read model."""
from __future__ import annotations

import sqlite3

import pytest

from havvframe.core.db import Database
from havvframe.core.models import InventorySnapshot
from havvframe.inventory.ledger import InventoryLedger
from havvframe.ui.data import arcane_cells, inventory_rows

ARC = "/Lotus/Upgrades/CosmeticEnhancers/Defensive/InstantShieldOnDamage"
OTHER = "/Lotus/Upgrades/Mods/Immortal/ImmortalTwoMod"


@pytest.fixture()
def db(tmp_path, catalog_path):
    database = Database(tmp_path / "ledger_ranks.sqlite", catalog_path=catalog_path)
    yield database
    database.close()


def _snap(upgrades=None, levels=None, stacks=None):
    snapshot = InventorySnapshot()
    snapshot.upgrades = dict(upgrades or {})
    snapshot.upgrade_levels = levels
    snapshot.stacks = dict(stacks or {})
    return snapshot


def _led(db):
    return InventoryLedger(db, clock=lambda: 1000.0)


def _event_rows(db):
    return [
        dict(r)
        for r in db.query(
            "SELECT section, ref, delta, reason, resolved, rank FROM ledger_events ORDER BY id"
        )
    ]


def test_snapshot_roundtrip_keeps_exact_rank_distribution(db):
    led = _led(db)
    led.apply_snapshot(_snap({ARC: 3}, {ARC: {5: 1, 2: 1, 0: 1}}), "seed", ts=100)
    assert led.state()["upgrade"] == {ARC: 3}
    snap = led.to_snapshot()
    assert snap.upgrades == {ARC: 3}
    assert snap.upgrade_levels == {ARC: {5: 1, 2: 1, 0: 1}}


def test_add_event_rank_changes_only_that_bucket_and_aggregate(db):
    led = _led(db)
    led.apply_snapshot(_snap({ARC: 3}, {ARC: {5: 1, 2: 1, 0: 1}}), "seed", ts=100)
    assert led.add_event(
        "upgrade", ARC, -1, "sale", "wfmarket", detail="продажа", rank=5
    ) is True
    assert led.state()["upgrade"] == {ARC: 2}
    assert led.to_snapshot().upgrade_levels == {ARC: {2: 1, 0: 1}}
    ev = led.events(limit=1)[0]
    assert ev["section"] == "upgrade" and ev["delta"] == -1 and ev["rank"] == 5
    assert ev["reason"] == "sale"

    # Wrong / absent rank: local no-op, no event, no partial bucket change.
    assert led.add_event("upgrade", ARC, -1, "sale", rank=4) is False
    assert led.add_event("upgrade", ARC, -1, "sale", rank=-1) is False
    assert led.add_event("upgrade", ARC, -1, "sale", rank=True) is False
    assert led.state()["upgrade"] == {ARC: 2}
    assert len(led.events(limit=100)) == 1

    # Ranked overdraw clamps to the bucket, never borrows another rank's copies.
    assert led.add_event("upgrade", ARC, -100, "sale", rank=2) is True
    assert led.state()["upgrade"] == {ARC: 1}
    assert led.to_snapshot().upgrade_levels == {ARC: {0: 1}}
    ev = led.events(limit=1)[0]
    assert ev["rank"] == 2 and ev["delta"] == -1
    assert "запрошено: -100" in ev["detail"]

    # An aggregate (rank=None) upgrade edit changes the total and invalidates ranks.
    assert led.add_event("upgrade", ARC, -1, "manual") is True
    assert ARC not in led.state().get("upgrade", {})
    assert led.to_snapshot().upgrade_levels == {}
    newest = db.query_one("SELECT rank FROM ledger_events ORDER BY id DESC LIMIT 1")
    assert newest["rank"] is None


def test_unknown_distribution_never_invents_rank0(db):
    led = _led(db)
    led.apply_snapshot(_snap({ARC: 2}, None), "seed", ts=100)
    assert led.to_snapshot().upgrade_levels == {}
    # Aggregate > 0 with no rank rows = unknown: ranked edits are refused.
    assert led.add_event("upgrade", ARC, -1, "sale", rank=0) is False
    assert led.add_event("upgrade", ARC, 1, "reward", rank=0) is False
    assert led.state()["upgrade"] == {ARC: 2}
    assert led.events() == []
    # A brand-new upgrade ref (aggregate 0) may start a known bucket.
    assert led.add_event("upgrade", OTHER, 1, "reward", rank=0) is True
    assert led.state()["upgrade"] == {ARC: 2, OTHER: 1}
    assert led.to_snapshot().upgrade_levels == {OTHER: {0: 1}}
    # Rank on a non-upgrade section is ignored and stays NULL.
    assert led.add_event("stack", "/x", 1, "reward", rank=5) is True
    assert led.events(limit=1)[0]["rank"] is None


def test_same_total_rank_rebalance_is_visible_but_not_unresolved(db):
    led = _led(db)
    led.apply_snapshot(_snap({ARC: 1}, {ARC: {0: 1}}), "seed", ts=100)
    result = led.apply_snapshot(_snap({ARC: 1}, {ARC: {5: 1}}), "alecaframe", ts=200)
    assert result["first"] is False
    assert result["changed"] == 1
    assert result["added"] == 0 and result["removed"] == 0
    assert led.state()["upgrade"] == {ARC: 1}
    assert led.unresolved() == []
    rows = _event_rows(db)
    assert len(rows) == 2
    assert {(r["rank"], r["delta"], r["reason"], r["resolved"]) for r in rows} == {
        (0, -1, "rank_change", 1),
        (5, 1, "rank_change", 1),
    }
    assert all(r["section"] == "upgrade" and r["ref"] == ARC for r in rows)
    assert led.to_snapshot().upgrade_levels == {ARC: {5: 1}}
    # The newest snapshot event list exposes the new nullable rank field.
    assert {e["rank"] for e in led.events(limit=10)} == {0, 5}


def test_unknown_to_known_learns_silently_and_known_stays_on_unknown_same_total(db):
    led = _led(db)
    led.apply_snapshot(_snap({ARC: 2}, None), "seed", ts=100)
    result = led.apply_snapshot(
        _snap({ARC: 2}, {ARC: {5: 1, 0: 1}}), "alecaframe", ts=200
    )
    assert result["first"] is False and result["changed"] == 0
    assert led.events() == [] and led.unresolved() == []
    assert led.to_snapshot().upgrade_levels == {ARC: {5: 1, 0: 1}}

    # known -> unknown with the SAME total keeps the known breakdown, no events.
    led.apply_snapshot(_snap({ARC: 2}, None), "alecaframe", ts=300)
    assert led.events() == [] and led.unresolved() == []
    assert led.to_snapshot().upgrade_levels == {ARC: {5: 1, 0: 1}}
    assert led.state()["upgrade"] == {ARC: 2}

    # A total change towards an unknown distribution invalidates it honestly.
    led.apply_snapshot(_snap({ARC: 1}, None), "alecaframe", ts=400)
    assert led.to_snapshot().upgrade_levels == {}
    ev = led.events(limit=1)[0]
    assert ev["rank"] is None and ev["delta"] == -1 and ev["reason"] == "snapshot"
    assert [(e["delta"], e["rank"]) for e in led.unresolved()] == [(-1, None)]


def test_unknown_to_known_with_changed_total_keeps_aggregate_event_rankless(db):
    led = _led(db)
    led.apply_snapshot(_snap({ARC: 1}, None), "seed", ts=100)
    led.apply_snapshot(_snap({ARC: 2}, {ARC: {5: 2}}), "alecaframe", ts=200)
    assert led.state()["upgrade"] == {ARC: 2}
    assert led.to_snapshot().upgrade_levels == {ARC: {5: 2}}
    ev = led.events(limit=1)[0]
    assert ev["rank"] is None and ev["delta"] == 1 and ev["reason"] == "drop"
    assert led.unresolved() == []


def test_known_total_change_emits_ranked_events_and_rank_aware_deficits(db):
    led = _led(db)
    led.apply_snapshot(_snap({ARC: 3}, {ARC: {5: 1, 0: 2}}), "seed", ts=100)
    led.apply_snapshot(_snap({ARC: 1}, {ARC: {5: 1}}), "alecaframe", ts=200)
    # One ranked deficit event for the missing rank-0 copies; no aggregate event.
    rows = _event_rows(db)
    assert len(rows) == 1
    assert rows[0]["rank"] == 0 and rows[0]["delta"] == -2
    assert rows[0]["reason"] == "snapshot" and rows[0]["resolved"] == 0
    assert led.state()["upgrade"] == {ARC: 1}
    assert led.to_snapshot().upgrade_levels == {ARC: {5: 1}}

    # A different rank does not explain the deficit; the same rank does (partially).
    assert led.consume_deficits(ARC, 1, rank=5) == 0
    assert led.consume_deficits(ARC, 1) == 0  # rank=None matches only aggregate (NULL) events
    assert [(e["delta"], e["rank"]) for e in led.unresolved()] == [(-2, 0)]
    assert led.consume_deficits(ARC, 1, rank=0) == 1
    unresolved = [(e["delta"], e["rank"]) for e in led.unresolved()]
    assert unresolved == [(-1, 0)]
    sale = [e for e in led.events(limit=10) if e["reason"] == "sale"]
    assert [(e["delta"], e["rank"]) for e in sale] == [(-1, 0)]
    assert led.consume_deficits(ARC, 1, rank=0) == 1
    assert led.unresolved() == []
    assert led.state()["upgrade"] == {ARC: 1}  # snapshot already lowered the aggregate


def test_set_qty_upgrade_invalidates_or_keeps_breakdown_consistently(db):
    led = _led(db)
    led.apply_snapshot(_snap({ARC: 2}, {ARC: {5: 1, 0: 1}}), "seed", ts=100)
    # No-op manual edit keeps the exact distribution.
    assert led.set_qty(ARC, 2, section="upgrade") is True
    assert led.to_snapshot().upgrade_levels == {ARC: {5: 1, 0: 1}}
    # A real aggregate edit invalidates the breakdown (never leaves a stale sum).
    assert led.set_qty(ARC, 4, section="upgrade") is True
    assert led.state()["upgrade"] == {ARC: 4}
    assert led.to_snapshot().upgrade_levels == {}
    ev = led.events(limit=1)[0]
    assert ev["reason"] == "manual" and ev["delta"] == 2 and ev["rank"] is None
    assert led.unresolved() == []


def test_clear_removes_rank_rows(db):
    led = _led(db)
    led.apply_snapshot(_snap({ARC: 2}, {ARC: {5: 1, 0: 1}}), "seed", ts=100)
    assert db.query("SELECT * FROM ledger_upgrade_ranks")
    led.clear()
    assert db.query("SELECT * FROM ledger_upgrade_ranks") == []
    assert led.to_snapshot().upgrade_levels == {}
    assert led.state()["upgrade"] == {}


def test_rank_write_rollback_keeps_state_events_and_ranks_consistent(db, monkeypatch):
    led = _led(db)
    led.apply_snapshot(_snap({ARC: 2}, {ARC: {5: 1, 0: 1}}), "seed", ts=100)
    before_state = led.state()
    before_events = _event_rows(db)
    before_ranks = db.query("SELECT ref, rank, qty FROM ledger_upgrade_ranks ORDER BY ref, rank")
    real_execute = db.execute
    real_executemany = db.executemany

    def failing_rank_write(sql, params=()):
        if "INSERT OR REPLACE INTO ledger_upgrade_ranks" in sql:
            raise sqlite3.OperationalError("rank write failed")
        return real_executemany(sql, params)

    monkeypatch.setattr(db, "executemany", failing_rank_write)
    with pytest.raises(sqlite3.OperationalError):
        led.apply_snapshot(_snap({ARC: 3}, {ARC: {5: 2, 0: 1}}), "alecaframe", ts=200)
    assert led.state() == before_state
    assert _event_rows(db) == before_events
    assert db.query("SELECT ref, rank, qty FROM ledger_upgrade_ranks ORDER BY ref, rank") == before_ranks

    def failing_state_write(sql, params=()):
        if sql.startswith("INSERT OR REPLACE INTO ledger_state"):
            raise sqlite3.OperationalError("state write failed")
        return real_execute(sql, params)

    monkeypatch.setattr(db, "execute", failing_state_write)
    with pytest.raises(sqlite3.OperationalError):
        led.add_event("upgrade", ARC, -1, "sale", rank=5, ts=300)
    assert led.state() == before_state
    assert _event_rows(db) == before_events
    assert db.query("SELECT ref, rank, qty FROM ledger_upgrade_ranks ORDER BY ref, rank") == before_ranks


def test_old_ledger_database_migrates_rank_column_and_table_without_backfill(db):
    # Simulate a pre-0.7 ledger: neither resolved nor rank exists on ledger_events.
    db.execute(
        "CREATE TABLE ledger_events (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, "
        "section TEXT, ref TEXT, delta INTEGER, reason TEXT, source TEXT, detail TEXT, "
        "dedupe TEXT)"
    )
    db.execute(
        "INSERT INTO ledger_events (ts, section, ref, delta, reason, source, detail) "
        "VALUES (1, 'stack', '/x', 1, 'reward', 'ee_log', 'old')"
    )
    led = InventoryLedger(db)
    cols = {str(r["name"]) for r in db.query("PRAGMA table_info(ledger_events)")}
    assert {"resolved", "rank"} <= cols
    old = led.events()[0]
    assert old["rank"] is None and old["delta"] == 1
    resolved = db.query_one("SELECT resolved FROM ledger_events WHERE id = ?", (old["id"],))
    assert int(resolved["resolved"]) == 0
    tables = {
        str(r["name"])
        for r in db.query("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    assert "ledger_upgrade_ranks" in tables

    # Legacy aggregate state without a distribution is NOT backfilled as rank 0.
    db.execute(
        "INSERT INTO ledger_state (section, ref, qty, updated_at) VALUES ('upgrade', ?, 2, 1)",
        (ARC,),
    )
    assert db.query("SELECT * FROM ledger_upgrade_ranks") == []
    assert led.to_snapshot().upgrade_levels == {}
    assert led.add_event("upgrade", ARC, -1, "sale", rank=0) is False
    assert led.state()["upgrade"] == {ARC: 2}

    # Re-opening runs the idempotent migration again without errors/duplication.
    again = InventoryLedger(db)
    cols2 = [str(r["name"]) for r in db.query("PRAGMA table_info(ledger_events)")]
    assert cols2.count("rank") == 1 and cols2.count("resolved") == 1
    assert again.state()["upgrade"] == {ARC: 2}


def test_read_model_uses_only_ledger_ranks_and_marks_unknown_cells(db):
    led = _led(db)
    arc = db.query_one(
        "SELECT id, game_ref, max_rank FROM items WHERE slug = 'arcane_barrier'"
    )
    mod = db.query_one(
        "SELECT id, game_ref, max_rank FROM items WHERE category = 'mod' "
        "AND game_ref IS NOT NULL AND game_ref != '' ORDER BY id LIMIT 1"
    )
    assert arc is not None and mod is not None
    aref, mref = str(arc["game_ref"]), str(mod["game_ref"])
    # Stale AlecaFrame archive rows with a DIFFERENT rank must never leak into ledgerx.
    db.execute(
        "INSERT OR REPLACE INTO inventory_upgrade_levels "
        "(game_ref, source, level, item_count, updated_at) VALUES (?, 'Upgrades', 4, 99, 1)",
        (aref,),
    )
    led.apply_snapshot(
        _snap(
            {aref: 2, mref: 1},
            {aref: {5: 1, 0: 1}, mref: {3: 1}},
        ),
        "seed",
        ts=100,
    )
    arcs = {r["id"]: r for r in inventory_rows(db, "arcanes", mode="ledgerx")}
    row = arcs[arc["id"]]
    assert row["count"] == 2
    assert row["ranks"] == {5: 1, 0: 1}
    assert row["rank"] == 5 and row["max_rank"] == int(arc["max_rank"])
    assert row["ranks_known"] is True
    mods = {r["id"]: r for r in inventory_rows(db, "mods", mode="ledgerx")}
    mrow = mods[mod["id"]]
    assert mrow["ranks"] == {3: 1} and mrow["rank"] == 3 and mrow["ranks_known"] is True

    cells = {c["key"]: c for c in arcane_cells([row])}
    assert set(cells) == {f"{arc['id']}:5", f"{arc['id']}:0"}
    assert cells[f"{arc['id']}:5"]["count"] == 1
    assert cells[f"{arc['id']}:0"]["count"] == 1

    # Remove rank rows: the aggregate stays but the breakdown becomes unknown, and
    # the stale archive-level row is still ignored by the ledgerx read model.
    db.execute("DELETE FROM ledger_upgrade_ranks")
    unknown = {r["id"]: r for r in inventory_rows(db, "arcanes", mode="ledgerx")}[arc["id"]]
    assert unknown["count"] == 2
    assert unknown["ranks"] == {} and unknown["rank"] is None
    assert unknown["ranks_known"] is False
    unknown_cells = arcane_cells([unknown])
    assert len(unknown_cells) == 1
    cell = unknown_cells[0]
    assert cell["key"] == arc["id"]
    assert cell["rank"] is None and cell["ranks"] == {}
    assert cell["ranks_known"] is False and cell["count"] == 2
    mrow2 = {r["id"]: r for r in inventory_rows(db, "mods", mode="ledgerx")}[mod["id"]]
    assert mrow2["rank"] is None and mrow2["ranks_known"] is False
