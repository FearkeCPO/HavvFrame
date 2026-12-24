"""Stage 9: manual upgrade/ranks reconciliation — controller + offscreen UI tests (no network)."""
from __future__ import annotations

import gc
import sqlite3
import weakref

import pytest

from havvframe.app import HavvFrameApp
from havvframe.core.config import AppConfig
from havvframe.core.models import InventorySnapshot
from havvframe.inventory.ledger import UPGRADE_RECONCILE_MAX_QTY
from havvframe.ui.data import arcane_cells, inventory_rows

MOD10 = "/Lotus/Upgrades/Mods/Warframe/DualStat/CorruptedPowerEfficiencyWarframe"  # cap 10
MOD3 = "/Lotus/Powersuits/Loki/DisarmAugmentCard"  # cap 3
ARC5 = "/Lotus/Upgrades/CosmeticEnhancers/Defensive/InstantShieldOnDamage"  # cap 5
ARC3 = "/Lotus/Upgrades/CosmeticEnhancers/OperatorAmps/IncreasedCriticalDamageOnCriticalStrike"
MOD_NULL = "/Lotus/Upgrades/Mods/Warframe/AvatarTimeLimitIncreaseMod"  # cap NULL
RIVEN = "/Lotus/Upgrades/Mods/Randomized/LotusModularPistolRandomModRare"  # cap NULL
PRIME_PART = "/Lotus/Powersuits/AntiMatter/MolecularPrimeAugmentCard"  # not rankable


def _app(mode: str = "ledgerx") -> HavvFrameApp:
    cfg = AppConfig(inventory_mode=mode)
    cfg.overlay_enabled = False
    return HavvFrameApp(cfg, create_overlay=False)


@pytest.fixture
def app(temp_data_dir):
    instance = _app("ledgerx")
    yield instance
    try:
        instance.shutdown()
    except Exception:  # noqa: BLE001
        pass


def _seed(app: HavvFrameApp, upgrades: dict[str, int], levels: dict | None = None,
          stacks: dict[str, int] | None = None) -> None:
    app.ledger.clear()
    snap = InventorySnapshot()
    snap.upgrades = {str(k): int(v) for k, v in upgrades.items()}
    snap.upgrade_levels = None if levels is None else {
        str(k): {int(r): int(q) for r, q in v.items()} for k, v in levels.items()
    }
    snap.stacks = {str(k): int(v) for k, v in (stacks or {}).items()}
    snap.platinum = 11
    snap.credits = 100
    app.ledger.apply_snapshot(snap, "seed", ts=10.0)
    app._apply_inventory_view()


def _catalog(app: HavvFrameApp, ref: str) -> dict:
    row = app.db.query_one(
        "SELECT id, slug, game_ref, ru_name, en_name, category, max_rank, tags_json FROM items "
        "WHERE game_ref = ? LIMIT 1",
        (ref,),
    )
    assert row is not None, ref
    return dict(row)


def _new_events(app: HavvFrameApp) -> list[dict]:
    return [dict(r) for r in app.db.query(
        "SELECT section, ref, delta, reason, source, resolved, rank, detail FROM ledger_events "
        "WHERE source = 'manual_reconcile' ORDER BY id"
    )]


def _count_events(app: HavvFrameApp) -> int:
    return int(app.db.query_one("SELECT COUNT(*) AS n FROM ledger_events")["n"])


def _ranks(app: HavvFrameApp) -> list[tuple[str, int, int]]:
    return [(str(r["ref"]), int(r["rank"]), int(r["qty"])) for r in app.db.query(
        "SELECT ref, rank, qty FROM ledger_upgrade_ranks ORDER BY ref, rank"
    )]


def _flush_deletes(qapp):
    from PySide6.QtCore import QCoreApplication, QEvent

    qapp.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()


# --------------------------------------------------------------------------- controller
def test_controller_open_commit_updates_read_model_arcane_cells_marks_limit_and_status(app):
    arc = _catalog(app, ARC5)
    mod = _catalog(app, MOD3)
    _seed(app, {ARC5: 3, MOD3: 2}, {ARC5: {0: 1, 5: 2}, MOD3: {3: 2}})
    opened = app.upgrade_reconcile_open()
    assert opened and opened["ok"] is True
    token = opened["token"]
    assert token["rows"] == {
        ARC5: {"total": 3, "ranks": {0: 1, 5: 2}},
        MOD3: {"total": 2, "ranks": {3: 2}},
    }
    assert isinstance(token["event_hi"], int) and isinstance(token["revision"], int)
    rows = {r["ref"]: r for r in opened["rows"]}
    assert rows[ARC5]["total"] == 3 and rows[ARC5]["known"] is True
    assert rows[ARC5]["ranks"] == {0: 1, 5: 2}
    assert rows[ARC5]["max_rank"] == 5 and rows[ARC5]["editable"] is True
    assert rows[ARC5]["name"] == arc["ru_name"]
    assert rows[ARC5]["category"] == arc["category"]
    assert rows[ARC5]["en_name"] == arc["en_name"]
    assert rows[MOD3]["max_rank"] == 3 and rows[MOD3]["name"] == mod["ru_name"]

    result = app.upgrade_reconcile_commit(
        token,
        {
            ARC5: {"total": 3, "ranks": {0: 2, 5: 1}},
            MOD3: {"total": 2, "ranks": {0: 1, 3: 1}},
        },
    )
    assert result["ok"] is True and result["conflict"] is False
    assert result["checked_count"] == 2 and result["changed_count"] == 2
    assert result["confirmed_at"] > 0
    assert app.ledger.state()["upgrade"] == {ARC5: 3, MOD3: 2}
    assert _ranks(app) == [(MOD3, 0, 1), (MOD3, 3, 1), (ARC5, 0, 2), (ARC5, 5, 1)]

    # read model: arcane cells are rank-aware again
    arc_rows = {r["game_ref"]: r for r in inventory_rows(app.db, "arcanes", mode="ledgerx")}
    row = arc_rows[ARC5]
    assert row["ranks_known"] is True and row["ranks"] == {0: 2, 5: 1} and row["count"] == 3
    cells = {c["rank"]: c for c in arcane_cells([row])}
    assert cells[0]["count"] == 2 and cells[5]["count"] == 1
    assert cells[5]["is_maxed"] is True and cells[0]["is_maxed"] is False
    mod_rows = {r["game_ref"]: r for r in inventory_rows(app.db, "mods", mode="ledgerx")}
    assert mod_rows[MOD3]["ranks_known"] is True
    assert mod_rows[MOD3]["ranks"] == {0: 1, 3: 1}

    # marks, snapshot and the rank-exact sale limit follow the committed book
    assert app.snapshot.upgrade_levels[ARC5] == {0: 2, 5: 1}
    marks = app.inventory.marks_for_item(arc["id"])
    assert marks.owned is True and marks.owned_count == 3
    assert app._sellable_quantity(arc["id"], 0) == 2
    assert app._sellable_quantity(arc["id"], 5) == 1
    assert app._sellable_quantity(arc["id"], 3) == 0

    st = app.ledger_status()
    rec = st["upgrade_reconcile"]
    assert rec is not None
    assert rec["scope"] == "upgrade_ranks" and rec["source"] == "manual_reconcile"
    assert rec["checked_count"] == 2 and rec["changed_count"] == 2
    assert rec["confirmed_at"] == result["confirmed_at"]
    meta = app.ledger.meta_get("upgrade_reconcile_v1")
    assert meta["scope"] == "upgrade_ranks" and meta["source"] == "manual_reconcile"
    assert meta["checked_count"] == 2 and meta["changed_count"] == 2
    assert meta["session_id"] == token["session_id"]
    assert "complete" not in meta and "stack" not in meta
    # stack confirmation stays separate and absent
    assert st["stack_reconcile"] is None
    assert app.ledger.meta_get("stack_reconcile_v1") is None

    # the token was consumed: replaying it is refused and changes nothing
    again = app.upgrade_reconcile_commit(token, {ARC5: {"total": 3, "ranks": {5: 3}}})
    assert again["ok"] is False and again["conflict"] is True
    assert app.ledger.state()["upgrade"] == {ARC5: 3, MOD3: 2}
    assert _ranks(app) == [(MOD3, 0, 1), (MOD3, 3, 1), (ARC5, 0, 2), (ARC5, 5, 1)]


def test_controller_search_rankable_only_ru_en_and_mode_gate(app):
    mod = _catalog(app, MOD10)
    for query in (mod["ru_name"][:4], mod["ru_name"][:4].lower(),
                  mod["en_name"][:4], mod["en_name"][:4].lower()):
        results = app.upgrade_reconcile_search(query, limit=50)
        hits = [r for r in results if r["ref"] == MOD10]
        assert hits, query
        assert hits[0]["name"] == mod["ru_name"]
        assert hits[0]["en_name"] == mod["en_name"]
        assert hits[0]["category"] == mod["category"]
        assert hits[0]["max_rank"] == 10
    assert app.upgrade_reconcile_search("k") == []
    assert app.upgrade_reconcile_search("") == []

    # every returned item is rankable with a real catalog max_rank (never guessed)
    for query in (mod["ru_name"][:2], mod["en_name"][:2], "мистич", "arcane"):
        results = app.upgrade_reconcile_search(query, limit=80)
        for r in results:
            cat = _catalog(app, r["ref"])
            assert isinstance(r["max_rank"], int) and r["max_rank"] > 0
            assert r["max_rank"] == cat["max_rank"]
            assert cat["category"] in ("mod", "riven") or (
                "cosmeticenhancers" in r["ref"].lower() or '"arcane_enhancement"' in cat["tags_json"]
            )
            # a riven (category=riven, max_rank NULL) can never pass the cap
            if cat["category"] == "riven" or cat["max_rank"] is None:
                raise AssertionError(r)

    # riven / prime part / mod with NULL cap are excluded from search results
    excluded = [RIVEN, PRIME_PART, MOD_NULL]
    for ref in excluded:
        row = _catalog(app, ref)
        needle = (row["ru_name"] or row["en_name"] or "")[:4]
        if len(needle) >= 2:
            ids = {r["ref"] for r in app.upgrade_reconcile_search(needle, limit=200)}
            assert ref not in ids, (ref, needle)
    # a broad query never returns a prime part or a NULL-max_rank item
    wide = app.upgrade_reconcile_search("a", limit=100)
    assert wide == []
    for query in ("an", "ar", "mo", "ре"):
        for r in app.upgrade_reconcile_search(query, limit=200):
            assert r["ref"] not in excluded
            assert _catalog(app, r["ref"])["max_rank"] is not None

    app.set_inventory_mode("alecaframe")
    assert app.upgrade_reconcile_search(mod["en_name"][:4]) == []
    assert app.upgrade_reconcile_open() is None
    app.set_inventory_mode("ledgerx")


def test_controller_conflict_is_atomic_and_new_token_succeeds(app):
    _seed(app, {ARC5: 2}, {ARC5: {5: 2}}, stacks={"/Lotus/Types/Items/MiscItems/Kuva": 4})
    opened = app.upgrade_reconcile_open()
    token = opened["token"]
    events_before = _count_events(app)
    assert app.ledger.add_event("upgrade", ARC5, 1, "reward", "ee_log", rank=5) is True
    state_after = app.ledger.state()
    events_after = _count_events(app)
    assert events_after == events_before + 1

    conflict = app.upgrade_reconcile_commit(token, {ARC5: {"total": 4, "ranks": {5: 4}}})
    assert conflict["ok"] is False and conflict["conflict"] is True
    assert conflict["error"]
    assert app.ledger.state() == state_after
    assert _count_events(app) == events_after
    assert app.ledger.meta_get("upgrade_reconcile_v1") is None
    # a second attempt with the same token never reaches the core (single-use session)
    retry = app.upgrade_reconcile_commit(token, {ARC5: {"total": 4, "ranks": {5: 4}}})
    assert retry["ok"] is False and retry["conflict"] is True
    assert app.ledger.state() == state_after

    reopened = app.upgrade_reconcile_open()
    assert reopened["ok"] is True
    assert reopened["token"]["rows"][ARC5] == {"total": 3, "ranks": {5: 3}}
    assert reopened["token"]["event_hi"] > token["event_hi"]
    assert reopened["token"]["revision"] > token["revision"]
    assert reopened["token"]["session_id"] != token["session_id"]
    final = app.upgrade_reconcile_commit(reopened["token"], {ARC5: {"total": 4, "ranks": {5: 4}}})
    assert final["ok"] is True and final["changed_count"] == 1
    assert app.ledger.state()["upgrade"][ARC5] == 4
    assert _ranks(app) == [(ARC5, 5, 4)]
    # only the reconcile event is attributed to the manual baseline (+1 reward is separate)
    manual = _new_events(app)
    assert [(e["ref"], e["rank"], e["delta"]) for e in manual] == [(ARC5, 5, 1)]
    rec = app.ledger_status()["upgrade_reconcile"]
    assert rec["checked_count"] == 1 and rec["changed_count"] == 1


def test_controller_silent_same_total_snapshot_invalidates_token_and_unknown_learns(app):
    _seed(app, {ARC3: 4}, None)
    opened = app.upgrade_reconcile_open()
    token = opened["token"]
    assert token["rows"][ARC3]["ranks"] is None
    events_before = _count_events(app)
    # an event-less unknown→known same-total snapshot arrives while the dialog is open
    app.ledger.apply_snapshot(
        _full_snapshot({ARC3: 4}, {ARC3: {0: 1, 3: 3}}), "snap", ts=20.0
    )
    assert _count_events(app) == events_before
    assert app.ledger.upgrade_reconcile_token()["event_hi"] == token["event_hi"]  # no new events
    conflict = app.upgrade_reconcile_commit(token, {ARC3: {"total": 4, "ranks": {0: 1, 3: 3}}})
    assert conflict["ok"] is False and conflict["conflict"] is True
    assert app.ledger.meta_get("upgrade_reconcile_v1") is None
    assert app.ledger.state()["upgrade"] == {ARC3: 4}
    assert _ranks(app) == [(ARC3, 0, 1), (ARC3, 3, 3)]


def _full_snapshot(upgrades, levels, *, stacks=None) -> InventorySnapshot:
    snap = InventorySnapshot()
    snap.upgrades = dict(upgrades)
    snap.upgrade_levels = None if levels is None else {k: dict(v) for k, v in levels.items()}
    snap.stacks = dict(stacks or {})
    snap.platinum = 11
    snap.credits = 100
    return snap


def test_manual_and_snapshot_never_set_upgrade_confirmation_but_old_stack_works(app):
    _seed(app, {ARC5: 2}, {ARC5: {5: 2}}, stacks={"/Lotus/Types/Items/MiscItems/Kuva": 2})
    # ordinary ledger writes never create the upgrade confirmation
    assert app.ledger.add_event("upgrade", ARC5, 1, "reward", "ee_log", rank=5) is True
    assert app.ledger.add_event("upgrade", ARC5, -1, "sale", "wf_sale", rank=5) is True
    assert app.ledger.set_qty(ARC5, 2, section="upgrade") is True
    app.ledger.apply_snapshot(_full_snapshot({ARC5: 2}, {ARC5: {5: 2}},
                                              stacks={"/Lotus/Types/Items/MiscItems/Kuva": 2}),
                              "snap", ts=30.0)
    assert app.ledger.upgrade_reconcile_status() is None
    assert app.ledger_status()["upgrade_reconcile"] is None
    # the old stack confirmation path still works and is separate
    st_open = app.stack_reconcile_open()
    st = app.stack_reconcile_commit(st_open["token"], {"/Lotus/Types/Items/MiscItems/Kuva": 5})
    assert st["ok"] is True
    assert app.ledger_status()["stack_reconcile"] is not None
    assert app.ledger_status()["upgrade_reconcile"] is None
    # and the upgrade confirmation does not overwrite the stack one
    up = app.upgrade_reconcile_open()
    assert app.upgrade_reconcile_commit(up["token"], {ARC5: {"total": 2, "ranks": {5: 2}}})["ok"]
    assert app.ledger_status()["stack_reconcile"] is not None
    assert app.ledger_status()["upgrade_reconcile"] is not None


def test_app_clear_ledger_invalidates_both_sessions_and_keeps_epoch_growing(app):
    STACK_REF = "/Lotus/Types/Items/MiscItems/Kuva"
    _seed(app, {ARC5: 2}, {ARC5: {5: 2}}, stacks={STACK_REF: 2})
    up = app.upgrade_reconcile_open()
    st = app.stack_reconcile_open()
    assert up and up["ok"] and st and st["ok"]
    assert app._upgrade_reconcile_session == up["session_id"]
    assert app._stack_reconcile_session == st["session_id"]
    old_up_epoch = up["token"]["revision"]
    assert app.clear_ledger() is True
    assert app._upgrade_reconcile_session is None
    assert app._stack_reconcile_session is None
    assert app.ledger._revision() > old_up_epoch
    assert app.ledger.state()["upgrade"] == {} and app.ledger.state()["stack"] == {}
    assert app.ledger.meta_get("upgrade_reconcile_v1") is None
    assert app.ledger.meta_get("stack_reconcile_v1") is None
    # old sessions / tokens can never write into the cleared book
    up_refused = app.upgrade_reconcile_commit(
        up["token"], {ARC5: {"total": 3, "ranks": {5: 3}}}
    )
    st_refused = app.stack_reconcile_commit(st["token"], {STACK_REF: 5})
    assert up_refused["ok"] is False and up_refused["conflict"] is True
    assert st_refused["ok"] is False and st_refused["conflict"] is True
    assert app.ledger.state()["upgrade"] == {} and app.ledger.state()["stack"] == {}
    assert _count_events(app) == 0
    # a fresh token after clear has the higher epoch and works
    fresh = app.upgrade_reconcile_open()
    assert fresh and fresh["ok"] is True
    assert fresh["token"]["revision"] > old_up_epoch
    res = app.upgrade_reconcile_commit(fresh["token"], {ARC5: {"total": 2, "ranks": {5: 2}}})
    assert res["ok"] is True and res["changed_count"] == 1
    assert app.ledger.state()["upgrade"] == {ARC5: 2}


def test_app_stack_token_from_empty_book_cannot_reuse_after_clear(app):
    """The stack token now also carries the shared epoch (app-level commit passes it)."""
    STACK_REF = "/Lotus/Types/Items/MiscItems/Kuva"
    _seed(app, {}, None)
    st = app.stack_reconcile_open()
    assert st and st["ok"] is True
    assert st["token"]["rows"] == {} and st["token"]["event_hi"] == 0
    # an unrelated upgrade-only snapshot + clear: the stack section stays empty
    app.ledger.apply_snapshot(_full_snapshot({ARC5: 1}, None), "snap", ts=20.0)
    assert app.clear_ledger() is True
    assert app.ledger.state()["stack"] == {}
    refused = app.stack_reconcile_commit(st["token"], {STACK_REF: 1})
    assert refused["ok"] is False and refused["conflict"] is True
    assert app.ledger.state()["stack"] == {}
    assert app.ledger.meta_get("stack_reconcile_v1") is None
    # fresh stack token after clear sees the new epoch and commits normally
    fresh = app.stack_reconcile_open()
    assert fresh and fresh["ok"] is True
    assert fresh["token"]["epoch"] > st["token"]["epoch"]
    assert app.stack_reconcile_commit(fresh["token"], {STACK_REF: 1})["ok"] is True
    assert app.ledger.state()["stack"] == {STACK_REF: 1}


# --------------------------------------------------------------------------- UI: dialog basics
def test_dialog_lists_positive_rows_known_unknown_readonly_and_filter(qapp, app):
    from havvframe.ui.upgrade_reconcile_dialog import UpgradeReconcileDialog

    _seed(app, {ARC5: 2, ARC3: 3, MOD_NULL: 1, RIVEN: 1, PRIME_PART: 2},
          {ARC5: {5: 2}})
    dlg = UpgradeReconcileDialog(app)
    try:
        assert dlg._token is not None
        assert dlg._table.rowCount() == 5  # every positive upgrade ref, no empty ones
        info = dlg._row_info[ARC5]
        assert info["editable"] is True and info["mode"] == "ranks"
        assert info["base_total"] == 2 and info["base_ranks"] == {5: 2}
        assert info["max_rank"] == 5 and info["name"] == _catalog(app, ARC5)["ru_name"]
        dlg._select_ref(ARC5)
        assert set(dlg._rank_spins) == {0, 1, 2, 3, 4, 5}
        assert dlg._rank_spins[5].value() == 2 and dlg._rank_spins[0].value() == 0
        for rank, spin in dlg._rank_spins.items():
            assert spin.minimum() == 0 and spin.maximum() == UPGRADE_RECONCILE_MAX_QTY
        assert info["category"] == _catalog(app, ARC5)["category"]
        assert dlg._table.item(info["row"], UpgradeReconcileDialog._COL_MAX).text() == "5"

        # unknown distribution is an explicit mode, NOT a row of zeros
        unknown = dlg._row_info[ARC3]
        assert unknown["editable"] is True and unknown["mode"] == "unknown"
        assert unknown["ranks"] == {} and unknown["total"] == 3
        assert unknown["base_ranks"] is None
        dlg._select_ref(ARC3)
        assert dlg._rank_spins == {}  # no zero spinboxes for unknown
        assert dlg._rank_container.isHidden() is True
        assert "неизвестно" in dlg._table.item(unknown["row"], 4).text().lower()

        # read-only: mod with NULL max_rank, riven, non-rankable prime part
        for ref in (MOD_NULL, RIVEN, PRIME_PART):
            ro = dlg._row_info[ref]
            assert ro["editable"] is False and ro["readonly_reason"]
            assert ro["mode"] == "unknown"
        assert "неизвестен" in dlg._row_info[MOD_NULL]["readonly_reason"].lower()
        assert "неизвестен" in dlg._row_info[RIVEN]["readonly_reason"].lower()
        assert "не мод/аркан" in dlg._row_info[PRIME_PART]["readonly_reason"].lower()
        ro_row = dlg._row_info[RIVEN]["row"]
        assert dlg._table.item(ro_row, UpgradeReconcileDialog._COL_MAX).text() == "неизвестен"
        # read-only rows never become targets
        assert dlg._targets() == {}

        # filter by name (case-insensitive), ref and category
        name = dlg._row_info[ARC5]["name"]
        dlg._filter_edit.setText(name.upper())
        assert not dlg._table.isRowHidden(info["row"])
        assert dlg._table.isRowHidden(dlg._row_info[ARC3]["row"])
        dlg._filter_edit.setText("instantshieldondamage")
        assert not dlg._table.isRowHidden(info["row"])
        assert dlg._table.isRowHidden(dlg._row_info[ARC3]["row"])
        dlg._filter_edit.setText(dlg._row_info[ARC3]["category"] or "other")
        assert not dlg._table.isRowHidden(dlg._row_info[ARC3]["row"])
        dlg._filter_edit.setText("")
        assert not dlg._table.isRowHidden(info["row"])
        assert not dlg._table.isRowHidden(dlg._row_info[ARC3]["row"])
    finally:
        dlg.reject()
        dlg.deleteLater()
        qapp.processEvents()


def test_dialog_unknown_apply_without_ranks_keeps_it_unknown(qapp, app):
    from havvframe.ui.upgrade_reconcile_dialog import UpgradeReconcileDialog

    _seed(app, {ARC3: 4}, None)
    events_before = _count_events(app)
    dlg = UpgradeReconcileDialog(app)
    try:
        info = dlg._row_info[ARC3]
        assert info["mode"] == "unknown" and info["ranks"] == {}
        assert dlg._targets() == {}  # an untouched unknown row is not sent at all
        assert "Изменено: 0" in dlg._counters_label.text()
        assert "Проверено в книге: 1" in dlg._counters_label.text()
        dlg._btn_apply.click()
        assert dlg.result() == 1
        assert app.ledger.state()["upgrade"] == {ARC3: 4}
        assert _ranks(app) == []  # no rank0 distribution was invented
        assert _count_events(app) == events_before
        rec = app.ledger_status()["upgrade_reconcile"]
        assert rec["checked_count"] == 1 and rec["changed_count"] == 0
        assert app.ledger.to_snapshot().upgrade_levels == {}
    finally:
        dlg.deleteLater()
        qapp.processEvents()
    # reopening still shows unknown (not zeros)
    dlg2 = UpgradeReconcileDialog(app)
    try:
        assert dlg2._row_info[ARC3]["mode"] == "unknown"
        assert dlg2._row_info[ARC3]["ranks"] == {}
    finally:
        dlg2.reject()
        dlg2.deleteLater()
        qapp.processEvents()


def test_dialog_known_edit_sum_validation_blocks_apply_then_applies(qapp, app):
    from havvframe.ui.upgrade_reconcile_dialog import UpgradeReconcileDialog

    _seed(app, {MOD3: 2}, {MOD3: {0: 1, 3: 1}})
    dlg = UpgradeReconcileDialog(app)
    try:
        dlg._select_ref(MOD3)
        info = dlg._row_info[MOD3]
        assert info["mode"] == "ranks" and set(dlg._rank_spins) == {0, 1, 2, 3}
        assert dlg._rank_spins[0].value() == 1 and dlg._rank_spins[3].value() == 1
        assert dlg._total_spin.value() == 2
        assert dlg._validation_label.isHidden() is True
        # edit only the total: sum mismatch is shown and blocks applying
        dlg._total_spin.setValue(5)
        assert not dlg._validation_label.isHidden()
        assert "Сумма по рангам 2 не равна итогу 5" in dlg._validation_label.text()
        dlg._btn_apply.click()
        assert dlg.result() != 1
        assert not dlg._error_label.isHidden()
        assert "Сумма по рангам" in dlg._error_label.text()
        assert dlg._token is not None  # token stays valid for corrections
        assert app.ledger.state()["upgrade"] == {MOD3: 2}
        assert _ranks(app) == [(MOD3, 0, 1), (MOD3, 3, 1)]
        assert _new_events(app) == []
        # fix the buckets so that the sum equals the total
        dlg._rank_spins[0].setValue(2)
        dlg._rank_spins[3].setValue(3)
        assert dlg._validation_label.isHidden() is True
        assert "Сумма по рангам: 5 · Итог: 5" in dlg._sum_label.text()
        assert "Изменено: 1" in dlg._counters_label.text()
        dlg._btn_apply.click()
        assert dlg.result() == 1
        assert app.ledger.state()["upgrade"] == {MOD3: 5}
        assert _ranks(app) == [(MOD3, 0, 2), (MOD3, 3, 3)]
        manual = _new_events(app)
        assert sorted((e["rank"], e["delta"]) for e in manual) == [(0, 1), (3, 2)]
        assert all(e["ref"] == MOD3 and e["resolved"] == 1 and e["reason"] == "manual" for e in manual)
    finally:
        dlg.deleteLater()
        qapp.processEvents()


def test_dialog_unknown_explicit_ranks_mode_requires_matching_sum_and_learns_silently(qapp, app):
    from havvframe.ui.upgrade_reconcile_dialog import UpgradeReconcileDialog

    _seed(app, {ARC3: 4}, None)
    events_before = _count_events(app)
    dlg = UpgradeReconcileDialog(app)
    try:
        info = dlg._row_info[ARC3]
        assert info["mode"] == "unknown" and not dlg._rank_spins
        dlg._btn_mode_ranks.click()
        assert info["mode"] == "ranks"
        assert set(dlg._rank_spins) == {0, 1, 2, 3}  # cap 3 from the catalog
        assert all(spin.value() == 0 for spin in dlg._rank_spins.values())
        assert not dlg._validation_label.isHidden()
        assert "Сумма по рангам 0 не равна итогу 4" in dlg._validation_label.text()
        # applying now must not learn a false rank0 distribution
        dlg._btn_apply.click()
        assert dlg.result() != 1
        assert _ranks(app) == []
        assert _count_events(app) == events_before
        assert app.ledger.state()["upgrade"] == {ARC3: 4}
        # enter the real distribution (same total) -> buckets learned without events
        dlg._rank_spins[0].setValue(1)
        dlg._rank_spins[3].setValue(3)
        assert dlg._validation_label.isHidden() is True
        dlg._btn_apply.click()
        assert dlg.result() == 1
        assert app.ledger.state()["upgrade"] == {ARC3: 4}
        assert _ranks(app) == [(ARC3, 0, 1), (ARC3, 3, 3)]
        assert _count_events(app) == events_before  # no fictitious drop/reward events
        assert _new_events(app) == []
        rec = app.ledger_status()["upgrade_reconcile"]
        assert rec["checked_count"] == 1 and rec["changed_count"] == 1
    finally:
        dlg.deleteLater()
        qapp.processEvents()


def test_dialog_known_to_unknown_keeps_total_without_events_and_zero_total_deletes(qapp, app):
    from havvframe.ui.upgrade_reconcile_dialog import UpgradeReconcileDialog

    _seed(app, {ARC5: 2}, {ARC5: {5: 2}})
    events_before = _count_events(app)
    dlg = UpgradeReconcileDialog(app)
    try:
        dlg._select_ref(ARC5)
        dlg._btn_mode_unknown.click()
        assert dlg._row_info[ARC5]["mode"] == "unknown"
        assert dlg._rank_container.isHidden() is True
        assert dlg._total_spin.value() == 2
        dlg._btn_apply.click()
        assert dlg.result() == 1
        assert app.ledger.state()["upgrade"] == {ARC5: 2}
        assert _ranks(app) == []
        assert _count_events(app) == events_before
        rec = app.ledger_status()["upgrade_reconcile"]
        assert rec["changed_count"] == 1
    finally:
        dlg.deleteLater()
        qapp.processEvents()
    # the row is now unknown; setting its total to 0 removes it with one rank-less event
    dlg2 = UpgradeReconcileDialog(app)
    try:
        info = dlg2._row_info[ARC5]
        assert info["mode"] == "unknown"
        dlg2._select_ref(ARC5)
        dlg2._total_spin.setValue(0)
        assert "Изменено: 1" in dlg2._counters_label.text()
        assert dlg2._targets() == {ARC5: {"total": 0, "ranks": None}}
        dlg2._btn_apply.click()
        assert dlg2.result() == 1
        assert ARC5 not in app.ledger.state()["upgrade"]
        manual = _new_events(app)
        assert [(e["ref"], e["rank"], e["delta"]) for e in manual] == [(ARC5, None, -2)]
    finally:
        dlg2.deleteLater()
        qapp.processEvents()


def test_dialog_known_all_ranks_zero_deletes_ref_with_per_rank_events(qapp, app):
    from havvframe.ui.upgrade_reconcile_dialog import UpgradeReconcileDialog

    _seed(app, {MOD3: 2, ARC5: 1}, {MOD3: {0: 2}, ARC5: {5: 1}})
    dlg = UpgradeReconcileDialog(app)
    try:
        dlg._select_ref(MOD3)
        dlg._rank_spins[0].setValue(0)
        dlg._total_spin.setValue(0)
        assert dlg._validation_label.isHidden() is True
        assert "Изменено: 1" in dlg._counters_label.text()
        dlg._btn_apply.click()
        assert dlg.result() == 1
        assert MOD3 not in app.ledger.state()["upgrade"]
        assert ARC5 in app.ledger.state()["upgrade"]
        manual = _new_events(app)
        assert [(e["ref"], e["rank"], e["delta"]) for e in manual] == [(MOD3, 0, -2)]
        assert all(e["resolved"] == 1 for e in manual)
    finally:
        dlg.deleteLater()
        qapp.processEvents()


def test_dialog_catalog_search_ru_en_adds_only_rankable_with_cap_and_applies(qapp, app):
    from PySide6.QtCore import Qt

    from havvframe.ui.upgrade_reconcile_dialog import UpgradeReconcileDialog

    mod = _catalog(app, MOD10)
    _seed(app, {ARC5: 2}, {ARC5: {5: 2}})
    dlg = UpgradeReconcileDialog(app)
    try:
        dlg._catalog_edit.setText(mod["ru_name"][:4].lower())
        assert dlg._catalog_list.count() >= 1
        assert not dlg._catalog_list.isHidden()
        labels = [dlg._catalog_list.item(i).text() for i in range(dlg._catalog_list.count())]
        assert any(mod["ru_name"] in t for t in labels)
        assert any(mod["category"] in t for t in labels)
        assert any("макс. ранг 10" in t for t in labels)
        target_row = None
        for i in range(dlg._catalog_list.count()):
            data = dlg._catalog_list.item(i).data(Qt.ItemDataRole.UserRole)
            if isinstance(data, dict) and data.get("ref") == MOD10:
                target_row = i
                break
        assert target_row is not None
        dlg._catalog_list.setCurrentRow(target_row)
        assert dlg._btn_add.isEnabled() is True
        dlg._btn_add.click()
        assert MOD10 in dlg._row_info
        added = dlg._row_info[MOD10]
        assert added["new"] is True and added["base_total"] == 0 and added["base_ranks"] is None
        assert added["mode"] == "unknown" and added["editable"] is True
        assert added["max_rank"] == 10
        assert "Новых: 1" in dlg._counters_label.text()
        assert "неизвестно" in dlg._table.item(added["row"], 4).text().lower()
        assert dlg._targets() == {}  # adding with no quantities changes nothing
        # the same item found by EN never duplicates a row
        dlg._catalog_edit.setText(mod["en_name"][:4].lower())
        assert dlg._catalog_list.count() >= 1
        for i in range(dlg._catalog_list.count()):
            data = dlg._catalog_list.item(i).data(Qt.ItemDataRole.UserRole)
            if isinstance(data, dict) and data.get("ref") == MOD10:
                dlg._catalog_list.setCurrentRow(i)
                break
        dlg._btn_add.click()
        assert dlg._table.rowCount() == 2
        # any accidental rank outside the cap cannot be produced: the spin max is 10
        dlg._select_ref(MOD10)
        dlg._total_spin.setValue(3)
        dlg._btn_mode_ranks.click()
        assert set(dlg._rank_spins) == set(range(11))  # one spin per catalog rank 0..10
        assert all(
            spin.maximum() == UPGRADE_RECONCILE_MAX_QTY for spin in dlg._rank_spins.values()
        )
        assert "Сумма по рангам 0 не равна итогу 3" in dlg._validation_label.text()
        dlg._rank_spins[5].setValue(1)
        dlg._rank_spins[10].setValue(2)
        assert dlg._validation_label.isHidden() is True
        dlg._btn_apply.click()
        assert dlg.result() == 1
        assert app.ledger.state()["upgrade"] == {ARC5: 2, MOD10: 3}
        assert _ranks(app) == [(ARC5, 5, 2), (MOD10, 5, 1), (MOD10, 10, 2)]
        manual = _new_events(app)
        assert [(e["ref"], e["rank"], e["delta"]) for e in manual] == [
            (MOD10, 5, 1), (MOD10, 10, 2)
        ]
        rows = {r["game_ref"]: r for r in inventory_rows(app.db, "mods", mode="ledgerx")}
        assert rows[MOD10]["ranks_known"] is True
        assert rows[MOD10]["ranks"] == {5: 1, 10: 2}
    finally:
        dlg.deleteLater()
        qapp.processEvents()


# --------------------------------------------------------------------------- conflicts / errors / lifecycle
def test_dialog_conflict_preserves_draft_then_refresh_applies(qapp, app):
    from havvframe.ui.upgrade_reconcile_dialog import UpgradeReconcileDialog

    _seed(app, {ARC5: 2}, {ARC5: {5: 2}})
    dlg = UpgradeReconcileDialog(app)
    try:
        old_token = dlg._token
        assert old_token is not None
        dlg._select_ref(ARC5)
        dlg._rank_spins[5].setValue(4)
        dlg._total_spin.setValue(4)
        assert dlg._validation_label.isHidden() is True
        # LedgerX changes underneath the open dialog (a reward arrives)
        assert app.ledger.add_event("upgrade", ARC5, 1, "reward", "ee_log", rank=5) is True
        dlg._btn_apply.click()
        # conflict: dialog stays, draft preserved, message + refresh offered
        assert dlg.result() != 1
        assert dlg._conflict is True
        assert dlg._token is not None  # kept for display; controller consumed the session
        assert dlg._row_info[ARC5]["ranks"][5] == 4 and dlg._row_info[ARC5]["total"] == 4
        assert dlg._row_info[ARC5]["base_total"] == 2  # base is still the old token's book
        assert not dlg._error_label.isHidden()
        assert "изменился" in dlg._error_label.text()
        assert "обновите" in dlg._error_label.text().lower()
        assert not dlg._btn_refresh.isHidden()
        assert dlg._btn_apply.isEnabled() is False
        assert "Конфликт: да" in dlg._counters_label.text()
        assert _new_events(app) == []
        assert app.ledger.state()["upgrade"][ARC5] == 3
        assert app.ledger.upgrade_reconcile_status() is None

        # explicit refresh gets a new token, keeps the edited draft, re-bases «Было»
        dlg._btn_refresh.click()
        assert dlg._conflict is False
        assert dlg._token is not None and dlg._token["session_id"] != old_token["session_id"]
        assert dlg._token["rows"][ARC5] == {"total": 3, "ranks": {5: 3}}
        info = dlg._row_info[ARC5]
        assert info["mode"] == "ranks" and info["ranks"][5] == 4 and info["total"] == 4
        assert info["base_total"] == 3 and info["base_ranks"] == {5: 3}
        assert dlg._total_spin.value() == 4 and dlg._rank_spins[5].value() == 4
        assert dlg._error_label.isHidden()
        assert dlg._btn_refresh.isHidden()
        assert dlg._btn_apply.isEnabled() is True

        dlg._btn_apply.click()
        assert dlg.result() == 1
        assert app.ledger.state()["upgrade"][ARC5] == 4
        manual = _new_events(app)
        assert [(e["ref"], e["rank"], e["delta"]) for e in manual] == [(ARC5, 5, 1)]
        rec = app.ledger_status()["upgrade_reconcile"]
        assert rec["checked_count"] == 1 and rec["changed_count"] == 1
        # the old token stays rejected after the successful new commit
        res = app.upgrade_reconcile_commit(old_token, {ARC5: {"total": 1, "ranks": {5: 1}}})
        assert res["ok"] is False and res["conflict"] is True
        assert app.ledger.state()["upgrade"][ARC5] == 4
    finally:
        dlg.deleteLater()
        qapp.processEvents()


def test_dialog_refresh_keeps_newly_added_draft_row(qapp, app):
    from PySide6.QtCore import Qt

    from havvframe.ui.upgrade_reconcile_dialog import UpgradeReconcileDialog

    mod = _catalog(app, MOD10)
    _seed(app, {ARC5: 2}, {ARC5: {5: 2}})
    dlg = UpgradeReconcileDialog(app)
    try:
        dlg._catalog_edit.setText(mod["ru_name"][:4])
        assert dlg._catalog_list.count() >= 1
        for i in range(dlg._catalog_list.count()):
            data = dlg._catalog_list.item(i).data(Qt.ItemDataRole.UserRole)
            if isinstance(data, dict) and data.get("ref") == MOD10:
                dlg._catalog_list.setCurrentRow(i)
                break
        dlg._btn_add.click()
        dlg._select_ref(MOD10)
        dlg._total_spin.setValue(3)
        dlg._btn_mode_ranks.click()
        dlg._rank_spins[5].setValue(3)
        # the book changes: the new draft row is not in the book yet
        app.ledger.add_event("upgrade", ARC5, 1, "reward", "ee_log", rank=5)
        dlg._btn_apply.click()
        assert dlg._conflict is True and dlg.result() != 1
        dlg._btn_refresh.click()
        assert dlg._conflict is False and dlg._btn_apply.isEnabled()
        info = dlg._row_info[MOD10]
        assert info["new"] is True and info["base_total"] == 0
        assert info["mode"] == "ranks" and info["total"] == 3
        assert info["ranks"] == {5: 3}
        dlg._btn_apply.click()
        assert dlg.result() == 1
        assert app.ledger.state()["upgrade"][MOD10] == 3
    finally:
        dlg.deleteLater()
        qapp.processEvents()


def test_dialog_rank_bucket_quantity_may_exceed_max_rank_and_survives_refresh(qapp, app):
    """Regression: the catalog cap limits the rank index, not the number of copies."""
    from havvframe.ui.upgrade_reconcile_dialog import UpgradeReconcileDialog

    _seed(app, {ARC5: 8}, {ARC5: {5: 8}})
    dlg = UpgradeReconcileDialog(app)
    try:
        dlg._select_ref(ARC5)
        assert set(dlg._rank_spins) == {0, 1, 2, 3, 4, 5}  # ranks 0..max_rank=5
        assert dlg._rank_spins[5].maximum() == UPGRADE_RECONCILE_MAX_QTY
        assert dlg._rank_spins[5].value() == 8  # 8 copies of the max rank are shown as is
        info = dlg._row_info[ARC5]
        assert info["ranks"] == {5: 8}
        assert dlg._targets() == {}  # untouched bucket is not sent/clamped
        # a conflict + refresh must keep the draft bucket exactly (no min(qty, cap))
        dlg._rank_spins[4].setValue(1)
        dlg._total_spin.setValue(9)
        assert dlg._validation_label.isHidden() is True
        app.ledger.add_event("upgrade", ARC5, -1, "sale", "wf_sale", rank=5)
        dlg._btn_apply.click()
        assert dlg._conflict is True and dlg.result() != 1
        dlg._btn_refresh.click()
        assert dlg._btn_apply.isEnabled() is True
        info = dlg._row_info[ARC5]
        assert info["ranks"] == {4: 1, 5: 8}
        assert info["total"] == 9
        assert info["base_ranks"] == {5: 7}
        assert dlg._rank_spins[5].value() == 8
        dlg._btn_apply.click()
        assert dlg.result() == 1
        assert app.ledger.state()["upgrade"][ARC5] == 9
        assert _ranks(app) == [(ARC5, 4, 1), (ARC5, 5, 8)]
    finally:
        dlg.deleteLater()
        qapp.processEvents()


def test_dialog_db_error_preserves_draft_and_offers_refresh(qapp, app, monkeypatch):
    from havvframe.ui.upgrade_reconcile_dialog import UpgradeReconcileDialog

    _seed(app, {ARC5: 2}, {ARC5: {5: 2}})
    dlg = UpgradeReconcileDialog(app)
    try:
        dlg._select_ref(ARC5)
        dlg._rank_spins[5].setValue(4)
        dlg._total_spin.setValue(4)
        real = app.ledger.reconcile_upgrades

        def boom(*_args, **_kwargs):
            raise sqlite3.OperationalError("simulated I/O error")

        monkeypatch.setattr(app.ledger, "reconcile_upgrades", boom)
        dlg._btn_apply.click()
        assert dlg.result() != 1
        assert dlg._conflict is False
        assert dlg._row_info[ARC5]["ranks"][5] == 4 and dlg._row_info[ARC5]["total"] == 4
        assert dlg._row_info[ARC5]["base_total"] == 2
        assert not dlg._error_label.isHidden()
        assert "Не удалось применить сверку" in dlg._error_label.text()
        assert "OperationalError" in dlg._error_label.text()
        assert "черновик" in dlg._error_label.text().lower()
        assert not dlg._btn_refresh.isHidden()
        assert dlg._btn_apply.isEnabled() is False
        assert "Конфликт: нет" in dlg._counters_label.text()
        assert app.ledger.state()["upgrade"][ARC5] == 2
        assert app.ledger.upgrade_reconcile_status() is None
        assert _new_events(app) == []
        # explicit refresh gets a new token; the draft survives and then commits
        monkeypatch.setattr(app.ledger, "reconcile_upgrades", real)
        dlg._btn_refresh.click()
        assert dlg._btn_apply.isEnabled() is True
        assert dlg._rank_spins[5].value() == 4
        assert dlg._error_label.isHidden()
        dlg._btn_apply.click()
        assert dlg.result() == 1
        assert app.ledger.state()["upgrade"][ARC5] == 4
    finally:
        dlg.deleteLater()
        qapp.processEvents()


def test_dialog_initial_open_failure_offers_refresh(qapp, app, monkeypatch):
    from havvframe.ui.upgrade_reconcile_dialog import UpgradeReconcileDialog

    _seed(app, {ARC5: 2}, {ARC5: {5: 2}})
    real = app.ledger.upgrade_reconcile_token

    def boom():
        raise sqlite3.OperationalError("token read failed")

    monkeypatch.setattr(app.ledger, "upgrade_reconcile_token", boom)
    dlg = UpgradeReconcileDialog(app)
    try:
        assert dlg._token is None
        assert dlg._btn_apply.isEnabled() is False
        assert not dlg._btn_refresh.isHidden()
        assert not dlg._error_label.isHidden()
        monkeypatch.setattr(app.ledger, "upgrade_reconcile_token", real)
        dlg._btn_refresh.click()
        assert dlg._token is not None
        assert dlg._btn_apply.isEnabled() is True
        assert dlg._btn_refresh.isHidden()
        assert dlg._error_label.isHidden()
        assert ARC5 in dlg._row_info
    finally:
        dlg.reject()
        dlg.deleteLater()
        qapp.processEvents()


def test_dialog_cancel_and_close_invalidate_token_and_leave_book_untouched(qapp, app):
    from havvframe.ui.upgrade_reconcile_dialog import UpgradeReconcileDialog

    _seed(app, {ARC5: 2}, {ARC5: {5: 2}})
    before_state = app.ledger.state()
    before_events = app.db.query("SELECT id, ref, delta, source FROM ledger_events ORDER BY id")
    before_meta = app.db.query("SELECT key, value FROM ledger_meta ORDER BY key")
    dlg = UpgradeReconcileDialog(app)
    token = dlg._token
    assert token is not None
    dlg._select_ref(ARC5)
    dlg._rank_spins[5].setValue(3)
    dlg._total_spin.setValue(5)
    dlg._btn_cancel.click()
    assert dlg.result() == 0
    assert dlg._token is None
    res = app.upgrade_reconcile_commit(token, {ARC5: {"total": 5, "ranks": {5: 5}}})
    assert res["ok"] is False and res["conflict"] is True
    assert app.ledger.state() == before_state
    assert app.db.query("SELECT id, ref, delta, source FROM ledger_events ORDER BY id") == before_events
    assert app.db.query("SELECT key, value FROM ledger_meta ORDER BY key") == before_meta
    assert app.ledger.upgrade_reconcile_status() is None
    dlg.deleteLater()
    qapp.processEvents()

    # closing the window (not just cancel) invalidates as well
    dlg2 = UpgradeReconcileDialog(app)
    token2 = dlg2._token
    assert token2 is not None
    dlg2.close()
    assert dlg2._closed is True and dlg2._token is None
    assert app.upgrade_reconcile_commit(token2, {ARC5: {"total": 1, "ranks": {5: 1}}})["ok"] is False
    assert app.ledger.state() == before_state
    dlg2.deleteLater()
    qapp.processEvents()


def test_dialog_closes_and_invalidates_token_on_mode_switch(qapp, app):
    from havvframe.ui.upgrade_reconcile_dialog import UpgradeReconcileDialog

    _seed(app, {ARC5: 2}, {ARC5: {5: 2}})
    dlg = UpgradeReconcileDialog(app)
    token = dlg._token
    dlg._rank_spins[5].setValue(4)
    dlg._total_spin.setValue(4)
    assert token is not None
    app.set_inventory_mode("alecaframe")  # emits inventory_changed
    assert dlg._token is None
    assert dlg._closed is True
    assert dlg.result() == 0
    res = app.upgrade_reconcile_commit(token, {ARC5: {"total": 4, "ranks": {5: 4}}})
    assert res["ok"] is False and res["conflict"] is True
    assert app.ledger.state()["upgrade"][ARC5] == 2
    assert app.ledger.meta_get("upgrade_reconcile_v1") is None
    dlg.deleteLater()
    qapp.processEvents()
    app.set_inventory_mode("ledgerx")


def test_dialog_noop_apply_writes_confirmation_without_events(qapp, app):
    from havvframe.ui.upgrade_reconcile_dialog import UpgradeReconcileDialog

    _seed(app, {ARC5: 2, ARC3: 1}, {ARC5: {5: 2}})
    events_before = _count_events(app)
    dlg = UpgradeReconcileDialog(app)
    try:
        dlg._btn_apply.click()
        assert dlg.result() == 1
        assert _count_events(app) == events_before
        assert app.ledger.state()["upgrade"] == {ARC5: 2, ARC3: 1}
        assert _ranks(app) == [(ARC5, 5, 2)]
        rec = app.ledger_status()["upgrade_reconcile"]
        assert rec["checked_count"] == 2 and rec["changed_count"] == 0
    finally:
        dlg.deleteLater()
        qapp.processEvents()


# --------------------------------------------------------------------------- buttons / settings / lifecycle
def test_inventory_upgrade_button_enabled_only_in_ledgerx(qapp, app):
    from PySide6.QtCore import Qt

    from havvframe.ui.pages_inventory import InventoryPage
    from havvframe.ui.upgrade_reconcile_dialog import UpgradeReconcileDialog

    _seed(app, {ARC5: 2}, {ARC5: {5: 2}})
    page = InventoryPage(app)
    try:
        assert page._btn_upgrade_reconcile.isEnabled() is True
        assert page._btn_upgrade_reconcile.isHidden() is False
        assert "только upgrade-ранги" in page._btn_upgrade_reconcile.toolTip()
        assert page._btn_stack_reconcile.isEnabled() is True  # old button still there
        page._btn_upgrade_reconcile.click()
        assert isinstance(page._upgrade_dialog, UpgradeReconcileDialog)
        assert page._upgrade_dialog.testAttribute(Qt.WidgetAttribute.WA_DeleteOnClose) is True
        page._upgrade_dialog.reject()
        _flush_deletes(qapp)
        assert page._upgrade_dialog is None

        app.set_inventory_mode("alecaframe")
        page.reload()
        assert page._btn_upgrade_reconcile.isEnabled() is False
        assert page._btn_upgrade_reconcile.isHidden() is True
        assert page._btn_stack_reconcile.isEnabled() is False
        assert page._btn_stack_reconcile.isHidden() is True
        assert "LedgerX" in page._btn_upgrade_reconcile.toolTip()
        page._btn_upgrade_reconcile.click()
        assert page._upgrade_dialog is None
        # open() itself is gated too
        assert app.upgrade_reconcile_open() is None
        app.set_inventory_mode("ledgerx")
        page.reload()
        assert page._btn_upgrade_reconcile.isEnabled() is True
        assert page._btn_upgrade_reconcile.isHidden() is False
    finally:
        try:
            page._timer.stop()
            if page._upgrade_dialog is not None:
                page._upgrade_dialog.reject()
            page.deleteLater()
            qapp.processEvents()
        except Exception:  # noqa: BLE001
            pass


def test_inventory_page_repeated_open_close_leaks_no_upgrade_dialogs(qapp, app):
    from havvframe.ui.pages_inventory import InventoryPage
    from havvframe.ui.upgrade_reconcile_dialog import UpgradeReconcileDialog

    _seed(app, {ARC5: 2, ARC3: 1}, {ARC5: {5: 2}})
    page = InventoryPage(app)
    try:
        refs = []
        for _ in range(3):
            page._btn_upgrade_reconcile.click()
            dlg = page._upgrade_dialog
            assert isinstance(dlg, UpgradeReconcileDialog)
            refs.append(weakref.ref(dlg))
            assert len(page.findChildren(UpgradeReconcileDialog)) == 1
            dlg.reject()
            _flush_deletes(qapp)
            assert page._upgrade_dialog is None
            assert page.findChildren(UpgradeReconcileDialog) == []
        del dlg
        gc.collect()
        qapp.processEvents()
        assert all(r() is None for r in refs), "closed dialogs must be freed, not kept alive"
        # the old stack dialog is still reachable and works through its own button
        from havvframe.ui.stack_reconcile_dialog import StackReconcileDialog

        page._btn_stack_reconcile.click()
        assert isinstance(page._stack_dialog, StackReconcileDialog)
        page._stack_dialog.reject()
        _flush_deletes(qapp)
        assert page._stack_dialog is None
    finally:
        try:
            page._timer.stop()
            if page._upgrade_dialog is not None:
                page._upgrade_dialog.reject()
            if page._stack_dialog is not None:
                page._stack_dialog.reject()
            page.deleteLater()
            qapp.processEvents()
        except Exception:  # noqa: BLE001
            pass


def test_dialog_disconnects_controller_signal_on_close(qapp, app):
    from havvframe.ui.upgrade_reconcile_dialog import UpgradeReconcileDialog

    _seed(app, {ARC5: 2}, {ARC5: {5: 2}})
    dlg = UpgradeReconcileDialog(app)
    assert dlg._inv_signal is not None
    wr = weakref.ref(dlg)
    dlg.reject()
    assert dlg._inv_signal is None
    assert dlg._closed is True and dlg._token is None
    dlg.deleteLater()
    del dlg
    _flush_deletes(qapp)
    gc.collect()
    qapp.processEvents()
    assert wr() is None, "controller signal must not keep a closed dialog alive"
    # the controller signal itself keeps working after the dialog is gone
    app.inventory_changed.emit(app.snapshot)


def test_settings_show_honest_upgrade_only_coverage_status(qapp, app):
    from PySide6.QtWidgets import QLabel

    from havvframe.ui.pages_misc import SettingsPage

    _seed(app, {ARC5: 2}, {ARC5: {5: 2}})
    page = SettingsPage(app, None)
    try:
        page._refresh_ledger_status()
        assert "не сверялись" in page._upgrade_reconcile_label.text()
        assert "не сверялись" in page._stack_reconcile_label.text()
        opened = app.upgrade_reconcile_open()
        assert app.upgrade_reconcile_commit(
            opened["token"], {ARC5: {"total": 3, "ranks": {5: 3}}}
        )["ok"] is True
        page._refresh_ledger_status()
        text = page._upgrade_reconcile_label.text()
        assert "Моды и ранги сверены вручную:" in text
        assert "только upgrade-ранги (без ривенов)" in text
        assert "стеки/оборудование/кузница/валюты не проверялись" in text
        assert "полностью" not in text.lower()
        assert "complete" not in text.lower()
        # stack status is separate: it still says stacks were not reconciled
        assert "не сверялись" in page._stack_reconcile_label.text()
        labels = [lab.text() for lab in page.findChildren(QLabel)]
        assert any("РУЧНАЯ ПРАВКА (НЕ СВЕРКА)" in t for t in labels)
        # an ordinary snapshot/manual change never creates the upgrade confirmation
        _seed(app, {ARC5: 1}, {ARC5: {5: 1}})
        assert app.ledger_status()["upgrade_reconcile"] is None
        page._refresh_ledger_status()
        assert "не сверялись" in page._upgrade_reconcile_label.text()
    finally:
        page.deleteLater()
        qapp.processEvents()
