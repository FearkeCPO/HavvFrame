"""Stage 10: manual equipment-count reconciliation — controller + offscreen UI tests."""
from __future__ import annotations

import gc
import sqlite3
import weakref

import pytest

from havvframe.app import HavvFrameApp
from havvframe.core.config import AppConfig
from havvframe.core.models import InventorySnapshot
from havvframe.inventory.ledger import EQUIP_RECONCILE_MAX_QTY
from havvframe.ui.data import inventory_rows

# Catalog-known rows (used for names, marks and the exact-add panel).
EQUIP_A = "/Lotus/Types/Items/MiscItems/PhotoboothTileSyndicateRedVeilInfestedShip"
EQUIP_B = "/Lotus/Types/Items/MiscItems/PhotoboothTileSyndicateNewLokaConveyor"
SET_ROOT = "/Lotus/Powersuits/Frost/FrostPrime"  # catalog set row; equip = built set
UNKNOWN = "/Lotus/Types/Items/Suits/Excalibur"  # not in the catalog here
UNKNOWN2 = "/Lotus/Types/Items/Suits/Loki"
STACK_REF = "/Lotus/Types/Items/MiscItems/Kuva"
MOD10 = "/Lotus/Upgrades/Mods/Warframe/DualStat/CorruptedPowerEfficiencyWarframe"
HUGE = EQUIP_RECONCILE_MAX_QTY + 1000
HUGE_REF = "/Lotus/Types/Items/Suits/TooManyInstances"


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


def _seed(app: HavvFrameApp, equip: dict[str, int] | None = None,
          stacks: dict[str, int] | None = None,
          upgrades: dict[str, int] | None = None,
          levels: dict | None = None, ts: float = 10.0) -> None:
    app.ledger.clear()
    snap = InventorySnapshot()
    snap.equipment = {str(k): int(v) for k, v in (equip or {}).items()}
    snap.stacks = {str(k): int(v) for k, v in (stacks or {}).items()}
    snap.upgrades = {str(k): int(v) for k, v in (upgrades or {}).items()}
    snap.upgrade_levels = None if levels is None else {
        str(k): {int(r): int(q) for r, q in v.items()} for k, v in levels.items()
    }
    snap.platinum = 11
    snap.credits = 100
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


def _equip(app: HavvFrameApp) -> dict[str, int]:
    return {
        str(r["ref"]): int(r["qty"])
        for r in app.db.query("SELECT ref, qty FROM ledger_state WHERE section='equip' ORDER BY ref")
        if int(r["qty"] or 0) > 0
    }


def _reconcile_events(app: HavvFrameApp) -> list[dict]:
    return [dict(r) for r in app.db.query(
        "SELECT section, ref, delta, reason, source, resolved, rank, detail FROM ledger_events "
        "WHERE source = 'manual_reconcile' ORDER BY id"
    )]


def _count_events(app: HavvFrameApp) -> int:
    return int(app.db.query_one("SELECT COUNT(*) AS n FROM ledger_events")["n"])


def _flush_deletes(qapp):
    from PySide6.QtCore import QCoreApplication, QEvent

    qapp.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()


# --------------------------------------------------------------------------- controller
def test_controller_open_commit_read_model_marks_signals_and_status(qapp, app):
    cat_a = _catalog(app, EQUIP_A)
    _seed(app, equip={EQUIP_A: 2, SET_ROOT: 0}, stacks={STACK_REF: 3},
          upgrades={MOD10: 2}, levels={MOD10: {5: 2}})
    # before: the Frost Prime set is not built, its marks say the set is incomplete
    marks_before = app.inventory.marks_for_item(_catalog(app, SET_ROOT)["id"])
    assert marks_before.set_complete is False
    assert "Сет собран (предмет в инвентаре)" != marks_before.set_label

    opened = app.equip_reconcile_open()
    assert opened and opened["ok"] is True
    token = opened["token"]
    assert token["rows"] == {EQUIP_A: 2}
    assert isinstance(token["event_hi"], int) and isinstance(token["revision"], int)
    assert token["session_id"] == opened["session_id"]
    assert app._equip_reconcile_session == token["session_id"]
    rows = {r["ref"]: r for r in opened["rows"]}
    assert set(rows) == {EQUIP_A}
    assert rows[EQUIP_A]["name"] == cat_a["ru_name"]
    assert rows[EQUIP_A]["category"] == cat_a["category"]
    assert rows[EQUIP_A]["qty"] == 2 and rows[EQUIP_A]["editable"] is True
    assert rows[EQUIP_A]["known"] is True

    inv_sig: list = []
    st_sig: list = []
    notices: list = []
    app.inventory_changed.connect(lambda snap: inv_sig.append(snap))
    app.status_changed.connect(lambda: st_sig.append(1))
    app.notice.connect(lambda text: notices.append(text))

    result = app.equip_reconcile_commit(token, {EQUIP_A: 3, SET_ROOT: 1})
    assert result["ok"] is True and result["conflict"] is False
    assert result["checked_count"] == 1 and result["changed_count"] == 2
    assert result["confirmed_at"] > 0
    assert _equip(app) == {EQUIP_A: 3, SET_ROOT: 1}
    assert inv_sig and st_sig  # refreshed live view emitted both signals
    assert any("Оборудование сверено вручную" in str(n) for n in notices)
    assert any("Только количество собранных экземпляров" in str(n) for n in notices)
    assert not any("весь инвентарь" in str(n).lower() for n in notices)

    # snapshot / read model carry the new aggregate counts; the old archive is untouched
    assert app.snapshot.equipment == {EQUIP_A: 3, SET_ROOT: 1}
    assert app.inventory.load_snapshot().equipment == {EQUIP_A: 3, SET_ROOT: 1}
    # marks for the built set now confirm it; unknown refs never break the view
    marks = app.inventory.marks_for_item(_catalog(app, SET_ROOT)["id"])
    assert marks.set_complete is True
    assert marks.set_label == "Сет собран (предмет в инвентаре)"
    # _sellable_quantity still follows the stack/upgrade read model (equip is not a stack)
    assert app._sellable_quantity(cat_a["id"]) == 0
    assert app._sellable_quantity(_catalog(app, STACK_REF)["id"]) == 3
    # inventory archive tables were not rewritten
    assert app.db.query("SELECT * FROM inventory_equipment") == []
    assert inventory_rows(app.db, "mods", mode="ledgerx")[0]["count"] == 2

    ev = _reconcile_events(app)
    assert len(ev) == 2
    assert {e["section"] for e in ev} == {"equip"}
    assert {e["reason"] for e in ev} == {"manual"}
    assert all(e["resolved"] == 1 and e["rank"] is None for e in ev)

    st = app.ledger_status()
    rec = st["equip_reconcile"]
    assert rec is not None
    assert rec["scope"] == "equip" and rec["source"] == "manual_reconcile"
    assert rec["checked_count"] == 1 and rec["changed_count"] == 2
    assert rec["confirmed_at"] == result["confirmed_at"]
    assert rec["session_id"] == token["session_id"]
    meta = app.ledger.meta_get("equip_reconcile_v1")
    assert meta["scope"] == "equip" and meta["source"] == "manual_reconcile"
    assert "complete" not in meta and "stack" not in meta
    # stack/upgrade confirmations stay absent and separate
    assert st["stack_reconcile"] is None and st["upgrade_reconcile"] is None
    assert app.ledger.meta_get("stack_reconcile_v1") is None
    assert app.ledger.meta_get("upgrade_reconcile_v1") is None
    assert app._equip_reconcile_session is None

    # the token is single-use: replaying it is refused and changes nothing
    before = _count_events(app)
    again = app.equip_reconcile_commit(token, {SET_ROOT: 0})
    assert again["ok"] is False and again["conflict"] is True
    assert _equip(app) == {EQUIP_A: 3, SET_ROOT: 1}
    assert _count_events(app) == before


def test_controller_unknown_ref_fallback_is_never_dropped(qapp, app):
    _seed(app, equip={UNKNOWN: 4, EQUIP_A: 1})
    opened = app.equip_reconcile_open()
    rows = {r["ref"]: r for r in opened["rows"]}
    assert set(rows) == {UNKNOWN, EQUIP_A}
    assert rows[UNKNOWN]["name"] == "Excalibur"  # basename fallback, not dropped
    assert rows[UNKNOWN]["known"] is False and rows[UNKNOWN]["qty"] == 4
    assert rows[UNKNOWN]["category"] == ""
    assert rows[UNKNOWN]["editable"] is True
    # the authoritative token still lists the unknown ref; commit can zero it
    res = app.equip_reconcile_commit(opened["token"], {UNKNOWN: 0, EQUIP_A: 1})
    assert res["ok"] is True and res["changed_count"] == 1
    assert _equip(app) == {EQUIP_A: 1}


def test_controller_exact_search_only_exact_game_ref_or_ru_en_name(app, monkeypatch):
    eq = _catalog(app, EQUIP_A)
    ru, en = eq["ru_name"], eq["en_name"]
    for query in (EQUIP_A, EQUIP_A.upper(), ru, ru.lower(), ru.upper(), en, en.lower(), f"  {en}  "):
        results = app.equip_reconcile_search(query, limit=20)
        hits = [r for r in results if r["ref"] == EQUIP_A]
        assert hits, query
        assert hits[0]["name"] == ru and hits[0]["en_name"] == en
        assert hits[0]["category"] == eq["category"]
        assert "qty" not in hits[0]  # never the stack-qty catalog search contract
    # partial names / substrings / empty queries are NOT a search
    for query in (ru[:4], en[:4], en.split()[0], "a", "e", "мистич", substring_of(ru), ""):
        if not query:
            assert app.equip_reconcile_search(query) == []
            continue
        results = app.equip_reconcile_search(query, limit=200)
        assert all(r["ref"] != EQUIP_A for r in results), query
    # blueprint / prime_part / set items are not filtered out by market category —
    # the dialog must warn instead (the catalog does not confirm «built»)
    bp = _catalog(app, "/Lotus/Types/Recipes/Components/FormaBlueprint")
    part = _catalog(app, "/Lotus/Types/Recipes/Weapons/WeaponParts/RedeemerPrimeBlade")
    set_item = _catalog(app, SET_ROOT)
    for item in (bp, part, set_item):
        hits = app.equip_reconcile_search(item["en_name"])
        assert any(r["ref"] == item["game_ref"] for r in hits), item["en_name"]
        assert hits[0]["category"] == item["category"]
    # archive/ledger rows are not read by the search (items only)
    app.set_inventory_mode("alecaframe")
    assert app.equip_reconcile_search(EQUIP_A) == []
    app.set_inventory_mode("ledgerx")


def substring_of(text: str) -> str:
    # a long proper substring that is not an exact name/ref
    words = str(text).split()
    if len(words) > 1:
        return " ".join(words[:-1])
    return str(text)[:-2]


def test_controller_mode_gate_single_session_and_old_tokens(qapp, app):
    _seed(app, equip={EQUIP_A: 2}, stacks={STACK_REF: 4},
          upgrades={MOD10: 2}, levels={MOD10: {5: 2}})
    app.set_inventory_mode("alecaframe")
    assert app.equip_reconcile_open() is None
    assert app.equip_reconcile_search(EQUIP_A) == []
    app.set_inventory_mode("ledgerx")

    opened = app.equip_reconcile_open()
    token = opened["token"]
    # open stack and upgrade sessions, then commit the equipment confirmation:
    # the shared book epoch makes the older tokens stale
    st = app.stack_reconcile_open()
    up = app.upgrade_reconcile_open()
    eq = app.equip_reconcile_open()
    res = app.equip_reconcile_commit(eq["token"], {EQUIP_A: 5})
    assert res["ok"] is True and _equip(app) == {EQUIP_A: 5}
    assert app.stack_reconcile_commit(st["token"], {STACK_REF: 1})["ok"] is False
    assert app.upgrade_reconcile_commit(
        up["token"], {MOD10: {"total": 3, "ranks": {5: 3}}}
    )["ok"] is False
    assert app.ledger.state()["stack"] == {STACK_REF: 4}
    assert app.ledger.state()["upgrade"] == {MOD10: 2}
    # opening equip does not invalidate the own latest equip session (new token replaces it)
    # the earlier equip token is stale
    old = app.equip_reconcile_commit(token, {EQUIP_A: 1})
    assert old["ok"] is False and old["conflict"] is True
    assert _equip(app) == {EQUIP_A: 5}

    # mode switch invalidates the open equip session without touching the book
    opened = app.equip_reconcile_open()
    app.set_inventory_mode("alecaframe")
    assert app._equip_reconcile_session is None
    res = app.equip_reconcile_commit(opened["token"], {EQUIP_A: 0})
    assert res["ok"] is False and res["conflict"] is True
    assert _equip(app) == {EQUIP_A: 5}
    app.set_inventory_mode("ledgerx")


def test_controller_close_and_clear_ledger_invalidate_the_session(qapp, app):
    _seed(app, equip={EQUIP_A: 2})
    opened = app.equip_reconcile_open()
    assert app.equip_reconcile_close("wrong-session") is False
    assert app._equip_reconcile_session == opened["session_id"]
    assert app.equip_reconcile_close(opened["session_id"]) is True
    assert app._equip_reconcile_session is None
    assert app.equip_reconcile_commit(opened["token"], {EQUIP_A: 1})["ok"] is False
    assert _equip(app) == {EQUIP_A: 2}

    # clear_ledger (empty book included) invalidates the session and the token
    opened = app.equip_reconcile_open()
    assert app.clear_ledger() is True
    assert app._equip_reconcile_session is None
    res = app.equip_reconcile_commit(opened["token"], {})
    assert res["ok"] is False and res["conflict"] is True
    assert app.ledger_status()["equip_reconcile"] is None
    # a token taken on the empty book must also fail after a later clear
    empty = app.equip_reconcile_open()
    assert empty["token"]["rows"] == {}
    assert app.clear_ledger() is True
    res = app.equip_reconcile_commit(empty["token"], {})
    assert res["ok"] is False and res["conflict"] is True


def test_controller_conflict_between_open_and_commit_keeps_book_and_consumes_session(app):
    _seed(app, equip={EQUIP_A: 2}, stacks={STACK_REF: 3})
    opened = app.equip_reconcile_open()
    token = opened["token"]
    # any other book change (here a stack reward) invalidates the optimistic token
    app.ledger.add_event("stack", STACK_REF, 1, "reward", "ee_log")
    before = _equip(app)
    res = app.equip_reconcile_commit(token, {EQUIP_A: 9})
    assert res["ok"] is False and res["conflict"] is True
    assert _equip(app) == before
    assert app._equip_reconcile_session is None  # consumed even on conflict
    assert app.ledger_status()["equip_reconcile"] is None
    # the same token is dead even if the book returns to the old state
    res = app.equip_reconcile_commit(token, {EQUIP_A: 9})
    assert res["ok"] is False
    assert _equip(app) == before
    # a fresh open works
    fresh = app.equip_reconcile_open()
    ok = app.equip_reconcile_commit(fresh["token"], {EQUIP_A: 9})
    assert ok["ok"] is True and _equip(app) == {EQUIP_A: 9}


def test_controller_failed_clear_keeps_the_equip_session_and_epoch(app, monkeypatch):
    _seed(app, equip={EQUIP_A: 2})
    opened = app.equip_reconcile_open()

    def broken():
        raise sqlite3.OperationalError("clear failed")

    monkeypatch.setattr(app.ledger, "clear", broken)
    assert app.clear_ledger() is False
    assert app._equip_reconcile_session == opened["session_id"]
    assert app.ledger._revision() == opened["token"]["revision"]
    monkeypatch.undo()
    res = app.equip_reconcile_commit(opened["token"], {EQUIP_A: 4})
    assert res["ok"] is True
    assert _equip(app) == {EQUIP_A: 4}


def test_controller_noop_commit_writes_confirmation_and_bumps_epoch(app):
    _seed(app, equip={EQUIP_A: 2})
    opened = app.equip_reconcile_open()
    rev0 = opened["token"]["revision"]
    n0 = _count_events(app)
    res = app.equip_reconcile_commit(opened["token"], {})
    assert res["ok"] is True and res["changed_count"] == 0
    assert res["checked_count"] == 1
    assert _count_events(app) == n0
    assert app.ledger._revision() > rev0
    assert app.ledger_status()["equip_reconcile"]["checked_count"] == 1
    assert app.ledger_status()["equip_reconcile"]["changed_count"] == 0
    # ordinary writers never confirm
    app.ledger.add_event("equip", EQUIP_A, 1, "reward", "ee_log")
    app.ledger.set_qty(EQUIP_A, 2, section="equip")
    assert app.ledger_status()["equip_reconcile"] is not None  # old confirmation stays
    assert app.ledger_status()["equip_reconcile"]["checked_count"] == 1
    snap = InventorySnapshot()
    snap.equipment = {EQUIP_A: 2}
    snap.platinum = 11
    app.ledger.clear()
    assert app.ledger_status()["equip_reconcile"] is None
    app.ledger.apply_snapshot(snap, "seed", ts=10.0)
    app._apply_inventory_view()
    assert app.ledger_status()["equip_reconcile"] is None


def test_controller_old_stack_upgrade_flows_still_work(app):
    _seed(app, equip={EQUIP_A: 2}, stacks={STACK_REF: 4},
          upgrades={MOD10: 2}, levels={MOD10: {5: 2}})
    st = app.stack_reconcile_open()
    up = app.upgrade_reconcile_open()
    # equip confirmation must not break the stack/upgrade confirmations themselves
    eq = app.equip_reconcile_open()
    assert app.equip_reconcile_commit(eq["token"], {EQUIP_A: 3})["ok"] is True
    st2 = app.stack_reconcile_open()
    assert app.stack_reconcile_commit(st2["token"], {STACK_REF: 5})["ok"] is True
    up2 = app.upgrade_reconcile_open()
    assert app.upgrade_reconcile_commit(
        up2["token"], {MOD10: {"total": 3, "ranks": {5: 3}}}
    )["ok"] is True
    st_data = app.ledger_status()
    assert st_data["stack_reconcile"]["scope"] == "stack"
    assert st_data["upgrade_reconcile"]["scope"] == "upgrade_ranks"
    assert st_data["equip_reconcile"]["scope"] == "equip"
    assert app.ledger.state()["stack"] == {STACK_REF: 5}
    assert app.ledger.state()["upgrade"] == {MOD10: 3}
    # the older tokens validated before the newer commits are stale (shared epoch)
    assert app.stack_reconcile_commit(st["token"], {STACK_REF: 1})["ok"] is False
    assert app.upgrade_reconcile_commit(
        up["token"], {MOD10: {"total": 2, "ranks": {5: 2}}}
    )["ok"] is False


# --------------------------------------------------------------------------- dialog
def test_dialog_lists_positive_rows_fallback_filter_editor_and_single_spin(qapp, app):
    from PySide6.QtWidgets import QSpinBox

    from havvframe.ui.equip_reconcile_dialog import EquipReconcileDialog

    cat_a = _catalog(app, EQUIP_A)
    _seed(app, equip={EQUIP_A: 2, UNKNOWN: 5, HUGE_REF: HUGE})
    db = app.db
    db.execute(
        "INSERT OR REPLACE INTO ledger_state (section, ref, qty, updated_at) "
        "VALUES ('equip', '/Lotus/Zero', 0, 1.0)"
    )
    dlg = EquipReconcileDialog(app)
    dlg.show()
    try:
        infos = dlg._row_info
        assert set(infos) == {EQUIP_A, UNKNOWN, HUGE_REF}  # zero row excluded
        assert infos[EQUIP_A]["name"] == cat_a["ru_name"]
        assert infos[EQUIP_A]["category"] == cat_a["category"]
        assert infos[UNKNOWN]["name"] == "Excalibur"
        assert infos[UNKNOWN]["base"] == 5 and infos[UNKNOWN]["editable"] is True
        # an existing value above the editable int range is read-only, not clamped
        assert infos[HUGE_REF]["base"] == HUGE and infos[HUGE_REF]["editable"] is False
        assert dlg._table.rowCount() == 3
        # the name tooltip carries the full ref/category/qty
        row = infos[EQUIP_A]["row"]
        tip = dlg._table.item(row, EquipReconcileDialog._COL_NAME).toolTip()
        assert EQUIP_A in tip and cat_a["category"] in tip and "2" in tip
        # exactly ONE editor spin box for the selected row; none per row in the table
        assert len(dlg.findChildren(QSpinBox)) == 1
        assert dlg._table.findChildren(QSpinBox) == []
        # filter by row fields
        dlg._filter_edit.setText("Excalibur")
        visible = [
            r for r, info in infos.items()
            if not dlg._table.isRowHidden(int(info["row"]))
        ]
        assert visible == [UNKNOWN]
        dlg._filter_edit.setText(EQUIP_A)
        visible = [
            r for r, info in infos.items()
            if not dlg._table.isRowHidden(int(info["row"]))
        ]
        assert visible == [EQUIP_A]
        dlg._filter_edit.setText("")
        assert not any(dlg._table.isRowHidden(int(i["row"])) for i in infos.values())

        # selecting the editable row loads its quantity into the single editor
        dlg._table.selectRow(infos[EQUIP_A]["row"])
        assert dlg._selected_ref == EQUIP_A
        assert dlg._editor_row.isHidden() is False
        assert dlg._qty_spin.value() == 2
        dlg._qty_spin.setValue(7)
        assert infos[EQUIP_A]["target"] == 7
        assert "Изменено: 1" in dlg._counters_label.text()
        assert "Проверено в книге: 3" in dlg._counters_label.text()
        # selecting the huge row hides the editor (read-only) and never clamps it
        dlg._table.selectRow(infos[HUGE_REF]["row"])
        assert dlg._selected_ref == HUGE_REF
        assert dlg._editor_row.isHidden() is True
        assert "только чтение" in dlg._editor_note.text().lower()
        assert dlg._qty_spin.value() == 7  # untouched draft value of the other row
        # apply only the explicitly edited row; huge/unknown stay exactly as they are
        assert dlg._targets() == {EQUIP_A: 7}
        dlg._btn_apply.click()
        assert dlg.result() == 1
        assert _equip(app) == {EQUIP_A: 7, UNKNOWN: 5, HUGE_REF: HUGE}
        # 0 removes the row
        dlg2 = EquipReconcileDialog(app)
        try:
            dlg2._table.selectRow(dlg2._row_info[UNKNOWN]["row"])
            dlg2._qty_spin.setValue(0)
            assert dlg2._row_info[UNKNOWN]["target"] == 0
            assert dlg2._targets() == {UNKNOWN: 0}
            dlg2._btn_apply.click()
            assert dlg2.result() == 1
            assert _equip(app) == {EQUIP_A: 7, HUGE_REF: HUGE}
        finally:
            dlg2.deleteLater()
            qapp.processEvents()
    finally:
        dlg.deleteLater()
        qapp.processEvents()


def test_dialog_exact_add_panel_creates_new_row_with_default_one_and_applies(qapp, app):
    from havvframe.ui.equip_reconcile_dialog import EquipReconcileDialog

    _seed(app, equip={})
    target = _catalog(app, EQUIP_A)
    dlg = EquipReconcileDialog(app)
    try:
        assert dlg._row_info == {} and dlg._table.rowCount() == 0  # empty book => empty list
        # the explicit warning is always shown in the panel
        assert "не подтверждает built" in dlg._exact_warning.text()
        assert "Новый предмет получает количество 1" in dlg._exact_warning.text()
        # partial name: no matching list, button disabled, nothing added
        dlg._catalog_edit.setText(target["en_name"][:5].upper())
        assert dlg._catalog_list.count() == 0
        assert dlg._btn_add.isEnabled() is False
        assert "Точного совпадения нет" in dlg._catalog_hint.text()
        # exact name: one hit shown with category/ref; add only by explicit click
        dlg._catalog_edit.setText(target["ru_name"])
        assert dlg._catalog_list.count() >= 1
        assert dlg._btn_add.isEnabled() is True
        label = dlg._catalog_list.item(0).text()
        assert target["category"] in label and EQUIP_A in label
        # merely searching never adds a row
        assert dlg._row_info == {} and dlg._targets() == {}
        dlg._btn_add.click()
        assert EQUIP_A in dlg._row_info
        info = dlg._row_info[EQUIP_A]
        assert info["new"] is True and info["base"] == 0 and info["target"] == 1
        assert EQUIP_A in dlg._draft_added
        assert dlg._selected_ref == EQUIP_A
        assert "Новых к добавлению: 1" in dlg._counters_label.text()
        assert dlg._targets() == {EQUIP_A: 1}
        # clicking add again for the same existing row does not duplicate it
        dlg._btn_add.click()
        assert dlg._table.rowCount() == 1 and len(dlg._row_info) == 1
        # the default 1 can be changed; a new row with 0 is not sent at all
        dlg._qty_spin.setValue(4)
        assert dlg._targets() == {EQUIP_A: 4}
        dlg._btn_apply.click()
        assert dlg.result() == 1
        assert _equip(app) == {EQUIP_A: 4}
        # exact game_ref works too and mirrors the same rules (blueprint allowed + warned)
        bp = _catalog(app, "/Lotus/Types/Recipes/Components/FormaBlueprint")
        dlg2 = EquipReconcileDialog(app)
        try:
            assert dlg2._row_info[EQUIP_A]["base"] == 4
            dlg2._catalog_edit.setText(bp["game_ref"])
            assert dlg2._catalog_list.count() == 1
            assert bp["category"] in dlg2._catalog_list.item(0).text()
            dlg2._btn_add.click()
            assert dlg2._row_info[bp["game_ref"]]["new"] is True
            assert dlg2._targets() == {bp["game_ref"]: 1}
            dlg2._qty_spin.setValue(0)
            assert dlg2._targets() == {}
            dlg2._btn_apply.click()
            assert dlg2.result() == 1
            assert _equip(app) == {EQUIP_A: 4}
        finally:
            dlg2.deleteLater()
            qapp.processEvents()
    finally:
        dlg.deleteLater()
        qapp.processEvents()


def test_dialog_conflict_keeps_draft_then_refresh_has_new_token_and_applies(qapp, app):
    from havvframe.ui.equip_reconcile_dialog import EquipReconcileDialog

    _seed(app, equip={EQUIP_A: 2, EQUIP_B: 1})
    dlg = EquipReconcileDialog(app)
    try:
        dlg._table.selectRow(dlg._row_info[EQUIP_A]["row"])
        dlg._qty_spin.setValue(6)
        assert dlg._row_info[EQUIP_A]["target"] == 6
        # add a new draft row too: it must survive the conflict/refresh
        dlg._catalog_edit.setText(_catalog(app, SET_ROOT)["en_name"])
        dlg._btn_add.click()
        assert SET_ROOT in dlg._draft_added
        dlg._qty_spin.setValue(2)
        token_before = dlg._token
        # someone else changes the book (a stack event is enough — global epoch)
        app.ledger.add_event("stack", STACK_REF, 1, "reward", "ee_log")
        dlg._btn_apply.click()
        assert dlg.result() == 0  # not accepted
        assert dlg._token is token_before  # stale token kept only for the close call
        assert app._equip_reconcile_session is None
        assert dlg._conflict is True
        assert "черновик" in dlg._error_label.text().lower()
        assert "учёт изменился" in dlg._error_label.text().lower()
        assert dlg._btn_refresh.isHidden() is False
        assert dlg._btn_apply.isEnabled() is False
        assert "Конфликт: да" in dlg._counters_label.text()
        # draft untouched: values, new-row flag and the old session token are preserved
        assert dlg._row_info[EQUIP_A]["target"] == 6
        assert dlg._row_info[SET_ROOT]["target"] == 2
        assert SET_ROOT in dlg._draft_added
        assert _equip(app) == {EQUIP_A: 2, EQUIP_B: 1}
        assert app.ledger_status()["equip_reconcile"] is None
        # explicit refresh: new token, draft kept, apply re-enabled, no auto-retry
        dlg._btn_refresh.click()
        assert dlg._token is not None and dlg._token["session_id"] != token_before["session_id"]
        new_sid = dlg._token["session_id"]
        assert dlg._conflict is False and dlg._error_label.isHidden()
        assert dlg._btn_refresh.isHidden() is True
        assert dlg._btn_apply.isEnabled() is True
        assert dlg._row_info[EQUIP_A]["target"] == 6
        assert dlg._row_info[SET_ROOT]["target"] == 2
        assert SET_ROOT in dlg._draft_added
        assert _equip(app) == {EQUIP_A: 2, EQUIP_B: 1}  # refresh is read-only
        dlg._btn_apply.click()
        assert dlg.result() == 1
        assert _equip(app) == {EQUIP_A: 6, EQUIP_B: 1, SET_ROOT: 2}
        rec = app.ledger_status()["equip_reconcile"]
        assert rec["changed_count"] == 2 and rec["checked_count"] == 2
        assert rec["session_id"] == new_sid
    finally:
        dlg.deleteLater()
        qapp.processEvents()


def test_dialog_db_error_preserves_draft_and_offers_refresh(qapp, app, monkeypatch):
    from havvframe.ui.equip_reconcile_dialog import EquipReconcileDialog

    _seed(app, equip={EQUIP_A: 2})
    dlg = EquipReconcileDialog(app)
    try:
        dlg._table.selectRow(dlg._row_info[EQUIP_A]["row"])
        dlg._qty_spin.setValue(5)
        real = app.ledger.reconcile_equipment

        def broken(*args, **kwargs):
            raise sqlite3.OperationalError("simulated DB failure")

        monkeypatch.setattr(app.ledger, "reconcile_equipment", broken)
        dlg._btn_apply.click()
        assert dlg.result() == 0
        assert dlg._token is not None and dlg._conflict is False
        assert app._equip_reconcile_session is None
        assert "черновик" in dlg._error_label.text().lower()
        assert "OperationalError" in dlg._error_label.text()
        assert dlg._btn_refresh.isHidden() is False and dlg._btn_apply.isEnabled() is False
        assert dlg._row_info[EQUIP_A]["target"] == 5
        assert _equip(app) == {EQUIP_A: 2}
        assert app.ledger_status()["equip_reconcile"] is None
        # explicit refresh recovers a new token and keeps the draft
        monkeypatch.setattr(app.ledger, "reconcile_equipment", real)
        dlg._btn_refresh.click()
        assert dlg._token is not None and dlg._btn_apply.isEnabled() is True
        assert dlg._row_info[EQUIP_A]["target"] == 5
        dlg._btn_apply.click()
        assert dlg.result() == 1 and _equip(app) == {EQUIP_A: 5}
    finally:
        dlg.deleteLater()
        qapp.processEvents()


def test_dialog_initial_open_failure_offers_refresh_then_recovers(qapp, app, monkeypatch):
    from havvframe.ui.equip_reconcile_dialog import EquipReconcileDialog

    _seed(app, equip={EQUIP_A: 2})
    real = app.ledger.equip_reconcile_token

    def broken():
        raise sqlite3.OperationalError("cannot read token")

    monkeypatch.setattr(app.ledger, "equip_reconcile_token", broken)
    dlg = EquipReconcileDialog(app)
    try:
        assert dlg._token is None
        assert dlg._btn_apply.isEnabled() is False
        assert dlg._btn_refresh.isHidden() is False
        assert "Не удалось открыть сверку оборудования" in dlg._error_label.text()
        assert dlg._row_info == {}
        monkeypatch.setattr(app.ledger, "equip_reconcile_token", real)
        dlg._btn_refresh.click()
        assert dlg._token is not None
        assert dlg._btn_apply.isEnabled() is True
        assert dlg._btn_refresh.isHidden() is True
        assert dlg._error_label.isHidden()
        assert set(dlg._row_info) == {EQUIP_A}
        assert dlg._row_info[EQUIP_A]["base"] == 2
    finally:
        dlg.deleteLater()
        qapp.processEvents()


def test_dialog_cancel_close_noop_and_invalidation(qapp, app):
    from havvframe.ui.equip_reconcile_dialog import EquipReconcileDialog

    _seed(app, equip={EQUIP_A: 2})
    n0 = _count_events(app)
    # no-op apply writes a confirmation without events
    dlg = EquipReconcileDialog(app)
    sid = dlg._token["session_id"]
    dlg._btn_apply.click()
    assert dlg.result() == 1
    assert _count_events(app) == n0
    rec = app.ledger_status()["equip_reconcile"]
    assert rec["checked_count"] == 1 and rec["changed_count"] == 0
    assert rec["session_id"] == sid

    # cancel: token/session invalidated, book untouched
    dlg2 = EquipReconcileDialog(app)
    dlg2._table.selectRow(dlg2._row_info[EQUIP_A]["row"])
    dlg2._qty_spin.setValue(9)
    sid2 = dlg2._token["session_id"]
    dlg2.reject()
    assert dlg2._token is None and dlg2._closed is True
    assert app._equip_reconcile_session is None
    assert app.equip_reconcile_commit(
        {"session_id": sid2, "rows": {EQUIP_A: 2}, "event_hi": 0, "revision": 0}, {EQUIP_A: 9}
    )["ok"] is False
    assert _equip(app) == {EQUIP_A: 2}

    # close (window X) goes through closeEvent -> cleanup too
    dlg3 = EquipReconcileDialog(app)
    sid3 = dlg3._token["session_id"]
    dlg3.close()
    assert dlg3._token is None and app._equip_reconcile_session is None
    assert dlg3._inv_signal is None
    # a duplicate submit after success cannot touch the controller session
    dlg4 = EquipReconcileDialog(app)
    token = dlg4._token
    dlg4._btn_apply.click()
    assert dlg4.result() == 1 and dlg4._token is None
    # open another dialog; the old dialog's token is now stale and cannot be replayed
    dlg5 = EquipReconcileDialog(app)
    try:
        res = app.equip_reconcile_commit(token, {EQUIP_A: 0})
        assert res["ok"] is False and res["conflict"] is True
        assert _equip(app) == {EQUIP_A: 2}
    finally:
        dlg5.deleteLater()
        qapp.processEvents()


def test_dialog_mode_switch_closes_and_invalidates(qapp, app):
    from havvframe.ui.equip_reconcile_dialog import EquipReconcileDialog

    _seed(app, equip={EQUIP_A: 2})
    dlg = EquipReconcileDialog(app)
    try:
        dlg._table.selectRow(dlg._row_info[EQUIP_A]["row"])
        dlg._qty_spin.setValue(8)
        assert dlg._token is not None
        app.set_inventory_mode("alecaframe")
        assert dlg._token is None
        assert dlg._closed is True
        assert dlg.isHidden() is True
        assert app._equip_reconcile_session is None
        assert _equip(app) == {EQUIP_A: 2}
        # even if someone kept the old token, the controller refuses it now
        app.set_inventory_mode("ledgerx")
        assert app.equip_reconcile_open() is not None
    finally:
        dlg.deleteLater()
        qapp.processEvents()


# --------------------------------------------------------------------------- buttons / settings / lifecycle
def test_inventory_equip_button_enabled_only_in_ledgerx_and_old_buttons_work(qapp, app):
    from PySide6.QtCore import Qt

    from havvframe.ui.equip_reconcile_dialog import EquipReconcileDialog
    from havvframe.ui.pages_inventory import InventoryPage
    from havvframe.ui.stack_reconcile_dialog import StackReconcileDialog
    from havvframe.ui.upgrade_reconcile_dialog import UpgradeReconcileDialog

    _seed(app, equip={EQUIP_A: 2}, stacks={STACK_REF: 3},
          upgrades={MOD10: 2}, levels={MOD10: {5: 2}})
    page = InventoryPage(app)
    try:
        assert page._btn_equip_reconcile.text() == "Сверить оборудование"
        assert page._btn_equip_reconcile.isEnabled() is True
        assert page._btn_equip_reconcile.isHidden() is False
        assert "только агрегатные" in page._btn_equip_reconcile.toolTip()
        assert "XP" in page._btn_equip_reconcile.toolTip()
        assert page._btn_stack_reconcile.isEnabled() is True
        assert page._btn_upgrade_reconcile.isEnabled() is True
        page._btn_equip_reconcile.click()
        dlg = page._equip_dialog
        assert isinstance(dlg, EquipReconcileDialog)
        assert dlg.testAttribute(Qt.WidgetAttribute.WA_DeleteOnClose) is True
        assert len(page.findChildren(EquipReconcileDialog)) == 1
        # clicking again while visible raises the same dialog (no duplicate)
        page._btn_equip_reconcile.click()
        assert page._equip_dialog is dlg
        dlg.accept()
        _flush_deletes(qapp)
        assert page._equip_dialog is None
        assert page.findChildren(EquipReconcileDialog) == []
        assert _equip(app) == {EQUIP_A: 2}  # accept without apply changes nothing

        # old stack/upgrade buttons and dialogs keep working next to the new one
        page._btn_stack_reconcile.click()
        assert isinstance(page._stack_dialog, StackReconcileDialog)
        page._stack_dialog.reject()
        _flush_deletes(qapp)
        assert page._stack_dialog is None
        page._btn_upgrade_reconcile.click()
        assert isinstance(page._upgrade_dialog, UpgradeReconcileDialog)
        page._upgrade_dialog.reject()
        _flush_deletes(qapp)
        assert page._upgrade_dialog is None

        app.set_inventory_mode("alecaframe")
        page.reload()
        assert page._btn_equip_reconcile.isEnabled() is False
        assert page._btn_equip_reconcile.isHidden() is True
        assert page._btn_stack_reconcile.isEnabled() is False
        assert page._btn_stack_reconcile.isHidden() is True
        assert page._btn_upgrade_reconcile.isEnabled() is False
        assert page._btn_upgrade_reconcile.isHidden() is True
        assert "LedgerX" in page._btn_equip_reconcile.toolTip()
        page._btn_equip_reconcile.click()
        assert page._equip_dialog is None
        app.set_inventory_mode("ledgerx")
        page.reload()
        assert page._btn_equip_reconcile.isEnabled() is True
        assert page._btn_equip_reconcile.isHidden() is False
    finally:
        try:
            page._timer.stop()
            for attr, cls in (("_equip_dialog", EquipReconcileDialog),
                              ("_upgrade_dialog", UpgradeReconcileDialog),
                              ("_stack_dialog", StackReconcileDialog)):
                existing = getattr(page, attr, None)
                if existing is not None:
                    existing.reject()
            page.deleteLater()
            qapp.processEvents()
        except Exception:  # noqa: BLE001
            pass


def test_inventory_page_repeated_open_close_leaks_no_equip_dialogs(qapp, app):
    from havvframe.ui.equip_reconcile_dialog import EquipReconcileDialog
    from havvframe.ui.pages_inventory import InventoryPage

    _seed(app, equip={EQUIP_A: 2, EQUIP_B: 1})
    page = InventoryPage(app)
    try:
        refs = []
        for _ in range(3):
            page._btn_equip_reconcile.click()
            dlg = page._equip_dialog
            assert isinstance(dlg, EquipReconcileDialog)
            refs.append(weakref.ref(dlg))
            assert len(page.findChildren(EquipReconcileDialog)) == 1
            dlg.reject()
            _flush_deletes(qapp)
            assert page._equip_dialog is None
            assert page.findChildren(EquipReconcileDialog) == []
        del dlg
        gc.collect()
        qapp.processEvents()
        assert all(r() is None for r in refs), "closed dialogs must be freed, not kept alive"
    finally:
        try:
            page._timer.stop()
            if page._equip_dialog is not None:
                page._equip_dialog.reject()
            page.deleteLater()
            qapp.processEvents()
        except Exception:  # noqa: BLE001
            pass


def test_dialog_disconnects_controller_signal_on_close(qapp, app):
    from havvframe.ui.equip_reconcile_dialog import EquipReconcileDialog

    _seed(app, equip={EQUIP_A: 2})
    dlg = EquipReconcileDialog(app)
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


def test_settings_show_honest_equip_only_coverage_status(qapp, app):
    from PySide6.QtWidgets import QLabel

    from havvframe.ui.pages_misc import SettingsPage

    _seed(app, equip={EQUIP_A: 2})
    page = SettingsPage(app, None)
    try:
        page._refresh_ledger_status()
        assert "не сверялось" in page._equip_reconcile_label.text()
        assert "не сверялись" in page._stack_reconcile_label.text()
        assert "не сверялись" in page._upgrade_reconcile_label.text()
        opened = app.equip_reconcile_open()
        assert app.equip_reconcile_commit(opened["token"], {EQUIP_A: 3})["ok"] is True
        page._refresh_ledger_status()
        text = page._equip_reconcile_label.text()
        assert "Оборудование сверено вручную:" in text
        assert "только количество собранных экземпляров" in text
        assert "без XP/инстансов/модов/кузницы" in text
        assert "стеки/моды/ранги/кузница/валюты не проверялись" in text
        assert "полностью" not in text.lower() and "complete" not in text.lower()
        assert "весь инвентарь" not in text.lower()
        # stack/upgrade labels stay separate and say they were not reconciled
        assert "не сверялись" in page._stack_reconcile_label.text()
        assert "не сверялись" in page._upgrade_reconcile_label.text()
        labels = [lab.text() for lab in page.findChildren(QLabel)]
        assert any("РУЧНАЯ ПРАВКА (НЕ СВЕРКА)" in t for t in labels)
        # an ordinary snapshot never writes the equipment confirmation
        _seed(app, equip={EQUIP_A: 1})
        assert app.ledger_status()["equip_reconcile"] is None
        page._refresh_ledger_status()
        assert "не сверялось" in page._equip_reconcile_label.text()
    finally:
        page.deleteLater()
        qapp.processEvents()
