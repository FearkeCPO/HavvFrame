"""LedgerX per-instance equipment: snapshot sync, reads, per-instance XP edit, lifecycle."""
from __future__ import annotations

import sqlite3

import pytest

from havvframe.core.db import Database
from havvframe.core.models import EquipmentInstance, InventorySnapshot
from havvframe.inventory.ledger import (
    EquipmentInstanceError,
    EquipmentInstanceValidationError,
    InventoryLedger,
)

SUIT = "/Lotus/Powersuits/Volt/VoltPrime"
GUN = "/Lotus/Weapons/Tenno/Rifle/TestRifle"
ING = "/Lotus/Types/Items/MiscItems/TestIngredient"


@pytest.fixture()
def env(tmp_path, catalog_path):
    db = Database(tmp_path / "ledger-equipment-instances.sqlite", catalog_path=catalog_path)
    clock = {"now": 5000.0}
    try:
        yield db, InventoryLedger(db, clock=lambda: clock["now"]), clock
    finally:
        db.close()


def _instance(game_ref=SUIT, instance_id="i1", section="Suits", xp=0):
    return EquipmentInstance(game_ref, instance_id, section, xp)


def _snap(*, instances=None, equipment=None, stacks=None):
    snap = InventorySnapshot()
    snap.stacks = dict(stacks or {})
    if instances is not None:
        snap.equipment_instances = tuple(instances)
        if equipment is None and all(isinstance(item, EquipmentInstance) for item in instances):
            counts: dict[str, int] = {}
            for item in instances:
                counts[item.game_ref] = counts.get(item.game_ref, 0) + 1
            snap.equipment = counts
        else:
            snap.equipment = dict(equipment or {})
    else:
        snap.equipment = dict(equipment or {})
    return snap


def _seed(led, *, instances, equipment=None, stacks=None, ts=10.0, source="seed"):
    return led.apply_snapshot(
        _snap(instances=instances, equipment=equipment, stacks=stacks),
        source,
        ts=ts,
    )


def _book(db, led):
    """Everything an instance edit / snapshot must leave unchanged on failure."""
    return {
        "state": db.query("SELECT section, ref, qty FROM ledger_state ORDER BY section, ref"),
        "events": db.query("SELECT * FROM ledger_events ORDER BY id"),
        "instances": db.query(
            "SELECT * FROM ledger_equipment_instances ORDER BY game_ref, instance_id"
        ),
        "jobs": db.query("SELECT * FROM ledger_foundry_jobs ORDER BY job_id"),
        "meta": led._meta(),
        "revision": led._revision(),
    }


def _raise_after(db, monkeypatch, prefix):
    real = db.execute

    def broken(sql, params=()):
        written = real(sql, params)
        if sql.lstrip().startswith(prefix):
            raise sqlite3.OperationalError("simulated I/O error")
        return written

    monkeypatch.setattr(db, "execute", broken)


# --------------------------------------------------------------------------- schema / migration
def test_instance_table_schema_index_and_idempotent_reinit(env):
    db, led, _clock = env
    columns = {
        row["name"] for row in db.query("PRAGMA table_info(ledger_equipment_instances)")
    }
    assert columns == {
        "game_ref", "instance_id", "section", "xp", "first_seen", "last_seen",
        "source", "updated_at",
    }
    indexes = {
        row["name"] for row in db.query("PRAGMA index_list(ledger_equipment_instances)")
    }
    assert "ledger_equipment_instances_game_ref" in indexes
    _seed(led, instances=(_instance(xp=100),))
    before = _book(db, led)
    again = InventoryLedger(db, clock=lambda: 5000.0)
    assert _book(db, again) == before
    assert [item["instance_id"] for item in again.equipment_instances()] == ["i1"]


def test_legacy_db_gets_the_instance_table_without_losing_ledger_state(tmp_path, catalog_path):
    db = Database(tmp_path / "legacy-instances.sqlite", catalog_path=catalog_path)
    try:
        led = InventoryLedger(db)
        led.apply_snapshot(_snap(stacks={ING: 3}, equipment={SUIT: 1}), "seed", ts=10.0)
        db.execute("DROP TABLE ledger_equipment_instances")
        assert db.query_one(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name='ledger_equipment_instances'"
        ) is None
        migrated = InventoryLedger(db)
        assert migrated.state()["stack"][ING] == 3
        assert migrated.equipment_instances() == []
        _seed(
            migrated, instances=(_instance(xp=50),), stacks={ING: 3}, ts=20.0,
        )
        assert [item["instance_id"] for item in migrated.equipment_instances()] == ["i1"]
    finally:
        db.close()


# --------------------------------------------------------------------------- snapshot sync
def test_apply_snapshot_adds_updates_removes_and_preserves_first_seen(env):
    db, led, clock = env
    clock["now"] = 10.0
    _seed(
        led,
        instances=(
            _instance(SUIT, "i1", "Suits", 100),
            _instance(GUN, "g1", "LongGuns", 50),
        ),
        ts=10.0,
    )
    rows = {row["instance_id"]: row for row in led.equipment_instances()}
    assert set(rows) == {"i1", "g1"}
    assert rows["i1"]["first_seen"] == 10.0 and rows["i1"]["last_seen"] == 10.0
    assert rows["i1"]["updated_at"] == 10.0 and rows["i1"]["source"] == "seed"
    assert rows["i1"]["section"] == "Suits" and rows["i1"]["xp"] == 100
    assert rows["g1"]["xp"] == 50 and rows["g1"]["section"] == "LongGuns"
    assert led.state()["equip"] == {SUIT: 1, GUN: 1}

    clock["now"] = 20.0
    # i1 survives (XP/section/source updated), g1 disappears, i2 is new.
    led.apply_snapshot(
        _snap(
            instances=(
                _instance(SUIT, "i1", "LongGuns", 200),
                _instance(SUIT, "i2", "Suits", 0),
            )
        ),
        "alecaframe",
        ts=20.0,
    )
    rows = {row["instance_id"]: row for row in led.equipment_instances()}
    assert set(rows) == {"i1", "i2"}
    assert rows["i1"]["first_seen"] == 10.0 and rows["i1"]["last_seen"] == 20.0
    assert rows["i1"]["updated_at"] == 20.0 and rows["i1"]["source"] == "alecaframe"
    assert rows["i1"]["section"] == "LongGuns" and rows["i1"]["xp"] == 200
    assert rows["i2"]["first_seen"] == 20.0 and rows["i2"]["last_seen"] == 20.0
    assert rows["i2"]["xp"] == 0 and rows["i2"]["section"] == "Suits"
    # aggregate equip diff/craft logic unchanged: SUIT 1->2 is a drop, GUN 1->0 a deficit
    assert led.state()["equip"] == {SUIT: 2}
    events = db.query(
        "SELECT section, ref, delta, reason, resolved FROM ledger_events ORDER BY id"
    )
    assert sorted(events, key=lambda event: (event["ref"], event["delta"])) == sorted(
        [
            {"section": "equip", "ref": SUIT, "delta": 1, "reason": "drop", "resolved": 1},
            {"section": "equip", "ref": GUN, "delta": -1, "reason": "snapshot", "resolved": 0},
        ],
        key=lambda event: (event["ref"], event["delta"]),
    )
    # an explicit empty tuple removes every instance while aggregates come from the snapshot
    led.apply_snapshot(_snap(instances=(), equipment={}), "alecaframe", ts=30.0)
    assert led.equipment_instances() == []
    assert led.state()["equip"] == {}


def test_apply_snapshot_dedupes_composite_keys_with_last_row_winning(env):
    db, led, _clock = env
    _seed(
        led,
        instances=(
            _instance(SUIT, "i1", "Suits", 1),
            _instance(SUIT, "i1", "LongGuns", 2),
        ),
        equipment={SUIT: 1},
    )
    rows = led.equipment_instances()
    assert len(rows) == 1
    assert rows[0]["instance_id"] == "i1" and rows[0]["xp"] == 2
    assert rows[0]["section"] == "LongGuns"
    # same instance_id under a different game_ref is a different instance
    _seed(
        led,
        instances=(
            _instance(SUIT, "same", "Suits", 1),
            _instance(GUN, "same", "LongGuns", 2),
        ),
    )
    assert [(r["game_ref"], r["instance_id"]) for r in led.equipment_instances()] == sorted(
        [(SUIT, "same"), (GUN, "same")]
    )


def test_legacy_snapshot_without_instances_leaves_the_instance_table_untouched(env):
    db, led, clock = env
    _seed(
        led,
        instances=(_instance(SUIT, "i1", "Suits", 100),),
        ts=10.0,
    )
    rows_before = db.query(
        "SELECT * FROM ledger_equipment_instances ORDER BY game_ref, instance_id"
    )
    clock["now"] = 20.0
    legacy = _snap(equipment={GUN: 3})  # equipment_instances stays None
    assert legacy.equipment_instances is None
    led.apply_snapshot(legacy, "alecaframe", ts=20.0)
    assert db.query(
        "SELECT * FROM ledger_equipment_instances ORDER BY game_ref, instance_id"
    ) == rows_before
    assert led.state()["equip"] == {GUN: 3}


def test_legacy_first_snapshot_never_inserts_instances(env):
    db, led, _clock = env
    led.apply_snapshot(_snap(equipment={SUIT: 2}), "seed", ts=10.0)
    assert led.equipment_instances() == []
    assert led.state()["equip"] == {SUIT: 2}


# --------------------------------------------------------------------------- snapshot validation
@pytest.mark.parametrize(
    "bad",
    [
        {"game_ref": "", "instance_id": "i"},
        {"game_ref": 5, "instance_id": "i"},
        {"game_ref": SUIT, "instance_id": ""},
        {"game_ref": SUIT, "instance_id": 7},
        {"game_ref": SUIT, "instance_id": "i", "section": None},
        {"game_ref": SUIT, "instance_id": "i", "section": 5},
        {"game_ref": SUIT, "instance_id": "i", "xp": -1},
        {"game_ref": SUIT, "instance_id": "i", "xp": True},
        {"game_ref": SUIT, "instance_id": "i", "xp": 1.5},
        {"game_ref": SUIT, "instance_id": "i", "xp": "5"},
        {"game_ref": SUIT, "instance_id": "i", "xp": 2**63},
        None,
    ],
)
def test_malformed_equipment_instance_rejects_the_whole_snapshot(env, bad):
    db, led, clock = env
    _seed(led, instances=(_instance(SUIT, "i1", "Suits", 100),), ts=10.0)
    before = _book(db, led)
    clock["now"] = 20.0
    snap = _snap(instances=(bad,), stacks={ING: 9})
    with pytest.raises(EquipmentInstanceValidationError):
        led.apply_snapshot(snap, "bad", ts=20.0)
    assert _book(db, led) == before


@pytest.mark.parametrize(
    "bad",
    [
        "not-a-sequence",
        {"game_ref": SUIT, "instance_id": "i"},
        42,
    ],
)
def test_malformed_equipment_instances_container_is_rejected_atomically(env, bad):
    db, led, _clock = env
    _seed(led, instances=(_instance(SUIT, "i1", "Suits", 100),), ts=10.0)
    before = _book(db, led)
    snap = _snap(stacks={ING: 9})
    snap.equipment_instances = bad
    with pytest.raises(EquipmentInstanceValidationError):
        led.apply_snapshot(snap, "bad", ts=20.0)
    assert _book(db, led) == before


# --------------------------------------------------------------------------- reads
def test_equipment_instances_are_sorted_and_filterable(env):
    db, led, _clock = env
    _seed(
        led,
        instances=(
            _instance(GUN, "g-z", "LongGuns", 10),
            _instance(SUIT, "i-b", "Suits", 20),
            _instance(SUIT, "i-a", "Suits", 30),
        ),
    )
    all_rows = led.equipment_instances()
    keys = [(row["game_ref"], row["instance_id"]) for row in all_rows]
    assert keys == sorted(keys) == [(SUIT, "i-a"), (SUIT, "i-b"), (GUN, "g-z")]
    assert set(all_rows[0]) == {
        "game_ref", "instance_id", "section", "xp", "first_seen", "last_seen",
        "source", "updated_at",
    }
    assert [row["instance_id"] for row in led.equipment_instances(game_ref=SUIT)] == [
        "i-a", "i-b",
    ]
    assert led.equipment_instances(game_ref=GUN)[0]["xp"] == 10
    assert led.equipment_instances(game_ref="missing") == []


# --------------------------------------------------------------------------- set_equipment_xp
def test_set_equipment_xp_updates_only_that_instance_and_bumps_revision(env):
    db, led, _clock = env
    _seed(
        led,
        instances=(
            _instance(SUIT, "i1", "Suits", 100),
            _instance(SUIT, "i2", "Suits", 100),
            _instance(GUN, "i1", "LongGuns", 100),
        ),
    )
    before_revision = led._revision()
    assert led.set_equipment_xp(SUIT, "i1", 500, ts=30.0) is True
    assert led._revision() == before_revision + 1
    rows = {(row["game_ref"], row["instance_id"]): row for row in led.equipment_instances()}
    changed = rows[(SUIT, "i1")]
    assert changed["xp"] == 500 and changed["updated_at"] == 30.0
    assert changed["first_seen"] == 10.0 and changed["last_seen"] == 10.0
    assert changed["section"] == "Suits" and changed["source"] == "seed"
    assert rows[(SUIT, "i2")]["xp"] == 100 and rows[(SUIT, "i2")]["updated_at"] == 10.0
    # same instance_id on another game_ref is untouched
    assert rows[(GUN, "i1")]["xp"] == 100 and rows[(GUN, "i1")]["updated_at"] == 10.0
    # aggregate equipment counts never change from an XP edit
    assert led.state()["equip"] == {SUIT: 2, GUN: 1}
    # same value: no-op, no revision bump and no updated_at change
    assert led.set_equipment_xp(SUIT, "i1", 500, ts=40.0) is False
    assert led._revision() == before_revision + 1
    rows = {(row["game_ref"], row["instance_id"]): row for row in led.equipment_instances()}
    assert rows[(SUIT, "i1")]["updated_at"] == 30.0
    # XP 0 is a valid editable value
    assert led.set_equipment_xp(SUIT, "i1", 0, ts=50.0) is True
    assert led._revision() == before_revision + 2
    assert led.equipment_instances(game_ref=SUIT)[0]["xp"] == 0


@pytest.mark.parametrize("xp", [-1, True, 1.5, "5", None, 2**63])
def test_set_equipment_xp_validates_the_xp_value(env, xp):
    db, led, _clock = env
    _seed(led, instances=(_instance(SUIT, "i1", "Suits", 100),))
    before = _book(db, led)
    with pytest.raises(EquipmentInstanceValidationError):
        led.set_equipment_xp(SUIT, "i1", xp, ts=30.0)
    assert _book(db, led) == before


@pytest.mark.parametrize(
    "game_ref,instance_id",
    [
        ("", "i1"),
        ("   ", "i1"),
        (None, "i1"),
        (5, "i1"),
        (SUIT, ""),
        (SUIT, "   "),
        (SUIT, None),
        (SUIT, 7),
    ],
)
def test_set_equipment_xp_validates_instance_keys(env, game_ref, instance_id):
    db, led, _clock = env
    _seed(led, instances=(_instance(SUIT, "i1", "Suits", 100),))
    before = _book(db, led)
    with pytest.raises(EquipmentInstanceValidationError):
        led.set_equipment_xp(game_ref, instance_id, 200, ts=30.0)
    assert _book(db, led) == before


def test_set_equipment_xp_rejects_unknown_instance_and_invalid_ts(env):
    db, led, _clock = env
    _seed(led, instances=(_instance(SUIT, "i1", "Suits", 100),))
    before = _book(db, led)
    with pytest.raises(EquipmentInstanceError) as excinfo:
        led.set_equipment_xp(SUIT, "no-such-instance", 200, ts=30.0)
    assert type(excinfo.value) is EquipmentInstanceError
    assert _book(db, led) == before
    with pytest.raises(EquipmentInstanceValidationError):
        led.set_equipment_xp(SUIT, "i1", 200, ts="bad")
    assert _book(db, led) == before


def test_set_equipment_xp_rolls_back_on_a_fault(env, monkeypatch):
    db, led, _clock = env
    _seed(led, instances=(_instance(SUIT, "i1", "Suits", 100),))
    before = _book(db, led)
    _raise_after(db, monkeypatch, "UPDATE ledger_equipment_instances")
    with pytest.raises(sqlite3.OperationalError):
        led.set_equipment_xp(SUIT, "i1", 900, ts=30.0)
    assert _book(db, led) == before
    assert led.equipment_instances()[0]["xp"] == 100


# --------------------------------------------------------------------------- clear / has_data / retention / roundtrip
def test_clear_and_has_data_include_equipment_instances(env):
    db, led, _clock = env
    _seed(led, instances=(_instance(SUIT, "i1", "Suits", 100),))
    assert led.has_data() is True
    revision = led._revision()
    led.clear()
    assert led.equipment_instances() == [] and led.has_data() is False
    assert led._revision() == revision + 1
    # a lone instance row (even without state/events) counts as LedgerX data
    db.execute(
        "INSERT INTO ledger_equipment_instances (game_ref, instance_id) VALUES (?, ?)",
        (SUIT, "i-only"),
    )
    assert led.has_data() is True
    revision = led._revision()
    led.clear()
    assert led.has_data() is False and led._revision() == revision + 1
    assert db.query("SELECT game_ref FROM ledger_equipment_instances") == []


def test_prune_history_keeps_equipment_instances(env):
    db, led, clock = env
    clock["now"] = 1000.0
    _seed(led, instances=(_instance(SUIT, "i1", "Suits", 100),), ts=1000.0, stacks={ING: 2})
    assert led.add_event("stack", ING, 1, "reward", "ee_log", ts=1000.0) is True
    instances_before = db.query(
        "SELECT * FROM ledger_equipment_instances ORDER BY game_ref, instance_id"
    )
    clock["now"] = 1_000_000.0
    cutoff = 1_000_000.0 - 10 * 86400
    result = led.prune_history(cutoff)
    assert result["events_deleted"] == 1
    assert db.query(
        "SELECT * FROM ledger_equipment_instances ORDER BY game_ref, instance_id"
    ) == instances_before
    assert [item["instance_id"] for item in led.equipment_instances()] == ["i1"]
    assert led.state()["equip"] == {SUIT: 1}
    assert led.state()["stack"][ING] == 3


def test_to_snapshot_includes_equipment_instances_and_roundtrips(env):
    db, led, clock = env
    clock["now"] = 10.0
    _seed(
        led,
        instances=(
            _instance(SUIT, "i1", "Suits", 900),
            _instance(GUN, "g1", "LongGuns", 300),
        ),
        stacks={ING: 7},
        ts=10.0,
    )
    snapshot = led.to_snapshot()
    assert set(snapshot.equipment_instances) == {
        EquipmentInstance(SUIT, "i1", "Suits", 900),
        EquipmentInstance(GUN, "g1", "LongGuns", 300),
    }
    assert snapshot.equipment == {SUIT: 1, GUN: 1}
    assert snapshot.stacks == {ING: 7}
    clock["now"] = 6000.0
    other = InventoryLedger(db, clock=lambda: 6000.0)
    result = other.apply_snapshot(snapshot, "roundtrip", ts=6000.0)
    assert result["changed"] == 0
    again = other.to_snapshot()
    assert again.equipment_instances == snapshot.equipment_instances
    assert again.equipment == snapshot.equipment
    # a surviving roundtrip preserves first_seen; it does not reset it to the apply ts
    rows = {(row["game_ref"], row["instance_id"]): row for row in other.equipment_instances()}
    assert rows[(SUIT, "i1")]["first_seen"] == 10.0
    assert rows[(SUIT, "i1")]["last_seen"] == 6000.0


def test_legacy_book_to_snapshot_has_empty_instances_and_keeps_aggregate(env):
    db, led, _clock = env
    led.apply_snapshot(_snap(equipment={SUIT: 3}), "seed", ts=10.0)
    snapshot = led.to_snapshot()
    assert snapshot.equipment == {SUIT: 3}
    assert snapshot.equipment_instances == ()
    assert snapshot.pending_orders == ()
