"""0.6.0 LedgerX — InventoryLedger core (snapshots, deltas, reconcile events, dedupe)."""
from __future__ import annotations

from havvframe.core.db import Database
from havvframe.core.models import InventorySnapshot
from havvframe.inventory.ledger import InventoryLedger

KUVA = "/Lotus/Types/Items/MiscItems/Kuva"
RELIC = "/Lotus/Types/Game/Projections/T2VoidProjectionStyanaxPrimeBBronze"
PRIME_BP = "/Lotus/Types/Recipes/WarframeRecipes/GyrePrimeSystemsBlueprint"


def _make_db(tmp_path, catalog_path):
    return Database(tmp_path / "ledger.sqlite", catalog_path=catalog_path)


def _snap(kuva=5, relic=3, credits=1000, bp=0):
    s = InventorySnapshot()
    s.stacks = {KUVA: kuva, RELIC: relic}
    if bp:
        s.stacks[PRIME_BP] = bp
    s.credits = credits
    s.platinum = 25
    s.last_sync = "sync-1"
    s.player_level = 17
    return s


def test_ledger_snapshot_then_reward_then_reconcile(tmp_path, catalog_path):
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 1000.0)
        assert led.stats()["has_state"] is False
        assert led.to_snapshot().is_empty()

        r = led.apply_snapshot(_snap(), "alecaframe", ts=1000.0)
        assert r["first"] is True and r["changed"] == 0
        st = led.stats()
        assert st["items"] == 2 and st["total"] == 8
        assert st["last_snapshot_ts"] == 1000.0 and st["last_snapshot_source"] == "alecaframe"
        snap = led.to_snapshot()
        assert snap.stacks[KUVA] == 5 and snap.stacks[RELIC] == 3
        assert snap.relic_counts == {RELIC: 3}
        assert snap.credits == 1000 and snap.platinum == 25 and snap.player_level == 17
        assert snap.source == "ledgerx"

        # EE.log: relic reward +1
        assert led.add_event("stack", PRIME_BP, 1, "reward", "ee_log", "/Lotus/StoreItems/...",
                             ts=1010.0) is True
        assert led.to_snapshot().stacks[PRIME_BP] == 1
        ev = led.events()
        assert ev[0]["reason"] == "reward" and ev[0]["delta"] == 1
        assert ev[0]["ref"] == PRIME_BP
        assert led.stats()["events"] == 1

        # next AlecaFrame snapshot: it already contains the reward (bp=1) and one relic was
        # consumed (3 -> 2) without our event: only the unexplained diff becomes an event.
        r2 = led.apply_snapshot(_snap(relic=2, bp=1), "alecaframe", ts=2000.0)
        assert r2["first"] is False and r2["changed"] == 1
        assert r2["removed"] == 1
        ev = led.events()
        assert ev[0]["reason"] == "snapshot" and ev[0]["ref"] == RELIC and ev[0]["delta"] == -1
        assert len(ev) == 2
        assert led.to_snapshot().relic_counts == {RELIC: 2}
        assert led.to_snapshot().stacks[PRIME_BP] == 1
    finally:
        db.close()


def test_ledger_dedupe_and_clamp(tmp_path, catalog_path):
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 500.0)
        led.apply_snapshot(_snap(), "alecaframe", ts=500.0)
        assert led.add_event("stack", KUVA, 1, "reward", dedupe="d1") is True
        assert led.add_event("stack", KUVA, 1, "reward", dedupe="d1") is False
        assert led.state()["stack"][KUVA] == 6
        assert led.stats()["events"] == 1

        # cannot go below zero: removed from state, delta still logged
        assert led.add_event("stack", KUVA, -100, "manual") is True
        assert KUVA not in led.state()["stack"]
        assert KUVA not in led.to_snapshot().stacks
        assert led.events()[0]["delta"] == -100
    finally:
        db.close()


def test_ledger_clear_and_event_limit(tmp_path, catalog_path):
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db)
        led.apply_snapshot(_snap(), "alecaframe")
        for i in range(7):
            led.add_event("stack", KUVA, 1, "reward", ts=100.0 + i)
        assert len(led.events(limit=3)) == 3
        assert led.events(limit=3)[0]["delta"] == 1
        led.clear()
        assert led.stats()["has_state"] is False
        assert led.events() == []
        # a snapshot after clear is «first» again (no reconcile spam)
        r = led.apply_snapshot(_snap(), "alecaframe")
        assert r["first"] is True and r["changed"] == 0
    finally:
        db.close()


def test_ledger_reconcile_queue_and_resolution(tmp_path, catalog_path):
    """0.7.0/0.7.1: недостача со снимка попадает в «Сверку»; приход — drop (не в «Сверку»)."""
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 100.0)
        led.apply_snapshot(_snap(kuva=5, relic=3), "alecaframe", ts=100.0)
        # unexplained snapshot diff: relic 3 -> 1 (loss), bp +2 (gain)
        led.apply_snapshot(_snap(kuva=5, relic=1, bp=2), "alecaframe", ts=200.0)
        un = led.unresolved()
        # 0.7.1: приход (+2 bp) — это drop; в «Сверке» только недостача (−2 relic).
        assert len(un) == 1
        assert un[0]["ref"] == RELIC and un[0]["delta"] == -2 and un[0]["reason"] == "snapshot"
        assert led.stats()["unresolved"] == 1
        ev = {e["ref"]: e for e in led.events(limit=10) if e["reason"] in ("drop", "snapshot")}
        assert ev[PRIME_BP]["delta"] == 2 and ev[PRIME_BP]["reason"] == "drop"
        # reward events are already «explained» and do not clutter the queue
        led.add_event("stack", KUVA, 1, "reward")
        assert len(led.unresolved()) == 1
        # user says: the −2 relic is a craft
        assert led.resolve_event(un[0]["id"], "craft") is True
        assert led.unresolved() == [] and led.stats()["unresolved"] == 0
        ev = {e["id"]: e for e in led.events(limit=10)}
        assert ev[un[0]["id"]]["reason"] == "craft"
        assert led.resolve_event(999999, "x") is False
    finally:
        db.close()


def test_ledger_positive_backlog_auto_drop(tmp_path, catalog_path):
    """0.7.1: старые «плюсы» в очереди сверки (0.7.0) при первом старте → drop, resolved."""
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 100.0)
        led.apply_snapshot(_snap(kuva=5, relic=3), "alecaframe", ts=100.0)
        led.add_event("stack", KUVA, 3, "snapshot", "alecaframe", resolved=0)  # old-style +
        led.add_event("stack", RELIC, -1, "snapshot", "alecaframe", resolved=0)
        assert led.unresolved_count() == 2
        assert led.resolve_positive_backlog() == 1
        left = led.unresolved()
        assert len(left) == 1 and left[0]["ref"] == RELIC
        ev = {e["ref"]: e for e in led.events(limit=10)}
        assert ev[KUVA]["reason"] == "drop" and ev[KUVA]["delta"] == 3
        assert led.resolve_positive_backlog() == 0  # nothing left to move
    finally:
        db.close()


def test_ledger_manual_set_qty(tmp_path, catalog_path):
    db = _make_db(tmp_path, catalog_path)
    try:
        led = InventoryLedger(db, clock=lambda: 300.0)
        led.apply_snapshot(_snap(kuva=5, relic=3), "alecaframe", ts=100.0)
        assert led.set_qty(KUVA, 10) is True
        assert led.state()["stack"][KUVA] == 10
        ev = led.events(limit=1)[0]
        assert ev["reason"] == "manual" and ev["delta"] == 5 and ev["source"] == "manual"
        # no-op when the quantity is already right
        assert led.set_qty(KUVA, 10) is True and led.stats()["events"] == 1
        # set to 0 removes the item
        assert led.set_qty(KUVA, 0) is True
        assert KUVA not in led.state()["stack"]
        assert led.set_qty(KUVA, -5) is True  # clamps to 0
        assert KUVA not in led.state()["stack"]
    finally:
        db.close()


def test_catalog_relics_for_reward(catalog, catalog_db):
    """0.7.0: по награде находим релики, в чьей дроп-таблице она есть."""
    row = catalog_db.query_one("SELECT relic_uid, game_ref FROM relic_rewards LIMIT 1")
    assert row is not None
    found = catalog.relics_for_reward(row["game_ref"])
    assert row["relic_uid"] in found
    assert catalog.relics_for_reward("") == []
