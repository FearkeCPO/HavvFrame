"""Stage 6 UI: «Требуют подтверждения (N)» panel + quantity dialog + reject."""
from __future__ import annotations

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QLabel, QPushButton

from havvframe.ui.pages_market import MarketPage


class _Ctrl(QObject):
    account_changed = Signal()
    status_changed = Signal()
    notice = Signal(str)
    error = Signal(str)
    orders_bulk_done = Signal(object)
    batch_progress = Signal(int, int, str)

    def __init__(self, pending=None, orders=None) -> None:
        super().__init__()
        self.pending = list(pending or [])
        self.orders = list(orders or [])
        self.calls: list[tuple] = []
        self.logged_in = True

    def market_account_status(self):
        return {
            "available": True,
            "logged_in": self.logged_in,
            "name": "Tenno",
            "verified": True,
            "orders": len(self.orders),
        }

    def my_sell_orders(self):
        return [dict(o) for o in self.orders]

    def my_sell_orders_for(self, item_id):
        return [o for o in self.orders if o.get("itemId") == item_id]

    def market_pending_sales(self):
        return [dict(o) for o in self.pending]

    def _drop(self, obs_id):
        self.pending = [o for o in self.pending if int(o.get("id") or 0) != int(obs_id)]

    def market_confirm_wf_sale(self, obs_id, qty=None):
        self.calls.append(("confirm", int(obs_id), qty))
        self._drop(obs_id)
        self.account_changed.emit()
        return True

    def market_reject_wf_sale(self, obs_id):
        self.calls.append(("reject", int(obs_id)))
        self._drop(obs_id)
        self.account_changed.emit()
        return True

    def refresh_my_orders(self, quiet=False):
        self.calls.append(("refresh", bool(quiet)))


def _obs(obs_id=1, **extra):
    obs = {
        "id": obs_id,
        "obs_id": obs_id,
        "order_id": f"o{obs_id}",
        "item_id": "i1",
        "name": "Бёрстон Прайм: Приёмник",
        "delta_qty": 2,
        "qty": 2,
        "baseline_qty": 5,
        "observed_qty": 3,
        "platinum": 7,
        "per_trade": 1,
        "total": 14,
        "reason": "quantity_reduced",
        "reason_text": "количество 5→3",
        "first_detected": 1766500000.0,
        "last_checked": 1766500000.0,
    }
    obs.update(extra)
    return obs


def _buttons(row):
    out = {}
    for btn in row.findChildren(QPushButton):
        key = btn.property("pendingAction")
        if key:
            out[str(key)] = btn
    return out


def _close_page(qapp, page):
    try:
        dlg = getattr(page, "_pending_dialog", None)
        if dlg is not None:
            dlg.close()
        page.hide()
        page.deleteLater()
        qapp.processEvents()
    except Exception:  # noqa: BLE001
        pass


def test_pending_panel_hidden_without_pending_and_visible_after_signal(qapp):
    ctrl = _Ctrl(pending=[])
    page = MarketPage(ctrl)
    try:
        page.refresh_account_ui()
        assert page._pending_box.isHidden() is True
        assert page._pending_title.text() == ""
        # The persisted observation arrives (e.g. after the first refresh after restart).
        ctrl.pending = [_obs()]
        ctrl.account_changed.emit()
        qapp.processEvents()
        assert page._pending_box.isHidden() is False
        assert page._pending_title.text() == "Требуют подтверждения (1)"
        labels = [lab.text() for lab in page._pending_box.findChildren(QLabel)]
        assert any("Бёрстон Прайм: Приёмник" in s for s in labels)
        assert any("×2" in s and "14 пл." in s and "5→3" in s for s in labels)
        assert any("." in s and ":" in s for s in labels if "×2" in s)  # time is shown
        buttons = _buttons(page._pending_rows[0])
        assert set(buttons) == {"confirm", "reject"}
        assert buttons["confirm"].text().upper() == "ПРОДАНО"
        assert buttons["reject"].text().upper() == "НЕ ПРОДАЖА"
        # Pending gone (confirmed/rejected elsewhere) → the section disappears.
        ctrl.pending = []
        ctrl.account_changed.emit()
        qapp.processEvents()
        assert page._pending_box.isHidden() is True
    finally:
        _close_page(qapp, page)


def test_pending_panel_shows_while_orders_list_is_empty_and_survives_logout(qapp):
    ctrl = _Ctrl(pending=[_obs()], orders=[])
    page = MarketPage(ctrl)
    try:
        page.refresh_account_ui()
        # No active orders, but the pending section is still there.
        assert page._pending_box.isHidden() is False
        assert any("ОРДЕРОВ НЕТ" in lab.text() for lab in page._orders_body.findChildren(QLabel))
        # Logged out → no pending section (account-specific); back in → visible again.
        ctrl.logged_in = False
        page.refresh_account_ui()
        assert page._pending_box.isHidden() is True
        ctrl.logged_in = True
        page.refresh_account_ui()
        assert page._pending_box.isHidden() is False
        # A fresh page object (app restart) renders the persisted pending from the controller.
        page2 = MarketPage(ctrl)
        try:
            page2.refresh_account_ui()
            assert page2._pending_box.isHidden() is False
            assert page2._pending_title.text() == "Требуют подтверждения (1)"
        finally:
            _close_page(qapp, page2)
    finally:
        _close_page(qapp, page)


def test_pending_dialog_defaults_to_delta_bounds_and_cancel(qapp):
    from havvframe.ui.sold_dialog import PendingSaleDialog

    ctrl = _Ctrl(pending=[_obs(1, delta_qty=5, qty=5, total=50, platinum=10, reason="disappeared",
                                reason_text="ордер исчез")])
    page = MarketPage(ctrl)
    try:
        page.refresh_account_ui()
        buttons = _buttons(page._pending_rows[0])
        buttons["confirm"].click()
        qapp.processEvents()
        dlg = page._pending_dialog
        assert isinstance(dlg, PendingSaleDialog)
        spin = dlg._qty_spin
        assert (spin.minimum(), spin.maximum(), spin.value()) == (1, 5, 5)
        spin.setValue(100)
        assert spin.value() == 5  # clamped to the detected delta
        spin.setValue(0)
        assert spin.value() == 1
        text = " ".join(lab.text() for lab in dlg.findChildren(QLabel))
        assert "ордер исчез" in text and "5 шт." in text
        spin.setValue(3)
        assert "−3 шт." in dlg._hint.text() and "+30 пл." in dlg._hint.text()
        assert "Остаток 2 шт." in dlg._hint.text()
        spin.setValue(5)
        assert "Остаток" not in dlg._hint.text()
        dlg._btn_cancel.click()
        qapp.processEvents()
        assert [c for c in ctrl.calls if c[0] == "confirm"] == []
        assert len(ctrl.pending) == 1
    finally:
        _close_page(qapp, page)


def test_pending_dialog_confirm_sends_quantity_and_panel_refreshes(qapp):
    ctrl = _Ctrl(pending=[_obs(1, delta_qty=5, qty=5, total=50, platinum=10)])
    page = MarketPage(ctrl)
    try:
        page.refresh_account_ui()
        _buttons(page._pending_rows[0])["confirm"].click()
        qapp.processEvents()
        dlg = page._pending_dialog
        dlg._qty_spin.setValue(2)
        dlg._btn_confirm.click()
        qapp.processEvents()
        assert [c for c in ctrl.calls if c[0] == "confirm"] == [("confirm", 1, 2)]
        assert ctrl.pending == []
        assert page._pending_box.isHidden() is True  # account_changed refreshed the page
    finally:
        _close_page(qapp, page)


def test_pending_dialog_default_confirm_uses_full_delta(qapp):
    ctrl = _Ctrl(pending=[_obs(7, delta_qty=3, qty=3, total=21)])
    page = MarketPage(ctrl)
    try:
        page.refresh_account_ui()
        _buttons(page._pending_rows[0])["confirm"].click()
        qapp.processEvents()
        dlg = page._pending_dialog
        dlg._btn_confirm.click()
        qapp.processEvents()
        assert [c for c in ctrl.calls if c[0] == "confirm"] == [("confirm", 7, 3)]
        assert page._pending_box.isHidden() is True
    finally:
        _close_page(qapp, page)


def test_pending_reject_button_calls_controller_and_section_closes(qapp):
    ctrl = _Ctrl(pending=[_obs(1), _obs(2, order_id="o2")])
    page = MarketPage(ctrl)
    try:
        page.refresh_account_ui()
        assert page._pending_title.text() == "Требуют подтверждения (2)"
        _buttons(page._pending_rows[0])["reject"].click()
        qapp.processEvents()
        assert [c for c in ctrl.calls if c[0] == "reject"] == [("reject", 1)]
        # controller emitted account_changed → one row remains
        assert page._pending_title.text() == "Требуют подтверждения (1)"
        assert page._pending_box.isHidden() is False
        _buttons(page._pending_rows[0])["reject"].click()
        qapp.processEvents()
        assert page._pending_box.isHidden() is True
        assert [c for c in ctrl.calls if c[0] == "confirm"] == []
    finally:
        _close_page(qapp, page)
