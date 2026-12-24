"""Stage 11: manual profile/currency reconciliation — controller + offscreen UI tests."""
from __future__ import annotations

import gc
import sqlite3
import time
import weakref

import pytest

from havvframe.app import HavvFrameApp
from havvframe.core.config import AppConfig
from havvframe.core.models import InventorySnapshot
from havvframe.inventory.ledger import PROFILE_RECONCILE_MAX

STACK_REF = "/Lotus/Types/Items/MiscItems/Kuva"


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


def _seed(app: HavvFrameApp, *, platinum=100, credits=500, ducats=30, endo=5,
          mastery_xp=900, player_level=3, ts=10.0) -> None:
    app.ledger.clear()
    snap = InventorySnapshot()
    snap.stacks = {STACK_REF: 1}
    snap.platinum = platinum
    snap.credits = credits
    snap.ducats = ducats
    snap.endo = endo
    snap.mastery_xp = mastery_xp
    snap.player_level = player_level
    snap.avatar_id = "avatar-a"
    app.ledger.apply_snapshot(snap, "seed", ts=ts)
    app._apply_inventory_view()


def _count_events(app: HavvFrameApp) -> int:
    return int(app.db.query_one("SELECT COUNT(*) AS n FROM ledger_events")["n"])


def _flush_deletes(qapp):
    from PySide6.QtCore import QCoreApplication, QEvent

    qapp.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()


def _wait_until(qapp, predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    qapp.processEvents()
    return bool(predicate())


# --------------------------------------------------------------------------- controller
def test_controller_mode_gate_session_single_use_and_close(qapp, temp_data_dir):
    _seed_holder = _app("alecaframe")
    try:
        assert _seed_holder.profile_reconcile_open() is None
        assert _seed_holder.profile_reconcile_commit({"session_id": "x"}, {"credits": 1})["ok"] is False
    finally:
        _seed_holder.shutdown()


def test_controller_open_commit_updates_status_summary_signals_and_report(qapp, app, monkeypatch):
    _seed(app)
    opened = app.profile_reconcile_open()
    assert opened and opened["ok"] is True
    token = opened["token"]
    assert token["values"]["credits"] == 500 and token["values"]["platinum"] == 100
    assert token["provenance"]["credits"]["source"] == "snapshot"
    assert token["epoch"] == token["revision"] == opened["revision"]
    assert token["epoch"] >= 2  # clear() + snapshot each bumped the epoch
    assert app._profile_reconcile_session == token["session_id"] == opened["session_id"]
    assert opened["values"]["endo"] == 5

    inv_sig: list = []
    st_sig: list = []
    notices: list = []
    reports: list = []
    app.inventory_changed.connect(lambda snap: inv_sig.append(snap))
    app.status_changed.connect(lambda: st_sig.append(1))
    app.notice.connect(lambda text: notices.append(text))
    real_report = app.request_platinum_report
    monkeypatch.setattr(
        app, "request_platinum_report", lambda: (reports.append(1), real_report())[1]
    )
    events_before = _count_events(app)
    result = app.profile_reconcile_commit(
        token, {"credits": 2**31 + 7, "ducats": 44, "endo": 6, "player_level": 9}
    )
    assert result["ok"] is True and result["conflict"] is False
    assert result["checked_fields"] == ["credits", "ducats", "endo", "player_level"]
    assert set(result["changed_fields"]) == {"credits", "ducats", "endo", "player_level"}
    assert inv_sig and st_sig and reports
    assert any("Валюты и профиль сверены вручную" in str(n) for n in notices)
    assert any("platinum/credits/ducats/endo/player_level" in str(n) for n in notices)
    assert _count_events(app) == events_before  # no journal events
    assert app._profile_reconcile_session is None

    snap = app.ledger.to_snapshot()
    assert snap.credits == 2**31 + 7 and snap.ducats == 44 and snap.endo == 6
    assert snap.player_level == 9 and snap.mastery_xp == 900
    assert snap.avatar_id == "avatar-a"
    assert snap.scalars_v1["credits"]["source"] == "manual_reconcile"
    assert snap.scalars_v1["credits"]["confidence"] == "exact"
    assert snap.scalars_v1["mastery_xp"]["source"] == "snapshot"
    # app.status()/summary expose per-field provenance
    inv = app.status()["inventory"]
    assert inv["credits"] == 2**31 + 7 and inv["endo"] == 6
    assert inv["scalars_v1"]["credits"]["source"] == "manual_reconcile"
    assert inv["scalars_v1"]["endo"]["source"] == "manual_reconcile"
    summary = app.inventory.summary()
    assert summary["scalars_v1"]["credits"]["source"] == "manual_reconcile"
    assert summary["credits"] == 2**31 + 7 and summary["platinum"] == 100
    conf = app.ledger_status()["profile_reconcile"]
    assert conf["scope"] == "profile_numeric" and conf["source"] == "manual_reconcile"
    assert conf["session_id"] == token["session_id"]
    assert conf["checked_fields"] == ["credits", "ducats", "endo", "player_level"]
    assert app.status()["inventory"]["profile_reconcile"]["revision"] == conf["revision"]
    # duplicate commit / old token is rejected and cannot touch anything
    again = app.profile_reconcile_commit(token, {"credits": 1})
    assert again["ok"] is False and again["conflict"] is True
    assert app.ledger.to_snapshot().credits == 2**31 + 7


def test_controller_platinum_anchor_unconfirmed_and_refreshed_report(qapp, app, monkeypatch):
    _seed(app, ts=time.time() - 10)
    first = app.ledger.add_plat(10, ts=time.time() - 5)
    second = app.ledger.add_plat(20, ts=time.time() - 4)
    third = app.ledger.add_plat(-5, ts=time.time() - 3)
    assert app.ledger.balance_now() == 125
    opened = app.profile_reconcile_open()
    token = opened["token"]
    assert token["wallet_state"]["pending_net"] == 25
    assert token["values"]["platinum"] == 125
    assert token["provenance"]["platinum"]["source"] == "snapshot+pending"
    reports: list = []
    real_report = app.request_platinum_report
    monkeypatch.setattr(
        app, "request_platinum_report", lambda: (reports.append(1), real_report())[1]
    )
    result = app.profile_reconcile_commit(token, {"platinum": 110})
    assert result["ok"] is True
    assert result["changed_fields"] == ["platinum"]
    assert reports
    wallet = app.ledger.wallet_state()
    assert wallet["amount"] == 110
    assert wallet["anchor"]["amount"] == 110 and wallet["anchor"]["source"] == "manual_reconcile"
    assert wallet["pending"] == [] and wallet["conflict"] is None
    assert wallet["source"] == "manual_reconcile" and wallet["confidence"] == "exact"
    inv = app.status()["inventory"]
    assert inv["platinum"] == 110
    assert inv["platinum_source"] == "manual_reconcile"
    assert inv["platinum_confidence"] == "exact"
    assert inv["wallet_conflict"] is False
    conf = app.ledger_status()["profile_reconcile"]
    assert conf["unconfirmed_plat_ids"] == [second, third]
    assert [e["delta"] for e in conf["unconfirmed"]] == [20, -5]
    assert [p["id"] for p in app.ledger.plat_tx()] == [third, second, first]
    # the background report refresh actually lands in the cache
    assert _wait_until(
        qapp, lambda: app.cached_platinum_report().get("balance_now") == 110
    )
    rep = app.cached_platinum_report()
    assert rep["today"]["earned"] == 30 and rep["today"]["spent"] == 5
    assert rep["today"]["balance_end"] == 110
    assert rep["today"]["unexplained"] == 10 - (30 - 5)


def test_controller_invalid_targets_and_empty_targets_refused(qapp, app):
    _seed(app)
    opened = app.profile_reconcile_open()
    token = opened["token"]
    before = app.ledger.to_snapshot().credits
    bad = app.profile_reconcile_commit(token, {"credits": -1})
    assert bad["ok"] is False and bad["conflict"] is False
    assert "отрицательное" in bad["error"]
    assert app._profile_reconcile_session is None  # failed attempt consumed the session
    assert app.ledger.to_snapshot().credits == before
    # empty targets
    opened = app.profile_reconcile_open()
    empty = app.profile_reconcile_commit(opened["token"], {})
    assert empty["ok"] is False and "не выбрано" in empty["error"].lower()
    # unknown key
    opened = app.profile_reconcile_open()
    unknown = app.profile_reconcile_commit(opened["token"], {"mastery_xp": 5})
    assert unknown["ok"] is False
    assert app.ledger.to_snapshot().mastery_xp == 900


def test_controller_mode_switch_and_close_invalidate(qapp, app, temp_data_dir):
    _seed(app)
    opened = app.profile_reconcile_open()
    token = opened["token"]
    app.set_inventory_mode("alecaframe")
    assert app._profile_reconcile_session is None
    assert app.profile_reconcile_open() is None
    forbidden = app.profile_reconcile_commit(token, {"credits": 600})
    assert forbidden["ok"] is False
    assert "LedgerX" in forbidden["error"]
    assert app.ledger.to_snapshot().credits == 500
    app.set_inventory_mode("ledgerx")
    opened = app.profile_reconcile_open()
    assert app.profile_reconcile_close(opened["session_id"]) is True
    assert app.profile_reconcile_close(opened["session_id"]) is False
    assert app.profile_reconcile_commit(opened["token"], {"credits": 600})["ok"] is False
    assert app.ledger.to_snapshot().credits == 500


def test_controller_clear_ledger_invalidates_profile_session(qapp, app):
    _seed(app)
    opened = app.profile_reconcile_open()
    token = opened["token"]
    assert app.clear_ledger() is True
    assert app._profile_reconcile_session is None
    assert app.ledger_status()["profile_reconcile"] is None
    res = app.profile_reconcile_commit(token, {"credits": 600})
    assert res["ok"] is False and res["conflict"] is True
    assert app.ledger.to_snapshot().credits is None
    assert app._stack_reconcile_session is None
    assert app._upgrade_reconcile_session is None
    assert app._equip_reconcile_session is None


# --------------------------------------------------------------------------- dialog
def test_dialog_prefill_unknown_blank_and_large_values(qapp, app):
    from PySide6.QtWidgets import QSpinBox

    from havvframe.ui.profile_reconcile_dialog import ProfileReconcileDialog

    _seed(app, platinum=None, credits=500, ducats=None, endo=5, player_level=3)
    dlg = ProfileReconcileDialog(app)
    try:
        assert dlg._edits["credits"].text() == "500"
        assert dlg._edits["endo"].text() == "5"
        assert dlg._edits["player_level"].text() == "3"
        # unknown fields are an empty line with an explicit label, never 0
        assert dlg._edits["platinum"].text() == ""
        assert dlg._edits["ducats"].text() == ""
        assert dlg._edits["platinum"].placeholderText() == "неизвестно"
        assert dlg._prov_labels["platinum"].text() == "неизвестно"
        assert dlg._prov_labels["ducats"].text() == "неизвестно"
        assert "источник" in dlg._prov_labels["credits"].text()
        assert dlg.findChildren(QSpinBox) == []  # QLineEdit only, no 32-bit spinbox

        # known values are prefilled; clearing one field omits it from targets
        dlg._edits["endo"].setText("")
        targets, error = dlg._targets()
        assert error == "" and "endo" not in targets
        assert targets == {"credits": 500, "player_level": 3}
        # large values: > 2**31 and SQLite signed max accepted via QLineEdit
        dlg._edits["credits"].setText(str(2**31 + 12345))
        dlg._edits["ducats"].setText(str(PROFILE_RECONCILE_MAX))
        targets, error = dlg._targets()
        assert error == ""
        assert targets["credits"] == 2**31 + 12345
        assert targets["ducats"] == PROFILE_RECONCILE_MAX
        dlg._btn_apply.click()
        assert dlg.result() == 1
        snap = app.ledger.to_snapshot()
        assert snap.credits == 2**31 + 12345 and snap.ducats == PROFILE_RECONCILE_MAX
        assert snap.endo == 5  # cleared/omitted field unchanged
        assert snap.player_level == 3 and snap.platinum is None
    finally:
        dlg.deleteLater()
        qapp.processEvents()


def test_dialog_validation_errors_keep_token_and_show_diff_and_consequences(qapp, app):
    from havvframe.ui.profile_reconcile_dialog import ProfileReconcileDialog

    _seed(app)
    dlg = ProfileReconcileDialog(app)
    try:
        token = dlg._token
        dlg._edits["credits"].setText("abc")
        dlg._btn_apply.click()
        assert dlg.result() == 0
        assert "нужно целое" in dlg._error_label.text()
        assert dlg._token is token  # validation happens before the token is consumed
        assert app._profile_reconcile_session == token["session_id"]
        dlg._edits["credits"].setText("9" * 20)
        dlg._btn_apply.click()
        assert dlg.result() == 0
        assert "больше допустимого максимума" in dlg._error_label.text()
        assert dlg._token is token
        # empty draft: nothing is confirmed
        for edit in dlg._edits.values():
            edit.setText("")
        dlg._btn_apply.click()
        assert dlg.result() == 0
        assert "Не выбрано" in dlg._error_label.text()
        assert dlg._token is token and app._profile_reconcile_session == token["session_id"]
        assert app.ledger.to_snapshot().credits == 500
        # diff and honest consequences are visible before apply
        dlg._edits["credits"].setText("600")
        dlg._edits["platinum"].setText("150")
        dlg._on_text_changed()
        preview = dlg._preview.text()
        assert "Кредиты: 500 → 600" in preview
        assert "Платина: 100 → 150" in preview and "новый якорь" in preview
        text = dlg._consequences.text()
        assert "unconfirmed" in text and "ledger_plat" in text
        assert "mastery_xp" in text and "инвентарь" in text
    finally:
        dlg.deleteLater()
        qapp.processEvents()


def test_dialog_cancel_and_close_invalidate_without_changes(qapp, app):
    from havvframe.ui.profile_reconcile_dialog import ProfileReconcileDialog

    _seed(app)
    dlg = ProfileReconcileDialog(app)
    sid = dlg._token["session_id"]
    tok = dict(dlg._token)
    dlg._edits["credits"].setText("999")
    dlg.reject()
    assert dlg._token is None and dlg._closed is True
    assert app._profile_reconcile_session is None
    assert app.profile_reconcile_commit(tok, {"credits": 999})["ok"] is False
    assert app.ledger.to_snapshot().credits == 500
    dlg2 = ProfileReconcileDialog(app)
    assert app._profile_reconcile_session == dlg2._token["session_id"]
    dlg2.close()
    assert dlg2._token is None and dlg2._inv_signal is None
    assert app._profile_reconcile_session is None
    assert app.ledger.to_snapshot().credits == 500


def test_dialog_conflict_keeps_draft_then_explicit_refresh_applies(qapp, app):
    from havvframe.ui.profile_reconcile_dialog import ProfileReconcileDialog

    _seed(app, credits=500)
    dlg = ProfileReconcileDialog(app)
    try:
        dlg._edits["credits"].setText("600")
        old_token = dlg._token
        # someone else changes the book (a stack event is enough — global epoch)
        app.ledger.add_event("stack", STACK_REF, 1, "reward", "ee_log")
        dlg._btn_apply.click()
        assert dlg.result() == 0
        assert app._profile_reconcile_session is None
        assert dlg._conflict is True
        assert "черновик" in dlg._error_label.text().lower()
        assert dlg._btn_refresh.isHidden() is False
        assert dlg._btn_apply.isEnabled() is False
        assert dlg._edits["credits"].text() == "600"  # draft preserved
        assert app.ledger.to_snapshot().credits == 500
        # no auto-retry: the error path alone did not apply anything
        assert dlg._token is None
        dlg._btn_refresh.click()
        assert dlg._token is not None
        assert dlg._token["session_id"] != old_token["session_id"]
        assert dlg._edits["credits"].text() == "600"
        assert dlg._conflict is False and dlg._error_label.isHidden()
        assert dlg._btn_refresh.isHidden() is True
        assert dlg._btn_apply.isEnabled() is True
        assert app.ledger.to_snapshot().credits == 500  # refresh is read-only
        dlg._btn_apply.click()
        assert dlg.result() == 1
        assert app.ledger.to_snapshot().credits == 600
        conf = app.ledger_status()["profile_reconcile"]
        assert conf["changed_fields"] == ["credits"]  # prefilled platinum was the same number
        assert conf["checked_fields"] == ["platinum", "credits", "ducats", "endo",
                                         "player_level"]
    finally:
        dlg.deleteLater()
        qapp.processEvents()


def test_dialog_db_error_keeps_draft_and_offers_refresh(qapp, app, monkeypatch):
    from havvframe.ui.profile_reconcile_dialog import ProfileReconcileDialog

    _seed(app, credits=500)
    dlg = ProfileReconcileDialog(app)
    try:
        dlg._edits["credits"].setText("650")
        real = app.ledger.reconcile_profile

        def broken(*args, **kwargs):
            raise sqlite3.OperationalError("simulated DB failure")

        monkeypatch.setattr(app.ledger, "reconcile_profile", broken)
        dlg._btn_apply.click()
        assert dlg.result() == 0
        assert app._profile_reconcile_session is None
        assert "черновик" in dlg._error_label.text().lower()
        assert "OperationalError" in dlg._error_label.text()
        assert dlg._btn_refresh.isHidden() is False and dlg._btn_apply.isEnabled() is False
        assert dlg._edits["credits"].text() == "650"
        assert app.ledger.to_snapshot().credits == 500
        assert app.ledger_status()["profile_reconcile"] is None
        monkeypatch.setattr(app.ledger, "reconcile_profile", real)
        dlg._btn_refresh.click()
        assert dlg._token is not None and dlg._btn_apply.isEnabled() is True
        assert dlg._edits["credits"].text() == "650"
        dlg._btn_apply.click()
        assert dlg.result() == 1 and app.ledger.to_snapshot().credits == 650
    finally:
        dlg.deleteLater()
        qapp.processEvents()


def test_dialog_initial_open_failure_offers_refresh_then_recovers(qapp, app, monkeypatch):
    from havvframe.ui.profile_reconcile_dialog import ProfileReconcileDialog

    _seed(app, credits=500)
    real = app.ledger.profile_reconcile_token

    def broken():
        raise sqlite3.OperationalError("cannot read token")

    monkeypatch.setattr(app.ledger, "profile_reconcile_token", broken)
    dlg = ProfileReconcileDialog(app)
    try:
        assert dlg._token is None
        assert dlg._btn_apply.isEnabled() is False
        assert dlg._btn_refresh.isHidden() is False
        assert "Не удалось открыть сверку валют и профиля" in dlg._error_label.text()
        assert dlg._edits["credits"].text() == ""
        monkeypatch.setattr(app.ledger, "profile_reconcile_token", real)
        dlg._btn_refresh.click()
        assert dlg._token is not None
        assert dlg._btn_apply.isEnabled() is True
        assert dlg._btn_refresh.isHidden() is True
        assert dlg._error_label.isHidden()
        assert dlg._edits["credits"].text() == "500"
    finally:
        dlg.deleteLater()
        qapp.processEvents()


def test_dialog_mode_switch_closes_and_invalidates(qapp, app):
    from havvframe.ui.profile_reconcile_dialog import ProfileReconcileDialog

    _seed(app)
    dlg = ProfileReconcileDialog(app)
    try:
        assert dlg._token is not None
        app.set_inventory_mode("alecaframe")
        assert dlg._closed is True
        assert dlg._token is None
        assert app._profile_reconcile_session is None
        assert app.ledger.to_snapshot().credits == 500
    finally:
        dlg.deleteLater()
        qapp.processEvents()


def test_dialog_invalid_wallet_warning(qapp, app):
    from havvframe.inventory.ledger import WALLET_META_KEY
    from havvframe.ui.profile_reconcile_dialog import ProfileReconcileDialog

    _seed(app)
    app.ledger.meta_set(WALLET_META_KEY, {"version": 99, "anchor": "broken"})
    dlg = ProfileReconcileDialog(app)
    try:
        assert dlg._edits["platinum"].text() == ""
        assert dlg._prov_labels["platinum"].text() == "неизвестно"
        assert dlg._wallet_warning.isHidden() is False
        warn = dlg._wallet_warning.text()
        assert "повреждена" in warn and "заменена" in warn
        assert "pending" in warn and "нечитаемы" in warn
        dlg._edits["platinum"].setText("55")
        dlg._btn_apply.click()
        assert dlg.result() == 1
        view = app.ledger.wallet_state()
        assert view["amount"] == 55 and view["conflict"] is None
        assert view["anchor"]["source"] == "manual_reconcile"
    finally:
        dlg.deleteLater()
        qapp.processEvents()


def test_dialog_invalid_wallet_with_readable_pending_warns_and_keeps_ids(qapp, app):
    from havvframe.inventory.ledger import WALLET_META_KEY
    from havvframe.ui.profile_reconcile_dialog import ProfileReconcileDialog

    _seed(app)
    app.ledger.meta_set(
        WALLET_META_KEY,
        {
            "version": 1,
            "anchor": {"amount": "broken", "ts": 10.0},
            "pending": [{"id": 41, "delta": 10}, {"id": 42, "delta": -3}],
            "conflict": None,
        },
    )
    dlg = ProfileReconcileDialog(app)
    try:
        assert dlg._edits["platinum"].text() == ""
        assert dlg._wallet_warning.isHidden() is False
        warn = dlg._wallet_warning.text()
        assert "повреждена" in warn and "заменена" in warn
        assert "Читаемых pending найдено: 2" in warn
        assert "unconfirmed" in warn
        dlg._edits["platinum"].setText("100")
        dlg._btn_apply.click()
        assert dlg.result() == 1
        conf = app.ledger_status()["profile_reconcile"]
        assert conf["unconfirmed_plat_ids"] == [41, 42]
        assert [e["delta"] for e in conf["unconfirmed"]] == [10, -3]
        assert app.ledger.wallet_state()["amount"] == 100
    finally:
        dlg.deleteLater()
        qapp.processEvents()


def test_dialog_mismatch_warning_counts_pending_from_conflict(qapp, app):
    from havvframe.ui.profile_reconcile_dialog import ProfileReconcileDialog

    _seed(app)
    app.ledger.add_plat(10, ts=10.0)
    app.ledger.apply_snapshot(
        InventorySnapshot(platinum=150, stacks={STACK_REF: 1}, credits=500), "seed", ts=20.0
    )
    view = app.ledger.wallet_state()
    assert view["conflict"]["reason"] == "mismatch"
    assert view["pending"] == [] and len(view["conflict"]["pending"]) == 1
    dlg = ProfileReconcileDialog(app)
    try:
        assert dlg._wallet_warning.isHidden() is False
        warn = dlg._wallet_warning.text()
        assert "mismatch" in warn
        assert "pending (1)" in warn
    finally:
        dlg.deleteLater()
        qapp.processEvents()


def test_dialog_rejects_whitespace_around_numbers(qapp, app):
    from havvframe.ui.profile_reconcile_dialog import ProfileReconcileDialog

    _seed(app, credits=500)
    dlg = ProfileReconcileDialog(app)
    try:
        token = dlg._token
        for raw in (" 123", "123 ", "\t123", "\n123", "1 23", "123\t"):
            dlg._edits["credits"].setText(raw)
            targets, error = dlg._targets()
            assert targets == {}, raw
            assert "только цифры" in error and "без пробелов" in error, raw
            dlg._btn_apply.click()
            assert dlg.result() == 0, raw
            assert dlg._token is token, raw
            assert dlg._error_label.isHidden() is False
            assert "без пробелов" in dlg._error_label.text()
            assert app._profile_reconcile_session == token["session_id"]
            assert app.ledger.to_snapshot().credits == 500
        # a clean number still works after the rejected attempts
        dlg._edits["credits"].setText("123")
        dlg._btn_apply.click()
        assert dlg.result() == 1
        assert app.ledger.to_snapshot().credits == 123
    finally:
        dlg.deleteLater()
        qapp.processEvents()


# --------------------------------------------------------------------------- InventoryPage / settings / refresh
def test_inventory_profile_button_enabled_only_in_ledgerx(qapp, app):
    from PySide6.QtCore import Qt

    from havvframe.ui.pages_inventory import InventoryPage
    from havvframe.ui.profile_reconcile_dialog import ProfileReconcileDialog
    from havvframe.ui.stack_reconcile_dialog import StackReconcileDialog
    from havvframe.ui.upgrade_reconcile_dialog import UpgradeReconcileDialog
    from havvframe.ui.equip_reconcile_dialog import EquipReconcileDialog

    _seed(app)
    page = InventoryPage(app)
    try:
        assert page._btn_profile_reconcile.text() == "Сверить валюты и профиль"
        assert page._btn_profile_reconcile.isEnabled() is True
        assert page._btn_profile_reconcile.isHidden() is False
        assert "platinum/credits/ducats/endo/player_level" in page._btn_profile_reconcile.toolTip()
        assert "mastery_xp" in page._btn_profile_reconcile.toolTip()
        page._btn_profile_reconcile.click()
        dlg = page._profile_dialog
        assert isinstance(dlg, ProfileReconcileDialog)
        assert dlg.testAttribute(Qt.WidgetAttribute.WA_DeleteOnClose) is True
        assert len(page.findChildren(ProfileReconcileDialog)) == 1
        page._btn_profile_reconcile.click()  # raises the same dialog
        assert page._profile_dialog is dlg
        dlg.accept()
        _flush_deletes(qapp)
        assert page._profile_dialog is None
        assert page.findChildren(ProfileReconcileDialog) == []
        # old reconcile buttons still work next to the new one
        page._btn_stack_reconcile.click()
        assert isinstance(page._stack_dialog, StackReconcileDialog)
        page._stack_dialog.reject()
        _flush_deletes(qapp)
        page._btn_upgrade_reconcile.click()
        assert isinstance(page._upgrade_dialog, UpgradeReconcileDialog)
        page._upgrade_dialog.reject()
        _flush_deletes(qapp)
        page._btn_equip_reconcile.click()
        assert isinstance(page._equip_dialog, EquipReconcileDialog)
        page._equip_dialog.reject()
        _flush_deletes(qapp)

        app.set_inventory_mode("alecaframe")
        page.reload()
        assert page._btn_profile_reconcile.isEnabled() is False
        assert page._btn_profile_reconcile.isHidden() is True
        assert "LedgerX" in page._btn_profile_reconcile.toolTip()
        page._btn_profile_reconcile.click()
        assert page._profile_dialog is None
        app.set_inventory_mode("ledgerx")
        page.reload()
        assert page._btn_profile_reconcile.isEnabled() is True
        assert page._btn_profile_reconcile.isHidden() is False
    finally:
        try:
            page._timer.stop()
            for attr, cls in (("_profile_dialog", ProfileReconcileDialog),
                              ("_equip_dialog", EquipReconcileDialog),
                              ("_upgrade_dialog", UpgradeReconcileDialog),
                              ("_stack_dialog", StackReconcileDialog)):
                existing = getattr(page, attr, None)
                if existing is not None:
                    existing.reject()
            page.deleteLater()
            qapp.processEvents()
        except Exception:  # noqa: BLE001
            pass


def test_inventory_page_repeated_profile_open_close_leaks_nothing(qapp, app):
    from havvframe.ui.pages_inventory import InventoryPage
    from havvframe.ui.profile_reconcile_dialog import ProfileReconcileDialog

    _seed(app)
    page = InventoryPage(app)
    try:
        refs = []
        for _ in range(3):
            page._btn_profile_reconcile.click()
            dlg = page._profile_dialog
            assert isinstance(dlg, ProfileReconcileDialog)
            refs.append(weakref.ref(dlg))
            assert len(page.findChildren(ProfileReconcileDialog)) == 1
            dlg.reject()
            _flush_deletes(qapp)
            assert page._profile_dialog is None
            assert page.findChildren(ProfileReconcileDialog) == []
        del dlg
        gc.collect()
        qapp.processEvents()
        assert all(r() is None for r in refs), "closed dialogs must be freed"
    finally:
        try:
            page._timer.stop()
            if page._profile_dialog is not None:
                page._profile_dialog.reject()
            page.deleteLater()
            qapp.processEvents()
        except Exception:  # noqa: BLE001
            pass


def test_dialog_disconnects_controller_signal_on_close(qapp, app):
    from havvframe.ui.profile_reconcile_dialog import ProfileReconcileDialog

    _seed(app)
    dlg = ProfileReconcileDialog(app)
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
    app.inventory_changed.emit(app.snapshot)


def test_settings_show_honest_profile_coverage_status(qapp, app):
    from havvframe.ui.pages_misc import SettingsPage

    _seed(app, credits=500)
    page = SettingsPage(app, None)
    try:
        page._refresh_ledger_status()
        assert "не сверялись" in page._profile_reconcile_label.text()
        assert "не сверялось" in page._equip_reconcile_label.text()
        opened = app.profile_reconcile_open()
        assert app.profile_reconcile_commit(opened["token"], {"credits": 777})["ok"] is True
        page._refresh_ledger_status()
        text = page._profile_reconcile_label.text()
        assert "Валюты и профиль сверены вручную:" in text
        assert "platinum/credits/ducats/endo/player_level только на момент" in text
        assert "mastery_xp/аватар/лоадаут и инвентарь не проверялись" in text
        assert "полностью" not in text.lower()
        assert "весь инвентарь" not in text.lower()
        assert "не сверялось" in page._equip_reconcile_label.text()
        # an ordinary snapshot never writes the profile confirmation
        _seed(app, credits=100)
        assert app.ledger_status()["profile_reconcile"] is None
        page._refresh_ledger_status()
        assert "не сверялись" in page._profile_reconcile_label.text()
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_profile_popup_and_money_refresh_see_non_platinum_changes(qapp, app, fake_controller):
    from PySide6.QtWidgets import QWidget

    from havvframe.ui.main_window import MainWindow
    from havvframe.ui.pages_misc import ProfilePopup

    _seed(app, credits=500)
    parent = QWidget()
    pop = ProfilePopup(parent, app)
    try:
        pop.refresh()
        assert "из снимка от" in pop._vals["credits"].toolTip()
        opened = app.profile_reconcile_open()
        assert app.profile_reconcile_commit(opened["token"], {"credits": 600})["ok"] is True
        pop.refresh()
        assert "сверено вручную" in pop._vals["credits"].toolTip()
        assert "сверено вручную" in pop._scalars_note.text()
        assert "из снимка от" in pop._vals["endo"].toolTip()  # other field unchanged
    finally:
        pop.hide()
        pop.deleteLater()
        parent.deleteLater()
        qapp.processEvents()

    # the main window's cheap money signature covers the non-platinum provenance
    fake_controller.ledger = app.ledger
    win = MainWindow(fake_controller)
    try:
        before = win._money_signature()
        opened = app.profile_reconcile_open()
        assert app.profile_reconcile_commit(opened["token"], {"credits": 601})["ok"] is True
        after = win._money_signature()
        assert after != before
        win._money_sig = before
        win._current = "report"
        calls = {"report": 0, "profile": 0}
        real_report_refresh = win._report_page.refresh

        class _PopupStub:
            def isVisible(self):
                return True

            def refresh(self):
                calls["profile"] += 1

        win._report_page.refresh = lambda: (calls.__setitem__("report", calls["report"] + 1),
                                             real_report_refresh())[1]
        win._profile_popup = _PopupStub()
        win._refresh_money_views()
        assert calls == {"report": 1, "profile": 1}
        assert win._money_sig == after
    finally:
        win._profile_popup = None
        try:
            win._refresh_timer.stop()
            win.hide()
            win.deleteLater()
            qapp.processEvents()
        except Exception:  # noqa: BLE001
            pass
