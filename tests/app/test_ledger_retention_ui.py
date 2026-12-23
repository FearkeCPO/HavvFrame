"""Stage 13 UI tests: settings dialog, two-step confirmation, worker states."""
from __future__ import annotations

import threading
import time

import pytest

from havvframe.app import HavvFrameApp
from havvframe.core.config import AppConfig
from havvframe.core.paths import app_data_dir
from havvframe.ui.pages_misc import SettingsPage


def _app():
    return HavvFrameApp(AppConfig(), create_overlay=False)


def _wait_until(qapp, predicate, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    qapp.processEvents()
    return bool(predicate())


def _seed(app):
    now = time.time()
    old = now - 100 * 86400.0
    app.ledger.clear()
    app.db.execute(
        "INSERT INTO ledger_events "
        "(ts, section, ref, delta, reason, source, detail, resolved, rank) "
        "VALUES (?, 'stack', '/r/old', 1, 'reward', 'test', '', 1, NULL)",
        (old,),
    )
    app.db.execute(
        "INSERT INTO ledger_events "
        "(ts, section, ref, delta, reason, source, detail, resolved, rank) "
        "VALUES (?, 'stack', '/r/old', -1, 'snapshot', 'test', '', 0, NULL)",
        (old - 10,),
    )
    app.db.execute(
        "INSERT INTO ledger_plat "
        "(ts, delta, category, item, qty, unit_price, source, note) "
        "VALUES (?, 12, 'trade', 'X', 1, 12, 'test', '')",
        (old,),
    )
    app.db.execute(
        "INSERT INTO ledger_balance (ts, balance, source) VALUES (?, 10, 'seed')",
        (old - 200,),
    )
    app.db.execute(
        "INSERT INTO ledger_balance (ts, balance, source) VALUES (?, 20, 'seed')",
        (old - 100,),
    )
    app.ledger._bump_revision()


def _backups():
    folder = app_data_dir() / "backups"
    return list(folder.glob("*.sqlite")) if folder.exists() else []


@pytest.fixture
def page(qapp, temp_data_dir):
    app = _app()
    widget = SettingsPage(app, None)
    widget.resize(1000, 800)
    widget.show()
    widget.set_tab("ledger")
    qapp.processEvents()
    yield app, widget
    try:
        widget._close_retention_dialog()
        widget.hide()
        widget.deleteLater()
        qapp.processEvents()
    finally:
        app.shutdown()


def test_retention_button_dialog_defaults_warning_backup_path_empty_and_cancel(page, qapp):
    app, widget = page
    btn = widget._btn_ledger_retention
    assert btn.text() == "Очистить старую историю…"
    assert btn.isEnabled() is True
    btn.click()
    dialog = widget._retention_dialog
    assert dialog is not None
    assert dialog.isVisible()
    spin = dialog._days_spin
    assert spin.minimum() == 1 and spin.maximum() == 3650
    assert dialog.days() == 90
    warning = dialog._warning_label.text()
    assert "resolved" in warning and "unresolved" in warning
    assert "НЕ удаляются" in warning
    assert "wallet_v1" in warning and "wf_*" in warning and "dedupe" in warning
    backup_text = dialog._backup_label.text()
    assert str(app_data_dir() / "backups") in backup_text
    assert "резервная копия" in backup_text
    assert "Отмена" in backup_text
    # empty book: preview says nothing to delete and the confirm button is disabled
    assert _wait_until(
        qapp, lambda: "Удалять нечего" in dialog._preview_label.text()
    )
    assert "Удалять нечего" in dialog._preview_label.text()
    assert dialog._btn_confirm.isEnabled() is False
    dialog._btn_confirm.click()
    qapp.processEvents()
    assert widget._retention_dialog is dialog
    assert dialog.isVisible()
    assert app._db_ops_busy is False
    assert _backups() == []
    # Cancel changes nothing and creates no backup
    dialog._btn_cancel.click()
    qapp.processEvents()
    assert widget._retention_dialog is None
    assert app._db_ops_busy is False
    assert _backups() == []
    assert widget._retention_label.text() == "Старая история LedgerX вручную не очищалась."


def test_retention_two_step_accept_runs_worker_shows_counts_and_backup(page, qapp):
    app, widget = page
    _seed(app)
    rev_before = app.ledger._revision()
    widget._btn_ledger_retention.click()
    dialog = widget._retention_dialog
    assert dialog is not None
    dialog._days_spin.setValue(30)
    assert _wait_until(
        qapp,
        lambda: "Будет удалено: событий 1, платиновых операций 1, снимков баланса 1"
        in dialog._preview_label.text(),
    )
    preview = dialog._preview_label.text()
    assert "Будет удалено: событий 1, платиновых операций 1, снимков баланса 1" in preview
    assert "unresolved 1" in preview

    # first click only arms the operation: no backup, no worker, no busy flag
    dialog._btn_confirm.click()
    qapp.processEvents()
    assert widget._retention_dialog is dialog
    assert "Точно удалить" in dialog._btn_confirm.text()
    assert app._db_ops_busy is False
    assert _backups() == []
    assert app.db.query_one("SELECT COUNT(*) AS n FROM ledger_events")["n"] == 2

    # changing the period resets the armed confirmation
    dialog._days_spin.setValue(31)
    assert dialog._btn_confirm.text() == "Очистить старую историю…"
    assert app._db_ops_busy is False
    assert _backups() == []
    dialog._days_spin.setValue(30)
    assert _wait_until(qapp, lambda: dialog._btn_confirm.isEnabled())
    dialog._btn_confirm.click()
    dialog._btn_confirm.click()
    assert _wait_until(
        qapp,
        lambda: not widget._retention_busy
        and "очищена" in widget._retention_label.text(),
    )
    text = widget._retention_label.text()
    assert "удалено событий 1" in text
    assert "платиновых операций 1" in text
    assert "снимков баланса 1" in text
    assert "сохранено unresolved 1" in text
    assert "backup:" in text
    files = _backups()
    assert len(files) == 1
    assert files[0].name.startswith("havvframe-pre-retention-")
    assert str(files[0]) in text
    assert widget._retention_dialog is None
    assert widget._retention_busy is False
    assert widget._btn_ledger_retention.isEnabled() is True
    assert app._db_ops_busy is False
    assert app.ledger._revision() == rev_before + 1
    assert app.db.query_one("SELECT COUNT(*) AS n FROM ledger_events")["n"] == 1
    assert app.db.query_one("SELECT COUNT(*) AS n FROM ledger_plat")["n"] == 0
    assert app.db.query_one("SELECT COUNT(*) AS n FROM ledger_balance")["n"] == 1
    assert app.ledger_status()["last_retention"]["backup"] == str(files[0])


def test_retention_busy_blocks_second_start_and_button(page, qapp, monkeypatch):
    app, widget = page
    _seed(app)
    entered = threading.Event()
    gate = threading.Event()
    calls: list[int] = []
    results: list[tuple[bool, dict]] = []
    real_prune = app.ledger.prune_history

    def gated(before_ts, **kwargs):
        calls.append(1)
        entered.set()
        assert gate.wait(10.0)
        return real_prune(before_ts, **kwargs)

    monkeypatch.setattr(app.ledger, "prune_history", gated)
    app.ledger_retention_done.connect(lambda ok, payload: results.append((ok, payload)))
    widget._start_ledger_retention(30)
    assert entered.wait(5.0)
    assert widget._retention_busy is True
    assert widget._btn_ledger_retention.isEnabled() is False
    # the disabled button opens no second dialog; direct calls are guarded too
    widget._btn_ledger_retention.click()
    qapp.processEvents()
    assert widget._retention_dialog is None
    widget._start_ledger_retention(30)
    assert app.start_ledger_history_prune(30) is False
    assert app._db_ops_busy is True
    gate.set()
    assert _wait_until(qapp, lambda: bool(results))
    assert len(calls) == 1
    assert results[0][0] is True and results[0][1]["events_deleted"] == 1
    assert widget._retention_busy is False
    assert widget._btn_ledger_retention.isEnabled() is True
    assert app._db_ops_busy is False
    assert len(_backups()) == 1


def test_retention_ui_error_shows_message_and_keeps_data(page, qapp, monkeypatch):
    app, widget = page
    _seed(app)
    rev_before = app.ledger._revision()
    results: list[tuple[bool, dict]] = []
    app.ledger_retention_done.connect(lambda ok, payload: results.append((ok, payload)))

    def boom(dest):
        raise RuntimeError("backup exploded")

    monkeypatch.setattr(app.db, "backup", boom)
    widget._start_ledger_retention(30)
    assert _wait_until(qapp, lambda: bool(results))
    ok, payload = results[0]
    assert ok is False and "backup exploded" in payload["error"]
    text = widget._retention_label.text()
    assert "Не удалось очистить старую историю" in text
    assert "backup exploded" in text
    assert widget._retention_busy is False
    assert widget._btn_ledger_retention.isEnabled() is True
    assert app._db_ops_busy is False
    assert app.db.query_one("SELECT COUNT(*) AS n FROM ledger_events")["n"] == 2
    assert app.db.query_one("SELECT COUNT(*) AS n FROM ledger_plat")["n"] == 1
    assert app.ledger._revision() == rev_before
    assert app.ledger.last_retention_status() is None
    assert _backups() == []


def test_retention_dialog_is_closed_on_tab_switch_without_action(page, qapp):
    app, widget = page
    _seed(app)
    widget._btn_ledger_retention.click()
    dialog = widget._retention_dialog
    assert dialog is not None
    dialog._days_spin.setValue(30)
    assert _wait_until(qapp, lambda: dialog._btn_confirm.isEnabled())
    dialog._btn_confirm.click()  # armed but not confirmed
    assert "Точно удалить" in dialog._btn_confirm.text()
    widget.set_tab("main")
    qapp.processEvents()
    assert widget._retention_dialog is None
    assert app._db_ops_busy is False
    assert _backups() == []
    assert app.db.query_one("SELECT COUNT(*) AS n FROM ledger_events")["n"] == 2
    # the dialog can be opened again after the tab switch
    widget.set_tab("ledger")
    widget._btn_ledger_retention.click()
    assert widget._retention_dialog is not None
    widget._retention_dialog._btn_cancel.click()
    qapp.processEvents()
    assert widget._retention_dialog is None


def test_retention_preview_rejects_invalid_and_updates_on_period_change(page, qapp, monkeypatch):
    app, widget = page
    _seed(app)
    widget._btn_ledger_retention.click()
    dialog = widget._retention_dialog
    assert dialog is not None
    dialog._days_spin.setValue(1)
    assert _wait_until(
        qapp, lambda: "Будет удалено" in dialog._preview_label.text()
    )
    # one day keeps 100-day-old rows eligible; the preview stays truthful
    assert "Будет удалено" in dialog._preview_label.text()
    # a preview error is shown but does not delete anything and leaves confirm usable
    monkeypatch.setattr(
        app, "ledger_history_retention_preview", lambda days: {"ok": False, "error": "preview boom"}
    )
    dialog._days_spin.setValue(2)
    assert _wait_until(
        qapp,
        lambda: "Не удалось оценить объём: preview boom"
        in dialog._preview_label.text(),
    )
    assert "Не удалось оценить объём: preview boom" in dialog._preview_label.text()
    assert app._db_ops_busy is False
    assert _backups() == []
    dialog._btn_cancel.click()
    qapp.processEvents()
    assert app.db.query_one("SELECT COUNT(*) AS n FROM ledger_events")["n"] == 2


def test_retention_dialog_close_drops_in_flight_preview(page, qapp, monkeypatch):
    app, widget = page
    _seed(app)
    entered = threading.Event()
    gate = threading.Event()
    results: list[tuple[int, dict]] = []
    app.ledger_retention_preview_done.connect(
        lambda token, payload: results.append((token, payload))
    )

    def fake_preview(days):
        entered.set()
        gate.wait(10.0)
        return {"ok": True, "days": days, "changed": True, "events_deleted": 1}

    monkeypatch.setattr(app, "ledger_history_retention_preview", fake_preview)
    widget._btn_ledger_retention.click()
    dialog = widget._retention_dialog
    assert dialog is not None
    # the debounce timer needs the event loop; pump it until the worker starts
    assert _wait_until(qapp, entered.is_set, timeout=5.0)
    dialog._btn_cancel.click()
    qapp.processEvents()
    assert widget._retention_dialog is None
    gate.set()
    assert _wait_until(qapp, lambda: False, timeout=0.3) is False
    assert results == []  # the closed dialog's in-flight preview was cancelled
    assert app._db_ops_busy is False
    assert _backups() == []
    assert app.db.query_one("SELECT COUNT(*) AS n FROM ledger_events")["n"] == 2


# --------------------------------------------------------------------------- stage 15: WFM wording/counts
def test_retention_ui_describes_wf_policy_and_tolerates_old_counts(page, qapp):
    from PySide6.QtWidgets import QLabel

    from havvframe.ui.retention_dialog import history_retention_status_text

    app, widget = page
    widget._btn_ledger_retention.click()
    dialog = widget._retention_dialog
    assert dialog is not None
    warning = dialog._warning_label.text()
    assert "wf_sale_observations" in warning and "wf_sale_applied" in warning
    assert "wf_order_accounts" in warning and "pending" in warning
    assert "baseline" in warning and "own_delete" in warning
    assert "confirmed_at" in warning and "last_checked" in warning
    assert "НЕ удаляются" in warning and "wf_*" in warning
    # the settings-page hint no longer promises that all of wf_* is untouched
    hint = next(
        label.text()
        for label in widget.findChildren(QLabel)
        if "Ручная очистка старой истории LedgerX" in label.text()
    )
    assert "wf_sale_applied" in hint and "wf_sale_observations" in hint
    assert "настройки и wf_* сохраняются" not in hint
    assert "wf_orders_seen" in hint and "pending" in hint

    # new preview payload: WFM counts are displayed
    new_stats = {
        "days": dialog.days(), "ok": True, "changed": True,
        "events_deleted": 2, "plat_deleted": 1, "balance_deleted": 1,
        "kept_unresolved": 3, "kept_pending_plat": 4, "kept_dedupe_events": 0,
        "kept_dedupe_plat": 0,
        "wf_observations_deleted": 5, "wf_orders_seen_deleted": 6,
        "wf_observations_kept_pending": 7, "wf_orders_seen_kept_protected": 8,
        "wf_sale_applied_kept": 9, "wf_order_accounts_kept": 10,
    }
    dialog.set_preview(new_stats)
    text = dialog._preview_label.text()
    assert "WFM:" in text and "наблюдений 5" in text
    assert "пустых gone-ордеров 6" in text
    assert "pending-наблюдений 7" in text and "защищённых ордеров 8" in text
    assert "wf_sale_applied 9" in text and "аккаунтов 10" in text
    assert dialog._btn_confirm.isEnabled() is True

    # old fake payload (no wf_* keys): still accepted, no invented WFM zeros
    dialog.set_preview({
        "days": dialog.days(), "ok": True, "changed": True,
        "events_deleted": 2, "plat_deleted": 1, "balance_deleted": 1,
        "kept_unresolved": 3, "kept_pending_plat": 4,
    })
    text = dialog._preview_label.text()
    assert "WFM:" not in text
    assert "событий 2" in text and "снимков баланса 1" in text

    # status text (last_retention_v1): new keys shown, old payload tolerated
    with_wf = history_retention_status_text({
        "at": time.time(), "changed": True, "backup": "b.sqlite",
        "events_deleted": 2, "plat_deleted": 1, "balance_deleted": 1,
        "kept_unresolved": 3, "kept_pending_plat": 4,
        "wf_observations_deleted": 5, "wf_orders_seen_deleted": 6,
    })
    assert "удалено событий 2" in with_wf and "наблюдений WFM 5" in with_wf
    assert "gone-ордеров WFM 6" in with_wf and with_wf.endswith("backup: b.sqlite")
    without_wf = history_retention_status_text({
        "at": time.time(), "changed": True, "backup": "b.sqlite",
        "events_deleted": 2, "plat_deleted": 1, "balance_deleted": 1,
        "kept_unresolved": 3, "kept_pending_plat": 4,
    })
    assert "WFM" not in without_wf and "удалено событий 2" in without_wf
    assert without_wf.endswith("backup: b.sqlite")
    # corrupt/None wf values never break the text
    bad = history_retention_status_text({
        "at": time.time(), "changed": True,
        "wf_observations_deleted": "oops", "wf_orders_seen_deleted": None,
    })
    assert "наблюдений WFM 0" in bad and "gone-ордеров WFM 0" in bad
    dialog._btn_cancel.click()
    qapp.processEvents()
    assert widget._retention_dialog is None
    assert app._db_ops_busy is False
    assert _backups() == []
