"""Stage 10: manual equipment-count reconciliation (LedgerX) — core guarantees.

Covers the global token (global event high-water mark + shared book epoch), the
strict target validation, exact isolation and rollback of every stored table.
Only the aggregate ``equip`` counts are in scope: instance ids, XP, mods, stacks,
upgrade ranks, foundry and currencies are never read or written here.
"""
from __future__ import annotations

import sqlite3

import pytest

from havvframe.core.db import Database
from havvframe.core.models import InventorySnapshot
from havvframe.inventory.ledger import (
    EQUIP_RECONCILE_MAX_QTY,
    EquipReconcileConflict,
    EquipReconcileError,
    EquipReconcileValidationError,
    InventoryLedger,
)

EQUIP_A = "/Lotus/Types/Items/MiscItems/PhotoboothTileSyndicateRedVeilInfestedShip"
EQUIP_B = "/Lotus/Types/Items/Suits/Excalibur"
EQUIP_C = "/Lotus/Types/Items/Suits/Loki"
STACK_REF = "/Lotus/Types/Items/MiscItems/Kuva"
MOD10 = "/Lotus/Upgrades/Mods/Warframe/DualStat/CorruptedPowerEfficiencyWarframe"
ARC5 = "/Lotus/Upgrades/CosmeticEnhancers/Defensive/InstantShieldOnDamage"

INVENTORY_TABLES = (
    "inventory_stacks",
    "inventory_equipment",
    "inventory_mastery",
    "inventory_pending",
    "inventory_pending_counts",
    "inventory_upgrades",
    "inventory_upgrade_levels",
    "inventory_meta",
)

HUGE = EQUIP_RECONCILE_MAX_QTY + 1000


def _make(tmp_path, catalog_path):
    db = Database(tmp_path / "ledger-equip-reconcile.sqlite", catalog_path=catalog_path)
    clock = {"now": 1000.0}
    ledger = InventoryLedger(db, clock=lambda: clock["now"])
    return db, ledger, clock


def _snap(*, equip=None, stacks=None, upgrades=None, levels=None, platinum=20):
    snap = InventorySnapshot()
    snap.equipment = dict(equip or {})
    snap.stacks = dict(stacks or {})
    snap.upgrades = dict(upgrades or {})
    snap.upgrade_levels = None if levels is None else {k: dict(v) for k, v in levels.items()}
    snap.mastery = {"/Lotus/Mastery/Excalibur": 100}
    snap.pending = {"/Lotus/Recipe/Gun": 111}
    snap.pending_counts = {"/Lotus/Recipe/Gun": 2}
    snap.credits = 500
    snap.platinum = platinum
    snap.ducats = 30
    snap.endo = 5
    snap.mastery_xp = 9
    snap.player_level = 3
    snap.avatar_id = "avatar-a"
    return snap


def _seed(db, ledger, *, equip=None, stacks=None, upgrades=None, levels=None, ts=10.0):
    ledger.apply_snapshot(
        _snap(equip=equip, stacks=stacks, upgrades=upgrades, levels=levels), "seed", ts=ts
    )


def _dump(db):
    """Full fingerprint of every table a reconcile must (not) touch."""
    return {
        "state": db.query(
            "SELECT section, ref, qty, updated_at FROM ledger_state ORDER BY section, ref"
        ),
        "events": db.query(
            "SELECT id, ts, section, ref, delta, reason, source, detail, dedupe, resolved, rank "
            "FROM ledger_events ORDER BY id"
        ),
        "meta": db.query("SELECT key, value FROM ledger_meta ORDER BY key"),
        "plat": db.query(
            "SELECT id, ts, delta, category, item, qty, unit_price, source, note, dedupe "
            "FROM ledger_plat ORDER BY id"
        ),
        "balance": db.query("SELECT id, ts, balance, source FROM ledger_balance ORDER BY id"),
        "ranks": db.query(
            "SELECT ref, rank, qty, updated_at FROM ledger_upgrade_ranks ORDER BY ref, rank"
        ),
        "revision": db.query("SELECT id, revision FROM ledger_revision ORDER BY id"),
        "inventory": {t: db.query(f"SELECT * FROM {t}") for t in INVENTORY_TABLES},
        "wf_tables": [
            str(r["name"])
            for r in db.query(
                "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'wf_%' ORDER BY name"
            )
        ],
        "user_version": db.query("PRAGMA user_version")[0]["user_version"],
    }


def _meta_without_equip_confirmation(db):
    return db.query(
        "SELECT key, value FROM ledger_meta WHERE key != 'equip_reconcile_v1' ORDER BY key"
    )


def _events(db, source=None):
    if source is None:
        rows = db.query(
            "SELECT section, ref, delta, reason, source, resolved, rank, detail FROM ledger_events "
            "ORDER BY id"
        )
    else:
        rows = db.query(
            "SELECT section, ref, delta, reason, source, resolved, rank, detail FROM ledger_events "
            "WHERE source = ? ORDER BY id",
            (source,),
        )
    return [dict(r) for r in rows]


def _equip(db):
    return {
        str(r["ref"]): int(r["qty"])
        for r in db.query("SELECT ref, qty FROM ledger_state WHERE section = 'equip' ORDER BY ref")
    }


# --------------------------------------------------------------------------- token
def test_token_only_positive_equip_rows_global_event_hi_epoch_and_session(tmp_path, catalog_path):
    db, ledger, clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, equip={EQUIP_A: 3, EQUIP_B: 1}, stacks={STACK_REF: 5},
          upgrades={MOD10: 2}, levels={MOD10: {5: 2}})
    # Non-positive / foreign-section rows must never leak into the token.
    db.execute(
        "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
        "VALUES ('equip', '/Lotus/Zero', 0, 1.0)"
    )
    db.execute(
        "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
        "VALUES ('equip', '/Lotus/Negative', -4, 1.0)"
    )
    ledger.add_event("stack", STACK_REF, 1, "reward", "ee_log")
    ledger.add_event("upgrade", MOD10, 1, "reward", "ee_log", rank=5)
    token = ledger.equip_reconcile_token()
    assert token["rows"] == {EQUIP_A: 3, EQUIP_B: 1}
    hi = db.query_one("SELECT MAX(id) AS hi FROM ledger_events")["hi"]
    assert token["event_hi"] == hi > 0
    assert token["revision"] == ledger._revision() > 0
    assert isinstance(token["session_id"], str) and len(token["session_id"]) >= 16
    # every call is a fresh session
    assert ledger.equip_reconcile_token()["session_id"] != token["session_id"]
    # reading a token never mutates the book
    before = _dump(db)
    ledger.equip_reconcile_token()
    assert _dump(db) == before


def test_empty_book_token_has_empty_rows(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    token = ledger.equip_reconcile_token()
    assert token["rows"] == {}
    assert token["event_hi"] == 0 and token["revision"] == 0
    # an explicit new row on an empty book is valid
    res = ledger.reconcile_equipment(token["rows"], {EQUIP_A: 2}, token["event_hi"],
                                     revision=token["revision"], session_id=token["session_id"])
    assert res["checked_count"] == 0 and res["changed_count"] == 1
    assert _equip(db) == {EQUIP_A: 2}


# --------------------------------------------------------------------------- diff semantics
def test_update_add_zero_delete_and_missing_rows_stay(tmp_path, catalog_path):
    db, ledger, clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, equip={EQUIP_A: 2, EQUIP_B: 1, EQUIP_C: 4},
          stacks={STACK_REF: 3})
    token = ledger.equip_reconcile_token()
    result = ledger.reconcile_equipment(
        token["rows"],
        {EQUIP_A: 5, EQUIP_B: 0, "/Lotus/Types/Items/NewGun": 3},
        token["event_hi"], revision=token["revision"],
        detail="моя сверка", session_id=token["session_id"],
    )
    # EQUIP_C is missing from targets and stays untouched (not zeroed / not "checked as 0")
    assert _equip(db) == {EQUIP_A: 5, EQUIP_C: 4, "/Lotus/Types/Items/NewGun": 3}
    assert result["scope"] == "equip" and result["source"] == "manual_reconcile"
    assert result["checked_count"] == 3 and result["changed_count"] == 3
    assert result["session_id"] == token["session_id"]
    assert result["revision"] == ledger._revision()
    assert result["confirmed_at"] == clock["now"] == 1000.0
    ev = _events(db)
    assert len(ev) == 3
    by_ref = {e["ref"]: e for e in ev}
    assert by_ref[EQUIP_A]["section"] == "equip" and by_ref[EQUIP_A]["delta"] == 3
    assert by_ref[EQUIP_A]["reason"] == "manual"
    assert by_ref[EQUIP_A]["source"] == "manual_reconcile"
    assert by_ref[EQUIP_A]["resolved"] == 1 and by_ref[EQUIP_A]["rank"] is None
    assert by_ref[EQUIP_A]["detail"] == "моя сверка"
    assert by_ref[EQUIP_B]["delta"] == -1
    assert by_ref["/Lotus/Types/Items/NewGun"]["delta"] == 3
    # zero row is deleted entirely (no zero row in ledger_state)
    assert db.query_one(
        "SELECT 1 AS x FROM ledger_state WHERE section='equip' AND ref=?", (EQUIP_B,)
    ) is None
    status = ledger.equip_reconcile_status()
    assert status == result
    meta = ledger.meta_get("equip_reconcile_v1")
    assert meta["scope"] == "equip" and meta["source"] == "manual_reconcile"
    assert "complete" not in meta and "stack" not in meta
    assert ledger.stack_reconcile_status() is None
    assert ledger.upgrade_reconcile_status() is None


def test_default_detail_and_session_id_optional(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, equip={EQUIP_A: 1})
    token = ledger.equip_reconcile_token()
    res = ledger.reconcile_equipment(token["rows"], {EQUIP_A: 2}, token["event_hi"],
                                     revision=token["revision"])
    assert "session_id" not in res
    assert "session_id" not in ledger.equip_reconcile_status()
    ev = _events(db, "manual_reconcile")
    assert len(ev) == 1 and ev[0]["detail"] == "ручная сверка оборудования"
    assert res["changed_count"] == 1


def test_noop_writes_confirmation_without_events_and_bumps_epoch(tmp_path, catalog_path):
    db, ledger, clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, equip={EQUIP_A: 2, EQUIP_B: 1})
    token = ledger.equip_reconcile_token()
    epoch_before = token["revision"]
    events_before = _events(db)
    clock["now"] = 2000.0
    res = ledger.reconcile_equipment(token["rows"], {EQUIP_A: 2, EQUIP_B: 1, EQUIP_C: 0},
                                     token["event_hi"], revision=token["revision"],
                                     session_id=token["session_id"])
    assert res["checked_count"] == 2 and res["changed_count"] == 0
    assert res["revision"] == epoch_before + 1
    assert ledger._revision() == epoch_before + 1
    assert res["confirmed_at"] == 2000.0
    assert _events(db) == events_before  # no-op => no events
    assert _equip(db) == {EQUIP_A: 2, EQUIP_B: 1}
    assert ledger.equip_reconcile_status() == res
    # the token is consumed: replay now conflicts (epoch/revision moved)
    with pytest.raises(EquipReconcileConflict):
        ledger.reconcile_equipment(token["rows"], {EQUIP_A: 1}, token["event_hi"],
                                   revision=token["revision"])
    assert _equip(db) == {EQUIP_A: 2, EQUIP_B: 1}
    # an empty targets mapping is a valid confirmation of the same checked rows
    token2 = ledger.equip_reconcile_token()
    res2 = ledger.reconcile_equipment(token2["rows"], {}, token2["event_hi"],
                                      revision=token2["revision"])
    assert res2["changed_count"] == 0 and res2["checked_count"] == 2
    assert res2["revision"] == epoch_before + 2


# --------------------------------------------------------------------------- conflicts
def _actions(db, ledger, clock):
    """Every kind of book change that must invalidate an open equip token."""
    snap = _snap(equip={EQUIP_A: 1}, stacks={STACK_REF: 5}, upgrades={MOD10: 2},
                 levels={MOD10: {5: 2}})
    return {
        "equip_event": lambda: ledger.add_event("equip", EQUIP_A, 1, "reward", "ee_log"),
        "stack_event": lambda: ledger.add_event("stack", STACK_REF, 1, "reward", "ee_log"),
        "upgrade_rank_event": lambda: ledger.add_event(
            "upgrade", MOD10, 1, "reward", "ee_log", rank=5
        ),
        "upgrade_aggregate_event": lambda: ledger.add_event(
            "upgrade", MOD10, 1, "manual", "manual"
        ),
        "manual_set_qty_equip": lambda: ledger.set_qty(EQUIP_A, 7, section="equip"),
        "manual_set_qty_stack": lambda: ledger.set_qty(STACK_REF, 9, section="stack"),
        "add_plat": lambda: ledger.add_plat(5, category="trade", source="test"),
        "apply_snapshot": lambda: ledger.apply_snapshot(snap, "snap", ts=50.0),
        "clear_snapshot": lambda: ledger.apply_snapshot(_snap(equip={}), "snap", ts=50.0),
        "resolve_event": lambda: ledger.resolve_event(1, "other"),
    }


@pytest.mark.parametrize("action", [
    "equip_event", "stack_event", "upgrade_rank_event", "upgrade_aggregate_event",
    "manual_set_qty_equip", "manual_set_qty_stack", "add_plat", "apply_snapshot",
    "clear_snapshot",
])
def test_any_book_change_after_token_is_a_conflict_without_side_effects(
    tmp_path, catalog_path, action
):
    db, ledger, clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, equip={EQUIP_A: 2, EQUIP_B: 1}, stacks={STACK_REF: 5},
          upgrades={MOD10: 2}, levels={MOD10: {5: 2}})
    token = ledger.equip_reconcile_token()
    _actions(db, ledger, clock)[action]()
    before = _dump(db)
    with pytest.raises(EquipReconcileConflict):
        ledger.reconcile_equipment(token["rows"], {EQUIP_A: 5}, token["event_hi"],
                                   revision=token["revision"])
    assert _dump(db) == before
    # the token stays stale after the failed attempt (conflict does not consume state)
    with pytest.raises(EquipReconcileConflict):
        ledger.reconcile_equipment(token["rows"], {EQUIP_A: 5}, token["event_hi"],
                                   revision=token["revision"])


def test_identical_silent_snapshot_and_epoch_bump_invalidate_the_token(tmp_path, catalog_path):
    db, ledger, clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, equip={EQUIP_A: 2})
    snap = _snap(equip={EQUIP_A: 2})
    # an identical snapshot produces zero events (a silent change) but bumps the epoch
    before = _dump(db)
    ledger.apply_snapshot(snap, "snap", ts=50.0)
    assert _events(db) == before["events"]
    token = ledger.equip_reconcile_token()
    ledger.apply_snapshot(snap, "snap", ts=60.0)  # identical again, event-less
    assert _events(db) == before["events"]
    with pytest.raises(EquipReconcileConflict):
        ledger.reconcile_equipment(token["rows"], {EQUIP_A: 3}, token["event_hi"],
                                   revision=token["revision"])
    # a direct epoch bump (book epoch is global) also invalidates
    token = ledger.equip_reconcile_token()
    ledger._bump_revision()
    with pytest.raises(EquipReconcileConflict):
        ledger.reconcile_equipment(token["rows"], {EQUIP_A: 3}, token["event_hi"],
                                   revision=token["revision"])
    assert _equip(db) == {EQUIP_A: 2}


def test_token_from_stale_rows_or_stale_event_hi_or_stale_revision_conflicts(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, equip={EQUIP_A: 2})
    token = ledger.equip_reconcile_token()
    cases = [
        ({**token["rows"], EQUIP_B: 1}, token["event_hi"], token["revision"]),
        ({EQUIP_A: 3}, token["event_hi"], token["revision"]),
        (token["rows"], token["event_hi"] + 1, token["revision"]),
        (token["rows"], token["event_hi"], token["revision"] + 1),
    ]
    before = _dump(db)
    for rows, hi, rev in cases:
        with pytest.raises(EquipReconcileConflict):
            ledger.reconcile_equipment(rows, {EQUIP_A: 0}, hi, revision=rev)
        assert _dump(db) == before
    # the genuine token still works after those failed conflicts
    res = ledger.reconcile_equipment(token["rows"], {EQUIP_A: 0}, token["event_hi"],
                                     revision=token["revision"])
    assert res["changed_count"] == 1 and _equip(db) == {}


# --------------------------------------------------------------------------- validation
@pytest.mark.parametrize("bad", [True, False, "1", "0", 1.0, 2.5, None, -1, -100,
                                 EQUIP_RECONCILE_MAX_QTY + 1, 10**30])
def test_invalid_targets_are_rejected_without_any_change(tmp_path, catalog_path, bad):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, equip={EQUIP_A: 2})
    token = ledger.equip_reconcile_token()
    before = _dump(db)
    with pytest.raises(EquipReconcileValidationError):
        ledger.reconcile_equipment(token["rows"], {EQUIP_A: bad}, token["event_hi"],
                                   revision=token["revision"])
    with pytest.raises(EquipReconcileValidationError):
        ledger.reconcile_equipment(token["rows"], {"/Lotus/Bad": bad}, token["event_hi"],
                                   revision=token["revision"])
    assert _dump(db) == before
    assert not isinstance(EquipReconcileValidationError("x"), EquipReconcileConflict)


def test_invalid_target_keys_and_token_shapes_are_rejected(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, equip={EQUIP_A: 2})
    token = ledger.equip_reconcile_token()
    before = _dump(db)
    for bad_targets in ({123: 1}, {"": 1}, "nope", None, [("a", 1)]):
        with pytest.raises(EquipReconcileValidationError):
            ledger.reconcile_equipment(token["rows"], bad_targets, token["event_hi"],
                                       revision=token["revision"])
    for bad_expected in ("nope", None, {123: 1}, {"": 1}, {EQUIP_A: -1},
                         {EQUIP_A: True}, {EQUIP_A: "2"}, {EQUIP_A: 1.0}):
        with pytest.raises(EquipReconcileValidationError):
            ledger.reconcile_equipment(bad_expected, {}, token["event_hi"],
                                       revision=token["revision"])
    assert _dump(db) == before
    # a well-formed but tampered expected map conflicts, it is not a validation error
    with pytest.raises(EquipReconcileConflict):
        ledger.reconcile_equipment({EQUIP_A: 3}, {}, token["event_hi"],
                                   revision=token["revision"])
    assert _dump(db) == before


@pytest.mark.parametrize("bad_hi", [True, "1", 1.0, -1, None])
def test_invalid_event_hi_is_rejected(tmp_path, catalog_path, bad_hi):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, equip={EQUIP_A: 2})
    token = ledger.equip_reconcile_token()
    before = _dump(db)
    with pytest.raises(EquipReconcileValidationError):
        ledger.reconcile_equipment(token["rows"], {EQUIP_A: 1}, bad_hi,
                                   revision=token["revision"])
    assert _dump(db) == before


@pytest.mark.parametrize("bad_rev", [True, "0", 0.0, -1, None])
def test_invalid_revision_is_rejected(tmp_path, catalog_path, bad_rev):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, equip={EQUIP_A: 2})
    token = ledger.equip_reconcile_token()
    before = _dump(db)
    with pytest.raises(EquipReconcileValidationError):
        ledger.reconcile_equipment(token["rows"], {EQUIP_A: 1}, token["event_hi"],
                                   revision=bad_rev)
    assert _dump(db) == before


def test_existing_value_above_the_limit_is_never_silently_clamped(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, equip={EQUIP_A: HUGE, EQUIP_B: 1})
    token = ledger.equip_reconcile_token()
    assert token["rows"][EQUIP_A] == HUGE
    # keeping the huge value verbatim in targets is refused (no silent clamp)
    before = _dump(db)
    with pytest.raises(EquipReconcileValidationError):
        ledger.reconcile_equipment(token["rows"], {EQUIP_A: HUGE}, token["event_hi"],
                                   revision=token["revision"])
    assert _dump(db) == before
    # ... and so is trying to keep it at MAX (that would be a silent clamp)
    with pytest.raises(EquipReconcileConflict):
        ledger.reconcile_equipment(token["rows"], {EQUIP_A: EQUIP_RECONCILE_MAX_QTY}, HUGE,
                                   revision=token["revision"])
    assert _dump(db) == before
    # the row above the limit stays as is when omitted from targets: no-op on it only
    res = ledger.reconcile_equipment(token["rows"], {EQUIP_B: 3}, token["event_hi"],
                                     revision=token["revision"])
    assert res["checked_count"] == 2 and res["changed_count"] == 1
    assert _equip(db) == {EQUIP_A: HUGE, EQUIP_B: 3}
    # the huge row is still outside editable targets; an explicit in-range value is a
    # deliberate manual change, not a clamp
    token2 = ledger.equip_reconcile_token()
    assert token2["rows"][EQUIP_A] == HUGE
    res2 = ledger.reconcile_equipment(token2["rows"], {EQUIP_A: 2}, token2["event_hi"],
                                      revision=token2["revision"])
    assert res2["changed_count"] == 1 and _equip(db) == {EQUIP_A: 2, EQUIP_B: 3}
    ev = _events(db, "manual_reconcile")[-1]
    assert ev["ref"] == EQUIP_A and ev["delta"] == 2 - HUGE


# --------------------------------------------------------------------------- atomicity / rollback
def test_add_event_refusal_midway_rolls_back_the_whole_reconcile(tmp_path, catalog_path, monkeypatch):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, equip={EQUIP_A: 2, EQUIP_B: 2, EQUIP_C: 1})
    token = ledger.equip_reconcile_token()
    before = _dump(db)
    real = ledger.add_event
    calls: list[str] = []

    def fake(section, ref, delta, reason, source="ee_log", detail="", dedupe=None, ts=None,
             resolved=1, rank=None):
        calls.append(ref)
        if ref == EQUIP_C and delta < 0:
            return False
        return real(section, ref, delta, reason, source, detail, dedupe, ts, resolved, rank)

    monkeypatch.setattr(ledger, "add_event", fake)
    with pytest.raises(EquipReconcileError) as excinfo:
        ledger.reconcile_equipment(
            token["rows"], {EQUIP_A: 4, EQUIP_B: 5, EQUIP_C: 0}, token["event_hi"],
            revision=token["revision"],
        )
    assert not isinstance(excinfo.value, EquipReconcileConflict)
    assert calls  # earlier refs were attempted before the refusal
    assert _dump(db) == before
    assert ledger.equip_reconcile_status() is None
    # the rolled-back attempt changed nothing: the same token still works
    monkeypatch.setattr(ledger, "add_event", real)
    res = ledger.reconcile_equipment(token["rows"], {EQUIP_C: 0}, token["event_hi"],
                                     revision=token["revision"])
    assert res["changed_count"] == 1 and _equip(db) == {EQUIP_A: 2, EQUIP_B: 2}


def test_database_error_midway_rolls_back_everything(tmp_path, catalog_path, monkeypatch):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, equip={EQUIP_A: 2, EQUIP_B: 2})
    token = ledger.equip_reconcile_token()
    before = _dump(db)
    real = ledger.add_event

    def fake(section, ref, delta, reason, source="ee_log", detail="", dedupe=None, ts=None,
             resolved=1, rank=None):
        if ref == EQUIP_B:
            raise sqlite3.OperationalError("simulated I/O error")
        return real(section, ref, delta, reason, source, detail, dedupe, ts, resolved, rank)

    monkeypatch.setattr(ledger, "add_event", fake)
    with pytest.raises(sqlite3.OperationalError):
        ledger.reconcile_equipment(token["rows"], {EQUIP_A: 5, EQUIP_B: 6}, token["event_hi"],
                                   revision=token["revision"])
    assert _dump(db) == before
    assert ledger.equip_reconcile_status() is None


def test_meta_write_error_rolls_back_state_events_and_epoch(tmp_path, catalog_path, monkeypatch):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, equip={EQUIP_A: 2})
    token = ledger.equip_reconcile_token()
    before = _dump(db)
    real_execute = db.execute

    def broken(sql, params=()):
        if "INSERT OR REPLACE INTO ledger_meta" in sql and "equip_reconcile_v1" in tuple(params):
            raise sqlite3.OperationalError("meta write failed")
        return real_execute(sql, params)

    monkeypatch.setattr(db, "execute", broken)
    with pytest.raises(sqlite3.OperationalError):
        ledger.reconcile_equipment(token["rows"], {EQUIP_A: 4}, token["event_hi"],
                                   revision=token["revision"])
    monkeypatch.setattr(db, "execute", real_execute)
    assert _dump(db) == before
    assert ledger.equip_reconcile_status() is None


def test_epoch_bump_error_rolls_back_the_whole_reconcile(tmp_path, catalog_path, monkeypatch):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, equip={EQUIP_A: 2})
    token = ledger.equip_reconcile_token()
    before = _dump(db)

    def broken():
        raise sqlite3.OperationalError("revision write failed")

    monkeypatch.setattr(ledger, "_bump_revision", broken)
    with pytest.raises(sqlite3.OperationalError):
        ledger.reconcile_equipment(token["rows"], {EQUIP_A: 4}, token["event_hi"],
                                   revision=token["revision"])
    assert _dump(db) == before
    assert ledger.equip_reconcile_status() is None


def test_reconcile_participates_in_outer_transaction(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, equip={EQUIP_A: 2})
    token = ledger.equip_reconcile_token()
    before = _dump(db)
    with pytest.raises(RuntimeError):
        with db.transaction():
            ledger.reconcile_equipment(token["rows"], {EQUIP_A: 3}, token["event_hi"],
                                       revision=token["revision"])
            raise RuntimeError("outer rollback")
    assert _dump(db) == before
    # the rolled-back attempt did not bump the epoch: the same token is still valid
    res = ledger.reconcile_equipment(token["rows"], {EQUIP_A: 3}, token["event_hi"],
                                     revision=token["revision"])
    assert res["changed_count"] == 1 and _equip(db) == {EQUIP_A: 3}


def test_nested_savepoints_work_inside_and_outside_reconcile(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, equip={EQUIP_A: 2})
    token = ledger.equip_reconcile_token()
    # inner savepoint rollback inside the reconcile: an event add rolled back does not
    # leave a partial state behind
    with db.transaction():
        ledger.reconcile_equipment(token["rows"], {EQUIP_A: 3}, token["event_hi"],
                                   revision=token["revision"])
        with pytest.raises(sqlite3.OperationalError):
            with db.transaction():
                ledger.add_event("equip", EQUIP_B, 1, "manual", "manual")
                raise sqlite3.OperationalError("nested failure")
    assert _equip(db) == {EQUIP_A: 3}
    # one bump for the equip event and one for the confirmation itself
    assert ledger._revision() == token["revision"] + 2
    # a savepoint rollback of the reconcile itself (outer still commits) leaves nothing
    first_status = ledger.equip_reconcile_status()
    token2 = ledger.equip_reconcile_token()
    rev_before = ledger._revision()
    with db.transaction():
        try:
            with db.transaction():
                ledger.reconcile_equipment(token2["rows"], {EQUIP_A: 9}, token2["event_hi"],
                                           revision=token2["revision"])
                raise RuntimeError("rollback only this savepoint")
        except RuntimeError:
            pass
        ledger.add_event("stack", STACK_REF, 1, "reward", "ee_log")
        assert _equip(db) == {EQUIP_A: 3}
        assert ledger._revision() == rev_before + 1  # only the committed stack event
        # the rolled-back attempt did not replace the previous confirmation
        assert ledger.equip_reconcile_status() == first_status


# --------------------------------------------------------------------------- single use / clear / isolation
def test_single_use_token_and_fresh_token_after_conflict(tmp_path, catalog_path):
    db, ledger, clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, equip={EQUIP_A: 2})
    token = ledger.equip_reconcile_token()
    ledger.reconcile_equipment(token["rows"], {EQUIP_A: 3}, token["event_hi"],
                               revision=token["revision"], session_id=token["session_id"])
    before = _dump(db)
    # replay: rows/event_hi old and epoch moved
    with pytest.raises(EquipReconcileConflict):
        ledger.reconcile_equipment(token["rows"], {EQUIP_A: 4}, token["event_hi"],
                                   revision=token["revision"])
    assert _dump(db) == before
    # even a token rebuilt from the current rows with the old epoch is refused
    fresh = ledger.equip_reconcile_token()
    with pytest.raises(EquipReconcileConflict):
        ledger.reconcile_equipment(fresh["rows"], {EQUIP_A: 4}, fresh["event_hi"],
                                   revision=token["revision"])
    assert _dump(db) == before
    res = ledger.reconcile_equipment(fresh["rows"], {EQUIP_A: 4}, fresh["event_hi"],
                                     revision=fresh["revision"], session_id=fresh["session_id"])
    assert res["changed_count"] == 1 and _equip(db) == {EQUIP_A: 4}
    assert ledger.equip_reconcile_status()["session_id"] == fresh["session_id"]
    # a stale session_id does not prevent the (valid) token from working in the core
    token3 = ledger.equip_reconcile_token()
    res3 = ledger.reconcile_equipment(token3["rows"], {EQUIP_A: 4}, token3["event_hi"],
                                      revision=token3["revision"], session_id="old-session")
    assert res3["session_id"] == "old-session"


def test_clear_invalidates_the_token_and_removes_the_confirmation(tmp_path, catalog_path):
    db, ledger, clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, equip={EQUIP_A: 2})
    token = ledger.equip_reconcile_token()
    res = ledger.reconcile_equipment(token["rows"], {EQUIP_A: 0}, token["event_hi"],
                                     revision=token["revision"])
    assert res["changed_count"] == 1 and _equip(db) == {}
    assert ledger.equip_reconcile_status() is not None
    epoch_before = ledger._revision()
    # open a token on the now-empty book; clear must invalidate even this one
    empty_token = ledger.equip_reconcile_token()
    assert empty_token["rows"] == {}
    ledger.clear()
    assert ledger._revision() == empty_token["revision"] + 1 == epoch_before + 1
    assert ledger.equip_reconcile_status() is None
    assert ledger.meta_get("equip_reconcile_v1") is None
    # the empty-book token taken before clear must not be accepted after it
    with pytest.raises(EquipReconcileConflict):
        ledger.reconcile_equipment(empty_token["rows"], {}, empty_token["event_hi"],
                                   revision=empty_token["revision"])
    assert ledger.equip_reconcile_status() is None
    # a token after clear works
    fresh = ledger.equip_reconcile_token()
    assert fresh["revision"] == epoch_before + 1
    res2 = ledger.reconcile_equipment(fresh["rows"], {EQUIP_A: 1}, fresh["event_hi"],
                                      revision=fresh["revision"])
    assert res2["changed_count"] == 1 and _equip(db) == {EQUIP_A: 1}


def test_failed_clear_rolls_back_epoch_and_keeps_the_token_valid(tmp_path, catalog_path,
                                                               monkeypatch):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, equip={EQUIP_A: 2})
    token = ledger.equip_reconcile_token()
    real_execute = db.execute

    def broken(sql, params=()):
        if sql.startswith("DELETE FROM ledger_state"):
            raise sqlite3.OperationalError("delete failed")
        return real_execute(sql, params)

    monkeypatch.setattr(db, "execute", broken)
    with pytest.raises(sqlite3.OperationalError):
        ledger.clear()
    monkeypatch.setattr(db, "execute", real_execute)
    assert ledger._revision() == token["revision"]
    assert _equip(db) == {EQUIP_A: 2}
    res = ledger.reconcile_equipment(token["rows"], {EQUIP_A: 3}, token["event_hi"],
                                     revision=token["revision"])
    assert res["changed_count"] == 1


def test_confirmation_isolation_and_ordinary_writers_never_confirm(tmp_path, catalog_path):
    db, ledger, clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, equip={EQUIP_A: 2}, stacks={STACK_REF: 2},
          upgrades={MOD10: 2}, levels={MOD10: {5: 2}})
    # ordinary operations on equip never write the confirmation
    ledger.add_event("equip", EQUIP_A, 1, "reward", "ee_log")
    ledger.add_event("equip", EQUIP_A, -1, "sale", "wf_sale")
    ledger.set_qty(EQUIP_A, 2, section="equip")
    ledger.manual_set_qty(EQUIP_A, 2) if hasattr(ledger, "manual_set_qty") else None
    clock["now"] = 30.0
    ledger.apply_snapshot(_snap(equip={EQUIP_A: 2}, stacks={STACK_REF: 2},
                                upgrades={MOD10: 2}, levels={MOD10: {5: 2}}), "snap", ts=30.0)
    assert ledger.meta_get("equip_reconcile_v1") is None
    assert ledger.equip_reconcile_status() is None
    # unreadable / wrong-scope confirmation is ignored, not trusted
    for bad in (
        "broken",
        {"scope": "stack", "source": "manual_reconcile", "confirmed_at": 1},
        {"scope": "equip", "source": "auto", "confirmed_at": 1},
        {"scope": "equip", "source": "manual_reconcile", "confirmed_at": "x"},
        {"scope": "equip", "source": "manual_reconcile", "confirmed_at": None},
    ):
        ledger.meta_set("equip_reconcile_v1", bad)
        assert ledger.equip_reconcile_status() is None
    ledger.meta_set("equip_reconcile_v1", {"scope": "equip", "source": "manual_reconcile",
                                           "confirmed_at": 1, "checked_count": 2,
                                           "changed_count": 1, "revision": 3})
    status = ledger.equip_reconcile_status()
    assert status["checked_count"] == 2 and status["changed_count"] == 1
    assert status["revision"] == 3 and "session_id" not in status

    # stack and upgrade confirmations stay separate and coexist with the equip one
    st_token = ledger.stack_reconcile_token()
    st_res = ledger.reconcile_stack(st_token["rows"], {STACK_REF: 3}, st_token["event_hi"],
                                    epoch=st_token["epoch"], revision=st_token["revision"])
    up_token = ledger.upgrade_reconcile_token()
    up_res = ledger.reconcile_upgrades(up_token["rows"],
                                       {MOD10: {"total": 3, "ranks": {5: 3}}},
                                       up_token["event_hi"], revision=up_token["revision"])
    eq_token = ledger.equip_reconcile_token()
    eq_res = ledger.reconcile_equipment(eq_token["rows"], {EQUIP_A: 3}, eq_token["event_hi"],
                                        revision=eq_token["revision"],
                                        session_id=eq_token["session_id"])
    meta_after = {
        "stack": ledger.meta_get("stack_reconcile_v1"),
        "upgrade": ledger.meta_get("upgrade_reconcile_v1"),
        "equip": ledger.meta_get("equip_reconcile_v1"),
    }
    assert meta_after["stack"] == st_res and meta_after["upgrade"] == up_res
    assert meta_after["equip"] == eq_res
    assert ledger.stack_reconcile_status() == st_res
    assert ledger.upgrade_reconcile_status() == up_res
    assert ledger.equip_reconcile_status() == eq_res
    assert meta_after["equip"]["scope"] == "equip"
    assert ledger.meta_get("equip_reconcile_v1")["checked_count"] == 1
    # the equip confirmation is the only equip key and keeps the others intact
    keys = [str(r["key"]) for r in db.query("SELECT key FROM ledger_meta ORDER BY key")]
    assert keys.count("equip_reconcile_v1") == 1
    # ordinary writers don't overwrite the existing confirmation either
    ledger.add_event("equip", EQUIP_A, 1, "reward", "ee_log")
    assert ledger.meta_get("equip_reconcile_v1") == eq_res


def test_only_equip_rows_events_meta_and_epoch_change(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, equip={EQUIP_A: 2, EQUIP_B: 1}, stacks={STACK_REF: 4},
          upgrades={MOD10: 2}, levels={MOD10: {5: 2}})
    # extra foreign history/archive rows
    ledger.add_plat(7, category="trade", item="x", source="test")
    db.execute(
        "CREATE TABLE IF NOT EXISTS wf_orders_seen (k TEXT PRIMARY KEY, v TEXT)"
    )
    db.execute("INSERT INTO wf_orders_seen (k, v) VALUES ('a', 'b')")
    db.execute(
        "CREATE TABLE IF NOT EXISTS inventory_meta (key TEXT PRIMARY KEY, value TEXT)"
    )
    db.execute("INSERT OR REPLACE INTO inventory_meta (key, value) VALUES ('src', 'aleca')")
    before = _dump(db)
    meta_before = _meta_without_equip_confirmation(db)
    token = ledger.equip_reconcile_token()
    res = ledger.reconcile_equipment(token["rows"], {EQUIP_A: 6, EQUIP_B: 0,
                                                     "/Lotus/Types/Items/NewGun": 1},
                                     token["event_hi"], revision=token["revision"],
                                     session_id=token["session_id"])
    after = _dump(db)
    # only equip state rows changed; new/zero rows are the only state diff
    state_after = [dict(r) for r in after["state"]]
    state_before = [dict(r) for r in before["state"]]
    changed_sections = {
        r["section"] for r in state_before + state_after
        if r not in state_before or r not in state_after
    }
    assert changed_sections == {"equip"}
    # pending/mastery rows are byte-identical (they are in state but foreign)
    assert [r for r in state_after if r["section"] != "equip"] == [
        r for r in state_before if r["section"] != "equip"
    ]
    # only the equip manual_reconcile events were appended; older events untouched
    assert after["events"][:len(before["events"])] == before["events"]
    new_events = after["events"][len(before["events"]):]
    assert {e["section"] for e in new_events} == {"equip"}
    assert all(e["source"] == "manual_reconcile" for e in new_events)
    # all other tables untouched
    for key in ("plat", "balance", "ranks", "inventory", "wf_tables", "user_version"):
        assert after[key] == before[key], key
    # only the equip confirmation key was added; other meta identical
    assert _meta_without_equip_confirmation(db) == meta_before
    assert ledger.meta_get("equip_reconcile_v1")["changed_count"] == 3
    # epoch only went forward
    assert ledger._revision() > token["revision"]
    assert res["revision"] == ledger._revision()


def test_stack_and_upgrade_open_tokens_are_stale_after_equip_confirmation(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, equip={EQUIP_A: 2}, stacks={STACK_REF: 5},
          upgrades={MOD10: 2}, levels={MOD10: {5: 2}})
    st_token = ledger.stack_reconcile_token()
    up_token = ledger.upgrade_reconcile_token()
    eq_token = ledger.equip_reconcile_token()
    ledger.reconcile_equipment(eq_token["rows"], {EQUIP_A: 3}, eq_token["event_hi"],
                               revision=eq_token["revision"])
    with pytest.raises(Exception):
        ledger.reconcile_stack(st_token["rows"], {STACK_REF: 6}, st_token["event_hi"],
                               epoch=st_token["epoch"], revision=st_token["revision"])
    with pytest.raises(Exception):
        ledger.reconcile_upgrades(up_token["rows"], {MOD10: {"total": 3, "ranks": {5: 3}}},
                                  up_token["event_hi"], revision=up_token["revision"])
    assert _equip(db) == {EQUIP_A: 3}
    assert ledger.state()["stack"][STACK_REF] == 5
    assert ledger.state()["upgrade"][MOD10] == 2
    # fresh stack/upgrade tokens still work and invalidate an open equip token
    eq2 = ledger.equip_reconcile_token()
    st2 = ledger.stack_reconcile_token()
    ledger.reconcile_stack(st2["rows"], {STACK_REF: 6}, st2["event_hi"],
                           epoch=st2["epoch"], revision=st2["revision"])
    with pytest.raises(EquipReconcileConflict):
        ledger.reconcile_equipment(eq2["rows"], {EQUIP_A: 0}, eq2["event_hi"],
                                   revision=eq2["revision"])


def test_legacy_db_without_revision_table_is_migrated_and_equip_works(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, equip={EQUIP_A: 2})
    # simulate an older stage-8 database: no ledger_revision singleton at all
    db.execute("DROP TABLE ledger_revision")
    assert db.query_one(
        "SELECT 1 AS x FROM sqlite_master WHERE type='table' AND name='ledger_revision'"
    ) is None
    ledger2 = InventoryLedger(db)
    token = ledger2.equip_reconcile_token()
    assert token["revision"] == 0 and token["rows"] == {EQUIP_A: 2}
    res = ledger2.reconcile_equipment(token["rows"], {EQUIP_A: 3}, token["event_hi"],
                                      revision=token["revision"])
    # first event bump + confirmation bump (both from the migrated epoch 0)
    assert res["changed_count"] == 1 and res["revision"] == 2
    assert ledger2.equip_reconcile_status() is not None
    assert db.query("PRAGMA user_version")[0]["user_version"] >= 1
