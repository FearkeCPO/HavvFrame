"""Shared fixtures for ``tests/app`` (v0.1.1: settings, self-check, UI, single instance).

Qt is forced to the **offscreen** platform before any PySide6 import so these
tests never open a real window on the user's desktop.  The QApplication is
session-scoped and intentionally *not* shut down: ``tests/vision/test_hud.py``
runs later in the full suite and reuses the existing instance.
"""
from __future__ import annotations

import os

# Must happen before PySide6 is imported anywhere in this test run.
os.environ["QT_QPA_PLATFORM"] = "offscreen"
# Deterministic screen layout: do not pick up a real EE.cfg UI scale (125% etc.).
os.environ.setdefault("HAVVFRAME_UI_SCALE", "1.0")

import time  # noqa: E402
from typing import Any, Callable, Optional  # noqa: E402

import pytest  # noqa: E402


@pytest.fixture(scope="session")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(["pytest-havvframe-app"])
    yield app
    # Leave the instance alive for later Qt test modules (tests/vision).


@pytest.fixture
def wait_until(qapp):
    """Poll ``predicate`` while pumping the Qt event loop; returns its truth value."""

    def _wait(predicate: Callable[[], Any], timeout: float = 4.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            qapp.processEvents()
            if predicate():
                return True
            time.sleep(0.01)
        qapp.processEvents()
        return bool(predicate())

    return _wait


@pytest.fixture
def temp_data_dir(monkeypatch, tmp_path):
    """Isolate ``%LOCALAPPDATA%\\HavvFrame`` (DB/config/logs) inside ``tmp_path``."""
    data_dir = tmp_path / "havvframe-data"
    data_dir.mkdir()
    monkeypatch.setenv("HAVVFRAME_DATA_DIR", str(data_dir))
    return data_dir


class FakeController:
    """Minimal stand-in for :class:`havvframe.app.HavvFrameApp` for UI tests.

    Uses real Qt signals so the window/dialog wiring is exercised exactly as in
    production (queued/direct connections, retry, etc.) without starting any
    watcher threads or touching the real database.
    """

    def __init__(self, config: Any = None) -> None:
        from PySide6.QtCore import QObject, Signal

        from havvframe.core.config import AppConfig

        class _Signals(QObject):
            status_changed = Signal()
            notice = Signal(str)
            error = Signal(str)
            selfcheck_done = Signal(object)
            tesseract_done = Signal(bool)
            # 0.8.2: bulk hide/cancel of own orders finished (see pages_market._on_bulk_done).
            orders_bulk_done = Signal(object)
            # Assisted OCR/icon stack scan finished/failed (token, payload).
            inventory_scan_done = Signal(int, object)
            inventory_scan_failed = Signal(int, str)
            # LedgerX inventory view changed (mode switch / live book update).
            inventory_changed = Signal(object)

        self._qobject = _Signals()
        self._signals = self._qobject
        self.config = config if config is not None else AppConfig()
        self.calls: list[tuple[Any, ...]] = []
        self.selfcheck_checks: list[dict[str, Any]] = []
        self.autodetect_result: Optional[str] = None
        self.selfcheck_calls = 0
        self.inventory_scan_token = 0
        self.inventory_scan_candidates: list[Any] = []
        self.ledger_details_calls = 0

    # -- signals forwarded to the window/dialog --------------------------------
    @property
    def status_changed(self):
        return self._signals.status_changed

    @property
    def notice(self):
        return self._signals.notice

    @property
    def error(self):
        return self._signals.error

    @property
    def selfcheck_done(self):
        return self._signals.selfcheck_done

    @property
    def tesseract_done(self):
        return self._signals.tesseract_done

    @property
    def orders_bulk_done(self):
        return self._signals.orders_bulk_done

    @property
    def inventory_scan_done(self):
        return self._signals.inventory_scan_done

    @property
    def inventory_scan_failed(self):
        return self._signals.inventory_scan_failed

    @property
    def inventory_changed(self):
        return self._signals.inventory_changed

    # -- controller API used by MainWindow -----------------------------------
    def status(self) -> dict[str, Any]:
        return {
            "inventory": {"loaded": False},
            "aleca": {"running": False, "exists": False, "delivered": 0},
            "ee_log": {"running": False, "exists": False, "dbwin": False},
            "overlay": {"enabled": bool(self.config.overlay_enabled), "available": True,
                        "visible": False, "state": "idle", "focused": True, "relic_pool": 0},
            "market": {"crossplay": bool(self.config.crossplay), "ttl": 45},
            "hud_offset": {"x": int(self.config.hud_offset_x), "y": int(self.config.hud_offset_y)},
            "demo_active": False,
            "version": "test",
        }

    def set_crossplay(self, enabled: bool) -> None:
        self.config.crossplay = bool(enabled)
        self.calls.append(("set_crossplay", bool(enabled)))

    def set_overlay_enabled(self, enabled: bool) -> None:
        self.config.overlay_enabled = bool(enabled)
        self.calls.append(("set_overlay_enabled", bool(enabled)))

    # -- 0.5.0: settings tabs (autostart / notifications / tesseract) ---------
    def autostart_enabled(self) -> bool:
        return bool(getattr(self.config, "autostart", False))

    def set_autostart(self, enabled: bool) -> None:
        enabled = bool(enabled)
        self.config.autostart = enabled
        self.calls.append(("set_autostart", enabled))

    def set_notifications_enabled(self, enabled: bool) -> None:
        enabled = bool(enabled)
        self.config.notifications_enabled = enabled
        self.calls.append(("set_notifications_enabled", enabled))

    def tesseract_status(self) -> dict[str, Any]:
        state = dict(getattr(self, "tesseract_state", None) or {})
        base = {
            "installed": False,
            "enabled": bool(getattr(self.config, "tesseract_enabled", True)),
            "size_mb": 0.0,
            "windows_ocr": True,
        }
        base.update(state)
        base["usable"] = bool(base["installed"] and base["enabled"])
        base["any_ocr"] = bool(base["windows_ocr"] or base["usable"])
        return base

    def set_tesseract_enabled(self, enabled: bool) -> None:
        enabled = bool(enabled)
        self.config.tesseract_enabled = enabled
        st = getattr(self, "tesseract_state", None)
        if isinstance(st, dict):
            st["enabled"] = enabled
        self.calls.append(("set_tesseract_enabled", enabled))

    def remove_tesseract(self) -> bool:
        self.calls.append(("remove_tesseract",))
        st = getattr(self, "tesseract_state", None)
        if isinstance(st, dict):
            st["installed"] = False
            st["size_mb"] = 0.0
        return True

    def download_tesseract(self) -> None:
        self.calls.append(("download_tesseract",))
        st = getattr(self, "tesseract_state", None)
        if isinstance(st, dict):
            st["installed"] = True
            st["size_mb"] = 120.0
        self.tesseract_done.emit(True)

    # -- 0.6.0 LedgerX ---------------------------------------------------------
    def inventory_mode(self) -> str:
        return str(getattr(self.config, "inventory_mode", "alecaframe") or "alecaframe")

    def set_inventory_mode(self, mode: str) -> None:
        mode = str(mode or "").lower()
        self.config.inventory_mode = mode
        self.calls.append(("set_inventory_mode", mode))

    def set_ledger_enabled(self, enabled: bool) -> None:
        self.config.ledger_enabled = bool(enabled)
        self.calls.append(("set_ledger_enabled", bool(enabled)))

    def ledger_status(self) -> dict[str, Any]:
        st = dict(getattr(self, "ledger_state", None) or {})
        base = {
            "enabled": bool(getattr(self.config, "ledger_enabled", True)),
            "mode": self.inventory_mode(),
            "items": 0,
            "events": 0,
            "recent": [],
        }
        base.update(st)
        return base

    def ledger_details(self, limit: int = 200) -> dict[str, Any]:
        self.ledger_details_calls += 1
        data = getattr(self, "ledger_details_data", None)
        if not isinstance(data, dict):
            return {"operations": [], "jobs": [], "instances": []}
        operations = list(data.get("operations") or [])
        try:
            limited = max(1, min(200, int(limit)))
        except (TypeError, ValueError):
            limited = 200
        return {
            "operations": operations[:limited],
            "jobs": list(data.get("jobs") or []),
            "instances": list(data.get("instances") or []),
        }

    def reconcile_list(self, limit: int = 12) -> list[dict[str, Any]]:
        return list(getattr(self, "reconcile_items", None) or [])[:limit]

    def resolve_reconcile(self, event_id: int, reason: str) -> bool:
        got = int(event_id)
        self.calls.append(("resolve_reconcile", got, str(reason)))
        cur = list(getattr(self, "reconcile_items", None) or [])
        self.reconcile_items = [r for r in cur if r.get("id") != got]
        return True

    def ledger_search_items(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        q = str(query or "").strip().lower()
        if len(q) < 2:
            return []
        rows = list(getattr(self, "ledger_search_results", None) or [])
        return [r for r in rows if q in str(r.get("name") or "").lower()][:limit]

    def manual_set_qty(self, ref: str, qty: int) -> bool:
        self.calls.append(("manual_set_qty", str(ref), int(qty)))
        return True

    def market_mark_sold(self, order_id: str, qty: Any = None) -> None:
        self.calls.append(("market_mark_sold", str(order_id), qty))

    # -- 0.8.2: bulk hide/cancel of own orders ---------------------------------
    def market_hide_all_orders(self, order_ids: Any) -> None:
        ids = [str(x) for x in (order_ids or [])]
        self.calls.append(("market_hide_all_orders", list(ids)))
        self.orders_bulk_done.emit(
            {"action": "hide_all", "ok": len(ids), "total": len(ids),
             "failed": [], "ok_ids": list(ids)}
        )

    def market_cancel_all_orders(self, order_ids: Any) -> None:
        ids = [str(x) for x in (order_ids or [])]
        self.calls.append(("market_cancel_all_orders", list(ids)))
        self.orders_bulk_done.emit(
            {"action": "cancel_all", "ok": len(ids), "total": len(ids),
             "failed": [], "ok_ids": list(ids)}
        )

    def add_manual_plat(self, delta: int, category: str = "", item: str = "", note: str = "") -> bool:
        self.calls.append(("add_manual_plat", int(delta), str(category), str(item)))
        return True

    def set_platinum_goals(self, day: Any = None, week: Any = None, month: Any = None) -> None:
        for key, val in (("platinum_goal_day", day), ("platinum_goal_week", week),
                         ("platinum_goal_month", month)):
            if val is not None:
                setattr(self.config, key, max(0, int(val)))
        self.calls.append(("set_platinum_goals", day, week, month))

    def platinum_report(self) -> dict[str, Any]:
        data = getattr(self, "platinum_report_data", None)
        if isinstance(data, dict):
            return data
        zero = {"from": 0, "to": 0, "earned": 0, "spent": 0, "net": 0, "count": 0,
                "categories": {}, "top": []}
        return {"ts": 0, "today": dict(zero), "week": dict(zero), "month": dict(zero),
                "all_time": dict(zero), "series": [], "recent": [], "has_data": False}

    def inventory_health(self) -> dict[str, Any]:
        base = {
            "mode": self.inventory_mode(),
            "collection": bool(getattr(self.config, "ledger_enabled", True)),
            "alecaframe": {
                "state": "ok",
                "message": "AlecaFrame свежая",
                "age_s": 60.0,
                "exists": True,
            },
            "ledger": {
                "items": 0,
                "events": 0,
                "last_snapshot_ts": None,
                "last_event_ts": None,
                "has_state": False,
            },
            "fallback": False,
        }
        override = getattr(self, "inventory_health_override", None)
        if isinstance(override, dict):
            base.update(override)
        return base

    def set_game_dir(self, path: str) -> None:
        self.config.game_dir = str(path or "").strip()
        self.calls.append(("set_game_dir", self.config.game_dir))

    def autodetect_game_dir(self) -> Optional[str]:
        self.calls.append(("autodetect_game_dir",))
        if self.autodetect_result:
            self.config.game_dir = self.autodetect_result
            return self.autodetect_result
        return None

    def set_hud_offset(self, x: Optional[int] = None, y: Optional[int] = None) -> None:
        if x is not None:
            self.config.hud_offset_x = int(x)
        if y is not None:
            self.config.hud_offset_y = int(y)
        self.calls.append(("set_hud_offset", self.config.hud_offset_x, self.config.hud_offset_y))

    def run_selfcheck(self) -> None:
        self.selfcheck_calls += 1
        self.calls.append(("run_selfcheck",))
        # Emit synchronously (the real controller emits from a worker thread).
        self.selfcheck_done.emit(list(self.selfcheck_checks))

    def open_logs_dir(self) -> bool:
        self.calls.append(("open_logs_dir",))
        return True

    def launch_game(self) -> None:
        self.calls.append(("launch_game",))

    def run_demo(self, *args: Any, **kwargs: Any) -> None:
        self.calls.append(("run_demo",))

    def refresh_inventory(self) -> None:
        self.calls.append(("refresh_inventory",))

    def import_inventory_file(self, path: Any) -> None:
        self.calls.append(("import_inventory_file", str(path)))

    # -- assisted OCR/icon stack scan -----------------------------------------
    def start_inventory_stack_scan(self, candidates: Any) -> int:
        self.inventory_scan_token += 1
        self.inventory_scan_candidates = list(candidates or [])
        self.calls.append(("start_inventory_stack_scan", self.inventory_scan_candidates))
        return self.inventory_scan_token

    def cancel_inventory_stack_scan(self, token: Optional[int] = None) -> None:
        if token is None or int(token) == self.inventory_scan_token:
            self.inventory_scan_token += 1
        self.calls.append(("cancel_inventory_stack_scan", token))

    # -- helpers ------------------------------------------------------------
    def emit_notice(self, text: str) -> None:
        self.notice.emit(text)

    def emit_error(self, text: str) -> None:
        self.error.emit(text)


@pytest.fixture
def fake_controller():
    return FakeController()


@pytest.fixture
def window(qapp, fake_controller):
    """An AdminWindow wired to :class:`FakeController`; cleaned up without quitting Qt."""
    from havvframe.ui.admin_window import AdminWindow

    win = AdminWindow(fake_controller)
    yield win
    try:
        win._refresh_timer.stop()
        if win._selfcheck_dialog is not None:
            win._selfcheck_dialog.close()
        if win._about_dialog is not None:
            win._about_dialog.close()
        win.hide()
        win.deleteLater()
        qapp.processEvents()
    except Exception:  # noqa: BLE001
        pass
