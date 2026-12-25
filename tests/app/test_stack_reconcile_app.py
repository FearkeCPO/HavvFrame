"""Stage 8: manual stack reconciliation — controller + offscreen UI tests (no network)."""
from __future__ import annotations

import pytest

from havvframe.app import HavvFrameApp
from havvframe.core.config import AppConfig
from havvframe.core.models import InventorySnapshot
from havvframe.inventory.ledger import STACK_RECONCILE_MAX_QTY
from havvframe.ui.data import inventory_rows

PRIME_SLUG = "redeemer_prime_blade"
UNKNOWN_REF = "/Lotus/Types/Items/MiscItems/UnknownThing"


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


def _prime(app: HavvFrameApp) -> dict:
    item = app.catalog.get_item_by_slug(PRIME_SLUG)
    assert isinstance(item, dict)
    return item


def _seed(app: HavvFrameApp, stacks: dict[str, int]) -> None:
    app.ledger.clear()
    snap = InventorySnapshot()
    snap.stacks = {str(k): int(v) for k, v in stacks.items()}
    snap.platinum = 11
    snap.credits = 100
    app.ledger.apply_snapshot(snap, "seed", ts=10.0)
    app._apply_inventory_view()


def _ledger_rows(app: HavvFrameApp, tab: str) -> dict[str, dict]:
    return {r["id"]: r for r in inventory_rows(app.db, tab, mode="ledgerx")}


# --------------------------------------------------------------------------- controller
def test_controller_open_commit_updates_read_model_marks_limit_and_status(app):
    prime = _prime(app)
    ref = prime["game_ref"]
    _seed(app, {ref: 2, UNKNOWN_REF: 1})
    opened = app.stack_reconcile_open()
    assert opened and opened["ok"] is True
    assert opened["token"]["rows"] == {ref: 2, UNKNOWN_REF: 1}
    rows = {r["ref"]: r for r in opened["rows"]}
    assert rows[ref]["qty"] == 2
    assert rows[ref]["name"] == prime["ru_name"]
    assert rows[ref]["category"] == prime["category"]
    assert rows[ref]["en_name"] == prime["en_name"]
    assert rows[UNKNOWN_REF]["qty"] == 1
    assert rows[UNKNOWN_REF]["name"]  # human fallback, no crash
    assert rows[UNKNOWN_REF]["category"] == ""

    new_ref = "/Lotus/Types/Items/MiscItems/BrandNewStack"
    result = app.stack_reconcile_commit(
        opened["token"], {ref: 5, UNKNOWN_REF: 0, new_ref: 3}
    )
    assert result["ok"] is True and result["conflict"] is False
    assert result["checked_count"] == 2 and result["changed_count"] == 3
    assert result["confirmed_at"] > 0
    assert app.ledger.state()["stack"] == {ref: 5, new_ref: 3}

    # read model / marks / sale limit / snapshot all follow the committed book
    assert _ledger_rows(app, "prime")[prime["id"]]["count"] == 5
    assert app.inventory.load_snapshot().stacks[ref] == 5
    assert app.snapshot.stacks[ref] == 5
    marks = app.inventory.marks_for_item(prime["id"])
    assert marks.owned is True and marks.owned_count == 5
    assert app._sellable_quantity(prime["id"]) == 5

    st = app.ledger_status()
    rec = st["stack_reconcile"]
    assert rec is not None
    assert rec["scope"] == "stack" and rec["source"] == "manual_reconcile"
    assert rec["checked_count"] == 2 and rec["changed_count"] == 3
    assert rec["confirmed_at"] == result["confirmed_at"]
    meta = app.ledger.meta_get("stack_reconcile_v1")
    assert meta["scope"] == "stack" and meta["source"] == "manual_reconcile"
    assert meta["checked_count"] == 2 and meta["changed_count"] == 3
    assert meta["session_id"] == opened["token"]["session_id"]
    # not presented as a full inventory check
    assert "complete" not in meta

    # the token was consumed: replaying it is refused and changes nothing
    again = app.stack_reconcile_commit(opened["token"], {ref: 9})
    assert again["ok"] is False and again["conflict"] is True
    assert app.ledger.state()["stack"][ref] == 5


def test_controller_search_ru_en_min_length_and_mode_gate(app):
    kuva = app.db.query_one(
        "SELECT game_ref, ru_name, en_name, category FROM items "
        "WHERE game_ref LIKE '%Kuva%' AND ru_name IS NOT NULL AND ru_name != '' LIMIT 1"
    )
    assert kuva and kuva["en_name"]
    for query in (kuva["ru_name"][:4], kuva["ru_name"][:4].lower(),
                  kuva["en_name"][:4], kuva["en_name"][:4].lower()):
        results = app.stack_reconcile_search(query, limit=20)
        hits = [r for r in results if r["ref"] == kuva["game_ref"]]
        assert hits, query
        assert hits[0]["name"] == kuva["ru_name"]
        assert hits[0]["category"] == kuva["category"]
        assert hits[0]["en_name"] == kuva["en_name"]
    assert app.stack_reconcile_search("k") == []
    assert app.stack_reconcile_search("") == []
    app.set_inventory_mode("alecaframe")
    assert app.stack_reconcile_search(kuva["en_name"][:4]) == []
    assert app.stack_reconcile_open() is None


def test_controller_search_includes_full_registry_with_wfm_priority(app):
    from havvframe.core.catalog import normalize_game_ref

    forma = "/Lotus/Types/Items/MiscItems/Forma"
    ash_chassis = "/Lotus/Types/Recipes/WarframeRecipes/AshChassisComponent"
    kuva = "/Lotus/Types/Items/MiscItems/Kuva"
    before_items = app.db.query(
        "SELECT game_ref, ru_name, en_name, category, is_blueprint "
        "FROM items ORDER BY game_ref"
    )
    wfm_refs = {normalize_game_ref(str(row["game_ref"])) for row in before_items}
    # Registry-only items are absent from the WFM items table but searchable.
    assert app.db.query_one(
        "SELECT game_ref FROM items WHERE game_ref = ?", (forma,)
    ) is None
    assert app.db.query_one(
        "SELECT game_ref FROM items WHERE game_ref = ?", (ash_chassis,)
    ) is None
    hits = app.stack_reconcile_search("Форма", limit=50)
    by_ref = {r["ref"]: r for r in hits}
    assert len(by_ref) == len(hits)  # no duplicate refs in the union
    assert forma in by_ref
    assert by_ref[forma]["name"] == "Форма"
    assert by_ref[forma]["en_name"] == "Forma"
    assert by_ref[forma]["category"] == "Equipment Adapter"
    assert "/Lotus/StoreItems/Types/Items/MiscItems/Forma" not in by_ref
    assert all({"ref", "name", "en_name", "category"} <= set(r) for r in hits)
    # Alias-only RU/EN queries reach the registry (WFM has no such raw names).
    for query in ("Ash Chassis", "Эш Каркас"):
        found = app.stack_reconcile_search(query, limit=20)
        ash = next((r for r in found if r["ref"] == ash_chassis), None)
        assert ash is not None, query
        assert ash["name"] == "Каркас" and ash["en_name"] == "Chassis"
        assert ash["category"] == "Components"
    # WFM entry wins (and is not duplicated) for a known item.
    wfm = app.db.query_one(
        "SELECT game_ref, ru_name, en_name, category FROM items WHERE game_ref = ?",
        (kuva,),
    )
    assert wfm and wfm["en_name"]
    hits = app.stack_reconcile_search("Кува", limit=50)
    matching = [r for r in hits if normalize_game_ref(r["ref"]) == kuva]
    assert len(matching) == 1
    assert matching[0]["ref"] == kuva
    assert matching[0]["name"] == wfm["ru_name"]
    assert matching[0]["en_name"] == wfm["en_name"]
    assert matching[0]["category"] == wfm["category"]
    # The union still honors the requested limit without duplicate refs.
    broad = app.stack_reconcile_search("каркас", limit=10)
    assert len(broad) == 10
    assert len({normalize_game_ref(r["ref"]) for r in broad}) == len(broad)
    assert app.stack_reconcile_search("а", limit=50) == []
    # Registry results are restricted to conservative stack items BEFORE the
    # output limit; non-stack registry-only matches never leak.
    from havvframe.core.game_items import get_game_items
    from havvframe.inventory.normalizer import is_registry_stack_item

    registry = get_game_items()
    # "Photobooth"/"Dangerroom" match only registry non-stack junk (WFM: none).
    assert app.ledger_search_items("Photobooth", 20) == []
    assert app.ledger_search_items("Dangerroom", 20) == []
    assert app.stack_reconcile_search("Photobooth", limit=50) == []
    assert app.stack_reconcile_search("Dangerroom", limit=50) == []
    # "Prex" has several non-stack registry refs and one stack blueprint.
    assert app.ledger_search_items("Prex", 20) == []
    prex_hits = app.stack_reconcile_search("Prex", limit=50)
    assert prex_hits
    for row in prex_hits:
        record = registry.get(row["ref"])
        assert record is not None and is_registry_stack_item(record), row["ref"]
    # Broad queries with dozens of non-stack registry hits still return stack
    # items; registry-only rows must pass the selector (WFM rows are legacy).
    for query in ("Кува", "Axi A2"):
        for row in app.stack_reconcile_search(query, limit=50):
            if normalize_game_ref(row["ref"]) in wfm_refs:
                continue
            record = registry.get(row["ref"])
            assert record is not None
            assert is_registry_stack_item(record), row["ref"]
    # "Axi A2" registry-only hits are all non-stack relics, so only the
    # pre-existing WFM relic rows remain and the limit is filled correctly.
    axi_hits = app.stack_reconcile_search("Axi A2", limit=50)
    assert axi_hits
    assert all(normalize_game_ref(row["ref"]) in wfm_refs for row in axi_hits)
    # Searching never writes to the WFM catalog.
    assert app.db.query(
        "SELECT game_ref, ru_name, en_name, category, is_blueprint "
        "FROM items ORDER BY game_ref"
    ) == before_items


def test_controller_conflict_is_atomic_and_new_token_succeeds(app):
    prime = _prime(app)
    ref = prime["game_ref"]
    _seed(app, {ref: 2})
    opened = app.stack_reconcile_open()
    token = opened["token"]
    events_before = app.db.query_one("SELECT COUNT(*) AS n FROM ledger_events")["n"]
    # an ordinary reward arrives while the dialog would be open
    assert app.ledger.add_event("stack", ref, 1, "reward", "ee_log") is True
    state_after_reward = app.ledger.state()
    events_after_reward = app.db.query_one("SELECT COUNT(*) AS n FROM ledger_events")["n"]
    assert events_after_reward == events_before + 1

    conflict = app.stack_reconcile_commit(token, {ref: 5})
    assert conflict["ok"] is False and conflict["conflict"] is True
    assert conflict["error"]
    assert app.ledger.state() == state_after_reward
    assert app.db.query_one("SELECT COUNT(*) AS n FROM ledger_events")["n"] == events_after_reward
    assert app.ledger.meta_get("stack_reconcile_v1") is None
    # retry of the same token never reaches the core (single-use session)
    retry = app.stack_reconcile_commit(token, {ref: 5})
    assert retry["ok"] is False and retry["conflict"] is True
    assert app.ledger.state() == state_after_reward

    # reconnect with a fresh read: reward is visible, final target applies from it
    reopened = app.stack_reconcile_open()
    assert reopened["ok"] is True
    assert reopened["token"]["rows"][ref] == 3
    assert reopened["token"]["event_hi"] > token["event_hi"]
    assert reopened["token"]["session_id"] != token["session_id"]
    final = app.stack_reconcile_commit(reopened["token"], {ref: 5})
    assert final["ok"] is True and final["changed_count"] == 1
    assert app.ledger.state()["stack"][ref] == 5
    # events: the reward (+1) and the reconcile (+2) — nothing lost, nothing duplicated
    reconcile = app.db.query(
        "SELECT delta FROM ledger_events WHERE source = 'manual_reconcile' ORDER BY id"
    )
    assert [int(r["delta"]) for r in reconcile] == [2]
    rec = app.ledger_status()["stack_reconcile"]
    assert rec["checked_count"] == 1 and rec["changed_count"] == 1


def test_mode_switch_and_close_invalidate_old_token(app):
    prime = _prime(app)
    ref = prime["game_ref"]
    _seed(app, {ref: 2})
    opened = app.stack_reconcile_open()
    token = opened["token"]
    app.set_inventory_mode("alecaframe")
    refused = app.stack_reconcile_commit(token, {ref: 9})
    assert refused["ok"] is False and refused["conflict"] is True
    assert app.ledger.state()["stack"][ref] == 2
    assert app.ledger.meta_get("stack_reconcile_v1") is None
    assert app.stack_reconcile_open() is None

    app.set_inventory_mode("ledgerx")
    assert app.stack_reconcile_commit(token, {ref: 9})["ok"] is False
    assert app.ledger.state()["stack"][ref] == 2

    second = app.stack_reconcile_open()
    assert second and second["ok"] is True
    assert app.stack_reconcile_close(second["token"]["session_id"]) is True
    assert app.stack_reconcile_close(second["token"]["session_id"]) is False
    assert app.stack_reconcile_commit(second["token"], {ref: 9})["ok"] is False
    assert app.ledger.state()["stack"][ref] == 2
    assert app.ledger.meta_get("stack_reconcile_v1") is None


def test_manual_set_qty_still_works_and_never_sets_confirmation(app):
    prime = _prime(app)
    ref = prime["game_ref"]
    _seed(app, {ref: 2})
    assert app.manual_set_qty(ref, 6) is True
    assert app.ledger.state()["stack"][ref] == 6
    assert app.inventory.marks_for_item(prime["id"]).owned_count == 6
    assert _ledger_rows(app, "prime")[prime["id"]]["count"] == 6
    assert app.ledger.stack_reconcile_status() is None
    assert app.ledger_status()["stack_reconcile"] is None
    # a reward/sale also never creates the confirmation
    app.ledger.add_event("stack", ref, 1, "reward", "ee_log")
    assert app.ledger.stack_reconcile_status() is None


# --------------------------------------------------------------------------- UI: buttons
def test_inventory_button_enabled_only_in_ledgerx(qapp, app):
    from havvframe.ui.pages_inventory import InventoryPage
    from havvframe.ui.stack_reconcile_dialog import StackReconcileDialog

    prime = _prime(app)
    _seed(app, {prime["game_ref"]: 2})
    page = InventoryPage(app)
    try:
        assert page._btn_stack_reconcile.isEnabled() is True
        assert page._btn_stack_reconcile.isHidden() is False
        assert "только стеки" in page._btn_stack_reconcile.toolTip()
        page._btn_stack_reconcile.click()
        assert isinstance(page._stack_dialog, StackReconcileDialog)
        page._stack_dialog.reject()
        qapp.processEvents()
        assert page._stack_dialog is None

        app.set_inventory_mode("alecaframe")
        page.reload()
        assert page._btn_stack_reconcile.isEnabled() is False
        assert page._btn_stack_reconcile.isHidden() is True
        assert "LedgerX" in page._btn_stack_reconcile.toolTip()
        page._btn_stack_reconcile.click()
        assert page._stack_dialog is None

        app.set_inventory_mode("ledgerx")
        page.reload()
        assert page._btn_stack_reconcile.isEnabled() is True
        assert page._btn_stack_reconcile.isHidden() is False
    finally:
        try:
            page._timer.stop()
            if page._stack_dialog is not None:
                page._stack_dialog.reject()
            page.deleteLater()
            qapp.processEvents()
        except Exception:  # noqa: BLE001
            pass


def test_inventory_reconcile_visibility_follows_real_mode_switch(qapp, app):
    """The real signal path: set_inventory_mode -> inventory_changed -> MainWindow reload."""
    from PySide6.QtTest import QTest

    from havvframe.ui.main_window import MainWindow

    window = MainWindow(app)
    try:
        window.resize(1000, 660)
        window.show()
        window.show_page("inventory")
        QTest.qWait(50)
        page = window._inventory_page
        reconcile = (
            page._btn_stack_reconcile,
            page._btn_upgrade_reconcile,
            page._btn_equip_reconcile,
            page._btn_profile_reconcile,
            page._btn_foundry_reconcile,
        )
        assert all(btn.isVisible() for btn in reconcile)

        app.set_inventory_mode("alecaframe")
        QTest.qWait(100)
        assert all(btn.isHidden() and not btn.isVisible() for btn in reconcile)
        assert page._reconcile_actions.isHidden() is True
        assert page._btn_refresh.isVisible() and page._btn_my_orders.isVisible()

        app.set_inventory_mode("ledgerx")
        QTest.qWait(100)
        assert all(btn.isVisible() for btn in reconcile)
        assert page._reconcile_actions.isVisible() is True
    finally:
        try:
            window._refresh_timer.stop()
            window.hide()
            window.deleteLater()
            qapp.processEvents()
        except Exception:  # noqa: BLE001
            pass


# --------------------------------------------------------------------------- UI: dialog
def test_dialog_shows_rows_names_category_qty_search_and_edit(qapp, app):
    from havvframe.ui.stack_reconcile_dialog import StackReconcileDialog

    prime = _prime(app)
    ref = prime["game_ref"]
    _seed(app, {ref: 2, UNKNOWN_REF: 4})
    dlg = StackReconcileDialog(app)
    try:
        assert dlg._token is not None
        assert dlg._table.rowCount() == 2
        info = dlg._row_info[ref]
        assert info["base"] == 2 and info["spin"].value() == 2
        assert info["name"] == prime["ru_name"]
        assert info["category"] == prime["category"]
        assert info["delta_item"].text() == "—"
        unknown = dlg._row_info[UNKNOWN_REF]
        assert unknown["base"] == 4 and unknown["spin"].value() == 4
        assert unknown["name"] == "UnknownThing"  # human fallback from the ref
        assert unknown["category"] == ""
        assert dlg._table.item(unknown["row"], 1).text() == "—"
        assert "Проверено в книге: 2" in dlg._counters_label.text()
        assert "Изменено: 0" in dlg._counters_label.text()
        assert "Конфликт: нет" in dlg._counters_label.text()
        # spin range is 0..the shared maximum and 0 means delete
        for row in dlg._row_info.values():
            assert row["spin"].minimum() == 0
            assert row["spin"].maximum() == STACK_RECONCILE_MAX_QTY

        # search by existing name (case-insensitive), ref and category
        dlg._filter_edit.setText(prime["ru_name"].upper())
        assert not dlg._table.isRowHidden(info["row"])
        assert dlg._table.isRowHidden(unknown["row"])
        dlg._filter_edit.setText("unknownthing")
        assert not dlg._table.isRowHidden(unknown["row"])
        assert dlg._table.isRowHidden(info["row"])
        dlg._filter_edit.setText(prime["category"])
        assert not dlg._table.isRowHidden(info["row"])
        dlg._filter_edit.setText("")
        assert not dlg._table.isRowHidden(info["row"])
        assert not dlg._table.isRowHidden(unknown["row"])

        info["spin"].setValue(5)
        assert info["delta_item"].text() == "+3"
        assert "Изменено: 1" in dlg._counters_label.text()
        info["spin"].setValue(0)
        assert info["delta_item"].text() == "−2"
        assert info["spin"].value() == 0
        assert "Изменено: 1" in dlg._counters_label.text()
    finally:
        dlg.reject()
        dlg.deleteLater()
        qapp.processEvents()


def test_dialog_catalog_search_ru_en_adds_explicit_new_stack_and_applies(qapp, app):
    from PySide6.QtCore import Qt
    from havvframe.ui.stack_reconcile_dialog import StackReconcileDialog

    prime = _prime(app)
    ref = prime["game_ref"]
    _seed(app, {ref: 2})
    hit = app.db.query_one(
        "SELECT game_ref, ru_name, en_name, category FROM items "
        "WHERE game_ref LIKE '%Kuva%' AND ru_name IS NOT NULL AND ru_name != '' LIMIT 1"
    )
    assert hit and hit["game_ref"] != ref and hit["game_ref"] not in app.ledger.state()["stack"]
    dlg = StackReconcileDialog(app)
    try:
        # RU search works case-insensitively; category/name are visible in the list
        dlg._catalog_edit.setText(hit["ru_name"][:4].lower())
        assert dlg._catalog_list.count() >= 1
        assert not dlg._catalog_list.isHidden()
        labels = [dlg._catalog_list.item(i).text() for i in range(dlg._catalog_list.count())]
        assert any(hit["ru_name"] in t for t in labels)
        assert any(hit["category"] in t for t in labels)
        target_row = None
        for i in range(dlg._catalog_list.count()):
            data = dlg._catalog_list.item(i).data(Qt.ItemDataRole.UserRole)
            if isinstance(data, dict) and data.get("ref") == hit["game_ref"]:
                target_row = i
                break
        assert target_row is not None
        dlg._catalog_list.setCurrentRow(target_row)
        assert dlg._btn_add.isEnabled() is True
        dlg._btn_add.click()
        assert hit["game_ref"] in dlg._row_info
        added = dlg._row_info[hit["game_ref"]]
        assert added["new"] is True and added["base"] == 0
        assert added["spin"].value() == 0  # old qty is 0; user sets the final one
        assert added["category"] == hit["category"]
        assert "Новых: 1" in dlg._counters_label.text()
        # the added item is shown under the "not in the book yet" label
        assert "нет в книге" in dlg._table.item(added["row"], 2).text()

        # EN search finds the same item; double add never duplicates a row
        dlg._catalog_edit.setText(hit["en_name"][:4].lower())
        assert dlg._catalog_list.count() >= 1
        dlg._catalog_list.setCurrentRow(target_row)
        dlg._btn_add.click()
        assert dlg._table.rowCount() == 2

        added["spin"].setValue(3)
        assert "Изменено: 1" in dlg._counters_label.text()
        dlg._btn_apply.click()
        assert dlg.result() == 1  # QDialog.Accepted
        assert app.ledger.state()["stack"][hit["game_ref"]] == 3
        assert app.ledger.state()["stack"][ref] == 2
        assert app.ledger.stack_reconcile_status() is not None
        rec = app.ledger_status()["stack_reconcile"]
        assert rec["checked_count"] == 1 and rec["changed_count"] == 1
        # the new stack row is visible in the live Items read model
        rows = {r["game_ref"]: r for r in inventory_rows(app.db, "items", mode="ledgerx")}
        assert hit["game_ref"] in rows and rows[hit["game_ref"]]["count"] == 3
        # the token is consumed; close after success must not release a newer session
        assert dlg._token is None
    finally:
        dlg.deleteLater()
        qapp.processEvents()


def test_dialog_cancel_keeps_book_untouched_and_invalidates_token(qapp, app):
    from havvframe.ui.stack_reconcile_dialog import StackReconcileDialog

    prime = _prime(app)
    ref = prime["game_ref"]
    _seed(app, {ref: 2})
    before_state = app.ledger.state()
    before_events = app.db.query(
        "SELECT id, ref, delta, source FROM ledger_events ORDER BY id"
    )
    before_meta = app.db.query("SELECT key, value FROM ledger_meta ORDER BY key")
    dlg = StackReconcileDialog(app)
    token = dlg._token
    assert token is not None
    dlg._row_info[ref]["spin"].setValue(9)
    assert "Изменено: 1" in dlg._counters_label.text()
    dlg._btn_cancel.click()
    assert dlg.result() == 0  # Rejected
    assert dlg._token is None
    # the cancelled session is invalidated at the controller: old token cannot apply
    res = app.stack_reconcile_commit(token, {ref: 9})
    assert res["ok"] is False and res["conflict"] is True
    assert app.ledger.state() == before_state
    assert app.db.query(
        "SELECT id, ref, delta, source FROM ledger_events ORDER BY id"
    ) == before_events
    assert app.db.query("SELECT key, value FROM ledger_meta ORDER BY key") == before_meta
    assert app.ledger.stack_reconcile_status() is None
    dlg.deleteLater()
    qapp.processEvents()


def test_dialog_conflict_preserves_draft_then_refresh_applies(qapp, app):
    from havvframe.ui.stack_reconcile_dialog import StackReconcileDialog

    prime = _prime(app)
    ref = prime["game_ref"]
    _seed(app, {ref: 2})
    dlg = StackReconcileDialog(app)
    try:
        old_token = dlg._token
        info = dlg._row_info[ref]
        info["spin"].setValue(7)
        # LedgerX changes underneath the open dialog (e.g. a reward arrives)
        assert app.ledger.add_event("stack", ref, 1, "reward", "ee_log") is True
        dlg._btn_apply.click()

        # conflict: dialog stays open, draft preserved, message + refresh offered
        assert dlg.isVisible() is False  # never shown; still not accepted
        assert dlg.result() != 1
        assert dlg._conflict is True
        assert dlg._token is not None  # token kept only for display; controller consumed it
        assert dlg._row_info[ref]["spin"].value() == 7
        assert dlg._row_info[ref]["base"] == 2
        assert not dlg._error_label.isHidden()
        assert "изменился" in dlg._error_label.text()
        assert "обновите" in dlg._error_label.text().lower()
        assert not dlg._btn_refresh.isHidden()
        assert dlg._btn_apply.isEnabled() is False
        assert "Конфликт: да" in dlg._counters_label.text()
        # no reconcile events were written by the conflict
        assert app.db.query(
            "SELECT COUNT(*) AS n FROM ledger_events WHERE source = 'manual_reconcile'"
        )[0]["n"] == 0
        assert app.ledger.state()["stack"][ref] == 3
        assert app.ledger.stack_reconcile_status() is None

        # explicit refresh gets a new token, keeps the edited target, re-bases «Было»
        dlg._btn_refresh.click()
        assert dlg._conflict is False
        assert dlg._token is not None and dlg._token["session_id"] != old_token["session_id"]
        assert dlg._token["rows"][ref] == 3
        assert dlg._row_info[ref]["spin"].value() == 7
        assert dlg._row_info[ref]["base"] == 3
        assert dlg._error_label.isHidden()
        assert dlg._btn_refresh.isHidden()
        assert dlg._btn_apply.isEnabled() is True

        dlg._btn_apply.click()
        assert dlg.result() == 1
        assert app.ledger.state()["stack"][ref] == 7
        deltas = app.db.query(
            "SELECT delta FROM ledger_events WHERE source = 'manual_reconcile' ORDER BY id"
        )
        assert [int(r["delta"]) for r in deltas] == [4]
        rec = app.ledger_status()["stack_reconcile"]
        assert rec["checked_count"] == 1 and rec["changed_count"] == 1
        # old token stays rejected after the successful new commit
        assert app.stack_reconcile_commit(old_token, {ref: 1})["ok"] is False
        assert app.ledger.state()["stack"][ref] == 7
    finally:
        dlg.deleteLater()
        qapp.processEvents()


def test_dialog_db_error_preserves_draft_and_offers_refresh(qapp, app, monkeypatch):
    import sqlite3

    from havvframe.ui.stack_reconcile_dialog import StackReconcileDialog

    prime = _prime(app)
    ref = prime["game_ref"]
    _seed(app, {ref: 2})
    dlg = StackReconcileDialog(app)
    try:
        dlg._row_info[ref]["spin"].setValue(7)
        real = app.ledger.reconcile_stack

        def boom(*_args, **_kwargs):
            raise sqlite3.OperationalError("simulated I/O error")

        monkeypatch.setattr(app.ledger, "reconcile_stack", boom)
        dlg._btn_apply.click()
        # DB error: draft kept, message shown, refresh offered, no auto-retry
        assert dlg.result() != 1
        assert dlg._conflict is False
        assert dlg._row_info[ref]["spin"].value() == 7
        assert dlg._row_info[ref]["base"] == 2
        assert not dlg._error_label.isHidden()
        assert "Не удалось применить сверку" in dlg._error_label.text()
        assert "OperationalError" in dlg._error_label.text()
        assert "черновик" in dlg._error_label.text().lower()
        assert not dlg._btn_refresh.isHidden()
        assert dlg._btn_apply.isEnabled() is False
        assert "Конфликт: нет" in dlg._counters_label.text()
        assert app.ledger.state()["stack"][ref] == 2
        assert app.ledger.stack_reconcile_status() is None
        assert app.db.query(
            "SELECT COUNT(*) AS n FROM ledger_events WHERE source = 'manual_reconcile'"
        )[0]["n"] == 0
        # explicit refresh gets a new token; the draft survives and then commits
        monkeypatch.setattr(app.ledger, "reconcile_stack", real)
        dlg._btn_refresh.click()
        assert dlg._btn_apply.isEnabled() is True
        assert dlg._row_info[ref]["spin"].value() == 7
        assert dlg._error_label.isHidden()
        dlg._btn_apply.click()
        assert dlg.result() == 1
        assert app.ledger.state()["stack"][ref] == 7
    finally:
        dlg.deleteLater()
        qapp.processEvents()


def test_dialog_closes_and_invalidates_token_on_mode_switch(qapp, app):
    from havvframe.ui.stack_reconcile_dialog import StackReconcileDialog

    prime = _prime(app)
    ref = prime["game_ref"]
    _seed(app, {ref: 2})
    dlg = StackReconcileDialog(app)
    token = dlg._token
    dlg._row_info[ref]["spin"].setValue(9)
    assert token is not None
    app.set_inventory_mode("alecaframe")  # emits inventory_changed
    assert dlg._token is None
    assert dlg._closed is True
    assert dlg.result() == 0
    res = app.stack_reconcile_commit(token, {ref: 9})
    assert res["ok"] is False
    assert app.ledger.state()["stack"][ref] == 2
    assert app.ledger.meta_get("stack_reconcile_v1") is None
    dlg.deleteLater()
    qapp.processEvents()


def test_dialog_noop_apply_writes_confirmation_without_events(qapp, app):
    from havvframe.ui.stack_reconcile_dialog import StackReconcileDialog

    prime = _prime(app)
    ref = prime["game_ref"]
    _seed(app, {ref: 2})
    events_before = app.db.query_one("SELECT COUNT(*) AS n FROM ledger_events")["n"]
    dlg = StackReconcileDialog(app)
    try:
        assert dlg._counters_label.text().startswith("Проверено в книге: 1")
        dlg._btn_apply.click()
        assert dlg.result() == 1
        assert app.ledger.state()["stack"] == {ref: 2}
        assert app.db.query_one("SELECT COUNT(*) AS n FROM ledger_events")["n"] == events_before
        rec = app.ledger_status()["stack_reconcile"]
        assert rec["checked_count"] == 1 and rec["changed_count"] == 0
    finally:
        dlg.deleteLater()
        qapp.processEvents()


# --------------------------------------------------------------------------- settings
def test_settings_show_honest_stack_only_coverage_status(qapp, app):
    from PySide6.QtWidgets import QLabel
    from havvframe.ui.pages_misc import SettingsPage

    prime = _prime(app)
    ref = prime["game_ref"]
    _seed(app, {ref: 2})
    page = SettingsPage(app, None)
    try:
        page._refresh_ledger_status()
        assert "не сверялись" in page._stack_reconcile_label.text()
        opened = app.stack_reconcile_open()
        assert app.stack_reconcile_commit(opened["token"], {ref: 6})["ok"] is True
        page._refresh_ledger_status()
        text = page._stack_reconcile_label.text()
        assert "Стеки сверены вручную:" in text
        assert "только стеки" in text
        assert "моды, снаряжение, кузница и валюты не проверялись" in text
        assert "полностью" not in text.lower()
        assert "complete" not in text.lower()

        # the old single-item manual card still exists and is explicitly «не сверка»
        labels = [lab.text() for lab in page.findChildren(QLabel)]
        assert any("РУЧНАЯ ПРАВКА (НЕ СВЕРКА)" in t for t in labels)
        assert any("не сверка" in t.lower() for t in labels)
        # and the old controller method still works without creating a confirmation
        _seed(app, {ref: 1})
        assert app.ledger_status()["stack_reconcile"] is None
        assert app.manual_set_qty(ref, 4) is True
        assert app.ledger.state()["stack"][ref] == 4
        assert app.ledger_status()["stack_reconcile"] is None
        page._refresh_ledger_status()
        assert "не сверялись" in page._stack_reconcile_label.text()
    finally:
        page.deleteLater()
        qapp.processEvents()


# --------------------------------------------------------------------------- large quantities
def test_dialog_large_existing_stack_2500000_is_not_clamped(qapp, app):
    """Regression: 2_500_000 must show as-is and a no-op apply must not lower it."""
    from havvframe.ui.stack_reconcile_dialog import StackReconcileDialog

    prime = _prime(app)
    ref = prime["game_ref"]
    big = 2_500_000
    _seed(app, {ref: big})
    events_before = app.db.query("SELECT id, ref, delta, ts FROM ledger_events ORDER BY id")
    dlg = StackReconcileDialog(app)
    try:
        info = dlg._row_info[ref]
        assert info["base"] == big
        assert info["spin"].value() == big  # not clamped to a smaller limit
        assert info["spin"].maximum() == STACK_RECONCILE_MAX_QTY
        assert info["delta_item"].text() == "—"
        assert "Изменено: 0" in dlg._counters_label.text()
        assert dlg._table.item(info["row"], 2).text() == str(big)
        assert dlg._targets() == {ref: big}
        dlg._btn_apply.click()
        assert dlg.result() == 1
        assert app.ledger.state()["stack"] == {ref: big}
        assert app.db.query(
            "SELECT id, ref, delta, ts FROM ledger_events ORDER BY id"
        ) == events_before
        rec = app.ledger_status()["stack_reconcile"]
        assert rec["checked_count"] == 1 and rec["changed_count"] == 0
    finally:
        dlg.deleteLater()
        qapp.processEvents()
    # the raised shared limit also allows a real edit above the old 999_999 bound
    dlg2 = StackReconcileDialog(app)
    try:
        info = dlg2._row_info[ref]
        info["spin"].setValue(3_000_000)
        assert info["spin"].value() == 3_000_000
        assert info["delta_item"].text() == "+500000"
        dlg2._btn_apply.click()
        assert dlg2.result() == 1
        assert app.ledger.state()["stack"][ref] == 3_000_000
        deltas = app.db.query(
            "SELECT delta FROM ledger_events WHERE source = 'manual_reconcile' ORDER BY id"
        )
        assert [int(r["delta"]) for r in deltas] == [500_000]
    finally:
        dlg2.deleteLater()
        qapp.processEvents()


def test_dialog_existing_qty_above_int_max_is_readonly_and_excluded_from_targets(qapp, app):
    from havvframe.ui.stack_reconcile_dialog import StackReconcileDialog

    prime = _prime(app)
    ref = prime["game_ref"]
    huge = STACK_RECONCILE_MAX_QTY + 1_000_000
    _seed(app, {ref: huge})
    events_before = app.db.query("SELECT id, ref, delta, ts FROM ledger_events ORDER BY id")
    dlg = StackReconcileDialog(app)
    try:
        info = dlg._row_info[ref]
        assert info["base"] == huge
        assert info["spin"] is None
        assert info["readonly"] is True
        assert info["delta_item"].text() == "—"
        assert dlg._table.cellWidget(info["row"], StackReconcileDialog._COL_AFTER) is None
        assert str(huge) in dlg._table.item(info["row"], 2).text()
        assert "только чтение" in dlg._table.item(info["row"], 3).text()
        assert "Изменено: 0" in dlg._counters_label.text()
        assert not dlg._readonly_label.isHidden()
        assert "только для чтения" in dlg._readonly_label.text()
        assert dlg._targets() == {}  # the huge row is never sent/clamped
        dlg._btn_apply.click()
        assert dlg.result() == 1
        assert app.ledger.state()["stack"] == {ref: huge}
        assert app.db.query(
            "SELECT id, ref, delta, ts FROM ledger_events ORDER BY id"
        ) == events_before
        rec = app.ledger_status()["stack_reconcile"]
        assert rec["checked_count"] == 1 and rec["changed_count"] == 0
    finally:
        dlg.deleteLater()
        qapp.processEvents()


# --------------------------------------------------------------------------- dialog lifecycle
def _flush_deletes(qapp):
    from PySide6.QtCore import QCoreApplication, QEvent

    qapp.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()


def test_inventory_page_repeated_open_close_leaks_no_dialogs(qapp, app):
    import gc
    import weakref

    from havvframe.ui.pages_inventory import InventoryPage
    from havvframe.ui.stack_reconcile_dialog import StackReconcileDialog

    prime = _prime(app)
    ref = prime["game_ref"]
    _seed(app, {ref: 2})
    page = InventoryPage(app)
    try:
        refs = []
        for _ in range(3):
            page._btn_stack_reconcile.click()
            dlg = page._stack_dialog
            assert isinstance(dlg, StackReconcileDialog)
            refs.append(weakref.ref(dlg))
            assert len(page.findChildren(StackReconcileDialog)) == 1
            dlg.reject()
            _flush_deletes(qapp)
            assert page._stack_dialog is None
            assert page.findChildren(StackReconcileDialog) == []
        del dlg
        gc.collect()
        qapp.processEvents()
        assert all(r() is None for r in refs), "closed dialogs must be freed, not kept alive"
        # the page stays reusable after several cycles
        page._btn_stack_reconcile.click()
        assert isinstance(page._stack_dialog, StackReconcileDialog)
        page._stack_dialog.reject()
        _flush_deletes(qapp)
        assert page._stack_dialog is None
        assert page.findChildren(StackReconcileDialog) == []
    finally:
        try:
            page._timer.stop()
            if page._stack_dialog is not None:
                page._stack_dialog.reject()
            page.deleteLater()
            qapp.processEvents()
        except Exception:  # noqa: BLE001
            pass


def test_dialog_disconnects_controller_signal_on_close(qapp, app):
    import gc
    import weakref

    from havvframe.ui.stack_reconcile_dialog import StackReconcileDialog

    prime = _prime(app)
    ref = prime["game_ref"]
    _seed(app, {ref: 2})
    dlg = StackReconcileDialog(app)
    assert dlg._inv_signal is not None
    wr = weakref.ref(dlg)
    dlg.reject()
    assert dlg._inv_signal is None
    assert dlg._closed is True
    assert dlg._token is None
    dlg.deleteLater()
    del dlg
    _flush_deletes(qapp)
    gc.collect()
    qapp.processEvents()
    assert wr() is None, "controller signal must not keep a closed dialog alive"
    # the controller signal itself keeps working after the dialog is gone
    app.inventory_changed.emit(app.snapshot)
