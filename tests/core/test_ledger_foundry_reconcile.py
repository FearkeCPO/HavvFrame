"""Stage 12: manual foundry/pending reconciliation (LedgerX) — core guarantees.

The foundry truth in LedgerX is ``ledger_state`` sections ``pending``
(ref → completion_ms, 0 = unknown) and ``pending_count`` (ref → aggregated order
count).  There are no job ids / ItemIds, no ledger_events and no craft side
effects.  These tests cover the token fallbacks, conservative completion handling,
strict validation, optimistic concurrency, rollback, isolation and the known
interaction with snapshots / craft inference.
"""
from __future__ import annotations

import sqlite3

import pytest

from havvframe.core.db import Database
from havvframe.core.models import InventorySnapshot
from havvframe.inventory.ledger import (
    FOUNDRY_RECONCILE_META_KEY,
    FOUNDRY_RECONCILE_MAX_COMPLETION_MS,
    FOUNDRY_RECONCILE_MAX_COUNT,
    FOUNDRY_RECONCILE_SCOPE,
    FOUNDRY_RECONCILE_SOURCE,
    FoundryReconcileConflict,
    FoundryReconcileError,
    FoundryReconcileValidationError,
    InventoryLedger,
)

BP_A = "/Lotus/Types/Recipes/WarframeRecipes/VoltPrimeBlueprint"
BP_B = "/Lotus/Types/Recipes/WarframeRecipes/VoltPrimeChassisBlueprint"
BP_UNKNOWN = "/Lotus/Recipe/UnknownGun"
STACK_REF = "/Lotus/Types/Items/MiscItems/Kuva"
MOD10 = "/Lotus/Upgrades/Mods/Warframe/DualStat/CorruptedPowerEfficiencyWarframe"
BP_FORMA = "/Lotus/Types/Recipes/Components/FormaBlueprint"
PRODUCT_A = "/Lotus/Types/Recipes/WarframeRecipes/VoltPrimeComponent"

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


def _make(tmp_path, catalog_path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    db = Database(tmp_path / "ledger-foundry-reconcile.sqlite", catalog_path=catalog_path)
    clock = {"now": 1000.0}
    ledger = InventoryLedger(db, clock=lambda: clock["now"])
    return db, ledger, clock


def _snap(*, pending=None, counts=None, stacks=None, equip=None, upgrades=None, platinum=20):
    snap = InventorySnapshot()
    snap.pending = dict(pending if pending is not None else {BP_A: 0, BP_B: 111})
    snap.pending_counts = dict(counts if counts is not None else {BP_A: 1, BP_B: 1})
    snap.stacks = dict(stacks if stacks is not None else {STACK_REF: 5})
    snap.equipment = dict(
        equip if equip is not None else {"/Lotus/Powersuits/Volt/VoltPrime": 1}
    )
    snap.upgrades = dict(upgrades if upgrades is not None else {MOD10: 2})
    snap.upgrade_levels = (
        {MOD10: {5: 2}} if upgrades is None else ({MOD10: {5: 2}} if upgrades else {})
    )
    snap.mastery = {"/Lotus/Mastery/Volt": 100}
    snap.credits = 500
    snap.platinum = platinum
    snap.ducats = 30
    snap.endo = 5
    snap.mastery_xp = 9
    snap.player_level = 3
    snap.avatar_id = "avatar-a"
    return snap


def _seed(db, ledger, *, pending=None, counts=None, stacks=None, equip=None,
          upgrades=None, ts=10.0, platinum=20):
    ledger.apply_snapshot(
        _snap(pending=pending, counts=counts, stacks=stacks, equip=equip,
              upgrades=upgrades, platinum=platinum),
        "seed",
        ts=ts,
    )


def _state(db):
    return db.query(
        "SELECT section, ref, qty FROM ledger_state ORDER BY section, ref"
    )


def _rows(ledger):
    return ledger.foundry_reconcile_token()["rows"]


def _dump_non_foundry(db):
    """Fingerprint of everything a foundry reconcile must not touch."""
    return {
        "state": db.query(
            "SELECT section, ref, qty, updated_at FROM ledger_state "
            "WHERE section NOT IN ('pending', 'pending_count') ORDER BY section, ref"
        ),
        "events": db.query(
            "SELECT id, ts, section, ref, delta, reason, source, detail, dedupe, resolved, rank "
            "FROM ledger_events ORDER BY id"
        ),
        "ranks": db.query(
            "SELECT ref, rank, qty, updated_at FROM ledger_upgrade_ranks ORDER BY ref, rank"
        ),
        "plat": db.query(
            "SELECT id, ts, delta, category, item, qty, unit_price, source, note, dedupe "
            "FROM ledger_plat ORDER BY id"
        ),
        "balance": db.query("SELECT id, ts, balance, source FROM ledger_balance ORDER BY id"),
        "inventory": {t: db.query(f"SELECT * FROM {t}") for t in INVENTORY_TABLES},
        "wf_tables": [
            str(r["name"])
            for r in db.query(
                "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'wf_%' ORDER BY name"
            )
        ],
        "user_version": db.query("PRAGMA user_version")[0]["user_version"],
        "meta_except_confirmation": db.query(
            "SELECT key, value FROM ledger_meta WHERE key != ? ORDER BY key",
            (FOUNDRY_RECONCILE_META_KEY,),
        ),
    }


def _event_count(db):
    return int(db.query_one("SELECT COUNT(*) AS n FROM ledger_events")["n"])


def _event_hi(db):
    return int(db.query_one("SELECT COALESCE(MAX(id), 0) AS hi FROM ledger_events")["hi"])


def _pending(db, section):
    return {
        str(r["ref"]): int(r["qty"])
        for r in db.query("SELECT ref, qty FROM ledger_state WHERE section = ?", (section,))
    }


def _commit(ledger, targets, **kw):
    tok = ledger.foundry_reconcile_token()
    return ledger.reconcile_foundry(
        tok["rows"], targets, tok["event_hi"], revision=tok["revision"], **kw
    )


# --------------------------------------------------------------------------- token
def test_token_rows_map_block_orders_and_completion(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger)
    tok = ledger.foundry_reconcile_token()
    assert tok["rows"] == {
        BP_A: {"count": 1, "completion_ms": 0},  # completion 0 is still an order
        BP_B: {"count": 1, "completion_ms": 111},
    }
    assert isinstance(tok["event_hi"], int) and isinstance(tok["revision"], int)
    assert tok["session_id"]
    assert tok["rows"] == ledger.foundry_reconcile_token()["rows"]
    assert tok["session_id"] != ledger.foundry_reconcile_token()["session_id"]
    assert tok["event_hi"] == _event_hi(db) == 0


def test_token_legacy_pending_without_count_is_one_order(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, pending={BP_A: 5000}, counts={BP_A: 1})
    db.execute("DELETE FROM ledger_state WHERE section = 'pending_count'")
    assert _rows(ledger) == {BP_A: {"count": 1, "completion_ms": 5000}}


def test_token_count_positive_without_pending_is_visible_with_unknown_completion(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger)
    db.execute("DELETE FROM ledger_state WHERE section = 'pending' AND ref = ?", (BP_A,))
    assert _rows(ledger) == {BP_A: {"count": 1, "completion_ms": 0},
                             BP_B: {"count": 1, "completion_ms": 111}}


def test_token_zero_completion_row_present_and_broken_zero_count_not_hidden(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, pending={BP_A: 0}, counts={BP_A: 1})
    db.execute(
        "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
        "VALUES ('pending_count', '/Lotus/BrokenZero', 0, 1.0)"
    )
    rows = _rows(ledger)
    assert rows[BP_A] == {"count": 1, "completion_ms": 0}
    assert rows["/Lotus/BrokenZero"] == {"count": 0, "completion_ms": 0}


def test_token_negative_or_huge_values_not_normalised_or_clamped(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger)
    huge = FOUNDRY_RECONCILE_MAX_COUNT + 10
    db.execute(
        "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
        "VALUES ('pending_count', '/Lotus/Huge', ?, 1.0)",
        (huge,),
    )
    db.execute(
        "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
        "VALUES ('pending', '/Lotus/Huge', 0, 1.0)"
    )
    db.execute(
        "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
        "VALUES ('pending_count', '/Lotus/Negative', -3, 1.0)"
    )
    rows = _rows(ledger)
    assert rows["/Lotus/Huge"] == {"count": huge, "completion_ms": 0}
    assert rows["/Lotus/Negative"] == {"count": -3, "completion_ms": 0}


def test_token_multi_order_completion_normalized_to_unknown(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, pending={BP_A: 7777, BP_B: 111}, counts={BP_A: 2, BP_B: 1})
    rows = _rows(ledger)
    assert rows[BP_A] == {"count": 2, "completion_ms": 0}
    assert rows[BP_B] == {"count": 1, "completion_ms": 111}
    # the raw value is untouched until a real write
    assert _pending(db, "pending")[BP_A] == 7777


# --------------------------------------------------------------------------- upsert / update / delete
def test_noop_commit_writes_confirmation_and_bumps_epoch_without_events(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger)
    before_state = _state(db)
    before_events = _event_count(db)
    before_hi = _event_hi(db)
    tok = ledger.foundry_reconcile_token()
    result = ledger.reconcile_foundry(
        tok["rows"], {}, tok["event_hi"], revision=tok["revision"], session_id="sid-1"
    )
    assert result["scope"] == FOUNDRY_RECONCILE_SCOPE
    assert result["source"] == FOUNDRY_RECONCILE_SOURCE
    assert result["checked_count"] == 2 and result["changed_count"] == 0
    assert result["revision"] == tok["revision"] + 1
    assert result["session_id"] == "sid-1"
    assert ledger._revision() == tok["revision"] + 1
    assert _state(db) == before_state
    assert _event_count(db) == before_events and _event_hi(db) == before_hi
    assert ledger.stats()["events"] == before_events
    status = ledger.foundry_reconcile_status()
    assert status == {
        "confirmed_at": 1000.0,
        "scope": FOUNDRY_RECONCILE_SCOPE,
        "source": FOUNDRY_RECONCILE_SOURCE,
        "checked_count": 2,
        "changed_count": 0,
        "revision": result["revision"],
        "session_id": "sid-1",
    }
    # the old token is now stale (epoch moved after a no-op confirmation)
    with pytest.raises(FoundryReconcileConflict):
        ledger.reconcile_foundry(tok["rows"], {}, tok["event_hi"], revision=tok["revision"])


def test_noop_with_unchanged_targets_also_does_not_touch_state(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger)
    tok = ledger.foundry_reconcile_token()
    before = _state(db)
    result = ledger.reconcile_foundry(
        tok["rows"],
        {BP_A: {"count": 1}, BP_B: {"count": 1, "completion_ms": 111}},
        tok["event_hi"],
        revision=tok["revision"],
    )
    assert result["changed_count"] == 0
    assert _state(db) == before
    assert ledger._revision() == tok["revision"] + 1


def test_upsert_new_ref_update_completion_omit_completion_and_delete(tmp_path, catalog_path):
    db, ledger, clock = _make(tmp_path, catalog_path)
    _seed(db, ledger)
    # new ref, completion unknown (pending key exists with 0)
    res = _commit(ledger, {BP_UNKNOWN: {"count": 1}})
    assert res["changed_count"] == 1
    assert _pending(db, "pending")[BP_UNKNOWN] == 0
    assert _pending(db, "pending_count")[BP_UNKNOWN] == 1
    assert _rows(ledger)[BP_UNKNOWN] == {"count": 1, "completion_ms": 0}
    # set completion for one order (absolute epoch ms, in the past is allowed)
    res = _commit(ledger, {BP_UNKNOWN: {"count": 1, "completion_ms": 500}})
    assert res["changed_count"] == 1
    assert _rows(ledger)[BP_UNKNOWN] == {"count": 1, "completion_ms": 500}
    # omitted completion keeps current for a single order
    res = _commit(ledger, {BP_UNKNOWN: {"count": 1}})
    assert res["changed_count"] == 0
    assert _rows(ledger)[BP_UNKNOWN] == {"count": 1, "completion_ms": 500}
    # count 1 -> 2: completion must be unknown (omitted resets to 0)
    res = _commit(ledger, {BP_UNKNOWN: {"count": 2}})
    assert _rows(ledger)[BP_UNKNOWN] == {"count": 2, "completion_ms": 0}
    assert _pending(db, "pending")[BP_UNKNOWN] == 0
    assert _pending(db, "pending_count")[BP_UNKNOWN] == 2
    # 2 -> 1 keeps completion unknown (no stale multi-order timestamp)
    res = _commit(ledger, {BP_UNKNOWN: {"count": 1}})
    assert _rows(ledger)[BP_UNKNOWN] == {"count": 1, "completion_ms": 0}
    # normalising count 2 -> 1 drops stored raw completion (multi-order time is stale)
    _commit(ledger, {BP_UNKNOWN: {"count": 2, "completion_ms": 0}})
    assert _rows(ledger)[BP_UNKNOWN]["count"] == 2
    _commit(ledger, {BP_UNKNOWN: {"count": 1}})
    assert _rows(ledger)[BP_UNKNOWN] == {"count": 1, "completion_ms": 0}
    # zero deletes both rows
    res = _commit(ledger, {BP_UNKNOWN: {"count": 0}})
    assert res["changed_count"] == 1
    assert BP_UNKNOWN not in _pending(db, "pending")
    assert BP_UNKNOWN not in _pending(db, "pending_count")
    assert BP_UNKNOWN not in _rows(ledger)


def test_delete_all_rows_leaves_empty_foundry_and_writes_confirmation(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger)
    res = _commit(ledger, {BP_A: {"count": 0}, BP_B: {"count": 0}})
    assert res["changed_count"] == 2
    assert _pending(db, "pending") == {} and _pending(db, "pending_count") == {}
    assert _rows(ledger) == {}
    status = ledger.foundry_reconcile_status()
    assert status is not None and status["checked_count"] == 2 and status["changed_count"] == 2
    # deleting a non-existent ref is a no-op (confirmation + epoch only)
    rev = ledger._revision()
    res = _commit(ledger, {"/Lotus/Nope": {"count": 0}})
    assert res["changed_count"] == 0 and ledger._revision() == rev + 1


def test_target_zero_for_broken_zero_count_row_deletes_both(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger)
    db.execute(
        "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
        "VALUES ('pending_count', '/Lotus/BrokenZero', 0, 1.0)"
    )
    res = _commit(ledger, {"/Lotus/BrokenZero": {"count": 0}})
    assert res["changed_count"] == 1
    assert "/Lotus/BrokenZero" not in _pending(db, "pending_count")


def test_positive_count_without_pending_key_gets_pending_zero_on_commit(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger)
    db.execute("DELETE FROM ledger_state WHERE section = 'pending' AND ref = ?", (BP_A,))
    tok = ledger.foundry_reconcile_token()
    assert tok["rows"][BP_A] == {"count": 1, "completion_ms": 0}
    res = ledger.reconcile_foundry(
        tok["rows"], {BP_A: {"count": 1, "completion_ms": 0}}, tok["event_hi"],
        revision=tok["revision"],
    )
    assert res["changed_count"] == 1
    assert _pending(db, "pending")[BP_A] == 0
    assert BP_A in ledger.to_snapshot().pending  # membership is what marks read


def test_legacy_pending_without_count_materializes_count_but_keeps_completion(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, pending={BP_A: 5000}, counts={BP_A: 1})
    db.execute("DELETE FROM ledger_state WHERE section = 'pending_count'")
    _commit(ledger, {BP_A: {"count": 1}})
    assert _pending(db, "pending")[BP_A] == 5000
    assert _pending(db, "pending_count")[BP_A] == 1


def test_multi_order_existing_completion_is_preserved_on_noop_but_token_unknown(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, pending={BP_A: 7777, BP_B: 111}, counts={BP_A: 2, BP_B: 1})
    tok = ledger.foundry_reconcile_token()
    assert tok["rows"][BP_A]["completion_ms"] == 0
    # explicit unknown completion for the same multi-order count: raw stays untouched
    res = ledger.reconcile_foundry(
        tok["rows"], {BP_A: {"count": 2, "completion_ms": 0}}, tok["event_hi"],
        revision=tok["revision"],
    )
    assert res["changed_count"] == 0
    assert _pending(db, "pending")[BP_A] == 7777
    # count change resets to unknown
    _commit(ledger, {BP_A: {"count": 3}})
    assert _pending(db, "pending")[BP_A] == 0
    assert _pending(db, "pending_count")[BP_A] == 3


def test_explicit_zero_completion_clears_single_order_completion(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger)
    _commit(ledger, {BP_B: {"count": 1, "completion_ms": 0}})
    assert _rows(ledger)[BP_B] == {"count": 1, "completion_ms": 0}
    assert _pending(db, "pending")[BP_B] == 0


# --------------------------------------------------------------------------- validation
@pytest.mark.parametrize(
    "bad",
    [True, False, -1, 1.0, "1", None, FOUNDRY_RECONCILE_MAX_COUNT + 1],
)
def test_target_count_validation(tmp_path, catalog_path, bad):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger)
    tok = ledger.foundry_reconcile_token()
    with pytest.raises(FoundryReconcileValidationError):
        ledger.reconcile_foundry(
            tok["rows"], {BP_A: {"count": bad}}, tok["event_hi"], revision=tok["revision"]
        )
    assert ledger._revision() == tok["revision"]
    assert ledger.foundry_reconcile_status() is None
    assert _rows(ledger) == tok["rows"]


@pytest.mark.parametrize(
    "bad",
    [True, -1, 1.5, "500", None, FOUNDRY_RECONCILE_MAX_COMPLETION_MS + 1],
)
def test_target_completion_validation(tmp_path, catalog_path, bad):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger)
    tok = ledger.foundry_reconcile_token()
    with pytest.raises(FoundryReconcileValidationError):
        ledger.reconcile_foundry(
            tok["rows"],
            {BP_A: {"count": 1, "completion_ms": bad}},
            tok["event_hi"],
            revision=tok["revision"],
        )
    assert ledger._revision() == tok["revision"]


def test_maximum_values_are_accepted(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger)
    _commit(ledger, {BP_A: {"count": FOUNDRY_RECONCILE_MAX_COUNT}})
    assert _rows(ledger)[BP_A]["count"] == FOUNDRY_RECONCILE_MAX_COUNT
    _commit(
        ledger,
        {BP_A: {"count": 1, "completion_ms": FOUNDRY_RECONCILE_MAX_COMPLETION_MS}},
    )
    assert _rows(ledger)[BP_A] == {
        "count": 1,
        "completion_ms": FOUNDRY_RECONCILE_MAX_COMPLETION_MS,
    }


def test_nonzero_completion_rejected_for_zero_or_multiple_orders(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger)
    tok = ledger.foundry_reconcile_token()
    for target in (
        {BP_A: {"count": 0, "completion_ms": 1}},
        {BP_A: {"count": 2, "completion_ms": 1}},
        {BP_A: {"count": 5, "completion_ms": 1}},
    ):
        with pytest.raises(FoundryReconcileValidationError):
            ledger.reconcile_foundry(
                tok["rows"], target, tok["event_hi"], revision=tok["revision"]
            )
    assert ledger._revision() == tok["revision"]
    assert ledger.foundry_reconcile_status() is None


def test_bad_target_shapes_and_refs_are_rejected(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger)
    tok = ledger.foundry_reconcile_token()
    for targets in (
        {BP_A: 1},
        {BP_A: {}},
        {"": {"count": 1}},
        {1: {"count": 1}},
        None,
    ):
        with pytest.raises(FoundryReconcileValidationError):
            ledger.reconcile_foundry(
                tok["rows"], targets, tok["event_hi"], revision=tok["revision"]
            )
    with pytest.raises(FoundryReconcileValidationError):
        ledger.reconcile_foundry(None, {}, tok["event_hi"], revision=tok["revision"])
    with pytest.raises(FoundryReconcileValidationError):
        ledger.reconcile_foundry(tok["rows"], {}, True, revision=tok["revision"])
    with pytest.raises(FoundryReconcileValidationError):
        ledger.reconcile_foundry(tok["rows"], {}, tok["event_hi"], revision=-1)
    with pytest.raises(FoundryReconcileValidationError):
        ledger.reconcile_foundry(tok["rows"], {}, tok["event_hi"], revision=1.0)
    assert ledger._revision() == tok["revision"]


def test_existing_huge_count_is_read_only_and_never_clamped(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger)
    huge = FOUNDRY_RECONCILE_MAX_COUNT + 1000
    db.execute(
        "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
        "VALUES ('pending', '/Lotus/Huge', 4444, 1.0)"
    )
    db.execute(
        "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
        "VALUES ('pending_count', '/Lotus/Huge', ?, 1.0)",
        (huge,),
    )
    tok = ledger.foundry_reconcile_token()
    assert tok["rows"]["/Lotus/Huge"] == {"count": huge, "completion_ms": 0}
    # a no-op commit leaving the huge row out of targets does not clamp it
    res = ledger.reconcile_foundry(
        tok["rows"], {BP_A: {"count": 1}}, tok["event_hi"], revision=tok["revision"]
    )
    assert res["changed_count"] == 0
    assert _pending(db, "pending_count")["/Lotus/Huge"] == huge
    assert _pending(db, "pending")["/Lotus/Huge"] == 4444
    # a target above the maximum is rejected, never clamped
    tok = ledger.foundry_reconcile_token()
    with pytest.raises(FoundryReconcileValidationError):
        ledger.reconcile_foundry(
            tok["rows"],
            {"/Lotus/Huge": {"count": huge}},
            tok["event_hi"],
            revision=tok["revision"],
        )
    # but deleting it (count 0) is allowed
    _commit(ledger, {"/Lotus/Huge": {"count": 0}})
    assert "/Lotus/Huge" not in _pending(db, "pending_count")


def test_existing_completion_above_max_is_read_only_and_never_clamped(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger)
    # SQLite integer max is 2**63-1: store a REAL above it to simulate a huge legacy value
    huge = float(FOUNDRY_RECONCILE_MAX_COMPLETION_MS) * 2
    db.execute(
        "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
        "VALUES ('pending', '/Lotus/HugeTime', ?, 1.0)",
        (huge,),
    )
    db.execute(
        "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
        "VALUES ('pending_count', '/Lotus/HugeTime', 1, 1.0)"
    )
    tok = ledger.foundry_reconcile_token()
    assert tok["rows"]["/Lotus/HugeTime"]["completion_ms"] > FOUNDRY_RECONCILE_MAX_COMPLETION_MS
    res = ledger.reconcile_foundry(
        tok["rows"], {BP_A: {"count": 1}}, tok["event_hi"], revision=tok["revision"]
    )
    assert res["changed_count"] == 0
    stored = db.query_one(
        "SELECT qty FROM ledger_state WHERE section = 'pending' AND ref = '/Lotus/HugeTime'"
    )["qty"]
    assert stored == huge


def test_expected_rows_validation_and_mismatch_conflict(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger)
    tok = ledger.foundry_reconcile_token()
    # expected is not the current rows -> conflict, nothing written
    bad_rows = {BP_A: {"count": 1, "completion_ms": 0}, BP_B: {"count": 1, "completion_ms": 999}}
    with pytest.raises(FoundryReconcileConflict):
        ledger.reconcile_foundry(
            bad_rows, {BP_A: {"count": 3}}, tok["event_hi"], revision=tok["revision"]
        )
    assert ledger._revision() == tok["revision"]
    assert ledger.foundry_reconcile_status() is None
    assert _rows(ledger) == tok["rows"]
    for bad in (
        {BP_A: {"count": True}},
        {BP_A: {"count": "1"}},
        {BP_A: {"count": 1, "completion_ms": "1"}},
        {BP_A: "bad"},
        {"": {"count": 1}},
    ):
        with pytest.raises(FoundryReconcileValidationError):
            ledger.reconcile_foundry(bad, {}, tok["event_hi"], revision=tok["revision"])


# --------------------------------------------------------------------------- conflicts
def test_conflict_after_any_event_snapshot_clear_or_noop(tmp_path, catalog_path):
    db, ledger, clock = _make(tmp_path, catalog_path)
    _seed(db, ledger)
    tok = ledger.foundry_reconcile_token()

    # any journal event (even in another section) invalidates the event_hi
    clock["now"] = 20.0
    ledger.add_event("stack", STACK_REF, 1, "reward", "ee_log")
    with pytest.raises(FoundryReconcileConflict):
        ledger.reconcile_foundry(
            tok["rows"], {BP_A: {"count": 2}}, tok["event_hi"], revision=tok["revision"]
        )
    assert ledger._revision() == tok["revision"] + 1

    # snapshot (including an event-less one) moves the epoch
    tok = ledger.foundry_reconcile_token()
    ledger.apply_snapshot(_snap(), "snapshot", ts=30.0)
    with pytest.raises(FoundryReconcileConflict):
        ledger.reconcile_foundry(
            tok["rows"], {BP_A: {"count": 2}}, tok["event_hi"], revision=tok["revision"]
        )

    # a successful no-op confirmation consumes the token via the bump
    tok = ledger.foundry_reconcile_token()
    ledger.reconcile_foundry(tok["rows"], {}, tok["event_hi"], revision=tok["revision"])
    with pytest.raises(FoundryReconcileConflict):
        ledger.reconcile_foundry(
            tok["rows"], {BP_A: {"count": 2}}, tok["event_hi"], revision=tok["revision"]
        )

    # clear() empties the book and moves the epoch
    tok = ledger.foundry_reconcile_token()
    ledger.clear()
    assert ledger.foundry_reconcile_status() is None
    assert ledger._revision() == tok["revision"] + 1
    with pytest.raises(FoundryReconcileConflict):
        ledger.reconcile_foundry(
            tok["rows"], {BP_A: {"count": 2}}, tok["event_hi"], revision=tok["revision"]
        )
    assert ledger._revision() == tok["revision"] + 1


def test_conflict_when_only_completion_or_event_hi_changes(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger)
    tok = ledger.foundry_reconcile_token()
    # completion changed behind our back (direct state write without epoch bump)
    db.execute(
        "UPDATE ledger_state SET qty = 999 WHERE section = 'pending' AND ref = ?", (BP_A,)
    )
    with pytest.raises(FoundryReconcileConflict):
        ledger.reconcile_foundry(
            tok["rows"], {BP_B: {"count": 1}}, tok["event_hi"], revision=tok["revision"]
        )
    assert ledger.foundry_reconcile_status() is None

    db2, ledger2, _clock2 = _make(tmp_path / "second", catalog_path)
    _seed(db2, ledger2)
    tok2 = ledger2.foundry_reconcile_token()
    # wrong event_hi (even if epoch matches)
    with pytest.raises(FoundryReconcileConflict):
        ledger2.reconcile_foundry(
            tok2["rows"], {}, tok2["event_hi"] + 1, revision=tok2["revision"]
        )
    # wrong revision
    with pytest.raises(FoundryReconcileConflict):
        ledger2.reconcile_foundry(
            tok2["rows"], {}, tok2["event_hi"], revision=tok2["revision"] + 5
        )
    assert ledger2.foundry_reconcile_status() is None
    assert ledger2._revision() == tok2["revision"]


# --------------------------------------------------------------------------- rollback
def test_outer_rollback_restores_state_meta_and_epoch(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger)
    tok = ledger.foundry_reconcile_token()
    before_state = _state(db)
    before_meta = db.query("SELECT key, value FROM ledger_meta ORDER BY key")
    with pytest.raises(RuntimeError):
        with db.transaction():
            ledger.reconcile_foundry(
                tok["rows"], {BP_A: {"count": 4, "completion_ms": 555}}, tok["event_hi"],
                revision=tok["revision"],
            )
            raise RuntimeError("outer rollback")
    assert _state(db) == before_state
    assert db.query("SELECT key, value FROM ledger_meta ORDER BY key") == before_meta
    assert ledger._revision() == tok["revision"]
    assert ledger.foundry_reconcile_status() is None


def test_sqlite_failure_on_state_write_rolls_everything_back(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger)
    tok = ledger.foundry_reconcile_token()
    before_state = _state(db)
    before_meta = db.query("SELECT key, value FROM ledger_meta ORDER BY key")
    db.execute(
        "CREATE TRIGGER fail_foundry_state BEFORE INSERT ON ledger_state "
        f"WHEN NEW.section = 'pending' AND NEW.ref = '{BP_B}' "
        "BEGIN SELECT RAISE(ABORT, 'simulated state failure'); END"
    )
    try:
        with pytest.raises(sqlite3.IntegrityError):
            ledger.reconcile_foundry(
                tok["rows"], {BP_A: {"count": 4}, BP_B: {"count": 3}}, tok["event_hi"],
                revision=tok["revision"],
            )
    finally:
        db.execute("DROP TRIGGER IF EXISTS fail_foundry_state")
    assert _state(db) == before_state
    assert db.query("SELECT key, value FROM ledger_meta ORDER BY key") == before_meta
    assert ledger._revision() == tok["revision"]
    assert ledger.foundry_reconcile_status() is None


def test_sqlite_failure_on_meta_write_rolls_state_and_epoch_back(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger)
    tok = ledger.foundry_reconcile_token()
    before_state = _state(db)
    db.execute(
        "CREATE TRIGGER fail_foundry_meta BEFORE INSERT ON ledger_meta "
        "WHEN NEW.key = 'foundry_reconcile_v1' "
        "BEGIN SELECT RAISE(ABORT, 'simulated meta failure'); END"
    )
    try:
        with pytest.raises(sqlite3.IntegrityError):
            ledger.reconcile_foundry(
                tok["rows"], {BP_A: {"count": 4}}, tok["event_hi"], revision=tok["revision"]
            )
    finally:
        db.execute("DROP TRIGGER IF EXISTS fail_foundry_meta")
    assert _state(db) == before_state
    assert ledger._revision() == tok["revision"]
    assert ledger.foundry_reconcile_status() is None


def test_sqlite_failure_on_revision_write_rolls_state_and_meta_back(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger)
    tok = ledger.foundry_reconcile_token()
    before_state = _state(db)
    db.execute(
        "CREATE TRIGGER fail_foundry_revision BEFORE INSERT ON ledger_revision "
        "BEGIN SELECT RAISE(ABORT, 'simulated revision failure'); END"
    )
    try:
        with pytest.raises(sqlite3.IntegrityError):
            ledger.reconcile_foundry(
                tok["rows"], {BP_A: {"count": 4}}, tok["event_hi"], revision=tok["revision"]
            )
    finally:
        db.execute("DROP TRIGGER IF EXISTS fail_foundry_revision")
    assert _state(db) == before_state
    assert ledger._revision() == tok["revision"]
    assert ledger.foundry_reconcile_status() is None


def test_outer_rollback_after_successful_reconcile_call(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger)
    tok = ledger.foundry_reconcile_token()
    before_state = _state(db)
    with pytest.raises(RuntimeError):
        with db.transaction():
            ledger.reconcile_foundry(
                tok["rows"], {BP_A: {"count": 4}}, tok["event_hi"], revision=tok["revision"]
            )
            # the epoch/confirmation inside the outer TX are visible only to it
            raise RuntimeError("rollback after reconcile")
    assert _state(db) == before_state
    assert ledger._revision() == tok["revision"]
    assert ledger.foundry_reconcile_status() is None
    # after the rollback the original token still matches the unchanged book
    res = ledger.reconcile_foundry(
        tok["rows"], {BP_A: {"count": 4}}, tok["event_hi"], revision=tok["revision"]
    )
    assert res["changed_count"] == 1


# --------------------------------------------------------------------------- confirmation strictness
def test_status_strict_scope_and_source(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger)
    _commit(ledger, {})
    assert ledger.foundry_reconcile_status() is not None
    raw = db.query_one(
        "SELECT value FROM ledger_meta WHERE key = ?", (FOUNDRY_RECONCILE_META_KEY,)
    )["value"]
    import json

    rec = json.loads(raw)
    rec["scope"] = "foundry"
    db.execute(
        "UPDATE ledger_meta SET value = ? WHERE key = ?",
        (json.dumps(rec), FOUNDRY_RECONCILE_META_KEY),
    )
    assert ledger.foundry_reconcile_status() is None
    rec["scope"] = FOUNDRY_RECONCILE_SCOPE
    rec["source"] = "manual"
    db.execute(
        "UPDATE ledger_meta SET value = ? WHERE key = ?",
        (json.dumps(rec), FOUNDRY_RECONCILE_META_KEY),
    )
    assert ledger.foundry_reconcile_status() is None
    rec["source"] = FOUNDRY_RECONCILE_SOURCE
    rec["confirmed_at"] = "not-a-date"
    db.execute(
        "UPDATE ledger_meta SET value = ? WHERE key = ?",
        (json.dumps(rec), FOUNDRY_RECONCILE_META_KEY),
    )
    assert ledger.foundry_reconcile_status() is None


def test_ordinary_operations_do_not_write_foundry_confirmation(tmp_path, catalog_path):
    db, ledger, clock = _make(tmp_path, catalog_path)
    _seed(db, ledger)
    assert ledger.foundry_reconcile_status() is None
    ledger.add_event("stack", STACK_REF, 1, "reward", "ee_log")
    assert ledger.foundry_reconcile_status() is None
    ledger.set_qty(STACK_REF, 9, section="stack")
    assert ledger.foundry_reconcile_status() is None
    clock["now"] = 20.0
    ledger.apply_snapshot(_snap(), "snapshot", ts=30.0)
    assert ledger.foundry_reconcile_status() is None
    # stack/upgrade/equip/profile confirmations are separate keys and stay absent
    for key in ("stack_reconcile_v1", "upgrade_reconcile_v1", "equip_reconcile_v1",
                "profile_reconcile_v1"):
        assert db.query_one("SELECT 1 AS x FROM ledger_meta WHERE key = ?", (key,)) is None


def test_other_reconcile_confirmations_are_not_touched(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger)
    st = ledger.stack_reconcile_token()
    ledger.reconcile_stack(st["rows"], {}, st["event_hi"], epoch=st["epoch"])
    et = ledger.equip_reconcile_token()
    ledger.reconcile_equipment(et["rows"], {}, et["event_hi"], revision=et["revision"])
    stack_conf = ledger.stack_reconcile_status()
    equip_conf = ledger.equip_reconcile_status()
    _commit(ledger, {BP_A: {"count": 2}})
    assert ledger.stack_reconcile_status() == stack_conf
    assert ledger.equip_reconcile_status() == equip_conf
    assert ledger.foundry_reconcile_status() is not None


# --------------------------------------------------------------------------- isolation
def test_only_pending_sections_confirmation_and_epoch_change(tmp_path, catalog_path):
    db, ledger, clock = _make(tmp_path, catalog_path)
    _seed(db, ledger)
    db.execute(
        "INSERT INTO ledger_meta (key, value) VALUES ('some_other_setting', '123')"
    )
    db.execute(
        "INSERT INTO ledger_events (ts, section, ref, delta, reason, source, detail, "
        "dedupe, resolved, rank) VALUES (1.0, 'stack', ?, 1, 'reward', 'ee_log', '', NULL, 1, NULL)",
        (STACK_REF,),
    )
    db.execute(
        "INSERT INTO ledger_plat (ts, delta, category, item, qty, unit_price, source, note, dedupe) "
        "VALUES (1.0, 5, 'sale', 'x', 1, 5, 'wfm', '', NULL)"
    )
    db.execute("INSERT INTO ledger_balance (ts, balance, source) VALUES (1.0, 20, 'seed')")
    before = _dump_non_foundry(db)
    _commit(ledger, {BP_A: {"count": 1, "completion_ms": 123456}, BP_B: {"count": 0}})
    assert _dump_non_foundry(db) == before
    assert _event_count(db) == 1
    # wallet / scalars untouched
    assert ledger.to_snapshot().platinum == 20
    assert ledger.to_snapshot().credits == 500


def test_clear_removes_foundry_confirmation_and_state_and_bumps_epoch(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger)
    _commit(ledger, {BP_A: {"count": 3}})
    rev = ledger._revision()
    assert ledger.foundry_reconcile_status() is not None
    ledger.clear()
    assert ledger.foundry_reconcile_status() is None
    assert _pending(db, "pending") == {} and _pending(db, "pending_count") == {}
    assert ledger._revision() == rev + 1
    # a fresh token on the empty book works and restores a confirmation
    res = _commit(ledger, {BP_A: {"count": 1}})
    assert res["changed_count"] == 1
    assert ledger.foundry_reconcile_status() is not None


# --------------------------------------------------------------------------- read model / snapshot / craft inference
def test_available_count_and_in_foundry_see_manual_pending(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path, )
    _seed(db, ledger, pending={}, counts={}, stacks={BP_A: 5, BP_UNKNOWN: 4})
    snap = ledger.to_snapshot()
    assert snap.available_count(BP_A) == 5
    assert "A" not in snap.pending and BP_A not in snap.pending
    items_before = ledger.stats()["items"]
    _commit(
        ledger,
        {
            BP_A: {"count": 2, "completion_ms": 0},
            BP_UNKNOWN: {"count": 1, "completion_ms": 0},
        },
    )
    snap = ledger.to_snapshot()
    assert snap.pending[BP_A] == 0 and snap.pending[BP_UNKNOWN] == 0
    assert snap.pending_counts == {BP_A: 2, BP_UNKNOWN: 1}
    assert snap.available_count(BP_A) == 3
    assert snap.available_count(BP_UNKNOWN) == 3
    assert snap.pending_count(BP_A) == 2
    # pending is NOT counted as items: the stats stay exactly as before
    assert ledger.stats()["items"] == items_before
    assert ledger.stats()["has_state"] is True
    assert ledger.foundry_reconcile_status() is not None


def test_confirmation_is_not_hidden_when_stats_has_state_is_false(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, pending={}, counts={}, stacks={}, equip={}, upgrades={})
    assert ledger.stats()["items"] == 0 and ledger.stats()["has_state"] is False
    _commit(ledger, {BP_A: {"count": 1, "completion_ms": 0}})
    assert ledger.stats()["items"] == 0
    assert ledger.stats()["has_state"] is False
    assert ledger.foundry_reconcile_status() is not None


def test_apply_snapshot_overwrites_manual_pending_but_keeps_history_confirmation(tmp_path, catalog_path):
    db, ledger, clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, pending={}, counts={})
    _commit(ledger, {BP_A: {"count": 3, "completion_ms": 0}})
    conf = ledger.foundry_reconcile_status()
    assert _rows(ledger)[BP_A]["count"] == 3
    clock["now"] = 50.0
    ledger.apply_snapshot(_snap(pending={BP_B: 111}, counts={BP_B: 1}), "snapshot", ts=60.0)
    rows = _rows(ledger)
    assert BP_A not in rows
    assert rows[BP_B] == {"count": 1, "completion_ms": 111}
    assert ledger.foundry_reconcile_status() == conf  # historical, not a guarantee


def test_future_craft_start_inference_side_effect_is_known_and_pinned(tmp_path, catalog_path):
    """A manually added pending ref is the «old» side -> no craft_start inference."""
    db, ledger, clock = _make(tmp_path, catalog_path)
    # craft recipe: blueprint + ingredient -> result (only stack sections here)
    recipe_bp = "/Lotus/Types/Recipes/Weapons/TestGunBlueprint"
    recipe_result = "/Lotus/Types/Recipes/Weapons/TestGunComponent"
    recipe_ing = "/Lotus/Types/Items/MiscItems/TestIngredient"
    recipes = {
        recipe_bp: {
            "result": recipe_result,
            "ingredients": [recipe_ing, recipe_ing],
            "num": 1,
        }
    }
    snap = InventorySnapshot()
    snap.stacks = {recipe_bp: 1, recipe_ing: 4}
    snap.pending = {}
    snap.pending_counts = {}
    ledger.apply_snapshot(snap, "seed", ts=10.0)
    # manual baseline marks the blueprint as busy in the foundry
    _commit(ledger, {recipe_bp: {"count": 1, "completion_ms": 0}})
    assert recipe_bp in ledger.to_snapshot().pending
    # next snapshot still has the same recipe pending, blueprint+ingredients consumed
    snap2 = InventorySnapshot()
    snap2.stacks = {recipe_bp: 0, recipe_ing: 2}
    snap2.pending = {recipe_bp: 9999}
    snap2.pending_counts = {recipe_bp: 1}
    clock["now"] = 100.0
    ledger.apply_snapshot(snap2, "snapshot", ts=110.0, recipes=recipes)
    events = db.query(
        "SELECT section, ref, delta, reason FROM ledger_events ORDER BY id"
    )
    # blueprint is NOT in `started` (it was already pending on the old side):
    # no craft_start event; the negative stack diff is a generic unresolved snapshot deficit
    assert all(e["reason"] != "craft_start" for e in events)
    bp_events = [e for e in events if e["ref"] == recipe_bp]
    assert bp_events and bp_events[0]["reason"] == "snapshot"
    assert bp_events[0]["delta"] == -1
    ing_events = [e for e in events if e["ref"] == recipe_ing]
    assert ing_events and ing_events[0]["reason"] == "snapshot"
    assert ing_events[0]["delta"] == -2


def test_future_snapshot_without_manual_pending_may_classify_craft_claim(tmp_path, catalog_path):
    db, ledger, clock = _make(tmp_path, catalog_path)
    recipe_bp = "/Lotus/Types/Recipes/Weapons/TestGunBlueprint"
    recipe_result = "/Lotus/Types/Recipes/Weapons/TestGunComponent"
    recipes = {recipe_bp: {"result": recipe_result, "ingredients": [], "num": 1}}
    snap = InventorySnapshot()
    snap.stacks = {recipe_bp: 1}
    snap.pending = {}
    snap.pending_counts = {}
    ledger.apply_snapshot(snap, "seed", ts=10.0)
    _commit(ledger, {recipe_bp: {"count": 1, "completion_ms": 0}})
    snap2 = InventorySnapshot()
    snap2.stacks = {recipe_bp: 0, recipe_result: 1}
    snap2.pending = {}
    snap2.pending_counts = {}
    clock["now"] = 100.0
    ledger.apply_snapshot(snap2, "snapshot", ts=110.0, recipes=recipes)
    events = db.query("SELECT ref, delta, reason FROM ledger_events ORDER BY id")
    claims = [e for e in events if e["reason"] == "craft_claim"]
    assert claims and claims[0]["ref"] == recipe_result
    starts = [e for e in events if e["reason"] == "craft_start"]
    assert starts == []  # manual pending was on the old side, so it is not «started»


# ----------------------------------------------------- zero-count pair / non-finite regressions
def test_zero_count_pair_with_stored_completion_is_kept_visible_and_not_deleted_by_noop(
    tmp_path, catalog_path
):
    """Regression: count=0 + completion_ms=1000 must not be hidden or silently deleted."""
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger)
    ref = "/Lotus/Recipe/ZeroPair"
    db.execute(
        "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
        "VALUES ('pending', ?, 1000, 1.0)",
        (ref,),
    )
    db.execute(
        "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
        "VALUES ('pending_count', ?, 0, 1.0)",
        (ref,),
    )
    tok = ledger.foundry_reconcile_token()
    assert tok["rows"][ref] == {"count": 0, "completion_ms": 1000}
    assert ref not in tok["broken"]
    before = _state(db)
    # An untouched/partial commit (empty targets) must not delete the broken pair.
    res = ledger.reconcile_foundry(tok["rows"], {}, tok["event_hi"], revision=tok["revision"])
    assert res["changed_count"] == 0
    assert _state(db) == before
    assert _pending(db, "pending")[ref] == 1000
    assert _pending(db, "pending_count")[ref] == 0
    # An explicit target with count=0 is the delete intent: it removes both rows.
    tok = ledger.foundry_reconcile_token()
    res = ledger.reconcile_foundry(
        tok["rows"], {ref: {"count": 0}}, tok["event_hi"], revision=tok["revision"]
    )
    assert res["changed_count"] == 1  # explicit target count=0 deletes both rows
    assert ref not in _pending(db, "pending")
    assert ref not in _pending(db, "pending_count")


def test_broken_non_numeric_legacy_value_is_visible_broken_and_repairable(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, pending={}, counts={})
    ref = "/Lotus/Recipe/Junk"
    db.execute(
        "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
        "VALUES ('pending', ?, 'not-a-number', 1.0)",
        (ref,),
    )
    db.execute(
        "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
        "VALUES ('pending_count', ?, 1, 1.0)",
        (ref,),
    )
    assert ledger.state()["pending"][ref] == 0  # state() must not raise
    tok = ledger.foundry_reconcile_token()
    assert tok["rows"][ref] == {"count": 1, "completion_ms": 0}
    assert ref in tok["broken"]
    res = ledger.reconcile_foundry(
        tok["rows"], {ref: {"count": 1, "completion_ms": 500}}, tok["event_hi"],
        revision=tok["revision"],
    )
    assert res["changed_count"] == 1
    assert _pending(db, "pending")[ref] == 500
    assert ref not in ledger.foundry_reconcile_token()["broken"]


@pytest.mark.parametrize("section", ["pending", "pending_count"])
@pytest.mark.parametrize("bad", [float("inf"), float("-inf")])
def test_non_finite_stored_real_does_not_break_state_token_or_reconcile(
    tmp_path, catalog_path, section, bad
):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, pending={}, counts={})
    ref = "/Lotus/Recipe/Inf"
    db.execute(
        "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
        "VALUES ('pending_count', ?, 1, 1.0)",
        (ref,),
    )
    db.execute(
        "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
        "VALUES ('pending', ?, 2000, 1.0)",
        (ref,),
    )
    db.execute(
        "UPDATE ledger_state SET qty = ? WHERE section = ? AND ref = ?",
        (bad, section, ref),
    )
    # the whole state() must remain readable; the damaged value is read as 0
    st = ledger.state()
    assert st[section][ref] == 0
    tok = ledger.foundry_reconcile_token()
    assert ref in tok["rows"]
    assert ref in tok["broken"]
    expected = {ref: {"count": 1 if section == "pending" else 0,
                      "completion_ms": 0 if section == "pending" else 2000}}
    assert tok["rows"][ref] == expected[ref]
    # the broken row can be repaired by an explicit target (positive count resets completion
    # by the normal rules when the multiplicity changed; an explicit time fixes the rest)
    res = ledger.reconcile_foundry(
        tok["rows"], {ref: {"count": 1, "completion_ms": 3000}},
        tok["event_hi"], revision=tok["revision"],
    )
    assert res["changed_count"] == 1
    assert _pending(db, "pending")[ref] == 3000
    assert _pending(db, "pending_count")[ref] == 1
    assert ref not in ledger.foundry_reconcile_token()["broken"]


@pytest.mark.parametrize("section", ["pending", "pending_count"])
def test_non_finite_stored_real_row_can_be_explicitly_deleted(tmp_path, catalog_path, section):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, pending={}, counts={})
    ref = "/Lotus/Recipe/InfDelete"
    db.execute(
        "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
        "VALUES ('pending_count', ?, 1, 1.0)",
        (ref,),
    )
    db.execute(
        "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
        "VALUES ('pending', ?, 2000, 1.0)",
        (ref,),
    )
    db.execute(
        "UPDATE ledger_state SET qty = 9e999 WHERE section = ? AND ref = ?",
        (section, ref),
    )
    tok = ledger.foundry_reconcile_token()
    assert ref in tok["broken"]
    res = ledger.reconcile_foundry(
        tok["rows"], {ref: {"count": 0}}, tok["event_hi"], revision=tok["revision"]
    )
    assert res["changed_count"] == 1
    assert ref not in _pending(db, "pending")
    assert ref not in _pending(db, "pending_count")


def test_ledger_stored_int_handles_nan_and_non_finite_without_raising():
    from havvframe.inventory.ledger import _ledger_stored_int

    assert _ledger_stored_int(float("nan")) == (0, True)
    assert _ledger_stored_int(float("inf")) == (0, True)
    assert _ledger_stored_int(float("-inf")) == (0, True)
    assert _ledger_stored_int(None) == (0, False)
    assert _ledger_stored_int("junk") == (0, True)
    assert _ledger_stored_int(7) == (7, False)
    # SQLite turns a bound NaN into NULL: the row stays visible as 0 (not broken).
    # The same damaged qty must not break state()/token()/reconcile().


def test_bound_nan_legacy_value_does_not_break_state_or_token(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, pending={}, counts={})
    ref = "/Lotus/Recipe/NanNull"
    db.execute(
        "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
        "VALUES ('pending', ?, ?, 1.0)",
        (ref, float("nan")),
    )
    db.execute(
        "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
        "VALUES ('pending_count', ?, 1, 1.0)",
        (ref,),
    )
    st = ledger.state()
    assert st["pending"][ref] == 0
    tok = ledger.foundry_reconcile_token()
    assert tok["rows"][ref] == {"count": 1, "completion_ms": 0}
    res = ledger.reconcile_foundry(
        tok["rows"], {ref: {"count": 1, "completion_ms": 999}}, tok["event_hi"],
        revision=tok["revision"],
    )
    assert res["changed_count"] == 1
    assert _pending(db, "pending")[ref] == 999
