"""Stage 14 UI tests: read-only LedgerX data dialog and its settings entry point."""
from __future__ import annotations

import gc
import json
import time
import weakref

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractItemView

from havvframe.app import HavvFrameApp
from havvframe.core.config import AppConfig
from havvframe.ui.pages_misc import SettingsPage
from havvframe.ui.theme import fmt_int


def _app(mode: str = "ledgerx") -> HavvFrameApp:
    cfg = AppConfig()
    cfg.inventory_mode = mode
    return HavvFrameApp(cfg, create_overlay=False)


def _add_operation(
    app: HavvFrameApp,
    ts: float,
    *,
    kind: str = "trade",
    inputs: list | None = None,
    outputs: list | None = None,
    platinum: int = 0,
    credits: int = 0,
    ducats: int = 0,
    endo: int = 0,
    note: str = "",
) -> int:
    payload = {
        "inputs": inputs or [],
        "outputs": outputs or [],
        "platinum": int(platinum),
        "credits": int(credits),
        "ducats": int(ducats),
        "endo": int(endo),
        "note": str(note),
    }
    app.db.execute(
        "INSERT INTO ledger_operations (ts, kind, dedupe, payload, note, revision) "
        "VALUES (?, ?, NULL, ?, ?, 0)",
        (float(ts), str(kind), json.dumps(payload, ensure_ascii=False), str(note)),
    )
    row = app.db.query_one("SELECT last_insert_rowid() AS id") or {}
    return int(row.get("id") or 0)


def _add_job(
    app: HavvFrameApp,
    job_id: str,
    blueprint_ref: str,
    *,
    item_id: str = "",
    item_id_known: bool = True,
    completion_ms: int = 0,
    status: str = "pending",
) -> None:
    app.db.execute(
        "INSERT INTO ledger_foundry_jobs (job_id, blueprint_ref, item_id, item_id_known, "
        "completion_ms, status, source, updated_at) VALUES (?, ?, ?, ?, ?, ?, 'test', ?)",
        (
            job_id,
            blueprint_ref,
            item_id,
            int(bool(item_id_known)),
            int(completion_ms),
            status,
            1_700_000_000.0,
        ),
    )


def _add_instance(
    app: HavvFrameApp,
    game_ref: str,
    instance_id: str,
    *,
    section: str = "equip",
    xp: int = 0,
    first_seen: float = 1_700_000_000.0,
    last_seen: float = 1_700_000_100.0,
    source: str = "snapshot",
) -> None:
    app.db.execute(
        "INSERT INTO ledger_equipment_instances (game_ref, instance_id, section, xp, "
        "first_seen, last_seen, source, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            game_ref,
            instance_id,
            section,
            int(xp),
            float(first_seen),
            float(last_seen),
            source,
            float(last_seen),
        ),
    )


def _row_by_first_text(table, text: str) -> int:
    for row in range(table.rowCount()):
        item = table.item(row, 0)
        if item is not None and item.text() == text:
            return row
    raise AssertionError(f"row not found: {text}")


@pytest.fixture
def ledgerx_page(qapp, temp_data_dir):
    app = _app("ledgerx")
    page = SettingsPage(app, None)
    page.resize(1000, 800)
    page.show()
    page.set_tab("ledger")
    qapp.processEvents()
    yield app, page
    try:
        page._close_ledger_details_dialog()
        page._close_retention_dialog()
        page.hide()
        page.deleteLater()
        qapp.processEvents()
    finally:
        app.shutdown()


def test_data_button_hidden_in_alecaframe_even_with_shadow_ledger_rows(qapp, temp_data_dir):
    app = _app("alecaframe")
    page = None
    try:
        _add_operation(app, 1_700_000_000.0, note="shadow")
        _add_job(app, "shadow-job", "/BP", item_id="shadow-item")
        _add_instance(app, "/Gear/Shadow", "shadow-instance", xp=10)
        page = SettingsPage(app, None)
        page.resize(1000, 800)
        page.show()
        page.set_tab("ledger")
        qapp.processEvents()

        btn = page._btn_ledger_data
        assert btn.text() == "Данные LedgerX…"
        assert btn.isVisible() is False
        assert btn.isEnabled() is False
        assert page._ledger_details_dialog is None
        page._open_ledger_details()
        qapp.processEvents()
        assert page._ledger_details_dialog is None
        # The book itself is readable regardless of which source is selected.
        details = app.ledger_details()
        assert details["operations"] and details["jobs"] and details["instances"]

        app.set_inventory_mode("ledgerx")
        qapp.processEvents()
        page.sync_from_config()
        assert btn.isVisible() is True
        assert btn.isEnabled() is True
        btn.click()
        qapp.processEvents()
        dialog = page._ledger_details_dialog
        assert dialog is not None and dialog.isVisible()
        assert dialog._operations_table.rowCount() == 1

        app.set_inventory_mode("alecaframe")
        qapp.processEvents()
        page.sync_from_config()
        assert page._ledger_details_dialog is None
        assert btn.isVisible() is False
        assert btn.isEnabled() is False
    finally:
        if page is not None:
            try:
                page._close_ledger_details_dialog()
                page.hide()
                page.deleteLater()
                qapp.processEvents()
            except Exception:  # noqa: BLE001
                pass
        app.shutdown()


def test_empty_dialog_states_tabs_buttons_and_read_only_tables(ledgerx_page, qapp):
    app, page = ledgerx_page
    page._btn_ledger_data.click()
    qapp.processEvents()
    dialog = page._ledger_details_dialog
    assert dialog is not None and dialog.isVisible()
    assert [dialog._tabs.tabText(i) for i in range(dialog._tabs.count())] == [
        "Операции",
        "Кузница",
        "Оборудование",
    ]
    assert dialog._btn_refresh.text() == "Обновить"
    assert dialog._btn_close.text() == "Закрыть"
    assert dialog._operations_table.rowCount() == 0
    assert dialog._jobs_table.rowCount() == 0
    assert dialog._instances_table.rowCount() == 0
    assert not dialog._operations_empty.isHidden()
    assert not dialog._jobs_empty.isHidden()
    assert not dialog._instances_empty.isHidden()
    assert "пока нет" in dialog._operations_empty.text()
    assert "пока нет" in dialog._jobs_empty.text()
    assert "пока нет" in dialog._instances_empty.text()
    assert dialog._operations_table.isHidden()
    assert dialog._jobs_table.isHidden()
    assert dialog._instances_table.isHidden()
    for table in (
        dialog._operations_table,
        dialog._jobs_table,
        dialog._instances_table,
    ):
        assert table.editTriggers() == QAbstractItemView.EditTrigger.NoEditTriggers
        assert (
            table.selectionBehavior()
            == QAbstractItemView.SelectionBehavior.SelectRows
        )
    dialog._btn_close.click()
    qapp.processEvents()
    assert page._ledger_details_dialog is None


def test_operations_limit_newest_first_and_all_fields(ledgerx_page, qapp):
    app, page = ledgerx_page
    base = 1_700_000_000.0
    ids = []
    for index in range(205):
        ids.append(
            _add_operation(
                app,
                base + index,
                kind="trade",
                inputs=[{"section": "stack", "ref": "/Lotus/Input/Ref", "qty": 2}],
                outputs=[{"section": "upgrade", "ref": "/Lotus/Output/Ref", "qty": 1, "rank": 3}],
                platinum=125,
                credits=-500,
                note=f"note {index}",
            )
        )

    details = app.ledger_details()
    assert len(details["operations"]) == 200
    assert len(app.ledger_details(500)["operations"]) == 200
    assert len(app.ledger_details(limit=7)["operations"]) == 7
    operations = details["operations"]
    assert operations[0]["id"] == ids[204]
    assert operations[199]["id"] == ids[5]
    assert [op["ts"] for op in operations] == sorted(
        (op["ts"] for op in operations), reverse=True
    )
    newest = operations[0]
    assert newest["kind"] == "trade"
    assert newest["inputs"][0]["ref"] == "/Lotus/Input/Ref"
    assert newest["outputs"][0]["ref"] == "/Lotus/Output/Ref"
    assert newest["platinum"] == 125
    assert newest["credits"] == -500
    assert newest["note"] == "note 204"

    page._btn_ledger_data.click()
    qapp.processEvents()
    dialog = page._ledger_details_dialog
    table = dialog._operations_table
    assert table.rowCount() == 200
    assert table.isHidden() is False
    assert dialog._operations_empty.isHidden()
    assert table.item(0, 0).text() == str(ids[204])
    assert table.item(199, 0).text() == str(ids[5])
    assert table.item(0, 2).text() == "trade"
    assert "/Lotus/Input/Ref" in table.item(0, 3).text()
    assert "×2" in table.item(0, 3).text()
    assert "/Lotus/Output/Ref" in table.item(0, 4).text()
    assert "r3" in table.item(0, 4).text()
    currencies = table.item(0, 5).text()
    assert "платина +125" in currencies
    assert "кредиты −500" in currencies
    assert table.item(0, 6).text() == "note 204"
    first_stamp = time.strftime(
        "%d.%m.%Y %H:%M:%S", time.localtime(base + 204)
    )
    assert table.item(0, 1).text() == first_stamp
    for column in range(table.columnCount()):
        item = table.item(0, column)
        assert item is not None
        assert not (item.flags() & Qt.ItemFlag.ItemIsEditable)


def test_foundry_statuses_and_completion_unknown_vs_ready(ledgerx_page, qapp):
    app, page = ledgerx_page
    now_ms = int(time.time() * 1000)
    ready_ms = now_ms - 60_000
    future_ms = now_ms + 3_600_000
    _add_job(
        app, "job-unknown", "/BP/Unknown", item_id="item-unknown",
        item_id_known=True, completion_ms=0, status="pending",
    )
    _add_job(
        app, "job-ready", "/BP/Ready", item_id="",
        item_id_known=False, completion_ms=ready_ms, status="pending",
    )
    _add_job(
        app, "job-claimed", "/BP/Claimed", item_id="item-claimed",
        item_id_known=True, completion_ms=future_ms, status="claimed",
    )
    _add_job(
        app, "job-closed", "/BP/Closed", item_id="item-closed",
        item_id_known=True, completion_ms=0, status="closed",
    )

    jobs = app.ledger_details()["jobs"]
    by_id = {job["job_id"]: job for job in jobs}
    assert set(by_id) == {"job-unknown", "job-ready", "job-claimed", "job-closed"}
    assert by_id["job-unknown"]["completion_ms"] == 0
    assert by_id["job-unknown"]["ready"] is False
    assert by_id["job-ready"]["ready"] is True
    assert by_id["job-ready"]["item_id_known"] is False
    assert by_id["job-claimed"]["status"] == "claimed"
    assert by_id["job-claimed"]["ready"] is False
    assert by_id["job-closed"]["status"] == "closed"

    page._btn_ledger_data.click()
    qapp.processEvents()
    dialog = page._ledger_details_dialog
    table = dialog._jobs_table
    assert table.rowCount() == 4
    assert table.isHidden() is False
    assert dialog._jobs_empty.isHidden()
    unknown = _row_by_first_text(table, "job-unknown")
    assert table.item(unknown, 4).text() == "pending"
    assert table.item(unknown, 5).text() == "неизвестно"
    assert table.item(unknown, 6).text() == "нет"
    assert table.item(unknown, 2).text() == "item-unknown"
    assert table.item(unknown, 3).text() == "да"
    ready = _row_by_first_text(table, "job-ready")
    assert table.item(ready, 1).text() == "/BP/Ready"
    assert table.item(ready, 2).text() == "—"
    assert table.item(ready, 3).text() == "нет"
    assert str(ready_ms) in table.item(ready, 5).text()
    assert table.item(ready, 5).text() != "неизвестно"
    assert table.item(ready, 6).text() == "да"
    claimed = _row_by_first_text(table, "job-claimed")
    assert table.item(claimed, 4).text() == "claimed"
    assert str(future_ms) in table.item(claimed, 5).text()
    assert table.item(claimed, 6).text() == "нет"
    closed = _row_by_first_text(table, "job-closed")
    assert table.item(closed, 4).text() == "closed"
    assert table.item(closed, 5).text() == "неизвестно"
    assert table.item(closed, 6).text() == "нет"


def test_equipment_instances_distinct_ids_under_one_ref_and_exact_big_xp(
    ledgerx_page, qapp
):
    app, page = ledgerx_page
    game_ref = "/Lotus/Types/Items/MiscItems/Equipment/Big"
    xp_big = 2**63 - 1
    xp_hi = 2**53 + 1
    first_seen = 1_700_000_000.0
    last_seen = 1_700_000_200.0
    _add_instance(
        app, game_ref, "instance-big", xp=xp_big,
        first_seen=first_seen, last_seen=last_seen, source="snapshot",
    )
    _add_instance(
        app, game_ref, "instance-hi", xp=xp_hi,
        first_seen=first_seen + 10, last_seen=last_seen + 10, source="manual",
    )

    instances = app.ledger_details()["instances"]
    assert len(instances) == 2
    assert {row["game_ref"] for row in instances} == {game_ref}
    assert {row["instance_id"] for row in instances} == {
        "instance-big",
        "instance-hi",
    }
    assert {row["xp"] for row in instances} == {xp_big, xp_hi}

    page._btn_ledger_data.click()
    qapp.processEvents()
    dialog = page._ledger_details_dialog
    table = dialog._instances_table
    assert table.rowCount() == 2
    big = _row_by_first_text(table, game_ref)
    assert table.item(big, 1).text() == "instance-big"
    assert table.item(big, 2).text() == "equip"
    assert table.item(big, 3).text() == fmt_int(xp_big)
    assert table.item(big, 3).text() == "9 223 372 036 854 775 807"
    assert table.item(big, 4).text() == "snapshot"
    assert table.item(big, 5).text() == time.strftime(
        "%d.%m.%Y %H:%M:%S", time.localtime(first_seen)
    )
    assert table.item(big, 6).text() == time.strftime(
        "%d.%m.%Y %H:%M:%S", time.localtime(last_seen)
    )
    other = 1 - big
    assert table.item(other, 1).text() == "instance-hi"
    assert table.item(other, 3).text() == "9 007 199 254 740 993"


def test_dialog_refreshes_on_open_button_and_coalesced_signal_then_disconnects(
    qapp, fake_controller
):
    ctrl = fake_controller
    ctrl.config.inventory_mode = "ledgerx"

    def data(op_id: int) -> dict:
        return {
            "operations": [{
                "id": op_id, "ts": 1_700_000_000.0, "kind": "trade",
                "inputs": [], "outputs": [], "platinum": 0, "credits": 0,
                "ducats": 0, "endo": 0, "note": "",
            }],
            "jobs": [],
            "instances": [],
        }

    ctrl.ledger_details_data = data(1)
    page = SettingsPage(ctrl, None)
    page.resize(1000, 800)
    page.show()
    page.set_tab("ledger")
    qapp.processEvents()
    page._btn_ledger_data.click()
    qapp.processEvents()
    dialog = page._ledger_details_dialog
    assert dialog is not None and dialog.isVisible()
    assert ctrl.ledger_details_calls == 1
    assert dialog._operations_table.item(0, 0).text() == "1"

    # status/config sync (the 1 Hz refresh path) must not read the details.
    page.sync_from_config()
    page.sync_from_config()
    qapp.processEvents()
    assert ctrl.ledger_details_calls == 1

    ctrl.ledger_details_data = data(2)
    dialog._btn_refresh.click()
    assert ctrl.ledger_details_calls == 2
    assert dialog._operations_table.item(0, 0).text() == "2"

    ctrl.ledger_details_data = data(3)
    ctrl.inventory_changed.emit(None)
    ctrl.inventory_changed.emit(None)
    ctrl.inventory_changed.emit(None)
    assert ctrl.ledger_details_calls == 2
    deadline = time.monotonic() + 2.0
    while ctrl.ledger_details_calls < 3 and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)
    assert ctrl.ledger_details_calls == 3
    assert dialog._operations_table.item(0, 0).text() == "3"

    # Hidden: the signal is ignored, no read is scheduled.
    dialog.hide()
    ctrl.ledger_details_data = data(4)
    ctrl.inventory_changed.emit(None)
    qapp.processEvents()
    assert ctrl.ledger_details_calls == 3
    dialog.show()
    qapp.processEvents()
    assert ctrl.ledger_details_calls == 3

    # Mode switch closes the dialog, disconnects the signal and clears the page ref.
    ctrl.config.inventory_mode = "alecaframe"
    ctrl.inventory_changed.emit(None)
    assert dialog._closed is True
    assert dialog._inv_signal is None
    assert not dialog.isVisible()
    assert page._ledger_details_dialog is None
    dialog_ref = weakref.ref(dialog)
    del dialog
    qapp.processEvents()
    gc.collect()
    assert dialog_ref() is None
    calls_after_close = ctrl.ledger_details_calls
    ctrl.inventory_changed.emit(None)
    qapp.processEvents()
    assert ctrl.ledger_details_calls == calls_after_close
    assert page._btn_ledger_data.isHidden()
    assert page._btn_ledger_data.isEnabled() is False

    page.hide()
    page.deleteLater()
    qapp.processEvents()


def test_page_tab_switch_and_hide_close_the_dialog_and_reopen_creates_new_one(
    qapp, fake_controller
):
    ctrl = fake_controller
    ctrl.config.inventory_mode = "ledgerx"
    page = SettingsPage(ctrl, None)
    page.resize(1000, 800)
    page.show()
    page.set_tab("ledger")
    qapp.processEvents()
    page._btn_ledger_data.click()
    qapp.processEvents()
    first = page._ledger_details_dialog
    assert first is not None and first.isVisible()
    page.set_tab("main")
    assert first._closed is True
    assert not first.isVisible()
    assert page._ledger_details_dialog is None
    qapp.processEvents()

    page.set_tab("ledger")
    page._btn_ledger_data.click()
    qapp.processEvents()
    second = page._ledger_details_dialog
    assert second is not None and second is not first and second.isVisible()
    page.hide()
    qapp.processEvents()
    assert page._ledger_details_dialog is None
    assert second._closed is True
    page.deleteLater()
    qapp.processEvents()


def test_ledger_details_is_read_only_and_never_mutates(ledgerx_page, qapp, monkeypatch):
    app, page = ledgerx_page
    _add_operation(app, 1_700_000_000.0, note="keep")
    _add_job(app, "job-keep", "/BP/Keep", item_id="item-keep", completion_ms=0)
    _add_instance(app, "/Gear/Keep", "instance-keep", xp=42)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("LedgerX details must stay read-only")

    monkeypatch.setattr(app.ledger, "record_operation", forbidden)
    monkeypatch.setattr(app.ledger, "claim_foundry_job", forbidden)
    monkeypatch.setattr(app.ledger, "set_foundry_job_completion", forbidden)
    monkeypatch.setattr(app.ledger, "set_equipment_xp", forbidden)

    revision = app.ledger._revision()
    counts = {
        table: app.db.query_one(f"SELECT COUNT(*) AS n FROM {table}")["n"]
        for table in (
            "ledger_operations",
            "ledger_foundry_jobs",
            "ledger_equipment_instances",
            "ledger_events",
            "ledger_plat",
        )
    }

    details = app.ledger_details()
    assert len(details["operations"]) == 1
    assert len(details["jobs"]) == 1
    assert len(details["instances"]) == 1
    page._btn_ledger_data.click()
    qapp.processEvents()
    dialog = page._ledger_details_dialog
    assert dialog is not None
    dialog._operations_table.selectRow(0)
    dialog._btn_refresh.click()
    dialog._tabs.setCurrentIndex(1)
    dialog._tabs.setCurrentIndex(2)
    qapp.processEvents()
    dialog._btn_close.click()
    qapp.processEvents()

    assert app.ledger._revision() == revision
    for table, expected in counts.items():
        row = app.db.query_one(f"SELECT COUNT(*) AS n FROM {table}") or {}
        assert int(row.get("n") or 0) == expected
    assert page._ledger_details_dialog is None
