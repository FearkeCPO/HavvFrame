"""Stage 7 app/UI tests: wallet conflict status/ack, background report, maintenance workers."""
from __future__ import annotations

import threading
import time

import pytest

from havvframe.app import HavvFrameApp
from havvframe.core.config import AppConfig
from havvframe.core.models import InventorySnapshot


def _app():
    return HavvFrameApp(AppConfig(), create_overlay=False)


def _wait_until(qapp, predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    qapp.processEvents()
    return bool(predicate())


@pytest.fixture
def new_window(qapp, fake_controller):
    from havvframe.ui.main_window import MainWindow

    win = MainWindow(fake_controller)
    yield win
    try:
        win._refresh_timer.stop()
        if win._profile_popup is not None:
            win._profile_popup.hide()
        win.hide()
        win.deleteLater()
        qapp.processEvents()
    except Exception:  # noqa: BLE001
        pass


def _snapshot(platinum=100, stacks=None):
    snap = InventorySnapshot()
    snap.stacks = dict(stacks or {"/x": 1})
    snap.platinum = platinum
    return snap


# --------------------------------------------------------------------------- app.status + ack
def test_status_exposes_conflict_reason_even_when_amount_is_unknown(temp_data_dir):
    app = _app()
    try:
        app.ledger.clear()
        app.ledger.apply_snapshot(_snapshot(100), "seed", ts=100.0)
        app.db.execute(
            "UPDATE ledger_meta SET value = ? WHERE key = 'wallet_v1'", ("{broken",)
        )
        st = app.status()["inventory"]
        assert st["platinum"] is None
        assert st["wallet_conflict"] is True
        assert st["wallet_conflict_reason"] == "invalid_wallet"
        assert st["wallet_conflict_can_ack"] is False
        assert st["platinum_confidence"] == "unknown"
        assert "wallet_conflict" in st and "wallet_conflict_reason" in st
        # no valid anchor → refused; the conflict is still visible afterwards
        assert app.acknowledge_wallet_conflict() is False
        assert app.status()["inventory"]["wallet_conflict"] is True
    finally:
        app.shutdown()


def test_status_and_ack_mismatch_preserves_wallet_and_history(temp_data_dir):
    app = _app()
    try:
        app.ledger.clear()
        app.ledger.apply_snapshot(_snapshot(100), "seed", ts=100.0)
        app.ledger.add_plat(25, ts=110.0)
        app.ledger.apply_snapshot(_snapshot(110), "seed", ts=200.0)  # mismatch
        st = app.status()["inventory"]
        assert st["platinum"] == 110
        assert st["wallet_conflict"] is True
        assert st["wallet_conflict_reason"] == "mismatch"
        assert st["wallet_conflict_can_ack"] is True
        before = app.ledger.wallet_state()
        signals: list[int] = []
        app.status_changed.connect(lambda: signals.append(1))
        assert app.acknowledge_wallet_conflict() is True
        assert signals
        st = app.status()["inventory"]
        assert st["wallet_conflict"] is False
        assert st["wallet_conflict_reason"] == ""
        assert st["platinum"] == 110
        after = app.ledger.wallet_state()
        assert after["conflict"] is None and after["anchor"] == before["anchor"]
        assert [r["delta"] for r in app.ledger.plat_tx()] == [25]
        assert app.db.query_one("SELECT COUNT(*) AS n FROM ledger_balance")["n"] == 2
        rep = app.ledger.platinum_report()
        assert rep["wallet"]["conflict"] is None and rep["balance_now"] == 110
        assert app.acknowledge_wallet_conflict() is False  # nothing left to acknowledge
    finally:
        app.shutdown()


def test_status_shows_ambiguous_conflict_and_ack_keeps_anchor(temp_data_dir):
    app = _app()
    try:
        app.ledger.clear()
        app.ledger.apply_snapshot(_snapshot(100), "seed", ts=100.0)
        app.ledger.add_plat(10, ts=110.0)
        app.ledger.add_plat(-10, ts=120.0)
        app.ledger.apply_snapshot(_snapshot(100), "seed", ts=200.0)  # k=0 and k=2 match
        st = app.status()["inventory"]
        assert st["wallet_conflict"] is True
        assert st["wallet_conflict_reason"] == "ambiguous"
        assert st["wallet_conflict_can_ack"] is True
        before = app.ledger.wallet_state()
        assert app.acknowledge_wallet_conflict() is True
        after = app.ledger.wallet_state()
        assert after["conflict"] is None and after["anchor"] == before["anchor"]
        assert after["amount"] == before["amount"] == 100
        assert app.status()["inventory"]["wallet_conflict"] is False
        assert [r["delta"] for r in app.ledger.plat_tx()] == [-10, 10]
    finally:
        app.shutdown()


def test_app_clear_ledger_wipes_report_cache_and_wallet(temp_data_dir):
    app = _app()
    try:
        app.ledger.clear()
        app.ledger.apply_snapshot(_snapshot(100), "seed", ts=100.0)
        app.ledger.add_plat(25, ts=110.0)
        app._report_last_good = {"marker": "old"}
        app._report_error = "old error"
        assert app.clear_ledger() is True
        assert app.ledger.has_data() is False
        assert app.ledger.balance_now() is None
        assert app.ledger.plat_tx() == [] and app.ledger.events() == []
        assert app.cached_platinum_report() == {}
        assert app.platinum_report_error() == ""
        assert app.status()["inventory"]["wallet_conflict"] is False
        assert app.db.query_one("PRAGMA user_version")["user_version"] >= 1
    finally:
        app.shutdown()


# --------------------------------------------------------------------------- background report
def test_background_report_latest_wins_and_error_keeps_last_good(
    temp_data_dir, qapp, monkeypatch
):
    app = _app()
    try:
        gate = threading.Event()
        started = threading.Event()

        def slow_report(*_a, **_k):
            started.set()
            gate.wait(5.0)
            return {"marker": "stale"}

        monkeypatch.setattr(app.ledger, "platinum_report", slow_report)
        first = app.request_platinum_report()  # returns immediately (worker is gated)
        assert started.wait(5.0)

        monkeypatch.setattr(
            app.ledger, "platinum_report", lambda *_a, **_k: {"marker": "fresh"}
        )
        second = app.request_platinum_report()
        assert second > first
        assert _wait_until(qapp, lambda: app.cached_platinum_report().get("marker") == "fresh")
        gate.set()
        # let the stale worker finish and emit; its token is older → it must be dropped
        assert _wait_until(qapp, lambda: False, timeout=0.3) is False
        assert app.cached_platinum_report().get("marker") == "fresh"

        def boom(*_a, **_k):
            raise RuntimeError("report boom")

        monkeypatch.setattr(app.ledger, "platinum_report", boom)
        app.request_platinum_report()
        assert _wait_until(qapp, lambda: app.platinum_report_error() == "report boom")
        assert app.cached_platinum_report().get("marker") == "fresh"

        monkeypatch.setattr(
            app.ledger, "platinum_report", lambda *_a, **_k: {"marker": "new"}
        )
        app.request_platinum_report()
        assert _wait_until(qapp, lambda: app.cached_platinum_report().get("marker") == "new")
        assert app.platinum_report_error() == ""

        # an explicitly stale token never overwrites the newest result
        app._handle_report_done(second, {"ok": True, "report": {"marker": "old-token"}})
        assert app.cached_platinum_report().get("marker") == "new"
        app._handle_report_done(app._report_token, {"ok": False, "error": "late error"})
        assert app.cached_platinum_report().get("marker") == "new"
        assert app.platinum_report_error() == "late error"
    finally:
        app.shutdown()


def test_report_page_worker_error_keeps_last_good_and_shows_error(
    temp_data_dir, qapp, monkeypatch
):
    from havvframe.ui.pages_report import ReportPage

    app = _app()
    page = None
    try:
        app.ledger.clear()
        app.ledger.apply_snapshot(_snapshot(100), "seed", ts=time.time())
        page = ReportPage(app)
        assert _wait_until(qapp, lambda: "100" in page._balance_now_label.text())

        def boom(*_a, **_k):
            raise RuntimeError("scan failed")

        monkeypatch.setattr(app.ledger, "platinum_report", boom)
        page.refresh()
        assert _wait_until(qapp, lambda: "scan failed" in page._report_error_label.text())
        assert not page._report_error_label.isHidden()
        assert "100" in page._balance_now_label.text()  # last good report stays visible

        monkeypatch.undo()
        page.refresh()
        assert _wait_until(qapp, lambda: page._report_error_label.isHidden())
        assert "100" in page._balance_now_label.text()
    finally:
        if page is not None:
            page.hide()
            page.deleteLater()
            qapp.processEvents()
        app.shutdown()


def test_report_page_clears_after_full_ledger_clear(temp_data_dir, qapp):
    from havvframe.ui.pages_report import ReportPage

    app = _app()
    page = None
    try:
        app.ledger.clear()
        app.ledger.apply_snapshot(_snapshot(100), "seed", ts=time.time())
        page = ReportPage(app)
        assert _wait_until(qapp, lambda: "100" in page._balance_now_label.text())
        assert app.clear_ledger() is True
        assert _wait_until(qapp, lambda: page._balance_now_label.text() == "—")
        assert page._balance_label.text() == "" or "пока нет" in page._balance_label.text()
        assert page._period_cards["today"][0].text().startswith("0 ")
    finally:
        if page is not None:
            page.hide()
            page.deleteLater()
            qapp.processEvents()
        app.shutdown()


def test_cheap_notice_and_goals_use_sql_aggregates_not_full_report(temp_data_dir, monkeypatch):
    app = _app()
    try:
        app.ledger.clear()
        now = time.time()
        app.ledger.add_plat(40, "trade", "X", 1, 40, ts=now - 5)
        monkeypatch.setattr(
            app.ledger,
            "platinum_report",
            lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("full report scan")),
        )
        app.config.platinum_goal_day = 10
        app.config.platinum_goal_week = 0
        app.config.platinum_goal_month = 0
        notices: list[str] = []
        app.notice.connect(notices.append)
        app.ledger.meta_set("goal_notify", {})
        app._check_platinum_goals()
        assert any("Дневная цель выполнена" in n for n in notices)
        # yesterday aggregate path must not call platinum_report either
        app.ledger.meta_set("daily_report_day", "2000-01-01")
        app._last_report_notice_check = 0.0
        app._maybe_daily_report_notice()
        assert app.ledger.meta_get("daily_report_day") != "2000-01-01"
    finally:
        app.shutdown()


# --------------------------------------------------------------------------- DB maintenance workers
def test_db_maintenance_workers_emit_results(temp_data_dir, qapp, tmp_path):
    from havvframe.core.paths import app_data_dir

    app = _app()
    events: list[tuple[str, bool, str]] = []
    app.db_maintenance_done.connect(lambda a, ok, m: events.append((a, ok, m)))
    try:
        dest = tmp_path / "my-backup.sqlite"
        assert app.start_database_backup(str(dest)) is True
        assert _wait_until(qapp, lambda: len(events) >= 1)
        assert events[0][0] == "backup" and events[0][1] is True
        assert str(dest) in events[0][2] and dest.is_file()

        assert app.start_database_check() is True
        assert _wait_until(qapp, lambda: len(events) >= 2)
        assert events[1][0] == "check" and events[1][1] is True
        assert "OK" in events[1][2]

        assert app.start_database_backup() is True  # default app_data_dir()/backups
        assert _wait_until(qapp, lambda: len(events) >= 3)
        assert events[2][0] == "backup" and events[2][1] is True
        backups = list((app_data_dir() / "backups").glob("havvframe-backup-*.sqlite"))
        assert backups and any(str(p) in events[2][2] for p in backups)
    finally:
        app.shutdown()


def test_backup_worker_does_not_block_status_reads(
    temp_data_dir, qapp, tmp_path, monkeypatch
):
    """Must-fix 2: a slow backup must not freeze 1 Hz status()/wallet_state() reads."""
    import havvframe.core.db as db_module

    app = _app()
    gate = threading.Event()
    entered = threading.Event()
    events: list[tuple[str, bool, str]] = []
    try:
        app.db_maintenance_done.connect(lambda a, ok, m: events.append((a, ok, m)))
        real = db_module._sqlite_backup

        def slow(src, dst):
            entered.set()
            assert gate.wait(10.0)
            return real(src, dst)

        monkeypatch.setattr(db_module, "_sqlite_backup", slow)
        dest = tmp_path / "worker-backup.sqlite"
        assert app.start_database_backup(str(dest)) is True
        assert entered.wait(5.0)
        try:
            started = time.perf_counter()
            st = app.status()
            assert st["inventory"]["wallet_conflict"] is False
            # what the main window's 1 Hz timer ends up calling
            assert app.ledger.wallet_state()["amount"] is None
            assert app.ledger.unresolved_count() == 0
            elapsed = time.perf_counter() - started
            assert elapsed < 1.5, f"status() was blocked by backup for {elapsed:.2f}s"
        finally:
            gate.set()
        assert _wait_until(qapp, lambda: len(events) >= 1)
        assert events[0][0] == "backup" and events[0][1] is True
        # UI-style reads work while/after the backup and the copy is valid
        assert app.status()["inventory"] is not None
        assert dest.is_file()
    finally:
        gate.set()
        app.shutdown()


# --------------------------------------------------------------------------- UI
def test_profile_popup_shows_wallet_conflict_and_scalar_notes(fake_controller, qapp):
    from PySide6.QtWidgets import QWidget

    from havvframe.ui.pages_misc import ProfilePopup

    ctrl = fake_controller
    base = ctrl.status()
    inv = dict(base.get("inventory") or {})
    inv.update(
        {
            "loaded": True,
            "platinum": None,
            "platinum_source": "",
            "platinum_confidence": "unknown",
            "wallet_conflict": True,
            "wallet_conflict_reason": "invalid_wallet",
            "wallet_conflict_can_ack": False,
            "credits": 1234,
            "ducats": 56,
            "endo": 789,
            "player_level": 14,
            "scalars_as_of": 1_700_000_000,
        }
    )
    base["inventory"] = inv
    ctrl.status = lambda: base
    parent = QWidget()
    pop = ProfilePopup(parent, ctrl)
    try:
        pop.refresh()
        assert not pop._wallet_warn.isHidden()
        assert "Баланс платины не сверён" in pop._wallet_warn.text()
        assert "invalid_wallet" in pop._wallet_warn.text()
        assert not pop._btn_wallet_ack.isHidden()
        assert pop._btn_wallet_ack.isEnabled() is False
        assert "из снимка от" in pop._scalars_note.text()
        for key in ("credits", "endo", "ducats"):
            assert "из снимка от" in pop._vals[key].toolTip()
        assert "из снимка от" in pop._mr.toolTip()

        inv["scalars_as_of"] = None
        inv["wallet_conflict_can_ack"] = True
        pop.refresh()
        assert "дата снимка неизвестна" in pop._scalars_note.text()
        assert "дата снимка неизвестна" in pop._vals["credits"].toolTip()
        assert pop._btn_wallet_ack.isEnabled() is True
        called: list[int] = []
        ctrl.acknowledge_wallet_conflict = lambda: called.append(1) or True
        pop._btn_wallet_ack.click()
        assert called == [1]
    finally:
        pop.hide()
        pop.deleteLater()
        parent.deleteLater()
        qapp.processEvents()


def test_report_page_wallet_conflict_badge_and_ack_enabled_state(fake_controller, qapp):
    from havvframe.ui.pages_report import ReportPage

    ctrl = fake_controller
    zero = {
        "earned": 0, "spent": 0, "net": 0, "count": 0, "categories": {}, "top": [],
    }
    report = {
        "ts": 1_700_000_000,
        "today": dict(zero), "week": dict(zero), "month": dict(zero), "all_time": dict(zero),
        "series": [], "recent": [], "has_data": False, "balance_now": 110,
        "wallet": {
            "amount": 110, "as_of": 200.0, "source": "snapshot", "confidence": "exact",
            "anchor": {"amount": 110, "ts": 200.0, "source": "seed"},
            "pending": [], "pending_net": 0,
            "conflict": {"reason": "mismatch", "anchor": 100, "observed": 110, "matches": 0},
        },
        "wallet_conflict": True, "wallet_conflict_reason": "mismatch",
    }
    ctrl.platinum_report_data = report
    page = ReportPage(ctrl)
    try:
        assert not page._wallet_conflict_label.isHidden()
        assert "Баланс платины не сверён" in page._wallet_conflict_label.text()
        assert "mismatch" in page._wallet_conflict_label.text()
        assert page._btn_wallet_ack.isEnabled() is True
        called: list[int] = []
        ctrl.acknowledge_wallet_conflict = lambda: called.append(1) or True
        page._btn_wallet_ack.click()
        assert called == [1]

        report["wallet"]["conflict"] = {"reason": "invalid_wallet"}
        report["wallet"]["anchor"] = None
        page.refresh()
        assert "invalid_wallet" in page._wallet_conflict_label.text()
        assert page._btn_wallet_ack.isEnabled() is False
    finally:
        page.hide()
        page.deleteLater()
        qapp.processEvents()


def test_settings_db_maintenance_buttons_call_controller_workers(
    new_window, fake_controller, qapp, tmp_path, monkeypatch, temp_data_dir
):
    from havvframe.ui import pages_misc

    page = new_window._settings_page
    assert page._btn_db_backup.text() == "Сохранить резервную копию…"
    assert page._btn_db_check.text() == "Проверить базу"
    calls: list[tuple] = []
    ctrl = fake_controller
    ctrl.start_database_backup = lambda p: calls.append(("backup", str(p))) or True
    ctrl.start_database_check = lambda: calls.append(("check",)) or True

    class _StubDialog:
        @staticmethod
        def getSaveFileName(*_a, **_k):
            return (str(tmp_path / "ui-backup.sqlite"), "")

    monkeypatch.setattr(pages_misc, "QFileDialog", _StubDialog)
    page._btn_db_backup.click()
    assert calls == [("backup", str(tmp_path / "ui-backup.sqlite"))]
    assert page._btn_db_check.isEnabled() is False
    page._on_db_maintenance_done("backup", True, "Резервная копия сохранена: x")
    assert page._btn_db_check.isEnabled() is True
    assert "сохранена" in page._db_ops_label.text()

    page._btn_db_check.click()
    assert calls[-1] == ("check",)
    page._on_db_maintenance_done("check", False, "Проверка целостности: broken")
    assert "broken" in page._db_ops_label.text()


def test_settings_clear_ledger_button_needs_explicit_confirmation(new_window, fake_controller):
    page = new_window._settings_page
    calls: list[int] = []
    fake_controller.clear_ledger = lambda: calls.append(1) or True
    assert page._btn_ledger_clear.text() == "Сбросить учёт LedgerX…"
    page._btn_ledger_clear.click()
    assert calls == []
    assert "Точно" in page._btn_ledger_clear.text()
    # leaving the tab (or hiding the page) drops the pending confirmation
    page.set_tab("main")
    page.set_tab("ledger")
    assert page._ledger_clear_confirm is False
    assert page._btn_ledger_clear.text() == "Сбросить учёт LedgerX…"
    assert calls == []
    page._btn_ledger_clear.click()
    page._btn_ledger_clear.click()
    assert calls == [1]
    assert page._btn_ledger_clear.text() == "Сбросить учёт LedgerX…"
