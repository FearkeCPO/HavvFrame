"""Stage 12: manual foundry/pending reconciliation — controller + offscreen UI tests."""
from __future__ import annotations

import gc
import sqlite3
import time
import weakref

import pytest

from havvframe.app import HavvFrameApp
from havvframe.core.config import AppConfig
from havvframe.core.models import InventorySnapshot
from havvframe.inventory.ledger import (
    FOUNDRY_RECONCILE_MAX_COMPLETION_MS,
    FOUNDRY_RECONCILE_MAX_COUNT,
)

BP_A = "/Lotus/Types/Recipes/WarframeRecipes/VoltPrimeBlueprint"
BP_B = "/Lotus/Types/Recipes/WarframeRecipes/VoltPrimeChassisBlueprint"
BP_FORMA = "/Lotus/Types/Recipes/Components/FormaBlueprint"
UNKNOWN = "/Lotus/Recipe/NotInCatalogBlueprint"
STACK_REF = "/Lotus/Types/Items/MiscItems/Kuva"
MOD10 = "/Lotus/Upgrades/Mods/Warframe/DualStat/CorruptedPowerEfficiencyWarframe"
HUGE = FOUNDRY_RECONCILE_MAX_COUNT + 1000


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


def _seed(app: HavvFrameApp, *, pending=None, counts=None, stacks=None,
          upgrades=None, ts: float = 10.0) -> None:
    app.ledger.clear()
    snap = InventorySnapshot()
    snap.pending = {str(k): int(v) for k, v in (pending or {}).items()}
    snap.pending_counts = {str(k): int(v) for k, v in (counts or {}).items()}
    snap.stacks = {
        str(k): int(v) for k, v in (stacks if stacks is not None else {BP_A: 5, BP_B: 3}).items()
    }
    snap.upgrades = dict(upgrades or {})
    snap.platinum = 11
    snap.credits = 100
    snap.ducats = 20
    snap.endo = 5
    snap.player_level = 3
    app.ledger.apply_snapshot(snap, "seed", ts=ts)
    app._apply_inventory_view()


def _catalog(app: HavvFrameApp, ref: str) -> dict:
    row = app.db.query_one(
        "SELECT id, slug, game_ref, ru_name, en_name, category, max_rank, tags_json FROM items "
        "WHERE game_ref = ? LIMIT 1",
        (ref,),
    )
    assert row is not None, ref
    return dict(row)


def _pending(app: HavvFrameApp, section: str) -> dict[str, int]:
    return {
        str(r["ref"]): int(r["qty"])
        for r in app.db.query("SELECT ref, qty FROM ledger_state WHERE section = ?", (section,))
    }


def _count_events(app: HavvFrameApp) -> int:
    return int(app.db.query_one("SELECT COUNT(*) AS n FROM ledger_events")["n"])


def _flush_deletes(qapp):
    from PySide6.QtCore import QCoreApplication, QEvent

    qapp.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()


def _commit(app: HavvFrameApp, targets) -> dict:
    opened = app.foundry_reconcile_open()
    assert opened and opened["ok"] is True
    return app.foundry_reconcile_commit(opened["token"], targets)


# --------------------------------------------------------------------------- controller
def test_controller_mode_gate_session_single_use_and_close(qapp, temp_data_dir):
    holder = _app("alecaframe")
    try:
        assert holder.foundry_reconcile_open() is None
        assert holder.foundry_reconcile_search("Forma") == []
        assert holder.foundry_reconcile_commit({"session_id": "x"}, {})["ok"] is False
        assert holder._foundry_reconcile_session is None
    finally:
        holder.shutdown()


def test_controller_open_commit_read_model_marks_signals_and_status(qapp, app):
    _seed(app, pending={}, counts={}, stacks={BP_A: 5, BP_B: 3})
    cat_a = _catalog(app, BP_A)
    before = app.inventory.marks_for_item(cat_a["id"])
    assert before.in_foundry is False
    assert app.snapshot.available_count(BP_A) == 5

    opened = app.foundry_reconcile_open()
    assert opened and opened["ok"] is True
    token = opened["token"]
    assert token["rows"] == {}
    assert token["session_id"] == opened["session_id"]
    assert app._foundry_reconcile_session == token["session_id"]
    assert isinstance(token["event_hi"], int) and isinstance(token["revision"], int)

    inv_sig: list = []
    st_sig: list = []
    notices: list = []
    app.inventory_changed.connect(lambda snap: inv_sig.append(snap))
    app.status_changed.connect(lambda: st_sig.append(1))
    app.notice.connect(lambda text: notices.append(text))
    events_before = _count_events(app)
    result = app.foundry_reconcile_commit(
        token, {BP_A: {"count": 2}, BP_B: {"count": 1, "completion_ms": 500}}
    )
    assert result["ok"] is True and result["conflict"] is False
    assert result["checked_count"] == 0 and result["changed_count"] == 2
    assert inv_sig and st_sig
    assert any("Кузница сверена вручную" in str(n) for n in notices)
    assert _count_events(app) == events_before  # no journal events, no craft
    assert app._foundry_reconcile_session is None
    assert _pending(app, "pending") == {BP_A: 0, BP_B: 500}
    assert _pending(app, "pending_count") == {BP_A: 2, BP_B: 1}

    # read model / marks / available_count / status / summary see the change
    assert app.snapshot.pending == {BP_A: 0, BP_B: 500}
    assert app.snapshot.pending_counts == {BP_A: 2, BP_B: 1}
    assert app.snapshot.available_count(BP_A) == 3
    assert app.snapshot.available_count(BP_B) == 2
    marks = app.inventory.marks_for_item(cat_a["id"])
    assert marks.in_foundry is True and marks.foundry_label == "В кузнице"
    assert app.inventory.summary()["pending"] == 2
    conf = app.ledger_status()["foundry_reconcile"]
    assert conf["scope"] == "foundry_pending" and conf["source"] == "manual_reconcile"
    assert conf["session_id"] == token["session_id"]
    assert conf["checked_count"] == 0 and conf["changed_count"] == 2
    assert app.status()["inventory"]["foundry_reconcile"] == conf
    assert app.status()["inventory"]["pending"] == 2

    # duplicate commit / old token is rejected and cannot touch anything
    stale = app.foundry_reconcile_commit(token, {BP_A: {"count": 99}})
    assert stale["ok"] is False and stale["conflict"] is True
    assert app.snapshot.pending_counts[BP_A] == 2
    # and the token is single-use even after a second open+commit
    opened2 = app.foundry_reconcile_open()
    assert opened2["token"]["rows"][BP_A] == {"count": 2, "completion_ms": 0}
    assert opened2["token"]["revision"] > token["revision"]


def test_controller_unknown_ref_fallback_and_broken_pair_flags(qapp, app):
    _seed(app, pending={UNKNOWN: 0}, counts={UNKNOWN: 1}, stacks={})
    opened = app.foundry_reconcile_open()
    row = {r["ref"]: r for r in opened["rows"]}[UNKNOWN]
    assert row["name"] == "NotInCatalogBlueprint"
    assert row["category"] == "" and row["known"] is False
    assert row["count"] == 1 and row["completion_ms"] == 0
    assert row["editable"] is True and row["completion_editable"] is True
    assert row["pending_present"] is True

    # positive count without a pending key -> flagged so the dialog repairs it
    app.db.execute("DELETE FROM ledger_state WHERE section = 'pending' AND ref = ?", (UNKNOWN,))
    opened = app.foundry_reconcile_open()
    row = {r["ref"]: r for r in opened["rows"]}[UNKNOWN]
    assert row["count"] == 1 and row["completion_ms"] == 0
    assert row["pending_present"] is False

    # huge count / completion are read-only, never clamped
    app.db.execute(
        "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
        "VALUES ('pending_count', '/Lotus/Huge', ?, 1.0)",
        (HUGE,),
    )
    opened = app.foundry_reconcile_open()
    row = {r["ref"]: r for r in opened["rows"]}["/Lotus/Huge"]
    assert row["count"] == HUGE and row["editable"] is False
    assert "только чтение" in row["readonly_reason"]
    # multi-order completion is shown unknown / not editable
    app.ledger.reconcile_foundry(
        opened["token"]["rows"], {BP_A: {"count": 2}},
        opened["token"]["event_hi"], revision=opened["token"]["revision"],
    )
    opened = app.foundry_reconcile_open()
    row = {r["ref"]: r for r in opened["rows"]}[BP_A]
    assert row["count"] == 2 and row["completion_ms"] == 0
    assert row["completion_editable"] is False


def test_controller_search_only_blueprint_refs_ru_en_bounded(app):
    _seed(app, pending={}, counts={})
    bp = _catalog(app, BP_FORMA)
    ru = app.foundry_reconcile_search(bp["ru_name"])
    assert any(r["ref"] == BP_FORMA for r in ru)
    assert all(r["ref"] != STACK_REF and r["ref"] != MOD10 for r in ru)
    # every hit is a recipe_products blueprint ref
    blueprint_refs = {
        str(r["blueprint_game_ref"])
        for r in app.db.query(
            "SELECT DISTINCT blueprint_game_ref FROM recipe_products "
            "WHERE blueprint_game_ref IS NOT NULL AND blueprint_game_ref != ''"
        )
    }
    assert {r["ref"] for r in ru} <= blueprint_refs
    # English name works too
    en = app.foundry_reconcile_search("Forma Blueprint")
    assert any(r["ref"] == BP_FORMA for r in en)
    # a non-blueprint item (equipment / stack / mod) is never offered, even by exact ref
    equipment = app.db.query_one(
        "SELECT game_ref FROM items WHERE category = 'suit' AND game_ref IS NOT NULL LIMIT 1"
    )
    if equipment is not None:
        assert app.foundry_reconcile_search(str(equipment["game_ref"])) == []
    assert app.foundry_reconcile_search(STACK_REF) == []
    assert app.foundry_reconcile_search(MOD10) == []
    # min length 2 and a bounded limit
    assert app.foundry_reconcile_search("a") == []
    assert len(app.foundry_reconcile_search("Prime", limit=3)) <= 3
    assert len(app.foundry_reconcile_search("Prime", limit=1000)) <= 1000
    # read-only: no state, no confirmation, no session
    assert _pending(app, "pending_count") == {}
    assert app.ledger_status()["foundry_reconcile"] is None
    assert app._foundry_reconcile_session is None
    # outside ledgerx nothing is offered
    app.set_inventory_mode("alecaframe")
    assert app.foundry_reconcile_search(bp["ru_name"]) == []


def test_controller_conflict_between_open_and_commit_keeps_book_and_consumes_session(app):
    _seed(app, pending={}, counts={})
    opened = app.foundry_reconcile_open()
    token = opened["token"]
    app.ledger.add_event("stack", STACK_REF, 1, "reward", "ee_log")
    before = _pending(app, "pending")
    result = app.foundry_reconcile_commit(token, {BP_A: {"count": 3}})
    assert result["ok"] is False and result["conflict"] is True
    assert app._foundry_reconcile_session is None
    assert _pending(app, "pending") == before
    assert app.ledger_status()["foundry_reconcile"] is None
    # the consumed token cannot be replayed
    again = app.foundry_reconcile_commit(token, {BP_A: {"count": 3}})
    assert again["ok"] is False and again["conflict"] is True
    # a snapshot or clear also invalidates
    opened = app.foundry_reconcile_open()
    app.ledger.clear()
    res = app.foundry_reconcile_commit(opened["token"], {BP_A: {"count": 1}})
    assert res["ok"] is False and res["conflict"] is True


def test_controller_close_and_clear_invalidate_session_and_noop_confirms(app):
    _seed(app, pending={}, counts={})
    opened = app.foundry_reconcile_open()
    sid = opened["session_id"]
    assert app.foundry_reconcile_close("wrong") is False
    assert app._foundry_reconcile_session == sid
    assert app.foundry_reconcile_close(sid) is True
    assert app._foundry_reconcile_session is None
    assert app.foundry_reconcile_commit(opened["token"], {})["ok"] is False

    opened = app.foundry_reconcile_open()
    token = opened["token"]
    rev = token["revision"]
    result = app.foundry_reconcile_commit(token, {})
    assert result["ok"] is True and result["changed_count"] == 0
    conf = app.ledger_status()["foundry_reconcile"]
    assert conf["revision"] == rev + 1 and conf["checked_count"] == 0
    assert _pending(app, "pending") == {}
    assert _pending(app, "pending_count") == {}

    opened = app.foundry_reconcile_open()
    assert app.clear_ledger() is True
    assert app._foundry_reconcile_session is None
    assert app.foundry_reconcile_commit(opened["token"], {})["ok"] is False
    assert app.ledger_status()["foundry_reconcile"] is None


def test_controller_db_error_and_invalid_targets_are_safe(app, monkeypatch):
    _seed(app, pending={}, counts={})
    opened = app.foundry_reconcile_open()
    real = app.ledger.reconcile_foundry

    def broken(*args, **kwargs):
        raise sqlite3.OperationalError("simulated DB failure")

    monkeypatch.setattr(app.ledger, "reconcile_foundry", broken)
    res = app.foundry_reconcile_commit(opened["token"], {BP_A: {"count": 1}})
    assert res["ok"] is False and res["conflict"] is False
    assert "OperationalError" in res["error"]
    assert app._foundry_reconcile_session is None
    assert app.ledger_status()["foundry_reconcile"] is None
    monkeypatch.setattr(app.ledger, "reconcile_foundry", real)

    opened = app.foundry_reconcile_open()
    res = app.foundry_reconcile_commit(opened["token"], {BP_A: {"count": -1}})
    assert res["ok"] is False and res["conflict"] is False
    assert app._foundry_reconcile_session is None
    assert app.ledger_status()["foundry_reconcile"] is None
    assert _pending(app, "pending") == {}
    # non-mapping token/targets are rejected without raising
    assert app.foundry_reconcile_commit("nope", {})["ok"] is False
    opened = app.foundry_reconcile_open()
    assert app.foundry_reconcile_commit(opened["token"], "nope")["ok"] is False


def test_controller_apply_snapshot_overwrites_manual_pending_and_keeps_history(app):
    _seed(app, pending={}, counts={})
    assert _commit(app, {BP_A: {"count": 2}})["ok"] is True
    conf = app.ledger_status()["foundry_reconcile"]
    assert conf is not None and BP_A in _pending(app, "pending")
    snap = InventorySnapshot()
    snap.pending = {BP_B: 55}
    snap.pending_counts = {BP_B: 1}
    snap.stacks = {STACK_REF: 2}
    app.ledger.apply_snapshot(snap, "snapshot", ts=50.0)
    app._apply_inventory_view()
    assert _pending(app, "pending") == {BP_B: 55}
    assert BP_A not in _pending(app, "pending_count")
    # the confirmation is history only: it stays but no longer describes current data
    assert app.ledger_status()["foundry_reconcile"] == conf
    status_text = app.ledger_status()["foundry_reconcile"]
    assert status_text["scope"] == "foundry_pending"
    # old token after snapshot is a conflict
    opened = app.foundry_reconcile_open()
    app.ledger.apply_snapshot(
        InventorySnapshot(stacks={STACK_REF: 1}), "snapshot", ts=99.0
    )
    res = app.foundry_reconcile_commit(opened["token"], {BP_B: {"count": 2}})
    assert res["conflict"] is True


def test_controller_old_stack_upgrade_equip_profile_flows_still_work(app):
    _seed(app, pending={BP_A: 0}, counts={BP_A: 1}, upgrades={MOD10: 2})
    st = app.stack_reconcile_open()
    assert app.stack_reconcile_commit(st["token"], {STACK_REF: 7})["ok"] is True
    ut = app.upgrade_reconcile_open()
    assert app.upgrade_reconcile_commit(
        ut["token"], {MOD10: {"total": 2, "ranks": {5: 2}}}
    )["ok"] is True
    et = app.equip_reconcile_open()
    assert app.equip_reconcile_commit(et["token"], {})["ok"] is True
    pt = app.profile_reconcile_open()
    assert app.profile_reconcile_commit(pt["token"], {"credits": 222})["ok"] is True
    # foundry pending was never part of those flows and is unchanged
    assert _pending(app, "pending_count") == {BP_A: 1}
    assert app.ledger_status()["stack_reconcile"] is not None
    assert app.ledger_status()["profile_reconcile"] is not None
    # and a foundry commit does not disturb those confirmations
    ft = app.foundry_reconcile_open()
    bt = app.ledger_status()
    assert app.foundry_reconcile_commit(ft["token"], {BP_A: {"count": 2}})["ok"] is True
    after = app.ledger_status()
    for key in ("stack_reconcile", "upgrade_reconcile", "equip_reconcile", "profile_reconcile"):
        assert after[key] == bt[key]


# --------------------------------------------------------------------------- dialog
def test_dialog_master_list_names_fallback_counts_completion_filter_and_editor(qapp, app):
    from PySide6.QtWidgets import QSpinBox

    from havvframe.ui.foundry_reconcile_dialog import FoundryReconcileDialog

    cat_a = _catalog(app, BP_A)
    _seed(
        app,
        pending={BP_A: 5000, BP_FORMA: 5000, UNKNOWN: 0},
        counts={BP_A: 1, BP_FORMA: 2, UNKNOWN: 1},
    )
    dlg = FoundryReconcileDialog(app)
    dlg.show()
    try:
        infos = dlg._row_info
        assert set(infos) == {BP_A, BP_FORMA, UNKNOWN}
        assert infos[BP_A]["name"] == cat_a["ru_name"]
        assert infos[BP_A]["category"] == cat_a["category"]
        assert infos[UNKNOWN]["name"] == "NotInCatalogBlueprint"
        assert infos[UNKNOWN]["category"] == ""
        # exactly one count spin and one minutes spin in the editor — not per row
        assert len(dlg.findChildren(QSpinBox)) == 2
        assert dlg._table.findChildren(QSpinBox) == []
        assert dlg._count_spin.maximum() == FOUNDRY_RECONCILE_MAX_COUNT

        # completion display: single known, single unknown, multi-order unknown
        def cell(ref, col):
            row = int(infos[ref]["row"])
            return dlg._table.item(row, col).text()

        assert "1969" in cell(BP_A, dlg._COL_WHEN) or "1970" in cell(BP_A, dlg._COL_WHEN)
        assert "несколько заказов" in cell(BP_FORMA, dlg._COL_WHEN)
        assert "неизвестно" in cell(UNKNOWN, dlg._COL_WHEN)
        assert cell(UNKNOWN, dlg._COL_COUNT) == "1"

        # filter by row fields
        dlg._filter_edit.setText("Forma")
        visible = {
            r for r, info in infos.items() if not dlg._table.isRowHidden(int(info["row"]))
        }
        assert visible == {BP_FORMA}
        dlg._filter_edit.setText(UNKNOWN)
        visible = {
            r for r, info in infos.items() if not dlg._table.isRowHidden(int(info["row"]))
        }
        assert visible == {UNKNOWN}
        dlg._filter_edit.setText("")
        assert not any(dlg._table.isRowHidden(int(i["row"])) for i in infos.values())

        # selecting a single-order row loads the count + remaining minutes
        dlg._table.selectRow(infos[BP_A]["row"])
        assert dlg._selected_ref == BP_A
        assert dlg._editor_row.isHidden() is False
        assert dlg._count_spin.value() == 1
        assert dlg._time_spin.isEnabled() is True
        assert dlg._count_spin.value() == 1
        # edit the count: a single order -> 3 orders disables the minutes field
        dlg._count_spin.setValue(3)
        assert infos[BP_A]["target"] == 3
        assert dlg._time_spin.isEnabled() is False
        assert "Изменено: 1" in dlg._counters_label.text()
        assert "Проверено в книге: 3" in dlg._counters_label.text()
        assert dlg._targets() == {BP_A: {"count": 3}}

        # selecting the multi-order row disables the time field and shows unknown
        dlg._table.selectRow(infos[BP_FORMA]["row"])
        assert dlg._selected_ref == BP_FORMA
        assert dlg._count_spin.value() == 2
        assert dlg._time_spin.isEnabled() is False
        assert "для нескольких заказов" in dlg._editor_note.text()

        # count 0 -> delete target
        dlg._count_spin.setValue(0)
        assert dlg._targets()[BP_FORMA] == {"count": 0}
        dlg._btn_apply.click()
        assert dlg.result() == 1
        assert _pending(app, "pending_count") == {BP_A: 3, UNKNOWN: 1}
        assert _pending(app, "pending") == {BP_A: 0, UNKNOWN: 0}
    finally:
        dlg.deleteLater()
        qapp.processEvents()


def test_dialog_time_input_only_for_single_order_and_converted_at_commit(qapp, app):
    from havvframe.ui.foundry_reconcile_dialog import FoundryReconcileDialog

    far_future = 9_999_999_999_999
    _seed(app, pending={BP_A: far_future}, counts={BP_A: 1}, stacks={})
    dlg = FoundryReconcileDialog(app)
    try:
        dlg._table.selectRow(dlg._row_info[BP_A]["row"])
        info = dlg._row_info[BP_A]
        assert info["base_completion"] == far_future
        assert dlg._time_spin.isEnabled() is True
        assert dlg._time_spin.value() > 0
        # untouched time -> no target at all (absolute completion preserved verbatim)
        assert dlg._targets() == {}
        # edit the minutes: 30 -> completion = now + 30*60000
        before = int(time.time() * 1000)
        dlg._time_spin.setValue(30)
        after = int(time.time() * 1000)
        targets = dlg._targets()
        assert targets[BP_A]["count"] == 1
        assert before + 30 * 60_000 <= targets[BP_A]["completion_ms"] <= after + 30 * 60_000
        assert "Изменено: 1" in dlg._counters_label.text()
        # back to zero minutes -> explicit unknown
        dlg._time_spin.setValue(0)
        assert dlg._targets()[BP_A] == {"count": 1, "completion_ms": 0}
        dlg._btn_apply.click()
        assert dlg.result() == 1
        assert _pending(app, "pending")[BP_A] == 0
        # multi-order: time field disabled, no completion target
        dlg2 = FoundryReconcileDialog(app)
        try:
            dlg2._table.selectRow(dlg2._row_info[BP_A]["row"])
            dlg2._count_spin.setValue(2)
            assert dlg2._time_spin.isEnabled() is False
            assert dlg2._targets() == {BP_A: {"count": 2}}
            dlg2._btn_apply.click()
            assert dlg2.result() == 1
            assert _pending(app, "pending")[BP_A] == 0
            assert _pending(app, "pending_count")[BP_A] == 2
        finally:
            dlg2.deleteLater()
            qapp.processEvents()
    finally:
        dlg.deleteLater()
        qapp.processEvents()


def test_dialog_past_completion_shows_ready_and_is_allowed(qapp, app):
    from havvframe.ui.foundry_reconcile_dialog import FoundryReconcileDialog

    _seed(app, pending={BP_A: 1000}, counts={BP_A: 1}, stacks={})
    dlg = FoundryReconcileDialog(app)
    try:
        dlg._table.selectRow(dlg._row_info[BP_A]["row"])
        info = dlg._row_info[BP_A]
        assert dlg._time_spin.value() == 0  # already ready / elapsed
        assert "готов" in dlg._editor_note.text().lower()
        row = int(info["row"])
        assert "готов" in dlg._table.item(row, dlg._COL_WHEN).text()
        # not edited -> existing absolute past completion is preserved
        assert dlg._targets() == {}
        dlg._count_spin.setValue(1)
        dlg._time_spin.setValue(5)
        assert dlg._targets()[BP_A]["completion_ms"] > time.time() * 1000
        dlg._btn_apply.click()
        assert dlg.result() == 1
        assert _pending(app, "pending")[BP_A] > time.time() * 1000
    finally:
        dlg.deleteLater()
        qapp.processEvents()


def test_dialog_large_values_are_read_only_and_never_clamped(qapp, app):
    from havvframe.ui.foundry_reconcile_dialog import FoundryReconcileDialog

    _seed(app, pending={"/Lotus/Huge": 4444}, counts={"/Lotus/Huge": HUGE}, stacks={})
    dlg = FoundryReconcileDialog(app)
    try:
        info = dlg._row_info["/Lotus/Huge"]
        assert info["base"] == HUGE and info["editable"] is False
        dlg._table.selectRow(info["row"])
        assert dlg._editor_row.isHidden() is True
        assert "только чтение" in dlg._editor_note.text().lower()
        assert dlg._targets() == {}
        dlg._btn_apply.click()
        assert dlg.result() == 1
        assert _pending(app, "pending_count")["/Lotus/Huge"] == HUGE
        assert _pending(app, "pending")["/Lotus/Huge"] == 4444
    finally:
        dlg.deleteLater()
        qapp.processEvents()


def test_dialog_empty_book_and_blueprint_search_add_panel(qapp, app):
    from havvframe.ui.foundry_reconcile_dialog import FoundryReconcileDialog

    _seed(app, pending={}, counts={}, stacks={STACK_REF: 3})
    bp = _catalog(app, BP_FORMA)
    dlg = FoundryReconcileDialog(app)
    try:
        assert dlg._row_info == {} and dlg._table.rowCount() == 0
        assert "не запускает и не завершает крафт" in dlg._warning_label.text()
        assert "Ингредиенты/результаты и job-id не проверяются" in dlg._warning_label.text()
        # partial name: list hidden; a stack/misc name never matches
        dlg._catalog_edit.setText("Kuva")
        assert dlg._catalog_list.count() == 0 and dlg._btn_add.isEnabled() is False
        assert "только по чертежам" in dlg._catalog_hint.text()
        # short query: hint, no list
        dlg._catalog_edit.setText("F")
        assert dlg._catalog_list.count() == 0
        # RU blueprint name -> hit
        dlg._catalog_edit.setText(bp["ru_name"])
        assert dlg._catalog_list.count() >= 1
        assert dlg._btn_add.isEnabled() is True
        assert bp["category"] in dlg._catalog_list.item(0).text()
        # searching alone never adds anything
        assert dlg._row_info == {} and dlg._targets() == {}
        dlg._btn_add.click()
        assert BP_FORMA in dlg._row_info
        info = dlg._row_info[BP_FORMA]
        assert info["new"] is True and info["base"] == 0 and info["target"] == 1
        assert info["base_completion"] == 0 and info["editable"] is True
        assert dlg._targets() == {BP_FORMA: {"count": 1}}
        assert dlg._selected_ref == BP_FORMA
        assert "Новых к добавлению: 1" in dlg._counters_label.text()
        # English search and duplicate add do not create a second row
        dlg._catalog_edit.setText(bp["en_name"])
        assert dlg._catalog_list.count() >= 1
        dlg._btn_add.click()
        assert dlg._table.rowCount() == 1 and len(dlg._row_info) == 1
        # edit count; new row 0 disappears from the draft (not sent)
        dlg._count_spin.setValue(2)
        assert dlg._targets() == {BP_FORMA: {"count": 2}}
        dlg._btn_apply.click()
        assert dlg.result() == 1
        assert _pending(app, "pending_count") == {BP_FORMA: 2}
        assert _pending(app, "pending") == {BP_FORMA: 0}
    finally:
        dlg.deleteLater()
        qapp.processEvents()


def test_dialog_add_zero_new_row_is_not_sent_and_refreshes_existing_selection(qapp, app):
    from havvframe.ui.foundry_reconcile_dialog import FoundryReconcileDialog

    _seed(app, pending={}, counts={}, stacks={})
    bp = _catalog(app, BP_FORMA)
    dlg = FoundryReconcileDialog(app)
    try:
        dlg._catalog_edit.setText(bp["en_name"])
        dlg._btn_add.click()
        dlg._count_spin.setValue(0)
        assert dlg._targets() == {}
        assert "0" in dlg._counters_label.text()
        # re-adding the same ref selects it and does not duplicate
        dlg._count_spin.setValue(1)
        dlg._catalog_edit.setText(bp["en_name"])
        dlg._btn_add.click()
        assert dlg._table.rowCount() == 1
        dlg._btn_cancel.click()
        assert _pending(app, "pending_count") == {}
        assert dlg._token is None
        assert app._foundry_reconcile_session is None
    finally:
        dlg.deleteLater()
        qapp.processEvents()


def test_dialog_conflict_keeps_draft_then_refresh_has_new_token_and_applies(qapp, app):
    from havvframe.ui.foundry_reconcile_dialog import FoundryReconcileDialog

    _seed(app, pending={BP_B: 4444}, counts={BP_B: 1}, stacks={BP_A: 5, BP_B: 3})
    dlg = FoundryReconcileDialog(app)
    try:
        dlg._table.selectRow(dlg._row_info[BP_B]["row"])
        dlg._time_spin.setValue(15)
        assert dlg._row_info[BP_B]["target"] == 1
        assert dlg._row_info[BP_B]["time_dirty"] is True
        # add a blueprint from the search as well: it must survive the conflict
        dlg._catalog_edit.setText(_catalog(app, BP_FORMA)["en_name"])
        dlg._btn_add.click()
        assert BP_FORMA in dlg._draft_added
        dlg._count_spin.setValue(2)
        token_before = dlg._token
        # someone else changes the book (a stack event is enough — global epoch/high-water)
        app.ledger.add_event("stack", STACK_REF, 1, "reward", "ee_log")
        dlg._btn_apply.click()
        assert dlg.result() == 0
        assert dlg._token is token_before  # stale token kept only for the close call
        assert app._foundry_reconcile_session is None
        assert dlg._conflict is True
        assert "черновик" in dlg._error_label.text().lower()
        assert "учёт изменился" in dlg._error_label.text().lower()
        assert dlg._btn_refresh.isHidden() is False
        assert dlg._btn_apply.isEnabled() is False
        assert "Конфликт: да" in dlg._counters_label.text()
        # draft untouched: values, time edit, new row flag
        assert dlg._row_info[BP_B]["target"] == 1
        assert dlg._row_info[BP_B]["time_dirty"] is True and dlg._row_info[BP_B]["minutes"] == 15
        assert dlg._row_info[BP_FORMA]["target"] == 2
        assert BP_FORMA in dlg._draft_added
        assert _pending(app, "pending_count") == {BP_B: 1}
        assert app.ledger_status()["foundry_reconcile"] is None
        # explicit refresh: new token, draft kept, apply re-enabled, no auto-retry
        dlg._btn_refresh.click()
        assert dlg._token is not None and dlg._token["session_id"] != token_before["session_id"]
        new_sid = dlg._token["session_id"]
        assert dlg._conflict is False and dlg._error_label.isHidden()
        assert dlg._btn_refresh.isHidden() is True
        assert dlg._btn_apply.isEnabled() is True
        assert dlg._row_info[BP_B]["target"] == 1
        assert dlg._row_info[BP_B]["time_dirty"] is True
        assert dlg._row_info[BP_FORMA]["target"] == 2
        assert _pending(app, "pending_count") == {BP_B: 1}  # refresh is read-only
        dlg._btn_apply.click()
        assert dlg.result() == 1
        assert _pending(app, "pending_count") == {BP_B: 1, BP_FORMA: 2}
        assert _pending(app, "pending")[BP_B] > int(time.time() * 1000)
        assert _pending(app, "pending")[BP_FORMA] == 0
        rec = app.ledger_status()["foundry_reconcile"]
        assert rec["changed_count"] == 2 and rec["checked_count"] == 1
        assert rec["session_id"] == new_sid
    finally:
        dlg.deleteLater()
        qapp.processEvents()


def test_dialog_db_error_preserves_draft_and_offers_refresh(qapp, app, monkeypatch):
    from havvframe.ui.foundry_reconcile_dialog import FoundryReconcileDialog

    _seed(app, pending={BP_B: 4444}, counts={BP_B: 1}, stacks={})
    dlg = FoundryReconcileDialog(app)
    try:
        dlg._table.selectRow(dlg._row_info[BP_B]["row"])
        dlg._count_spin.setValue(5)
        real = app.ledger.reconcile_foundry

        def broken(*args, **kwargs):
            raise sqlite3.OperationalError("simulated DB failure")

        monkeypatch.setattr(app.ledger, "reconcile_foundry", broken)
        dlg._btn_apply.click()
        assert dlg.result() == 0
        assert dlg._token is not None and dlg._conflict is False
        assert app._foundry_reconcile_session is None
        assert "черновик" in dlg._error_label.text().lower()
        assert "OperationalError" in dlg._error_label.text()
        assert dlg._btn_refresh.isHidden() is False and dlg._btn_apply.isEnabled() is False
        assert dlg._row_info[BP_B]["target"] == 5
        assert _pending(app, "pending_count") == {BP_B: 1}
        assert app.ledger_status()["foundry_reconcile"] is None
        # explicit refresh recovers a new token and keeps the draft
        monkeypatch.setattr(app.ledger, "reconcile_foundry", real)
        dlg._btn_refresh.click()
        assert dlg._token is not None and dlg._btn_apply.isEnabled() is True
        assert dlg._row_info[BP_B]["target"] == 5
        dlg._btn_apply.click()
        assert dlg.result() == 1 and _pending(app, "pending_count") == {BP_B: 5}
    finally:
        dlg.deleteLater()
        qapp.processEvents()


def test_dialog_initial_open_failure_offers_refresh_then_recovers(qapp, app, monkeypatch):
    from havvframe.ui.foundry_reconcile_dialog import FoundryReconcileDialog

    _seed(app, pending={}, counts={})
    real = app.ledger.foundry_reconcile_token

    def broken():
        raise sqlite3.OperationalError("cannot read token")

    monkeypatch.setattr(app.ledger, "foundry_reconcile_token", broken)
    dlg = FoundryReconcileDialog(app)
    try:
        assert dlg._token is None
        assert dlg._btn_apply.isEnabled() is False
        assert dlg._btn_refresh.isHidden() is False
        assert "Не удалось открыть сверку кузницы" in dlg._error_label.text()
        assert dlg._row_info == {}
        monkeypatch.setattr(app.ledger, "foundry_reconcile_token", real)
        dlg._btn_refresh.click()
        assert dlg._token is not None and dlg._btn_apply.isEnabled() is True
        assert dlg._error_label.isHidden()
    finally:
        dlg.deleteLater()
        qapp.processEvents()


def test_dialog_cancel_close_noop_and_invalidation(qapp, app):
    from havvframe.ui.foundry_reconcile_dialog import FoundryReconcileDialog

    _seed(app, pending={BP_B: 4444}, counts={BP_B: 1}, stacks={})
    dlg = FoundryReconcileDialog(app)
    try:
        dlg._table.selectRow(dlg._row_info[BP_B]["row"])
        dlg._count_spin.setValue(9)
        dlg._btn_cancel.click()
        assert dlg._token is None
        assert app._foundry_reconcile_session is None
        assert _pending(app, "pending_count") == {BP_B: 1}
        assert dlg.result() == 0
    finally:
        dlg.deleteLater()
        qapp.processEvents()
    # closeEvent invalidates as well
    dlg2 = FoundryReconcileDialog(app)
    try:
        assert app._foundry_reconcile_session is not None
        dlg2.close()
        assert app._foundry_reconcile_session is None
        assert dlg2._token is None
    finally:
        dlg2.deleteLater()
        qapp.processEvents()
    # no-op apply confirms, writes no events, but moves the epoch
    dlg3 = FoundryReconcileDialog(app)
    try:
        before = app.ledger._revision()
        events_before = _count_events(app)
        dlg3._btn_apply.click()
        assert dlg3.result() == 1
        assert app.ledger._revision() == before + 1
        assert _count_events(app) == events_before
        conf = app.ledger_status()["foundry_reconcile"]
        assert conf is not None and conf["changed_count"] == 0 and conf["checked_count"] == 1
        assert _pending(app, "pending")[BP_B] == 4444
    finally:
        dlg3.deleteLater()
        qapp.processEvents()
    # a second Apply on the same dialog after a conflict does nothing (single-use)
    dlg4 = FoundryReconcileDialog(app)
    try:
        dlg4._table.selectRow(dlg4._row_info[BP_B]["row"])
        dlg4._count_spin.setValue(3)
        app.ledger.add_event("stack", STACK_REF, 1, "reward", "ee_log")
        dlg4._btn_apply.click()
        assert dlg4._btn_apply.isEnabled() is False
        token = dlg4._token
        sid = app._foundry_reconcile_session
        dlg4._btn_apply.click()
        assert dlg4._token is token and app._foundry_reconcile_session == sid
    finally:
        dlg4.deleteLater()
        qapp.processEvents()


def test_dialog_mode_switch_closes_and_invalidates(qapp, app):
    from havvframe.ui.foundry_reconcile_dialog import FoundryReconcileDialog

    _seed(app, pending={}, counts={})
    dlg = FoundryReconcileDialog(app)
    try:
        assert dlg._token is not None
        token = dict(dlg._token)
        app.set_inventory_mode("alecaframe")
        qapp.processEvents()
        assert dlg._closed is True
        assert dlg._token is None
        assert dlg.result() == 0
        assert app._foundry_reconcile_session is None
        assert app.foundry_reconcile_commit(token, {})["ok"] is False
    finally:
        dlg.deleteLater()
        qapp.processEvents()


def test_inventory_foundry_button_enabled_only_in_ledgerx_and_old_buttons_work(qapp, app):
    from PySide6.QtCore import Qt

    from havvframe.ui.foundry_reconcile_dialog import FoundryReconcileDialog
    from havvframe.ui.pages_inventory import InventoryPage

    _seed(app, pending={}, counts={}, stacks={STACK_REF: 3}, upgrades={MOD10: 2})
    page = InventoryPage(app)
    try:
        assert page._btn_foundry_reconcile.text() == "Сверить кузницу"
        assert page._btn_foundry_reconcile.isEnabled() is True
        assert page._btn_foundry_reconcile.isHidden() is False
        tip = page._btn_foundry_reconcile.toolTip()
        assert "job-id" in tip and "снимок может заменить" in tip
        assert page._btn_profile_reconcile.isEnabled() is True
        page._btn_foundry_reconcile.click()
        dlg = page._foundry_dialog
        assert isinstance(dlg, FoundryReconcileDialog)
        assert dlg.testAttribute(Qt.WidgetAttribute.WA_DeleteOnClose) is True
        assert len(page.findChildren(FoundryReconcileDialog)) == 1
        page._btn_foundry_reconcile.click()
        assert page._foundry_dialog is dlg  # no duplicate while visible
        dlg.accept()
        _flush_deletes(qapp)
        assert page._foundry_dialog is None
        assert page.findChildren(FoundryReconcileDialog) == []
        assert _pending(app, "pending_count") == {}

        # old stack/upgrade/equip/profile buttons still open their dialogs
        for button, attr in (
            ("_btn_stack_reconcile", "_stack_dialog"),
            ("_btn_upgrade_reconcile", "_upgrade_dialog"),
            ("_btn_equip_reconcile", "_equip_dialog"),
            ("_btn_profile_reconcile", "_profile_dialog"),
        ):
            getattr(page, button).click()
            old = getattr(page, attr)
            assert old is not None
            old.reject()
            _flush_deletes(qapp)
            assert getattr(page, attr) is None

        app.set_inventory_mode("alecaframe")
        page.reload()
        assert page._btn_foundry_reconcile.isEnabled() is False
        assert page._btn_foundry_reconcile.isHidden() is True
        assert page._btn_profile_reconcile.isEnabled() is False
        assert page._btn_profile_reconcile.isHidden() is True
        assert "LedgerX" in page._btn_foundry_reconcile.toolTip()
        page._btn_foundry_reconcile.click()
        assert page._foundry_dialog is None
        app.set_inventory_mode("ledgerx")
        page.reload()
        assert page._btn_foundry_reconcile.isEnabled() is True
        assert page._btn_foundry_reconcile.isHidden() is False
    finally:
        try:
            page._timer.stop()
            for attr in ("_foundry_dialog", "_profile_dialog", "_equip_dialog",
                         "_upgrade_dialog", "_stack_dialog"):
                existing = getattr(page, attr, None)
                if existing is not None:
                    existing.reject()
            page.deleteLater()
            qapp.processEvents()
        except Exception:  # noqa: BLE001
            pass


def test_inventory_page_repeated_open_close_leaks_no_foundry_dialogs(qapp, app):
    from havvframe.ui.foundry_reconcile_dialog import FoundryReconcileDialog
    from havvframe.ui.pages_inventory import InventoryPage

    _seed(app, pending={BP_A: 100}, counts={BP_A: 1}, stacks={BP_B: 2})
    page = InventoryPage(app)
    try:
        refs = []
        for _ in range(3):
            page._btn_foundry_reconcile.click()
            dlg = page._foundry_dialog
            assert isinstance(dlg, FoundryReconcileDialog)
            refs.append(weakref.ref(dlg))
            assert len(page.findChildren(FoundryReconcileDialog)) == 1
            dlg.reject()
            _flush_deletes(qapp)
            assert page._foundry_dialog is None
            assert page.findChildren(FoundryReconcileDialog) == []
        del dlg
        gc.collect()
        qapp.processEvents()
        assert all(r() is None for r in refs), "closed dialogs must be freed, not kept alive"
    finally:
        try:
            page._timer.stop()
            if page._foundry_dialog is not None:
                page._foundry_dialog.reject()
            page.deleteLater()
            qapp.processEvents()
        except Exception:  # noqa: BLE001
            pass


def test_dialog_disconnects_controller_signal_on_close(qapp, app):
    from havvframe.ui.foundry_reconcile_dialog import FoundryReconcileDialog

    _seed(app, pending={}, counts={})
    dlg = FoundryReconcileDialog(app)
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
    app.inventory_changed.emit(app.snapshot)  # still works after dialog is gone


def test_settings_show_honest_foundry_coverage_and_not_hidden_by_stats(qapp, app):
    from PySide6.QtWidgets import QLabel

    from havvframe.ui.pages_misc import SettingsPage

    _seed(app, pending={}, counts={}, stacks={}, upgrades={})
    page = SettingsPage(app, None)
    try:
        page._refresh_ledger_status()
        assert "не сверялась" in page._foundry_reconcile_label.text()
        assert "данных пока нет" in page._ledger_status_label.text()
        opened = app.foundry_reconcile_open()
        assert app.foundry_reconcile_commit(opened["token"], {BP_A: {"count": 1}})["ok"] is True
        page._refresh_ledger_status()
        text = page._foundry_reconcile_label.text()
        assert "Кузница сверена вручную:" in text
        assert "только заказы по чертежам" in text
        assert "только для одного заказа" in text
        assert "без job-id/ItemId" in text
        assert "состав/ингредиенты/результаты, снаряжение, ранги и валюты не проверялись" in text
        assert "снимок может заменить" in text
        assert "полностью" not in text.lower() and "весь инвентарь" not in text.lower()
        # has_state/items do not count pending: the generic line must not claim «нет данных»
        assert app.ledger.stats()["has_state"] is False
        assert "данных пока нет" not in page._ledger_status_label.text()
        assert "кузниц" in page._ledger_status_label.text().lower()
        # stack/upgrade/equip/profile labels stay separate
        for label in (page._stack_reconcile_label, page._upgrade_reconcile_label,
                      page._equip_reconcile_label, page._profile_reconcile_label):
            assert "не сверял" in label.text()
        # the honest status is also exposed in the status() snapshot
        opened = app.foundry_reconcile_open()
        app.foundry_reconcile_commit(opened["token"], {})
        assert app.status()["inventory"]["foundry_reconcile"]["scope"] == "foundry_pending"
        page._refresh_ledger_status()
        latest = app.ledger_status()["foundry_reconcile"]
        assert page._foundry_reconcile_label.text().startswith("Кузница сверена вручную:")
        assert f"изменено: {latest['changed_count']}" in page._foundry_reconcile_label.text()
    finally:
        page.deleteLater()
        qapp.processEvents()


# ----------------------------------------------------- Checker must-fix regressions
def test_dialog_zero_count_pair_completion_is_shown_and_not_deleted_by_noop(qapp, app):
    """Regression: count=0 + completion_ms=1000 must not be «—» nor silently deleted."""
    from havvframe.ui.foundry_reconcile_dialog import FoundryReconcileDialog

    ref = "/Lotus/Recipe/ZeroPairApp"
    _seed(app, pending={BP_A: 5000}, counts={BP_A: 1}, stacks={})
    app.db.execute(
        "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
        "VALUES ('pending', ?, 1000, 1.0)",
        (ref,),
    )
    app.db.execute(
        "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
        "VALUES ('pending_count', ?, 0, 1.0)",
        (ref,),
    )
    dlg = FoundryReconcileDialog(app)
    dlg.show()
    try:
        info = dlg._row_info[ref]
        assert info["base"] == 0 and info["base_completion"] == 1000
        # the stored completion is visible (never hidden behind «—»)
        when_cell = dlg._table.item(int(info["row"]), dlg._COL_WHEN).text()
        assert "сохранено" in when_cell
        assert "1970" in when_cell or "1969" in when_cell
        # right after open the broken zero row is NOT a change
        assert dlg._targets() == {}
        assert "Изменено: 0" in dlg._counters_label.text()
        # its editor explains the broken pair and offers an explicit delete
        dlg._table.selectRow(info["row"])
        assert "сохранено время готовности" in dlg._editor_note.text()
        assert dlg._btn_delete_row.isEnabled() is True
        assert dlg._targets() == {}
        # editing another row must not delete the zero-count pair
        dlg._table.selectRow(dlg._row_info[BP_A]["row"])
        dlg._count_spin.setValue(2)
        assert dlg._targets() == {BP_A: {"count": 2}}
        dlg._btn_apply.click()
        assert dlg.result() == 1
        assert _pending(app, "pending")[ref] == 1000
        assert _pending(app, "pending_count")[ref] == 0
        assert _pending(app, "pending_count")[BP_A] == 2
        conf = app.ledger_status()["foundry_reconcile"]
        assert conf["changed_count"] == 1 and conf["checked_count"] == 2
    finally:
        dlg.deleteLater()
        qapp.processEvents()
    # reopen: still no implicit delete; only the explicit button requests deletion
    dlg2 = FoundryReconcileDialog(app)
    try:
        info = dlg2._row_info[ref]
        dlg2._table.selectRow(info["row"])
        assert dlg2._targets() == {}
        dlg2._btn_delete_row.click()
        assert dlg2._targets() == {ref: {"count": 0}}
        assert "Изменено: 1" in dlg2._counters_label.text()
        assert "удал" in dlg2._table.item(int(info["row"]), dlg2._COL_AFTER).text().lower()
        dlg2._btn_apply.click()
        assert dlg2.result() == 1
        assert ref not in _pending(app, "pending")
        assert ref not in _pending(app, "pending_count")
    finally:
        dlg2.deleteLater()
        qapp.processEvents()


def test_dialog_zero_count_pair_noop_apply_keeps_state_and_changed_count_zero(qapp, app):
    from havvframe.ui.foundry_reconcile_dialog import FoundryReconcileDialog

    ref = "/Lotus/Recipe/ZeroOnly"
    _seed(app, pending={}, counts={}, stacks={})
    app.db.execute(
        "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
        "VALUES ('pending', ?, 1000, 1.0)",
        (ref,),
    )
    app.db.execute(
        "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
        "VALUES ('pending_count', ?, 0, 1.0)",
        (ref,),
    )
    dlg = FoundryReconcileDialog(app)
    try:
        assert dlg._targets() == {}
        dlg._btn_apply.click()
        assert dlg.result() == 1
        assert _pending(app, "pending")[ref] == 1000
        assert _pending(app, "pending_count")[ref] == 0
        conf = app.ledger_status()["foundry_reconcile"]
        assert conf["checked_count"] == 1 and conf["changed_count"] == 0
    finally:
        dlg.deleteLater()
        qapp.processEvents()


def test_broken_stack_qty_does_not_wipe_pending_presence_flag(qapp, app):
    """Regression: one broken qty in stack must not make pending_present False."""
    from havvframe.ui.foundry_reconcile_dialog import FoundryReconcileDialog

    _seed(app, pending={BP_A: 5000}, counts={BP_A: 1}, stacks={STACK_REF: 3})
    app.db.execute(
        "UPDATE ledger_state SET qty = 'not-a-number' WHERE section = 'stack' AND ref = ?",
        (STACK_REF,),
    )
    # state() is robust as well now; the per-row flag comes from a direct SQL query
    assert app.ledger.state()["stack"][STACK_REF] == 0
    opened = app.foundry_reconcile_open()
    assert opened["ok"] is True
    row = {r["ref"]: r for r in opened["rows"]}[BP_A]
    assert row["pending_present"] is True and row["broken"] is False
    app.foundry_reconcile_close(opened["session_id"])

    dlg = FoundryReconcileDialog(app)
    try:
        info = dlg._row_info[BP_A]
        assert info["pending_present"] is True
        assert dlg._targets() == {}
        # add another blueprint explicitly; the untouched BP_A keeps its completion
        dlg._catalog_edit.setText(_catalog(app, BP_FORMA)["en_name"])
        dlg._btn_add.click()
        assert dlg._targets() == {BP_FORMA: {"count": 1}}
        dlg._btn_apply.click()
        assert dlg.result() == 1
        assert _pending(app, "pending")[BP_A] == 5000
        assert _pending(app, "pending_count")[BP_A] == 1
        assert _pending(app, "pending_count")[BP_FORMA] == 1
        conf = app.ledger_status()["foundry_reconcile"]
        assert conf["changed_count"] == 1 and conf["checked_count"] == 1
    finally:
        dlg.deleteLater()
        qapp.processEvents()


def test_non_finite_stored_values_are_visible_marked_and_repairable(qapp, app):
    from havvframe.ui.foundry_reconcile_dialog import FoundryReconcileDialog

    ref_time = "/Lotus/Recipe/InfTime"
    ref_count = "/Lotus/Recipe/InfCount"
    _seed(app, pending={ref_time: 2000}, counts={ref_time: 1}, stacks={})
    app.db.execute(
        "UPDATE ledger_state SET qty = 9e999 WHERE section = 'pending' AND ref = ?",
        (ref_time,),
    )
    app.db.execute(
        "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
        "VALUES ('pending', ?, 0, 1.0)",
        (ref_count,),
    )
    app.db.execute(
        "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
        "VALUES ('pending_count', ?, 9e999, 1.0)",
        (ref_count,),
    )
    opened = app.foundry_reconcile_open()
    assert opened["ok"] is True
    rows = {r["ref"]: r for r in opened["rows"]}
    assert rows[ref_time]["broken"] is True and rows[ref_time]["count"] == 1
    assert rows[ref_time]["completion_ms"] == 0
    assert rows[ref_count]["broken"] is True and rows[ref_count]["count"] == 0
    app.foundry_reconcile_close(opened["session_id"])

    dlg = FoundryReconcileDialog(app)
    try:
        # untouched broken values send nothing and stay untouched
        assert dlg._targets() == {}
        dlg._table.selectRow(dlg._row_info[ref_time]["row"])
        assert "повреждённое" in dlg._editor_note.text()
        assert dlg._time_spin.isEnabled() is True
        dlg._time_spin.setValue(30)
        targets = dlg._targets()
        assert targets[ref_time]["count"] == 1
        assert targets[ref_time]["completion_ms"] > time.time() * 1000
        # repair the broken count row by setting a positive count
        dlg._table.selectRow(dlg._row_info[ref_count]["row"])
        assert "повреждённое" in dlg._editor_note.text()
        dlg._count_spin.setValue(1)
        assert dlg._targets()[ref_count] == {"count": 1}
        dlg._btn_apply.click()
        assert dlg.result() == 1
        assert _pending(app, "pending")[ref_time] > int(time.time() * 1000)
        assert _pending(app, "pending_count")[ref_time] == 1
        assert _pending(app, "pending_count")[ref_count] == 1
        assert _pending(app, "pending")[ref_count] == 0
        tok = app.ledger.foundry_reconcile_token()
        assert tok["broken"] == []
    finally:
        dlg.deleteLater()
        qapp.processEvents()


# ----------------------------------------------------- zero-count -> single-order regressions
def test_zero_count_to_one_preserves_valid_completion_and_note_is_honest(qapp, app):
    """Regression: 0→1 with a stored valid completion must not reset it to unknown."""
    from havvframe.ui.foundry_reconcile_dialog import FoundryReconcileDialog

    ref = "/Lotus/Recipe/ZeroToSingle"
    base_completion = int(time.time() * 1000) + 3_600_000
    _seed(app, pending={ref: base_completion}, counts={ref: 0}, stacks={})
    dlg = FoundryReconcileDialog(app)
    try:
        info = dlg._row_info[ref]
        assert info["base"] == 0 and info["base_completion"] == base_completion
        assert info["editable"] is True and info["completion_editable"] is True
        dlg._table.selectRow(info["row"])
        assert dlg._targets() == {}
        assert dlg._time_spin.isEnabled() is False  # count is still 0
        dlg._count_spin.setValue(1)
        assert info["target"] == 1
        # the field is enabled for target==1 and the note no longer claims read-only
        assert dlg._time_spin.isEnabled() is True
        note = dlg._editor_note.text()
        assert "Готовность по книге:" in note
        assert "останется прежним" in note
        assert "вне допустимого диапазона" not in note.lower()
        assert "только чтение" not in note.lower()
        assert "неизвестно" not in note.split("Заказов:")[1].split("Строка «новая»")[0]
        assert dlg._targets() == {ref: {"count": 1, "completion_ms": base_completion}}
        assert "Изменено: 1" in dlg._counters_label.text()
        after_cell = dlg._table.item(int(info["row"]), dlg._COL_AFTER).text()
        assert "1 заказ" in after_cell
        dlg._btn_apply.click()
        assert dlg.result() == 1
        assert _pending(app, "pending")[ref] == base_completion
        assert _pending(app, "pending_count")[ref] == 1
        conf = app.ledger_status()["foundry_reconcile"]
        assert conf["checked_count"] == 1 and conf["changed_count"] == 1
        token = app.ledger.foundry_reconcile_token()
        assert token["rows"][ref] == {"count": 1, "completion_ms": base_completion}
        assert token["broken"] == []
    finally:
        dlg.deleteLater()
        qapp.processEvents()

    # reopen: editing the minutes is still an explicit new value
    dlg2 = FoundryReconcileDialog(app)
    try:
        info = dlg2._row_info[ref]
        dlg2._table.selectRow(info["row"])
        assert info["base"] == 1 and info["base_completion"] == base_completion
        assert dlg2._targets() == {}
        before = int(time.time() * 1000)
        dlg2._time_spin.setValue(30)
        after = int(time.time() * 1000)
        spec = dlg2._targets()[ref]
        assert spec["count"] == 1
        assert before + 30 * 60_000 <= spec["completion_ms"] <= after + 30 * 60_000
        assert spec["completion_ms"] != base_completion
        dlg2._btn_apply.click()
        assert dlg2.result() == 1
        new_completion = _pending(app, "pending")[ref]
        assert new_completion != base_completion
        assert new_completion >= before + 30 * 60_000
    finally:
        dlg2.deleteLater()
        qapp.processEvents()

    # count > 1 -> completion becomes unknown on purpose
    dlg3 = FoundryReconcileDialog(app)
    try:
        info = dlg3._row_info[ref]
        dlg3._table.selectRow(info["row"])
        dlg3._count_spin.setValue(2)
        assert dlg3._time_spin.isEnabled() is False
        assert dlg3._targets() == {ref: {"count": 2}}
        dlg3._btn_apply.click()
        assert dlg3.result() == 1
        assert _pending(app, "pending")[ref] == 0
        assert _pending(app, "pending_count")[ref] == 2
        token = app.ledger.foundry_reconcile_token()
        assert token["rows"][ref] == {"count": 2, "completion_ms": 0}
    finally:
        dlg3.deleteLater()
        qapp.processEvents()


def test_zero_count_to_one_with_explicit_minutes_uses_new_completion(qapp, app):
    from havvframe.ui.foundry_reconcile_dialog import FoundryReconcileDialog

    ref = "/Lotus/Recipe/ZeroToSingleEdited"
    base_completion = int(time.time() * 1000) + 3_600_000
    _seed(app, pending={ref: base_completion}, counts={ref: 0}, stacks={})
    dlg = FoundryReconcileDialog(app)
    try:
        dlg._table.selectRow(dlg._row_info[ref]["row"])
        dlg._count_spin.setValue(1)
        assert dlg._time_spin.isEnabled() is True
        before = int(time.time() * 1000)
        dlg._time_spin.setValue(45)
        after = int(time.time() * 1000)
        spec = dlg._targets()[ref]
        assert spec["count"] == 1
        assert before + 45 * 60_000 <= spec["completion_ms"] <= after + 45 * 60_000
        assert spec["completion_ms"] != base_completion
        dlg._btn_apply.click()
        assert dlg.result() == 1
        stored = _pending(app, "pending")[ref]
        assert stored != base_completion and stored >= before + 45 * 60_000
        assert _pending(app, "pending_count")[ref] == 1
    finally:
        dlg.deleteLater()
        qapp.processEvents()


def test_negative_completion_is_marked_broken_read_only_until_explicit_repair(qapp, app):
    from havvframe.ui.foundry_reconcile_dialog import FoundryReconcileDialog

    ref = "/Lotus/Recipe/NegativeCompletion"
    _seed(app, pending={ref: 5000}, counts={ref: 1}, stacks={})
    app.db.execute(
        "UPDATE ledger_state SET qty = -5 WHERE section = 'pending' AND ref = ?", (ref,)
    )
    token = app.ledger.foundry_reconcile_token()
    assert token["rows"][ref] == {"count": 1, "completion_ms": -5}
    assert ref in token["broken"]
    dlg = FoundryReconcileDialog(app)
    try:
        info = dlg._row_info[ref]
        assert info["broken"] is True and info["base_completion"] == -5
        when = dlg._table.item(int(info["row"]), dlg._COL_WHEN).text()
        assert "некорректное" in when.lower() and "-5" in when
        dlg._table.selectRow(info["row"])
        note = dlg._editor_note.text()
        assert "некорректное время" in note.lower()
        assert "повреждённое" in note.lower()
        assert dlg._targets() == {}  # untouched: preserved, no silent normalisation
        assert dlg._time_spin.isEnabled() is True  # explicit repair is possible
        dlg._time_spin.setValue(10)
        spec = dlg._targets()[ref]
        assert spec["count"] == 1 and spec["completion_ms"] > time.time() * 1000
        dlg._btn_apply.click()
        assert dlg.result() == 1
        assert _pending(app, "pending")[ref] > int(time.time() * 1000)
        assert app.ledger.foundry_reconcile_token()["broken"] == []
    finally:
        dlg.deleteLater()
        qapp.processEvents()
