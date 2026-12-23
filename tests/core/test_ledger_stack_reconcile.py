"""Stage 8: manual stack reconciliation (LedgerX) — core guarantees.

Covers the optimistic-concurrency token, the atomic diff-only write, confirmation
metadata/coverage, rollback on refusal/DB error, validation and the isolation of
everything outside the ``stack`` section.
"""
from __future__ import annotations

import sqlite3

import pytest

from havvframe.core.db import Database
from havvframe.core.models import InventorySnapshot
from havvframe.inventory.ledger import (
    LedgerError,
    InventoryLedger,
    STACK_RECONCILE_MAX_QTY,
    StackReconcileConflict,
    StackReconcileError,
    StackReconcileValidationError,
)

KUVA = "/Lotus/Types/Items/MiscItems/Kuva"
RELIC = "/Lotus/Types/Game/Projections/T2VoidProjectionStyanaxPrimeBBronze"
OTHER = "/Lotus/Types/Items/MiscItems/Neurodes"
NEW_REF = "/Lotus/Types/Items/MiscItems/Ayatans"
EQUIP = "/Lotus/Types/Items/Suits/Excalibur"
UPGRADE = "/Lotus/Types/Upgrades/Serration"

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
    db = Database(tmp_path / "ledger-stack-reconcile.sqlite", catalog_path=catalog_path)
    clock = {"now": 1000.0}
    ledger = InventoryLedger(db, clock=lambda: clock["now"])
    return db, ledger, clock


def _snap(kuva=5, relic=3, other=2, equip=1, up=2, platinum=20):
    snap = InventorySnapshot()
    snap.stacks = {KUVA: kuva, RELIC: relic, OTHER: other}
    snap.equipment = {EQUIP: equip}
    snap.upgrades = {UPGRADE: up}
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
        "inventory": {t: db.query(f"SELECT * FROM {t}") for t in INVENTORY_TABLES},
        "wf_tables": [
            str(r["name"])
            for r in db.query(
                "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'wf_%' ORDER BY name"
            )
        ],
        "user_version": db.query("PRAGMA user_version")[0]["user_version"],
    }


def _meta_without_confirmation(db):
    return db.query(
        "SELECT key, value FROM ledger_meta WHERE key != 'stack_reconcile_v1' ORDER BY key"
    )


def _seed(tmp_path, catalog_path, *, clock_value=None):
    db, ledger, clock = _make(tmp_path, catalog_path)
    if clock_value is not None:
        clock["now"] = float(clock_value)
    db.execute(
        "INSERT OR REPLACE INTO inventory_stacks (game_ref, item_count, sections, updated_at) "
        "VALUES ('/inv/keep', 9, 'stack', 1)"
    )
    db.execute(
        "INSERT OR REPLACE INTO inventory_meta (key, value) VALUES ('probe', 'archive')"
    )
    ledger.apply_snapshot(_snap(), "seed", ts=10.0)
    ledger.add_plat(15, category="trade", item="Kuva", ts=11.0)
    return db, ledger, clock


# --------------------------------------------------------------------------- happy path
def test_reconcile_changes_only_targeted_stack_refs_and_records_confirmation(
    tmp_path, catalog_path
):
    db, ledger, clock = _seed(tmp_path, catalog_path)
    before = _dump(db)
    token = ledger.stack_reconcile_token()
    assert token["rows"] == {KUVA: 5, RELIC: 3, OTHER: 2}
    assert token["event_hi"] == 0
    assert token["revision"] == 0
    assert isinstance(token["session_id"], str) and token["session_id"]

    clock["now"] = 1234.5
    result = ledger.reconcile_stack(
        token["rows"],
        {KUVA: 7, RELIC: 0, NEW_REF: 4},
        token["event_hi"],
        detail="сверка вручную",
        session_id=token["session_id"],
        revision=token["revision"],
    )

    assert result == {
        "confirmed_at": 1234.5,
        "scope": "stack",
        "source": "manual_reconcile",
        "checked_count": 3,
        "changed_count": 3,
        "revision": 1,
        "session_id": token["session_id"],
    }
    stack = ledger.state()["stack"]
    assert stack == {KUVA: 7, OTHER: 2, NEW_REF: 4}  # RELIC deleted; OTHER untouched
    events = db.query(
        "SELECT section, ref, delta, reason, source, detail, dedupe, resolved, rank, ts "
        "FROM ledger_events WHERE source = 'manual_reconcile' ORDER BY id"
    )
    assert [(e["ref"], e["delta"]) for e in events] == [
        (KUVA, 2),
        (RELIC, -3),
        (NEW_REF, 4),
    ]
    for e in events:
        assert e["section"] == "stack"
        assert e["reason"] == "manual"
        assert e["resolved"] == 1
        assert e["dedupe"] is None
        assert e["rank"] is None
        assert e["detail"] == "сверка вручную"
        assert e["ts"] == 1234.5
    # target=0 on an already absent ref and unchanged refs never create events
    assert len(events) == 3

    # only the stack section changed
    after = _dump(db)
    after_state = [r for r in after["state"] if r["section"] != "stack"]
    before_state = [r for r in before["state"] if r["section"] != "stack"]
    assert after_state == before_state
    assert after["plat"] == before["plat"]
    assert after["balance"] == before["balance"]
    assert after["ranks"] == before["ranks"]
    assert after["inventory"] == before["inventory"]
    assert after["inventory"]["inventory_stacks"][0]["item_count"] == 9
    assert after["wf_tables"] == before["wf_tables"]
    assert after["user_version"] == before["user_version"]
    # meta: only the confirmation key was added
    assert _meta_without_confirmation(db) == before["meta"]
    # new events are stack-only manual_reconcile rows
    old_ids = {r["id"] for r in before["events"]}
    new_events = [r for r in after["events"] if r["id"] not in old_ids]
    assert len(new_events) == 3
    assert all(e["section"] == "stack" and e["source"] == "manual_reconcile" for e in new_events)

    status = ledger.stack_reconcile_status()
    assert status == result
    assert status["scope"] == "stack" and status["source"] == "manual_reconcile"


def test_noop_reconcile_writes_confirmation_without_events(tmp_path, catalog_path):
    db, ledger, clock = _seed(tmp_path, catalog_path)
    before = _dump(db)
    token = ledger.stack_reconcile_token()
    clock["now"] = 2000.0
    result = ledger.reconcile_stack(
        token["rows"],
        dict(token["rows"]),
        token["event_hi"],
        session_id=token["session_id"],
        revision=token["revision"],
    )
    assert result["changed_count"] == 0
    assert result["checked_count"] == 3
    assert result["confirmed_at"] == 2000.0
    assert result["revision"] == 1
    after = _dump(db)
    assert after["state"] == before["state"]
    assert after["events"] == before["events"]
    assert after["plat"] == before["plat"]
    assert after["balance"] == before["balance"]
    assert _meta_without_confirmation(db) == before["meta"]
    assert ledger.stack_reconcile_status()["changed_count"] == 0

    # a confirmation bumps the local revision: the old token is now stale even for a no-op
    stale_before = _dump(db)
    with pytest.raises(StackReconcileConflict):
        ledger.reconcile_stack(
            token["rows"],
            dict(token["rows"]),
            token["event_hi"],
            revision=token["revision"],
        )
    assert _dump(db) == stale_before


def test_confirmation_only_for_stack_and_counts_checked_rows(tmp_path, catalog_path):
    db, ledger, clock = _seed(tmp_path, catalog_path)
    token = ledger.stack_reconcile_token()
    # checking many unchanged rows still counts all positive stack rows
    result = ledger.reconcile_stack(
        token["rows"], {KUVA: 5}, token["event_hi"], revision=token["revision"]
    )
    assert result["checked_count"] == 3 and result["changed_count"] == 0
    meta = ledger.meta_get("stack_reconcile_v1")
    assert meta["scope"] == "stack"
    assert meta["source"] == "manual_reconcile"
    assert meta["checked_count"] == 3 and meta["changed_count"] == 0
    assert "session_id" not in meta  # optional and absent when not supplied
    # confirmation is not a full inventory check: no extra flags/keys are invented
    assert "equipment" not in meta and "complete" not in meta


# --------------------------------------------------------------------------- conflicts
@pytest.mark.parametrize(
    "change",
    [
        "reward",
        "sale",
        "set_qty",
        "other_ref",
        "delete_row",
        "snapshot_one_row",
        "add_event_zero_diff_snapshot_rewrite",
    ],
)
def test_conflict_after_external_stack_change_leaves_book_untouched(
    tmp_path, catalog_path, change
):
    db, ledger, _clock = _seed(tmp_path, catalog_path)
    token = ledger.stack_reconcile_token()
    if change == "reward":
        assert ledger.add_event("stack", KUVA, 1, "reward", "ee_log") is True
    elif change == "sale":
        assert ledger.add_event("stack", KUVA, -1, "sale", "wf_sale") is True
    elif change == "set_qty":
        assert ledger.set_qty(KUVA, 4) is True
    elif change == "other_ref":
        assert ledger.add_event("stack", NEW_REF, 1, "reward", "ee_log") is True
    elif change == "delete_row":
        assert ledger.add_event("stack", OTHER, -2, "sale", "wf_sale") is True
    elif change == "snapshot_one_row":
        ledger.apply_snapshot(_snap(kuva=6), "seed", ts=20.0)
    else:
        # a later snapshot rewrites one row (net zero event delta for the deleted row)
        ledger.apply_snapshot(_snap(kuva=6, other=0), "seed", ts=20.0)

    before = _dump(db)
    with pytest.raises(StackReconcileConflict) as excinfo:
        ledger.reconcile_stack(
            token["rows"],
            {KUVA: 0, RELIC: 0, OTHER: 0},
            token["event_hi"],
            session_id=token["session_id"],
            revision=token["revision"],
        )
    assert isinstance(excinfo.value, StackReconcileError)
    assert not isinstance(excinfo.value, sqlite3.Error)
    assert _dump(db) == before
    assert ledger.stack_reconcile_status() is None
    assert db.query_one(
        "SELECT value FROM ledger_meta WHERE key = 'stack_reconcile_v1'"
    ) is None


def test_high_water_mismatch_alone_is_a_conflict(tmp_path, catalog_path):
    db, ledger, _clock = _seed(tmp_path, catalog_path)
    token = ledger.stack_reconcile_token()
    # +1 then -1: rows are back to the same map, but the stack high-water changed
    assert ledger.add_event("stack", KUVA, 1, "reward", "ee_log") is True
    assert ledger.add_event("stack", KUVA, -1, "sale", "wf_sale") is True
    assert ledger.state()["stack"] == token["rows"]
    before = _dump(db)
    with pytest.raises(StackReconcileConflict):
        ledger.reconcile_stack(
            token["rows"], {KUVA: 9}, token["event_hi"], revision=token["revision"]
        )
    assert _dump(db) == before


@pytest.mark.parametrize(
    "change",
    ["reward", "sale", "set_qty", "add_event", "apply_snapshot"],
)
def test_stale_token_after_any_stack_change_is_rejected(tmp_path, catalog_path, change):
    """Deterministic named matrix for the five required external writers."""
    db, ledger, _clock = _seed(tmp_path, catalog_path)
    token = ledger.stack_reconcile_token()
    if change == "reward":
        ledger.add_event("stack", KUVA, 2, "reward", "ee_log")
    elif change == "sale":
        ledger.add_event("stack", KUVA, -2, "sale", "wf_sale")
    elif change == "set_qty":
        ledger.set_qty(KUVA, 6)
    elif change == "add_event":
        ledger.add_event("stack", RELIC, 1, "trade", "trade")
    else:
        ledger.apply_snapshot(_snap(kuva=6), "seed", ts=20.0)
    before = _dump(db)
    with pytest.raises(StackReconcileConflict):
        ledger.reconcile_stack(
            token["rows"], {KUVA: 1}, token["event_hi"], revision=token["revision"]
        )
    assert _dump(db) == before


def test_non_stack_snapshot_change_does_not_invalidate_stack_token(tmp_path, catalog_path):
    db, ledger, _clock = _seed(tmp_path, catalog_path)
    token = ledger.stack_reconcile_token()
    snap = _snap(equip=2)
    ledger.apply_snapshot(snap, "seed", ts=20.0)
    assert ledger.state()["stack"] == token["rows"]
    assert ledger.add_event("upgrade", "/x/up", 1, "reward") is True
    result = ledger.reconcile_stack(
        token["rows"], {KUVA: 4}, token["event_hi"], revision=token["revision"]
    )
    assert result["changed_count"] == 1
    assert ledger.state()["stack"][KUVA] == 4
    assert ledger.state()["equip"][EQUIP] == 2


def test_fresh_token_after_conflict_succeeds_and_reuses_no_stale_token(
    tmp_path, catalog_path
):
    db, ledger, clock = _seed(tmp_path, catalog_path)
    token = ledger.stack_reconcile_token()
    assert ledger.add_event("stack", KUVA, 1, "reward", "ee_log") is True
    with pytest.raises(StackReconcileConflict):
        ledger.reconcile_stack(
            token["rows"], {KUVA: 3}, token["event_hi"], revision=token["revision"]
        )
    # a full new read gets the updated rows and a higher high-water mark
    token2 = ledger.stack_reconcile_token()
    assert token2["rows"][KUVA] == 6
    assert token2["event_hi"] > token["event_hi"]
    assert token2["session_id"] != token["session_id"]
    clock["now"] = 3000.0
    result = ledger.reconcile_stack(
        token2["rows"],
        {KUVA: 6},
        token2["event_hi"],
        session_id=token2["session_id"],
        revision=token2["revision"],
    )
    assert result["changed_count"] == 0
    assert result["revision"] == 1
    assert ledger.stack_reconcile_status()["session_id"] == token2["session_id"]
    after = _dump(db)
    # both old tokens are rejected even for a no-op; nothing changes
    for stale_token in (token, token2):
        with pytest.raises(StackReconcileConflict):
            ledger.reconcile_stack(
                stale_token["rows"],
                dict(stale_token["rows"]),
                stale_token["event_hi"],
                revision=stale_token["revision"],
            )
        assert _dump(db) == after


# --------------------------------------------------------------------------- atomicity
def test_add_event_refusal_midway_rolls_back_whole_reconcile(
    tmp_path, catalog_path, monkeypatch
):
    db, ledger, _clock = _seed(tmp_path, catalog_path)
    token = ledger.stack_reconcile_token()
    before = _dump(db)
    real = ledger.add_event
    calls: list[str] = []

    def fake(section, ref, delta, reason, source="ee_log", detail="", dedupe=None, ts=None,
             resolved=1, rank=None):
        calls.append(ref)
        if ref == RELIC:
            return False
        return real(section, ref, delta, reason, source, detail, dedupe, ts, resolved, rank)

    monkeypatch.setattr(ledger, "add_event", fake)
    with pytest.raises(StackReconcileError) as excinfo:
        ledger.reconcile_stack(
            token["rows"],
            {KUVA: 7, RELIC: 1, OTHER: 0},
            token["event_hi"],
            session_id=token["session_id"],
            revision=token["revision"],
        )
    assert not isinstance(excinfo.value, StackReconcileConflict)
    assert calls == [KUVA, RELIC]
    assert _dump(db) == before
    assert ledger.stack_reconcile_status() is None


def test_database_error_midway_rolls_back_everything(tmp_path, catalog_path, monkeypatch):
    db, ledger, _clock = _seed(tmp_path, catalog_path)
    token = ledger.stack_reconcile_token()
    before = _dump(db)
    real = ledger.add_event

    def fake(section, ref, delta, reason, source="ee_log", detail="", dedupe=None, ts=None,
             resolved=1, rank=None):
        if ref == RELIC:
            raise sqlite3.OperationalError("simulated I/O error")
        return real(section, ref, delta, reason, source, detail, dedupe, ts, resolved, rank)

    monkeypatch.setattr(ledger, "add_event", fake)
    with pytest.raises(sqlite3.OperationalError):
        ledger.reconcile_stack(
            token["rows"], {KUVA: 7, RELIC: 1}, token["event_hi"], revision=token["revision"]
        )
    assert _dump(db) == before


def test_meta_write_error_rolls_back_state_and_events(tmp_path, catalog_path, monkeypatch):
    db, ledger, _clock = _seed(tmp_path, catalog_path)
    token = ledger.stack_reconcile_token()
    before = _dump(db)
    real_execute = db.execute

    def broken(sql, params=()):
        if "INSERT OR REPLACE INTO ledger_meta" in sql and "stack_reconcile_v1" in tuple(params):
            raise sqlite3.OperationalError("meta write failed")
        return real_execute(sql, params)

    monkeypatch.setattr(db, "execute", broken)
    with pytest.raises(sqlite3.OperationalError):
        ledger.reconcile_stack(
            token["rows"], {KUVA: 7, NEW_REF: 1}, token["event_hi"], revision=token["revision"]
        )
    assert _dump(db) == before


def test_reconcile_participates_in_outer_transaction(tmp_path, catalog_path):
    db, ledger, _clock = _seed(tmp_path, catalog_path)
    token = ledger.stack_reconcile_token()
    before = _dump(db)
    with pytest.raises(RuntimeError):
        with db.transaction():
            ledger.reconcile_stack(
                token["rows"], {KUVA: 7, NEW_REF: 2}, token["event_hi"],
                revision=token["revision"],
            )
            raise RuntimeError("outer rollback")
    assert _dump(db) == before
    # the rolled-back attempt did not bump the revision: the same token is still valid
    result = ledger.reconcile_stack(
        token["rows"], {KUVA: 7, NEW_REF: 2}, token["event_hi"], revision=token["revision"]
    )
    assert result["changed_count"] == 2
    assert ledger.state()["stack"][KUVA] == 7
    assert ledger.state()["stack"][NEW_REF] == 2


# --------------------------------------------------------------------------- validation
@pytest.mark.parametrize(
    "targets",
    [
        {"a": True},
        {"a": False},
        {"a": "3"},
        {"a": 3.0},
        {"a": 3.5},
        {"a": -1},
        {"a": STACK_RECONCILE_MAX_QTY + 1},
        {"a": None},
        {"": 1},
        {5: 1},
        [("a", 1)],
        None,
        "nope",
    ],
)
def test_invalid_targets_are_rejected_without_any_change(tmp_path, catalog_path, targets):
    db, ledger, _clock = _seed(tmp_path, catalog_path)
    token = ledger.stack_reconcile_token()
    before = _dump(db)
    with pytest.raises(StackReconcileValidationError):
        ledger.reconcile_stack(
            token["rows"], targets, token["event_hi"], revision=token["revision"]
        )
    assert _dump(db) == before


@pytest.mark.parametrize(
    "expected_rows",
    [
        {KUVA: True},
        {KUVA: "5"},
        {KUVA: 5.0},
        {KUVA: -1},
        {"": 1},
        {5: 1},
        [],
        None,
        "nope",
    ],
)
def test_invalid_expected_rows_are_rejected_without_any_change(
    tmp_path, catalog_path, expected_rows
):
    db, ledger, _clock = _seed(tmp_path, catalog_path)
    token = ledger.stack_reconcile_token()
    before = _dump(db)
    with pytest.raises(StackReconcileValidationError):
        ledger.reconcile_stack(expected_rows, {}, token["event_hi"], revision=0)
    assert _dump(db) == before


@pytest.mark.parametrize("bad_hi", [True, "1", 1.5, -1, None])
def test_invalid_event_hi_is_rejected(tmp_path, catalog_path, bad_hi):
    db, ledger, _clock = _seed(tmp_path, catalog_path)
    token = ledger.stack_reconcile_token()
    before = _dump(db)
    with pytest.raises(StackReconcileValidationError):
        ledger.reconcile_stack(token["rows"], {}, bad_hi, revision=0)
    assert _dump(db) == before


def test_boundary_quantities_are_accepted(tmp_path, catalog_path):
    db, ledger, _clock = _seed(tmp_path, catalog_path)
    token = ledger.stack_reconcile_token()
    result = ledger.reconcile_stack(
        token["rows"],
        {KUVA: 0, OTHER: STACK_RECONCILE_MAX_QTY, NEW_REF: STACK_RECONCILE_MAX_QTY},
        token["event_hi"],
        revision=token["revision"],
    )
    assert result["changed_count"] == 3
    stack = ledger.state()["stack"]
    assert stack == {OTHER: STACK_RECONCILE_MAX_QTY, NEW_REF: STACK_RECONCILE_MAX_QTY, RELIC: 3}
    assert KUVA not in stack  # target 0 deletes the row
    assert RELIC in stack and stack[RELIC] == 3  # missing from targets → unchanged


# --------------------------------------------------------------------------- coverage
def test_regular_operations_never_set_the_stack_confirmation(tmp_path, catalog_path):
    db, ledger, _clock = _seed(tmp_path, catalog_path)
    assert ledger.add_event("stack", KUVA, 1, "reward", "ee_log") is True
    assert ledger.set_qty(KUVA, 8) is True
    ledger.apply_snapshot(_snap(kuva=9), "seed", ts=20.0)
    ledger.add_plat(10, category="trade", ts=21.0)
    ledger.set_qty(UPGRADE, 3, section="upgrade")
    assert ledger.stack_reconcile_status() is None
    assert db.query_one(
        "SELECT value FROM ledger_meta WHERE key = 'stack_reconcile_v1'"
    ) is None
    assert "stack_reconcile_v1" not in ledger._meta()


def test_reconcile_does_not_touch_pending_wallet_or_aleca_archive(tmp_path, catalog_path):
    db, ledger, clock = _seed(tmp_path, catalog_path)
    clock["now"] = 1_700_000_000.0  # realistic clock for the platinum report periods
    token = ledger.stack_reconcile_token()
    wallet_before = ledger.wallet_state()
    report_before = ledger.platinum_report()
    before = _dump(db)
    ledger.reconcile_stack(
        token["rows"],
        {KUVA: 0, RELIC: 1, NEW_REF: 5},
        token["event_hi"],
        revision=token["revision"],
    )
    assert ledger.wallet_state() == wallet_before
    after = _dump(db)
    assert after["plat"] == before["plat"]
    assert after["balance"] == before["balance"]
    assert after["ranks"] == before["ranks"]
    assert after["inventory"] == before["inventory"]
    # pending/pending_counts/equip/upgrade/mastery/scalars stay identical
    st = ledger.state()
    assert st["pending"] == {"/Lotus/Recipe/Gun": 111}
    assert st["pending_count"] == {"/Lotus/Recipe/Gun": 2}
    assert st["equip"] == {EQUIP: 1}
    assert st["upgrade"] == {UPGRADE: 2}
    assert st["mastery"] == {"/Lotus/Mastery/Excalibur": 100}
    report_after = ledger.platinum_report()
    assert report_after["balance_now"] == report_before["balance_now"]
    snap = ledger.to_snapshot()
    assert snap.credits == 500 and snap.platinum == report_before["balance_now"] == 35
    assert snap.equipment == {EQUIP: 1} and snap.upgrades == {UPGRADE: 2}
    assert ledger.stats()["unresolved"] == 0


def test_status_is_none_for_foreign_or_broken_confirmation(tmp_path, catalog_path):
    db, ledger, _clock = _seed(tmp_path, catalog_path)
    ledger.meta_set("stack_reconcile_v1", {"scope": "everything"})
    assert ledger.stack_reconcile_status() is None
    ledger.meta_set("stack_reconcile_v1", "{broken")
    assert ledger.stack_reconcile_status() is None
    ledger.meta_set(
        "stack_reconcile_v1",
        {"confirmed_at": "x", "scope": "stack", "source": "manual_reconcile"},
    )
    assert ledger.stack_reconcile_status() is None
    # a reconciliation still works afterwards (a broken confirmation is not a lock)
    token = ledger.stack_reconcile_token()
    result = ledger.reconcile_stack(
        token["rows"], {KUVA: 6}, token["event_hi"], revision=token["revision"]
    )
    assert result["changed_count"] == 1
    assert ledger.stack_reconcile_status()["checked_count"] == 3


def test_conflict_is_a_domain_ledger_error_not_database_error(tmp_path, catalog_path):
    db, ledger, _clock = _seed(tmp_path, catalog_path)
    token = ledger.stack_reconcile_token()
    ledger.add_event("stack", KUVA, 1, "reward", "ee_log")
    with pytest.raises(LedgerError) as excinfo:
        ledger.reconcile_stack(
            token["rows"], {KUVA: 1}, token["event_hi"], revision=token["revision"]
        )
    assert type(excinfo.value).__name__ == "StackReconcileConflict"
    assert isinstance(excinfo.value, StackReconcileError)


# --------------------------------------------------------------------------- large quantities
def test_existing_stack_above_old_limit_is_preserved_not_clamped(tmp_path, catalog_path):
    """Regression: a real 2_500_000 stack must survive a no-op reconcile untouched."""
    db, ledger, _clock = _seed(tmp_path, catalog_path)
    ledger.clear()
    big = 2_500_000
    snap = InventorySnapshot()
    snap.stacks = {KUVA: big}
    ledger.apply_snapshot(snap, "seed", ts=10.0)
    token = ledger.stack_reconcile_token()
    assert token["rows"] == {KUVA: big}
    events_before = _dump(db)["events"]
    result = ledger.reconcile_stack(
        token["rows"],
        {KUVA: big},
        token["event_hi"],
        session_id=token["session_id"],
        revision=token["revision"],
    )
    assert result["checked_count"] == 1 and result["changed_count"] == 0
    assert ledger.state()["stack"] == {KUVA: big}
    assert _dump(db)["events"] == events_before
    assert ledger.stack_reconcile_status()["checked_count"] == 1

    # the shared limit was raised consistently: normal edits above the old 999_999
    # UI limit work and record the real diff event
    token2 = ledger.stack_reconcile_token()
    res2 = ledger.reconcile_stack(
        token2["rows"], {KUVA: big + 500_000}, token2["event_hi"],
        revision=token2["revision"],
    )
    assert res2["changed_count"] == 1
    assert ledger.state()["stack"][KUVA] == 3_000_000
    deltas = db.query(
        "SELECT delta FROM ledger_events WHERE source = 'manual_reconcile' ORDER BY id"
    )
    assert [int(r["delta"]) for r in deltas] == [500_000]
    # reducing a large stack is an ordinary diff as well
    token3 = ledger.stack_reconcile_token()
    res3 = ledger.reconcile_stack(
        token3["rows"], {KUVA: 2_400_000}, token3["event_hi"], revision=token3["revision"]
    )
    assert res3["changed_count"] == 1
    assert ledger.state()["stack"][KUVA] == 2_400_000
    assert [int(r["delta"]) for r in db.query(
        "SELECT delta FROM ledger_events WHERE source = 'manual_reconcile' ORDER BY id"
    )] == [500_000, -600_000]


def test_existing_stack_above_max_can_be_kept_or_reduced_but_not_increased(
    tmp_path, catalog_path
):
    db, ledger, _clock = _seed(tmp_path, catalog_path)
    ledger.clear()
    huge = STACK_RECONCILE_MAX_QTY + 1_000_000
    snap = InventorySnapshot()
    snap.stacks = {KUVA: huge}
    ledger.apply_snapshot(snap, "seed", ts=10.0)
    token = ledger.stack_reconcile_token()
    assert token["rows"] == {KUVA: huge}
    events_before = _dump(db)["events"]
    # keeping the existing value above the shared limit is valid (no silent clamp)
    result = ledger.reconcile_stack(
        token["rows"], {KUVA: huge}, token["event_hi"], revision=token["revision"]
    )
    assert result["changed_count"] == 0
    assert ledger.state()["stack"] == {KUVA: huge}
    assert _dump(db)["events"] == events_before

    token2 = ledger.stack_reconcile_token()
    before = _dump(db)
    # never silently lose the value: increasing beyond the per-ref ceiling is refused
    with pytest.raises(StackReconcileValidationError):
        ledger.reconcile_stack(
            token2["rows"], {KUVA: huge + 1}, token2["event_hi"],
            revision=token2["revision"],
        )
    assert _dump(db) == before
    # a new ref still must respect the shared upper bound
    with pytest.raises(StackReconcileValidationError):
        ledger.reconcile_stack(
            token2["rows"],
            {NEW_REF: STACK_RECONCILE_MAX_QTY + 1},
            token2["event_hi"],
            revision=token2["revision"],
        )
    assert _dump(db) == before
    # and the huge existing row can still be reduced/deleted on purpose
    res2 = ledger.reconcile_stack(
        token2["rows"], {KUVA: 0}, token2["event_hi"], revision=token2["revision"]
    )
    assert res2["changed_count"] == 1
    assert KUVA not in ledger.state()["stack"]
    last = db.query("SELECT delta, reason, source, resolved FROM ledger_events ORDER BY id")[-1]
    assert int(last["delta"]) == -huge
    assert last["reason"] == "manual" and last["source"] == "manual_reconcile"
    assert last["resolved"] == 1
