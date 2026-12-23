"""Stage 9: manual upgrade/ranks reconciliation (LedgerX) — core guarantees.

Covers the global token (global event high-water mark + book epoch), per-rank
diff semantics for known/unknown distributions, validation against the catalog
``max_rank``, exact isolation and rollback of every stored table.
"""
from __future__ import annotations

import sqlite3

import pytest

from havvframe.core.db import Database
from havvframe.core.models import InventorySnapshot
from havvframe.inventory.ledger import (
    UPGRADE_RECONCILE_MAX_QTY,
    InventoryLedger,
    LedgerError,
    StackReconcileConflict,
    UpgradeReconcileConflict,
    UpgradeReconcileError,
    UpgradeReconcileValidationError,
)
from havvframe.inventory.rankable import is_rankable_item, item_max_rank

MOD10 = "/Lotus/Upgrades/Mods/Warframe/DualStat/CorruptedPowerEfficiencyWarframe"  # cap 10
MOD3 = "/Lotus/Powersuits/Loki/DisarmAugmentCard"  # cap 3
ARC5 = "/Lotus/Upgrades/CosmeticEnhancers/Defensive/InstantShieldOnDamage"  # cap 5
ARC3 = "/Lotus/Upgrades/CosmeticEnhancers/OperatorAmps/IncreasedCriticalDamageOnCriticalStrike"
MOD_NULL = "/Lotus/Upgrades/Mods/Warframe/AvatarTimeLimitIncreaseMod"  # cap NULL
RIVEN = "/Lotus/Upgrades/Mods/Randomized/LotusModularPistolRandomModRare"  # cap NULL
PRIME_PART = "/Lotus/Powersuits/AntiMatter/MolecularPrimeAugmentCard"  # not rankable
STACK_REF = "/Lotus/Types/Items/MiscItems/Kuva"
EQUIP_REF = "/Lotus/Types/Items/Suits/Excalibur"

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
    db = Database(tmp_path / "ledger-upgrade-reconcile.sqlite", catalog_path=catalog_path)
    clock = {"now": 1000.0}
    ledger = InventoryLedger(db, clock=lambda: clock["now"])
    return db, ledger, clock


def _snap(*, upgrades=None, levels=None, stacks=None, equip=None, platinum=20):
    snap = InventorySnapshot()
    snap.upgrades = dict(upgrades or {})
    snap.upgrade_levels = None if levels is None else {k: dict(v) for k, v in levels.items()}
    snap.stacks = dict(stacks or {})
    snap.equipment = dict(equip or {})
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


def _seed(db, ledger, *, upgrades, levels=None, stacks=None, equip=None, ts=10.0):
    """Apply the full baseline snapshot (first snapshot => no events unless changed)."""
    ledger.apply_snapshot(
        _snap(upgrades=upgrades, levels=levels, stacks=stacks, equip=equip),
        "seed",
        ts=ts,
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


def _meta_without_upgrade_confirmation(db):
    return db.query(
        "SELECT key, value FROM ledger_meta WHERE key != 'upgrade_reconcile_v1' ORDER BY key"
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


def _rank_rows(db):
    return [(str(r["ref"]), int(r["rank"]), int(r["qty"])) for r in db.query(
        "SELECT ref, rank, qty FROM ledger_upgrade_ranks ORDER BY ref, rank"
    )]


# --------------------------------------------------------------------------- rankable predicate
def test_shared_rankable_predicate_and_max_rank_are_strict(catalog_db):
    def row(ref):
        return catalog_db.query_one(
            "SELECT game_ref, category, max_rank, tags_json FROM items WHERE game_ref = ? LIMIT 1",
            (ref,),
        )

    assert is_rankable_item(row(MOD10)) is True
    assert item_max_rank(row(MOD10)) == 10
    assert is_rankable_item(row(ARC5)) is True  # category=other, CosmeticEnhancers path
    assert item_max_rank(row(ARC5)) == 5
    assert is_rankable_item(row(MOD3)) is True and item_max_rank(row(MOD3)) == 3
    # prime part has a stored max_rank but is NOT a ranked upgrade item
    assert is_rankable_item(row(PRIME_PART)) is False
    assert item_max_rank(row(PRIME_PART)) is None
    # rivens are mods, but their max_rank is NULL: rankable without a usable cap
    assert is_rankable_item(row(RIVEN)) is True
    assert item_max_rank(row(RIVEN)) is None
    assert item_max_rank(row(MOD_NULL)) is None
    # a plain lens/helmet/skin (category=other, no arcane path/tag) is excluded
    assert is_rankable_item({"game_ref": "/Lotus/Upgrades/Focus/Lens", "category": "other"}) is False
    # parsed tags list and raw tags_json both work
    assert is_rankable_item({"game_ref": "/x", "category": "other", "tags": ["arcane_enhancement"]})
    assert is_rankable_item({"game_ref": "/x", "category": "other", "tags_json": '["arcane_enhancement"]'})
    # bool/zero/negative caps are never guessed
    for bad in (True, 0, -1, "5", 3.0, None):
        assert item_max_rank({"game_ref": "/x", "category": "mod", "max_rank": bad}) is None


# --------------------------------------------------------------------------- token
def test_token_has_only_positive_upgrade_rows_known_unknown_and_global_event_hi(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, upgrades={MOD10: 2, ARC3: 4},
          levels={MOD10: {0: 1, 5: 1}}, stacks={STACK_REF: 3}, equip={EQUIP_REF: 1})
    assert ledger.add_event("stack", STACK_REF, 1, "reward", "ee_log") is True
    token = ledger.upgrade_reconcile_token()
    assert token["rows"] == {
        MOD10: {"total": 2, "ranks": {0: 1, 5: 1}},
        ARC3: {"total": 4, "ranks": None},
    }
    assert set(token["rows"]) == {MOD10, ARC3}  # no zero/empty upgrade refs
    # event_hi counts EVERY ledger event (the stack reward above), not only upgrade ones
    max_id = db.query_one("SELECT MAX(id) AS hi FROM ledger_events")["hi"]
    assert token["event_hi"] == int(max_id) > 0
    assert token["revision"] == ledger._revision() > 0
    assert isinstance(token["session_id"], str) and token["session_id"]
    t2 = ledger.upgrade_reconcile_token()
    assert t2["session_id"] != token["session_id"]
    # an event in another section moves the global high-water mark
    ledger.add_event("equip", EQUIP_REF, 1, "reward", "ee_log")
    t3 = ledger.upgrade_reconcile_token()
    assert t3["event_hi"] > token["event_hi"]
    assert t3["rows"] == token["rows"]

    # A corrupt/incomplete rank breakdown is reported as unknown, never as rank 0.
    db.execute("UPDATE ledger_upgrade_ranks SET qty = 9 WHERE ref = ? AND rank = 5", (MOD10,))
    t4 = ledger.upgrade_reconcile_token()
    assert t4["rows"][MOD10]["ranks"] is None and t4["rows"][MOD10]["total"] == 2
    # orphan rank rows of a ref absent from the upgrade state are ignored
    db.execute(
        "INSERT INTO ledger_upgrade_ranks (ref, rank, qty, updated_at) VALUES (?, 0, 1, 1)",
        (MOD3,),
    )
    t5 = ledger.upgrade_reconcile_token()
    assert MOD3 not in t5["rows"]


# --------------------------------------------------------------------------- known -> known
def test_known_to_known_reconcile_diffs_per_rank_and_updates_aggregate(tmp_path, catalog_path):
    db, ledger, clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, upgrades={MOD10: 3}, levels={MOD10: {0: 2, 5: 1}},
          stacks={STACK_REF: 2}, equip={EQUIP_REF: 1})
    before = _dump(db)
    token = ledger.upgrade_reconcile_token()
    clock["now"] = 2000.5
    result = ledger.reconcile_upgrades(
        token["rows"],
        {MOD10: {"total": 4, "ranks": {0: 1, 5: 3}}},
        token["event_hi"],
        revision=token["revision"],
        detail="сверка рангов",
        session_id=token["session_id"],
    )
    assert result["scope"] == "upgrade_ranks" and result["source"] == "manual_reconcile"
    assert result["checked_count"] == 1 and result["changed_count"] == 1
    assert result["confirmed_at"] == 2000.5
    assert result["session_id"] == token["session_id"]
    assert result["revision"] == ledger._revision() > token["revision"]
    assert ledger.state()["upgrade"] == {MOD10: 4}
    assert _rank_rows(db) == [(MOD10, 0, 1), (MOD10, 5, 3)]
    evs = _events(db, "manual_reconcile")
    assert [(e["section"], e["ref"], e["delta"], e["rank"], e["reason"], e["resolved"]) for e in evs] == [
        ("upgrade", MOD10, -1, 0, "manual", 1),
        ("upgrade", MOD10, 2, 5, "manual", 1),
    ]
    assert all(e["detail"] == "сверка рангов" for e in evs)
    # Sum of per-rank events equals the aggregate delta; aggregate = sum of buckets.
    assert sum(e["delta"] for e in evs) == 1
    assert sum(q for _ref, _rank, q in _rank_rows(db)) == ledger.state()["upgrade"][MOD10]
    # Everything outside upgrade state/ranks/events/confirmation/epoch is untouched.
    after = _dump(db)
    assert after["plat"] == before["plat"] and after["balance"] == before["balance"]
    assert after["inventory"] == before["inventory"]
    assert after["wf_tables"] == before["wf_tables"]
    assert after["user_version"] == before["user_version"]
    before_state = [r for r in before["state"] if r["section"] != "upgrade"]
    after_state = [r for r in after["state"] if r["section"] != "upgrade"]
    assert after_state == before_state
    # stack confirmation untouched / absent; status is the upgrade record
    assert ledger.meta_get("stack_reconcile_v1") is None
    assert ledger.stack_reconcile_status() is None
    assert ledger.upgrade_reconcile_status() == result
    assert "complete" not in result and "equipment" not in result


def test_known_to_known_same_total_rebalance_emits_only_rank_events(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, upgrades={ARC5: 2}, levels={ARC5: {0: 2}})
    token = ledger.upgrade_reconcile_token()
    result = ledger.reconcile_upgrades(
        token["rows"], {ARC5: {5: 2}}, token["event_hi"], revision=token["revision"]
    )
    assert result["changed_count"] == 1
    assert ledger.state()["upgrade"] == {ARC5: 2}
    assert _rank_rows(db) == [(ARC5, 5, 2)]
    evs = _events(db, "manual_reconcile")
    assert [(e["rank"], e["delta"]) for e in evs] == [(0, -2), (5, 2)]
    assert all(e["resolved"] == 1 and e["reason"] == "manual" for e in evs)
    # no unresolved deficit was created by a simple rebalance
    assert ledger.unresolved() == []


# --------------------------------------------------------------------------- unknown -> known
def test_unknown_to_known_same_total_learns_buckets_without_events(tmp_path, catalog_path):
    db, ledger, clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, upgrades={ARC3: 4}, levels=None)
    before = _dump(db)
    token = ledger.upgrade_reconcile_token()
    assert token["rows"][ARC3] == {"total": 4, "ranks": None}
    clock["now"] = 1500.0
    result = ledger.reconcile_upgrades(
        token["rows"],
        {ARC3: {"total": 4, "ranks": {0: 1, 3: 3}}},
        token["event_hi"], revision=token["revision"],
    )
    assert result["changed_count"] == 1 and result["checked_count"] == 1
    assert ledger.state()["upgrade"] == {ARC3: 4}
    assert _rank_rows(db) == [(ARC3, 0, 1), (ARC3, 3, 3)]
    assert _events(db) == _events_of(before)  # no fictitious rank/aggregate events
    assert ledger.unresolved() == []
    # read-model round-trip now knows the distribution
    assert ledger.to_snapshot().upgrade_levels == {ARC3: {0: 1, 3: 3}}
    assert ledger.upgrade_reconcile_status()["changed_count"] == 1
    assert ledger.meta_get("upgrade_reconcile_v1")["revision"] == result["revision"]


def _events_of(dump):
    return [dict(r) for r in dump["events"]]


def test_max_rank_caps_the_rank_index_not_the_number_of_copies(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, upgrades={ARC5: 8}, levels={ARC5: {5: 8}})
    token = ledger.upgrade_reconcile_token()
    res = ledger.reconcile_upgrades(
        token["rows"], {ARC5: {"total": 9, "ranks": {4: 1, 5: 8}}},
        token["event_hi"], revision=token["revision"],
    )
    assert res["changed_count"] == 1
    assert ledger.state()["upgrade"] == {ARC5: 9}  # 8 copies of the max rank are fine
    assert _rank_rows(db) == [(ARC5, 4, 1), (ARC5, 5, 8)]
    assert [(e["rank"], e["delta"]) for e in _events(db, "manual_reconcile")] == [(4, 1)]


def test_unknown_to_known_changed_total_uses_one_rankless_event_and_buckets(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, upgrades={ARC3: 4}, levels=None)
    token = ledger.upgrade_reconcile_token()
    result = ledger.reconcile_upgrades(
        token["rows"], {ARC3: {"total": 6, "ranks": {0: 1, 3: 5}}},
        token["event_hi"], revision=token["revision"],
    )
    assert result["changed_count"] == 1
    assert ledger.state()["upgrade"] == {ARC3: 6}
    assert _rank_rows(db) == [(ARC3, 0, 1), (ARC3, 3, 5)]
    evs = _events(db, "manual_reconcile")
    assert [(e["ref"], e["delta"], e["rank"], e["reason"], e["resolved"]) for e in evs] == [
        (ARC3, 2, None, "manual", 1)
    ]
    # plain rank-map shorthand: the sum defines the new total too
    token = ledger.upgrade_reconcile_token()
    ledger.reconcile_upgrades(
        token["rows"], {ARC3: {0: 2, 3: 4}}, token["event_hi"], revision=token["revision"]
    )
    assert ledger.state()["upgrade"] == {ARC3: 6}
    assert _rank_rows(db) == [(ARC3, 0, 2), (ARC3, 3, 4)]
    assert [e["rank"] for e in _events(db, "manual_reconcile")] == [None, 0, 3]  # per-rank diffs after it became known


# --------------------------------------------------------------------------- known -> unknown
def test_known_to_unknown_same_total_only_deletes_rank_rows(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, upgrades={MOD10: 2}, levels={MOD10: {0: 1, 5: 1}})
    before = _dump(db)
    token = ledger.upgrade_reconcile_token()
    result = ledger.reconcile_upgrades(
        token["rows"], {MOD10: None}, token["event_hi"], revision=token["revision"]
    )
    assert result["changed_count"] == 1
    assert ledger.state()["upgrade"] == {MOD10: 2}
    assert _rank_rows(db) == []
    assert _events(db) == _events_of(before)  # explicit unknown with the same total: no events
    assert ledger.upgrade_reconcile_status()["changed_count"] == 1
    # now unknown: None / total-only equal is a true no-op
    token2 = ledger.upgrade_reconcile_token()
    res2 = ledger.reconcile_upgrades(
        token2["rows"], {MOD10: {"total": 2}}, token2["event_hi"], revision=token2["revision"]
    )
    assert res2["changed_count"] == 0
    assert _events(db) == _events_of(before)


def test_known_to_unknown_changed_total_emits_one_rankless_event(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, upgrades={MOD10: 3}, levels={MOD10: {0: 2, 5: 1}})
    token = ledger.upgrade_reconcile_token()
    res = ledger.reconcile_upgrades(
        token["rows"], {MOD10: {"total": 5, "ranks": None}},
        token["event_hi"], revision=token["revision"],
    )
    assert res["changed_count"] == 1
    assert ledger.state()["upgrade"] == {MOD10: 5}
    assert _rank_rows(db) == []
    evs = _events(db, "manual_reconcile")
    assert [(e["ref"], e["delta"], e["rank"], e["reason"], e["resolved"]) for e in evs] == [
        (MOD10, 2, None, "manual", 1)
    ]
    assert ledger.unresolved() == []


# --------------------------------------------------------------------------- delete / add
def test_zero_all_ranks_deletes_ref_and_all_rank_rows_known_and_unknown(tmp_path, catalog_path):
    db, ledger, clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, upgrades={MOD10: 2, ARC5: 3},
          levels={MOD10: {0: 1, 5: 1}, ARC5: {5: 3}}, stacks={STACK_REF: 1})
    token = ledger.upgrade_reconcile_token()
    # known: every bucket zero (structured total 0, explicit zeros) removes the ref
    res = ledger.reconcile_upgrades(
        token["rows"],
        {MOD10: {"total": 0, "ranks": {0: 0, 5: 0}}},
        token["event_hi"], revision=token["revision"],
    )
    assert res["changed_count"] == 1
    assert ledger.state()["upgrade"] == {ARC5: 3}
    assert _rank_rows(db) == [(ARC5, 5, 3)]
    evs = _events(db, "manual_reconcile")
    assert [(e["ref"], e["rank"], e["delta"]) for e in evs] == [
        (MOD10, 0, -1), (MOD10, 5, -1)
    ]
    assert all(e["resolved"] == 1 for e in evs)
    # unknown: total 0 = one rank-less removal event
    token = ledger.upgrade_reconcile_token()
    ledger.reconcile_upgrades(
        token["rows"], {ARC5: {"total": 0}}, token["event_hi"], revision=token["revision"]
    )
    assert ledger.state()["upgrade"] == {}
    assert _rank_rows(db) == []
    last = _events(db, "manual_reconcile")[-1]
    assert (last["ref"], last["delta"], last["rank"]) == (ARC5, -3, None)
    # an empty known rank-map shorthand deletes as well
    token = ledger.upgrade_reconcile_token()
    ledger.apply_snapshot(
        _snap(upgrades={MOD3: 1}, levels={MOD3: {3: 1}}, stacks={STACK_REF: 1}),
        "seed", ts=20.0,
    )
    token = ledger.upgrade_reconcile_token()
    ledger.reconcile_upgrades(token["rows"], {MOD3: {}}, token["event_hi"], revision=token["revision"])
    assert ledger.state()["upgrade"] == {}
    assert _rank_rows(db) == []
    assert ledger.upgrade_reconcile_status() is not None


def test_new_refs_known_and_total_only_unknown_and_missing_refs_unchanged(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, upgrades={MOD10: 2}, levels={MOD10: {5: 2}})
    token = ledger.upgrade_reconcile_token()
    assert token["rows"] == {MOD10: {"total": 2, "ranks": {5: 2}}}
    res = ledger.reconcile_upgrades(
        token["rows"],
        {
            ARC5: {"total": 2, "ranks": {5: 2}},
            MOD3: {"total": 3},
            # an absent ref with zero/None changes nothing and does not create rows
            RIVEN: None,
        },
        token["event_hi"], revision=token["revision"],
    )
    assert res["checked_count"] == 1 and res["changed_count"] == 2
    assert ledger.state()["upgrade"] == {MOD10: 2, ARC5: 2, MOD3: 3}
    assert _rank_rows(db) == [(ARC5, 5, 2), (MOD10, 5, 2)]
    evs = _events(db, "manual_reconcile")
    assert [(e["ref"], e["delta"], e["rank"]) for e in evs] == [
        (MOD3, 3, None), (ARC5, 2, 5)
    ]
    # refs missing from targets are not changed
    token = ledger.upgrade_reconcile_token()
    ledger.reconcile_upgrades(token["rows"], {MOD10: {5: 1}}, token["event_hi"], revision=token["revision"])
    assert ledger.state()["upgrade"] == {MOD10: 1, ARC5: 2, MOD3: 3}


def test_noop_writes_confirmation_without_events_and_consumes_the_token(tmp_path, catalog_path):
    db, ledger, clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, upgrades={MOD10: 2, ARC3: 2},
          levels={MOD10: {5: 2}}, stacks={STACK_REF: 1})
    before = _dump(db)
    token = ledger.upgrade_reconcile_token()
    clock["now"] = 2500.0
    result = ledger.reconcile_upgrades(
        token["rows"],
        {MOD10: {"total": 2, "ranks": {5: 2}}, ARC3: None},
        token["event_hi"], session_id=token["session_id"], revision=token["revision"],
    )
    assert result["changed_count"] == 0 and result["checked_count"] == 2
    assert result["confirmed_at"] == 2500.0 and result["revision"] > token["revision"]
    after = _dump(db)
    assert after["state"][:] == before["state"][:]
    assert after["events"] == before["events"]
    assert after["ranks"] == before["ranks"]
    assert after["plat"] == before["plat"] and after["balance"] == before["balance"]
    assert after["inventory"] == before["inventory"]
    assert _meta_without_upgrade_confirmation(db) == before["meta"]
    meta = ledger.meta_get("upgrade_reconcile_v1")
    assert meta["scope"] == "upgrade_ranks" and meta["source"] == "manual_reconcile"
    assert meta["checked_count"] == 2 and meta["changed_count"] == 0
    assert meta["session_id"] == token["session_id"]
    assert "complete" not in meta and "stack" not in meta and "equipment" not in meta
    assert ledger.stack_reconcile_status() is None
    # the token is single-use: even a no-op replay is a conflict, nothing changes
    stale_before = _dump(db)
    with pytest.raises(UpgradeReconcileConflict):
        ledger.reconcile_upgrades(
            token["rows"], {MOD10: {5: 2}}, token["event_hi"], revision=token["revision"]
        )
    assert _dump(db) == stale_before
    # confirmation is not set by ordinary writers
    assert ledger.add_event("upgrade", MOD10, 1, "reward", "ee_log") is True
    assert ledger.meta_get("upgrade_reconcile_v1")["revision"] == result["revision"]
    assert ledger.upgrade_reconcile_status()["revision"] == result["revision"]


# --------------------------------------------------------------------------- clear keeps the epoch monotonic
def test_clear_keeps_the_epoch_monotonic_and_old_token_from_empty_book_is_rejected(
    tmp_path, catalog_path
):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    empty_token = ledger.upgrade_reconcile_token()
    assert empty_token["rows"] == {} and empty_token["event_hi"] == 0
    assert empty_token["revision"] == 0
    # another writer applies a snapshot, then the book is cleared
    ledger.apply_snapshot(
        _snap(upgrades={MOD10: 2}, levels={MOD10: {5: 2}}), "seed", ts=10.0
    )
    after_seed = ledger._revision()
    assert after_seed > empty_token["revision"]
    ledger.clear()
    after_clear = ledger._revision()
    assert after_clear > after_seed, "clear() must bump the epoch, never reset it to 0"
    assert ledger.state()["upgrade"] == {}
    assert ledger.meta_get("upgrade_reconcile_v1") is None
    # the stale token from BEFORE the snapshot/clear must not match the empty book again
    before = _dump(db)
    with pytest.raises(UpgradeReconcileConflict):
        ledger.reconcile_upgrades(
            empty_token["rows"], {ARC5: {"total": 1, "ranks": {5: 1}}},
            empty_token["event_hi"], revision=empty_token["revision"],
        )
    assert _dump(db) == before
    assert ledger.state()["upgrade"] == {} and _events(db) == []
    assert ledger.upgrade_reconcile_status() is None
    # a fresh token after clear has the higher revision and works from the empty book
    fresh = ledger.upgrade_reconcile_token()
    assert fresh["revision"] == after_clear > empty_token["revision"]
    assert fresh["rows"] == {} and fresh["event_hi"] == 0
    result = ledger.reconcile_upgrades(
        fresh["rows"], {ARC5: {"total": 2, "ranks": {5: 2}}},
        fresh["event_hi"], revision=fresh["revision"],
    )
    assert result["checked_count"] == 0 and result["changed_count"] == 1
    assert ledger.state()["upgrade"] == {ARC5: 2}
    assert _rank_rows(db) == [(ARC5, 5, 2)]


def test_stack_token_with_epoch_is_rejected_after_clear(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    token = ledger.stack_reconcile_token()
    assert token["rows"] == {} and token["event_hi"] == 0
    assert token["revision"] == 0 and token["epoch"] == 0
    # no stack change at all: only the epoch moves (snapshot of upgrades + clear)
    ledger.apply_snapshot(
        _snap(upgrades={MOD10: 2}, levels={MOD10: {5: 2}}), "seed", ts=10.0
    )
    ledger.clear()
    assert ledger._revision() > token["epoch"]
    before = _dump(db)
    with pytest.raises(StackReconcileConflict):
        ledger.reconcile_stack(
            token["rows"], {STACK_REF: 1}, token["event_hi"],
            revision=token["revision"], epoch=token["epoch"],
        )
    assert _dump(db) == before
    # the optional epoch does not alter the legacy contract: without it the old
    # stack checks (rows/hi/local revision) still decide, and a fresh token works
    fresh = ledger.stack_reconcile_token()
    assert fresh["epoch"] > token["epoch"] and fresh["revision"] == 0
    result = ledger.reconcile_stack(
        fresh["rows"], {STACK_REF: 1}, fresh["event_hi"],
        revision=fresh["revision"], epoch=fresh["epoch"],
    )
    assert result["changed_count"] == 1
    assert ledger.state()["stack"] == {STACK_REF: 1}


@pytest.mark.parametrize(
    "failure",
    ["DELETE FROM ledger_balance", "INSERT OR REPLACE INTO ledger_revision"],
)
def test_failed_clear_rolls_back_epoch_and_keeps_the_old_token_valid(
    tmp_path, catalog_path, monkeypatch, failure
):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, upgrades={MOD10: 2}, levels={MOD10: {5: 2}}, stacks={STACK_REF: 3})
    token = ledger.upgrade_reconcile_token()
    stack_token = ledger.stack_reconcile_token()
    before = _dump(db)
    real_execute = db.execute
    needle = failure.upper()

    def broken(sql, params=()):
        text = str(sql).strip()
        if needle in text.upper():
            raise sqlite3.OperationalError("clear failed")
        return real_execute(sql, params)

    monkeypatch.setattr(db, "execute", broken)
    with pytest.raises(sqlite3.OperationalError):
        ledger.clear()
    monkeypatch.setattr(db, "execute", real_execute)
    assert _dump(db) == before  # state/events/meta/ranks/revision fully rolled back
    assert ledger._revision() == token["revision"]
    # stack token: same transaction guarantee (its epoch is unchanged too)
    assert ledger.stack_reconcile_token()["epoch"] == stack_token["epoch"]
    # the old token is still valid because the failed clear changed nothing
    res = ledger.reconcile_upgrades(
        token["rows"], {MOD10: {5: 2}}, token["event_hi"], revision=token["revision"]
    )
    assert res["changed_count"] == 0
    assert ledger.upgrade_reconcile_status() is not None
    # a successful clear afterwards bumps the epoch as usual
    before_clear = ledger._revision()
    ledger.clear()
    assert ledger._revision() == before_clear + 1


# --------------------------------------------------------------------------- conflicts
def _snapshot_change(db, ledger, kind, clock):
    if kind == "stack_reward":
        ledger.add_event("stack", STACK_REF, 1, "reward", "ee_log")
    elif kind == "stack_sale":
        ledger.add_event("stack", STACK_REF, -1, "sale", "wf_sale")
    elif kind == "upgrade_reward_other_ref":
        ledger.add_event("upgrade", MOD3, 1, "reward", "ee_log", rank=0)
    elif kind == "upgrade_sale_rank":
        ledger.add_event("upgrade", MOD10, -1, "sale", "wf_sale", rank=5)
    elif kind == "upgrade_manual_rankless":
        ledger.set_qty(MOD10, 1, section="upgrade")
    elif kind == "upgrade_same_value_rankful":
        # add then remove: rows back, but events + epoch moved
        ledger.add_event("upgrade", MOD10, 1, "reward", "ee_log", rank=5)
        ledger.add_event("upgrade", MOD10, -1, "sale", "wf_sale", rank=5)
    elif kind == "other_section_equip":
        ledger.add_event("equip", EQUIP_REF, 1, "reward", "ee_log")
    elif kind == "snapshot_identical":
        clock["now"] = 30.0
        ledger.apply_snapshot(
            _snap(upgrades={MOD10: 2, ARC3: 2}, levels={MOD10: {5: 2}}, stacks={STACK_REF: 1}),
            "snap", ts=30.0,
        )
    elif kind == "snapshot_other_section":
        clock["now"] = 30.0
        ledger.apply_snapshot(
            _snap(upgrades={MOD10: 2, ARC3: 2}, levels={MOD10: {5: 2}}, stacks={STACK_REF: 1},
                  equip={EQUIP_REF: 1}),
            "snap", ts=30.0,
        )
    elif kind == "snapshot_same_total_learns_ranks":
        # event-less unknown→known same-total snapshot: only the epoch moves
        clock["now"] = 30.0
        ledger.apply_snapshot(
            _snap(upgrades={MOD10: 2, ARC3: 2}, levels={MOD10: {5: 2}, ARC3: {3: 2}},
                  stacks={STACK_REF: 1}),
            "snap", ts=30.0,
        )
    elif kind == "snapshot_rebalance_known":
        clock["now"] = 30.0
        ledger.apply_snapshot(
            _snap(upgrades={MOD10: 2, ARC3: 2}, levels={MOD10: {0: 2}}, stacks={STACK_REF: 1}),
            "snap", ts=30.0,
        )
    elif kind == "stack_reconcile":
        tok = ledger.stack_reconcile_token()
        ledger.reconcile_stack(tok["rows"], {STACK_REF: 5}, tok["event_hi"], revision=tok["revision"])
    elif kind == "add_plat":
        ledger.add_plat(5, category="trade", item="x", ts=20.0)
    elif kind == "resolve_event":
        assert ledger.add_event("stack", STACK_REF, 1, "snapshot", "snap", resolved=0) is True
        ev = db.query_one("SELECT id FROM ledger_events WHERE resolved = 0 ORDER BY id DESC LIMIT 1")
        assert ev is not None
        assert ledger.resolve_event(int(ev["id"]), "trade") is True
    else:  # pragma: no cover
        raise AssertionError(kind)


@pytest.mark.parametrize(
    "kind",
    [
        "stack_reward", "stack_sale", "upgrade_reward_other_ref", "upgrade_sale_rank",
        "upgrade_manual_rankless", "upgrade_same_value_rankful", "other_section_equip",
        "snapshot_identical", "snapshot_other_section", "snapshot_same_total_learns_ranks",
        "snapshot_rebalance_known", "stack_reconcile", "add_plat", "resolve_event",
    ],
)
def test_any_book_change_after_the_token_is_a_conflict_without_side_effects(
    tmp_path, catalog_path, kind
):
    db, ledger, clock = _make(tmp_path, catalog_path)
    # ARC3 is known only if the parametrized case learns it from a snapshot.
    _seed(db, ledger, upgrades={MOD10: 2, ARC3: 2}, levels={MOD10: {5: 2}},
          stacks={STACK_REF: 1})
    token = ledger.upgrade_reconcile_token()
    events_before = len(_events(db))
    _snapshot_change(db, ledger, kind, clock)
    if kind == "snapshot_same_total_learns_ranks":
        # event-less unknown→known same-total snapshot: rows same, no new events,
        # only the book epoch moved — the old token must still be rejected.
        assert len(_events(db)) == events_before
        assert ledger.state()["upgrade"] == {MOD10: 2, ARC3: 2}
        learned = ledger.upgrade_reconcile_token()
        assert learned["rows"][ARC3]["ranks"] == {3: 2}
        assert learned["event_hi"] == token["event_hi"]
        assert learned["revision"] > token["revision"]
    before = _dump(db)
    with pytest.raises(UpgradeReconcileConflict) as excinfo:
        ledger.reconcile_upgrades(
            token["rows"], {MOD10: {"total": 2, "ranks": {5: 2}}},
            token["event_hi"], revision=token["revision"],
        )
    assert isinstance(excinfo.value, UpgradeReconcileError)
    assert not isinstance(excinfo.value, sqlite3.Error)
    assert _dump(db) == before
    assert ledger.meta_get("upgrade_reconcile_v1") is None
    assert ledger.upgrade_reconcile_status() is None


def test_global_event_hi_catches_changes_that_do_not_touch_upgrade_rows(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, upgrades={MOD10: 2}, levels={MOD10: {5: 2}}, stacks={STACK_REF: 1})
    token = ledger.upgrade_reconcile_token()
    # Only events in another section/rank move; if event_hi were upgrade-only this
    # would go unnoticed (rows and revision would be re-read, so force a sandbox row
    # snapshot: replace the token's rows with the current identical rows).
    ledger.add_event("stack", STACK_REF, 1, "reward", "ee_log")
    with pytest.raises(UpgradeReconcileConflict):
        ledger.reconcile_upgrades(token["rows"], {MOD10: {5: 2}}, token["event_hi"],
                                  revision=token["revision"])
    # a fresh token with the current hi + revision works
    t2 = ledger.upgrade_reconcile_token()
    assert t2["event_hi"] > token["event_hi"] and t2["revision"] > token["revision"]
    res = ledger.reconcile_upgrades(t2["rows"], {MOD10: {5: 2}}, t2["event_hi"],
                                    revision=t2["revision"])
    assert res["changed_count"] == 0


def test_fresh_token_after_conflict_succeeds_and_old_tokens_stay_stale(tmp_path, catalog_path):
    db, ledger, clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, upgrades={MOD10: 2}, levels={MOD10: {5: 2}})
    token = ledger.upgrade_reconcile_token()
    assert ledger.add_event("upgrade", MOD10, 1, "reward", "ee_log", rank=5) is True
    with pytest.raises(UpgradeReconcileConflict):
        ledger.reconcile_upgrades(token["rows"], {MOD10: {5: 4}}, token["event_hi"],
                                  revision=token["revision"])
    t2 = ledger.upgrade_reconcile_token()
    assert t2["rows"][MOD10] == {"total": 3, "ranks": {5: 3}}
    assert t2["event_hi"] > token["event_hi"] and t2["revision"] > token["revision"]
    clock["now"] = 3000.0
    res = ledger.reconcile_upgrades(t2["rows"], {MOD10: {5: 4}}, t2["event_hi"],
                                    revision=t2["revision"], session_id=t2["session_id"])
    assert res["changed_count"] == 1
    assert ledger.state()["upgrade"][MOD10] == 4
    after = _dump(db)
    for stale in (token, t2):
        with pytest.raises(UpgradeReconcileConflict):
            ledger.reconcile_upgrades(stale["rows"], {MOD10: {5: 0}}, stale["event_hi"],
                                      revision=stale["revision"])
        assert _dump(db) == after


# --------------------------------------------------------------------------- validation
@pytest.mark.parametrize(
    "targets",
    [
        {MOD10: True},
        {MOD10: False},
        {MOD10: "3"},
        {MOD10: 3.0},
        {MOD10: float("nan")},
        {MOD10: [("0", 1)]},
        {MOD10: {"total": True}},
        {MOD10: {"total": "3"}},
        {MOD10: {"total": 3.0}},
        {MOD10: {"total": float("nan")}},
        {MOD10: {"total": -1}},
        {MOD10: {"total": UPGRADE_RECONCILE_MAX_QTY + 1}},
        {MOD10: {"total": 2, "ranks": {0: -1}}},
        {MOD10: {"total": 2, "ranks": {0: True}}},
        {MOD10: {"total": 2, "ranks": {0: "2"}}},
        {MOD10: {"total": 2, "ranks": {0: 2.0}}},
        {MOD10: {"total": 2, "ranks": {0: float("nan")}}},
        {MOD10: {"total": 2, "ranks": {0: UPGRADE_RECONCILE_MAX_QTY + 1}}},
        # sum of buckets != declared total
        {MOD10: {"total": 5, "ranks": {0: 1, 5: 1}}},
        {MOD10: {"total": 1, "ranks": {0: 1, 5: 1}}},
        # sum / bucket over the agreed limit
        {MOD10: {"total": UPGRADE_RECONCILE_MAX_QTY, "ranks": {
            0: UPGRADE_RECONCILE_MAX_QTY - 1, 5: 2}}},
        {MOD10: {"total": UPGRADE_RECONCILE_MAX_QTY, "ranks": {
            0: UPGRADE_RECONCILE_MAX_QTY, 5: 1}}},
        # rank out of 0..max_rank (MOD10 cap 10); negative/bool/unknown keys
        {MOD10: {"total": 1, "ranks": {11: 1}}},
        {MOD10: {"total": 1, "ranks": {-1: 1}}},
        {MOD10: {"total": 1, "ranks": {True: 1}}},
        {MOD10: {"total": 1, "ranks": {"x": 1}}},
        # cap enforced per-item, not a hardcoded 5/10
        {MOD3: {"total": 1, "ranks": {4: 1}}},
        {ARC5: {"total": 1, "ranks": {6: 1}}},
        # NULL max_rank mod / riven / non-rankable prime part with a real cap
        {MOD_NULL: {"total": 1, "ranks": {0: 1}}},
        {RIVEN: {"total": 1, "ranks": {0: 1}}},
        {PRIME_PART: {"total": 1, "ranks": {0: 1}}},
        # unknown to the catalog
        {"/Lotus/Upgrades/Mods/Nope/UnknownMod": {"total": 1, "ranks": {0: 1}}},
        # malformed structure
        {"": {"total": 1}},
        {MOD10: {"total": 1, "ranks": {0: 1}, "extra": 1}},
        {MOD10: {"total": 1, "ranks": "0"}},
        {MOD10: {"ranks": None, "total": None, "bogus": 1}},
        {MOD10: {0: 1, "total": 1}},
    ],
)
def test_invalid_targets_are_rejected_without_any_change(tmp_path, catalog_path, targets):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, upgrades={MOD10: 2, MOD3: 2, ARC5: 2, MOD_NULL: 1},
          levels={MOD10: {5: 2}})
    token = ledger.upgrade_reconcile_token()
    before = _dump(db)
    with pytest.raises(UpgradeReconcileValidationError):
        ledger.reconcile_upgrades(token["rows"], targets, token["event_hi"],
                                  revision=token["revision"])
    assert _dump(db) == before
    assert ledger.upgrade_reconcile_status() is None
    # validation happens before the transaction: the same token is still usable
    ok = ledger.reconcile_upgrades(token["rows"], {MOD10: {5: 2}}, token["event_hi"],
                                   revision=token["revision"])
    assert ok["changed_count"] == 0


@pytest.mark.parametrize("bad", [-1, True, "0", 1.0, None])
def test_invalid_event_hi_and_revision_are_rejected(tmp_path, catalog_path, bad):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, upgrades={MOD10: 2}, levels={MOD10: {5: 2}})
    token = ledger.upgrade_reconcile_token()
    before = _dump(db)
    with pytest.raises(UpgradeReconcileValidationError):
        ledger.reconcile_upgrades(token["rows"], {MOD10: {5: 2}}, bad,
                                  revision=token["revision"])
    with pytest.raises(UpgradeReconcileValidationError):
        ledger.reconcile_upgrades(token["rows"], {MOD10: {5: 2}}, token["event_hi"],
                                  revision=bad)
    assert _dump(db) == before


def test_malformed_expected_token_is_rejected_and_tampered_wellformed_one_conflicts(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, upgrades={MOD10: 2}, levels={MOD10: {5: 2}})
    token = ledger.upgrade_reconcile_token()
    before = _dump(db)
    for bad in (None, [], "x"):
        with pytest.raises(UpgradeReconcileValidationError):
            ledger.reconcile_upgrades(bad, {}, token["event_hi"], revision=token["revision"])
    with pytest.raises(UpgradeReconcileValidationError):
        ledger.reconcile_upgrades({MOD10: {"total": 2, "ranks": {5: 1}}}, {},
                                  token["event_hi"], revision=token["revision"])
    with pytest.raises(UpgradeReconcileValidationError):
        ledger.reconcile_upgrades({MOD10: {"total": True, "ranks": None}}, {},
                                  token["event_hi"], revision=token["revision"])
    # well-formed but different from the book -> conflict (domain, no writes)
    tampered = {MOD10: {"total": 9, "ranks": {5: 9}}}
    with pytest.raises(UpgradeReconcileConflict):
        ledger.reconcile_upgrades(tampered, {}, token["event_hi"], revision=token["revision"])
    assert _dump(db) == before


def test_existing_values_above_the_shared_limit_are_never_silently_clamped(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    huge = UPGRADE_RECONCILE_MAX_QTY + 5_000
    _seed(db, ledger, upgrades={MOD10: huge})  # unknown distribution, huge total
    token = ledger.upgrade_reconcile_token()
    assert token["rows"][MOD10] == {"total": huge, "ranks": None}
    before = _dump(db)
    # an explicit target above MAX is a validation refusal (no silent clamp to MAX)
    with pytest.raises(UpgradeReconcileValidationError):
        ledger.reconcile_upgrades(token["rows"], {MOD10: {"total": huge}},
                                  token["event_hi"], revision=token["revision"])
    with pytest.raises(UpgradeReconcileValidationError):
        ledger.reconcile_upgrades(token["rows"], {MOD10: {0: UPGRADE_RECONCILE_MAX_QTY, 5: 10}},
                                  token["event_hi"], revision=token["revision"])
    assert _dump(db) == before
    # omitting the huge ref keeps it exactly as is and still confirms it
    res = ledger.reconcile_upgrades(token["rows"], {MOD10: None}, token["event_hi"],
                                    revision=token["revision"])
    assert res["checked_count"] == 1 and res["changed_count"] == 0
    assert ledger.state()["upgrade"][MOD10] == huge
    # an explicit reduction to a valid value is a real event with the true delta —
    # never a silent clamp of an untouched value
    token2 = ledger.upgrade_reconcile_token()
    res2 = ledger.reconcile_upgrades(token2["rows"], {MOD10: {"total": UPGRADE_RECONCILE_MAX_QTY}},
                                     token2["event_hi"], revision=token2["revision"])
    assert res2["changed_count"] == 1
    assert ledger.state()["upgrade"][MOD10] == UPGRADE_RECONCILE_MAX_QTY
    evs = _events(db, "manual_reconcile")
    assert [(e["ref"], e["delta"], e["rank"]) for e in evs] == [
        (MOD10, UPGRADE_RECONCILE_MAX_QTY - huge, None)
    ]


def test_known_huge_total_can_be_explicitly_set_unknown_without_changing_the_number(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    huge = UPGRADE_RECONCILE_MAX_QTY + 5_000
    _seed(db, ledger, upgrades={MOD10: huge}, levels={MOD10: {10: huge}})
    token = ledger.upgrade_reconcile_token()
    assert token["rows"][MOD10]["ranks"] == {10: huge}
    before_events = _events(db)
    res = ledger.reconcile_upgrades(token["rows"], {MOD10: None}, token["event_hi"],
                                    revision=token["revision"])
    assert res["changed_count"] == 1
    assert ledger.state()["upgrade"][MOD10] == huge  # no numeric change, no clamp
    assert _rank_rows(db) == []
    assert _events(db) == before_events


# --------------------------------------------------------------------------- atomicity / rollback
def test_add_event_refusal_midway_rolls_back_the_whole_reconcile(tmp_path, catalog_path, monkeypatch):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, upgrades={MOD10: 2, ARC5: 2}, levels={MOD10: {5: 2}, ARC5: {5: 2}})
    token = ledger.upgrade_reconcile_token()
    before = _dump(db)
    real = ledger.add_event
    calls: list[tuple] = []

    def fake(section, ref, delta, reason, source="ee_log", detail="", dedupe=None, ts=None,
             resolved=1, rank=None):
        calls.append((ref, rank, delta))
        if ref == ARC5 and rank == 5:
            return False
        return real(section, ref, delta, reason, source, detail, dedupe, ts, resolved, rank)

    monkeypatch.setattr(ledger, "add_event", fake)
    with pytest.raises(UpgradeReconcileError) as excinfo:
        ledger.reconcile_upgrades(
            token["rows"],
            {ARC5: {"total": 4, "ranks": {5: 4}}, MOD10: {"total": 1, "ranks": {5: 1}}},
            token["event_hi"], revision=token["revision"],
        )
    assert not isinstance(excinfo.value, UpgradeReconcileConflict)
    assert calls  # at least one event was attempted before the refusal
    assert _dump(db) == before
    assert ledger.upgrade_reconcile_status() is None
    # the rolled-back attempt changed nothing: the same token still works
    monkeypatch.setattr(ledger, "add_event", real)
    res = ledger.reconcile_upgrades(token["rows"], {ARC5: {5: 4}}, token["event_hi"],
                                    revision=token["revision"])
    assert res["changed_count"] == 1
    assert ledger.state()["upgrade"][ARC5] == 4


def test_database_error_midway_rolls_back_everything(tmp_path, catalog_path, monkeypatch):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, upgrades={MOD10: 2, ARC5: 2}, levels={MOD10: {5: 2}, ARC5: {5: 2}})
    token = ledger.upgrade_reconcile_token()
    before = _dump(db)
    real = ledger.add_event

    def fake(section, ref, delta, reason, source="ee_log", detail="", dedupe=None, ts=None,
             resolved=1, rank=None):
        if ref == ARC5:
            raise sqlite3.OperationalError("simulated I/O error")
        return real(section, ref, delta, reason, source, detail, dedupe, ts, resolved, rank)

    monkeypatch.setattr(ledger, "add_event", fake)
    with pytest.raises(sqlite3.OperationalError):
        ledger.reconcile_upgrades(
            token["rows"],
            {MOD10: {"total": 5, "ranks": {5: 5}}, ARC5: {"total": 4, "ranks": {5: 4}}},
            token["event_hi"], revision=token["revision"],
        )
    assert _dump(db) == before
    assert ledger.upgrade_reconcile_status() is None


def test_meta_write_error_rolls_back_state_ranks_events_and_epoch(tmp_path, catalog_path, monkeypatch):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, upgrades={MOD10: 2}, levels={MOD10: {5: 2}})
    token = ledger.upgrade_reconcile_token()
    before = _dump(db)
    real_execute = db.execute

    def broken(sql, params=()):
        if "INSERT OR REPLACE INTO ledger_meta" in sql and "upgrade_reconcile_v1" in tuple(params):
            raise sqlite3.OperationalError("meta write failed")
        return real_execute(sql, params)

    monkeypatch.setattr(db, "execute", broken)
    with pytest.raises(sqlite3.OperationalError):
        ledger.reconcile_upgrades(token["rows"], {MOD10: {"total": 4, "ranks": {0: 1, 5: 3}}},
                                  token["event_hi"], revision=token["revision"])
    monkeypatch.setattr(db, "execute", real_execute)
    assert _dump(db) == before
    assert ledger.upgrade_reconcile_status() is None


def test_reconcile_participates_in_outer_transaction(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, upgrades={MOD10: 2}, levels={MOD10: {5: 2}})
    token = ledger.upgrade_reconcile_token()
    before = _dump(db)
    with pytest.raises(RuntimeError):
        with db.transaction():
            ledger.reconcile_upgrades(token["rows"], {MOD10: {"total": 3, "ranks": {0: 1, 5: 2}}},
                                      token["event_hi"], revision=token["revision"])
            raise RuntimeError("outer rollback")
    assert _dump(db) == before
    # the rolled-back attempt did not bump the epoch: the same token is still valid
    res = ledger.reconcile_upgrades(token["rows"], {MOD10: {"total": 3, "ranks": {0: 1, 5: 2}}},
                                    token["event_hi"], revision=token["revision"])
    assert res["changed_count"] == 1
    assert ledger.state()["upgrade"] == {MOD10: 3}
    assert _rank_rows(db) == [(MOD10, 0, 1), (MOD10, 5, 2)]


# --------------------------------------------------------------------------- isolation of confirmations / tables
def test_stack_confirmation_and_status_are_separate_from_upgrade(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, upgrades={MOD10: 2}, levels={MOD10: {5: 2}}, stacks={STACK_REF: 5})
    st_token = ledger.stack_reconcile_token()
    stack_result = ledger.reconcile_stack(
        st_token["rows"], {STACK_REF: 6}, st_token["event_hi"],
        revision=st_token["revision"], session_id=st_token["session_id"],
    )
    assert ledger.stack_reconcile_status() == stack_result
    assert ledger.upgrade_reconcile_status() is None
    up_token = ledger.upgrade_reconcile_token()
    up_result = ledger.reconcile_upgrades(
        up_token["rows"], {MOD10: {"total": 3, "ranks": {0: 1, 5: 2}}},
        up_token["event_hi"], revision=up_token["revision"],
        session_id=up_token["session_id"],
    )
    # both confirmations coexist, own scopes/counts/sessions, neither overwrites the other
    st_meta = ledger.meta_get("stack_reconcile_v1")
    up_meta = ledger.meta_get("upgrade_reconcile_v1")
    assert st_meta == stack_result and up_meta["scope"] == "upgrade_ranks"
    assert up_meta["source"] == "manual_reconcile"
    assert st_meta["session_id"] == st_token["session_id"]
    assert up_meta["session_id"] == up_token["session_id"]
    assert st_meta["session_id"] != up_meta["session_id"]
    assert st_meta["scope"] == "stack" and st_meta["checked_count"] == 1
    assert up_meta["checked_count"] == 1 and up_meta["changed_count"] == 1
    assert ledger.stack_reconcile_status() == stack_result
    assert ledger.upgrade_reconcile_status() == up_result
    assert "stack" not in up_meta and "equipment" not in up_meta and "complete" not in up_meta
    assert "upgrade" not in st_meta


def test_only_upgrade_confirmation_is_written_and_ordinary_writers_never_set_it(tmp_path, catalog_path):
    db, ledger, clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, upgrades={MOD10: 2}, levels={MOD10: {5: 2}}, stacks={STACK_REF: 2})
    # ordinary add_event / manual_set_qty / reward / sale / snapshot never confirm
    ledger.add_event("upgrade", MOD10, 1, "reward", "ee_log", rank=5)
    ledger.add_event("upgrade", MOD10, -1, "sale", "wf_sale", rank=5)
    ledger.set_qty(MOD10, 2, section="upgrade")
    clock["now"] = 30.0
    ledger.apply_snapshot(_snap(upgrades={MOD10: 2}, levels={MOD10: {5: 2}},
                                stacks={STACK_REF: 2}), "snap", ts=30.0)
    assert ledger.meta_get("upgrade_reconcile_v1") is None
    assert ledger.upgrade_reconcile_status() is None
    # unreadable/invalid confirmation record is reported as None, not crashed on
    ledger.meta_set("upgrade_reconcile_v1", {"scope": "stack", "source": "manual_reconcile",
                                             "confirmed_at": 1, "checked_count": 1})
    assert ledger.upgrade_reconcile_status() is None
    ledger.meta_set("upgrade_reconcile_v1", "broken")
    assert ledger.upgrade_reconcile_status() is None
    # a real confirmation leaves stack confirmation absent and all other meta intact
    ledger.meta_set("upgrade_reconcile_v1", {"scope": "upgrade_ranks",
                                             "source": "manual_reconcile"})
    token = ledger.upgrade_reconcile_token()
    meta_before = _meta_without_upgrade_confirmation(db)
    ledger.reconcile_upgrades(token["rows"], {MOD10: {"total": 2, "ranks": {5: 2}}},
                              token["event_hi"], revision=token["revision"])
    assert _meta_without_upgrade_confirmation(db) == meta_before
    assert ledger.meta_get("stack_reconcile_v1") is None
    assert ledger.stack_reconcile_status() is None


def test_update_of_one_ref_keeps_other_rank_rows_and_all_foreign_tables(tmp_path, catalog_path):
    db, ledger, _clock = _make(tmp_path, catalog_path)
    _seed(db, ledger, upgrades={MOD10: 2, ARC5: 1, MOD3: 4},
          levels={MOD10: {5: 2}, ARC5: {5: 1}, MOD3: {0: 4}},
          stacks={STACK_REF: 3}, equip={EQUIP_REF: 1})
    before = _dump(db)
    token = ledger.upgrade_reconcile_token()
    res = ledger.reconcile_upgrades(token["rows"], {ARC5: {"total": 2, "ranks": {0: 1, 5: 1}}},
                                    token["event_hi"], revision=token["revision"])
    assert res["checked_count"] == 3 and res["changed_count"] == 1
    after = _dump(db)
    assert _rank_rows(db) == [(MOD3, 0, 4), (ARC5, 0, 1), (ARC5, 5, 1), (MOD10, 5, 2)]
    assert ledger.state()["upgrade"] == {MOD10: 2, ARC5: 2, MOD3: 4}
    # every foreign table / other section row is byte-for-byte unchanged
    assert after["plat"] == before["plat"] and after["balance"] == before["balance"]
    assert after["inventory"] == before["inventory"]
    assert after["wf_tables"] == before["wf_tables"]
    assert after["user_version"] == before["user_version"]
    b = [r for r in before["state"] if not (r["section"] == "upgrade" and r["ref"] == ARC5)]
    a = [r for r in after["state"] if not (r["section"] == "upgrade" and r["ref"] == ARC5)]
    assert a == b
    # pending / pending_count / mastery / equip / scalar snapshot rows specifically intact
    st = ledger.state()
    assert st["pending"] == {"/Lotus/Recipe/Gun": 111}
    assert st["pending_count"] == {"/Lotus/Recipe/Gun": 2}
    assert st["stack"] == {STACK_REF: 3}
    assert st["equip"] == {EQUIP_REF: 1}
    assert st["mastery"] == {"/Lotus/Mastery/Excalibur": 100}
    assert ledger.meta_get("credits") == 500 and ledger.meta_get("ducats") == 30
    assert ledger.meta_get("endo") == 5 and ledger.meta_get("mastery_xp") == 9
    assert ledger.meta_get("player_level") == 3 and ledger.meta_get("avatar_id") == "avatar-a"
    assert ledger.wallet_state()["amount"] == 20
