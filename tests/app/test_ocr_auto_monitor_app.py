"""Stage 19B offline tests: automatic OCR inventory monitor, UI, prefill/confirm."""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

import havvframe.app as app_module
from havvframe.app import HavvFrameApp
from havvframe.core.config import AppConfig, load_config, save_config
from havvframe.core.models import InventorySnapshot
from havvframe.game.ee_log import EELogEvent
from havvframe.inventory.ledger import StackReconcileConflict
from havvframe.vision.inventory_scan import (
    MAX_SCAN_CANDIDATES,
    InventoryScanResult,
    ScanPresence,
    ScanSuggestion,
    ScannedCell,
    StackCandidate,
    default_stack_grid,
)

REF_A = "/Lotus/Types/Items/MiscItems/OcrMonA"
REF_B = "/Lotus/Types/Items/MiscItems/OcrMonB"
REF_C = "/Lotus/Types/Items/MiscItems/OcrMonC"
REF_ABSENT = "/Lotus/Types/Items/MiscItems/OcrMonAbsent"
REF_WYRM = "/Lotus/Types/Recipes/SentinelRecipes/PrimeWyrmSentinelBlueprint"
_STACK_OPEN_LINE = "10501.000 Script [Info]: InventoryTest.lua: DBG: HudVis 1"
_STACK_CLOSE_LINE = "10502.000 Script [Info]: InventoryTest.lua: DBG: HudVis 0"
_RELIC_OPEN_LINE = "10520.000 Script [Info]: ThemedProjectionManager.lua: PopulateInventoryGrid"
_RELIC_CLOSE_LINE = "10520.100 Script [Info]: Created /Lotus/Interface/TopMenu.swf"


def _app(
    data_dir, *, monitor: bool = False, mode: str = "ledgerx", auto_apply: bool = True
) -> HavvFrameApp:
    cfg = AppConfig(
        inventory_mode=mode,
        ocr_auto_monitor=monitor,
        ocr_auto_apply=auto_apply,
        overlay_enabled=False,
        inventory_source="off",
        ee_log_path=str(Path(data_dir) / "test-ee.log"),
    )
    return HavvFrameApp(cfg, create_overlay=False)


def _wait_until(qapp, predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    qapp.processEvents()
    return bool(predicate())


def _seed(app: HavvFrameApp, stacks: dict[str, int]) -> None:
    app.ledger.clear()
    snap = InventorySnapshot()
    snap.stacks = {str(k): int(v) for k, v in stacks.items()}
    snap.platinum = 1
    app.ledger.apply_snapshot(snap, "seed", ts=10.0)
    app._apply_inventory_view()


def _frame(offset: int = 0) -> Image.Image:
    image = Image.new("RGB", (160, 90), (8, 8, 8))
    draw = ImageDraw.Draw(image)
    draw.rectangle((10 + offset, 10, 55 + offset, 60), fill=(250, 250, 250))
    draw.rectangle((80, 20, 150, 80), fill=(60, 120, 200))
    draw.ellipse((55 + offset, 25, 85 + offset, 55), fill=(220, 80, 50))
    return image


def _result(ref: str, qty: int, *, ocr_name: str | None = None) -> InventoryScanResult:
    name = ref.rsplit("/", 1)[-1]
    suggestion = ScanSuggestion(
        ref=ref, name=name, qty=qty, cell_indices=(0,), score=100.0,
        ocr_name=ocr_name if ocr_name is not None else name, match_via="ocr",
    )
    cell = ScannedCell(
        index=0, box=(0, 0, 10, 10), status="matched", name=name, qty=qty,
        ref=ref, score=100.0, match_via="ocr",
    )
    return InventoryScanResult(
        cells=(cell,),
        suggestions=(suggestion,),
        summary={"scanned": 1, "empty": 0, "matched": 1, "ambiguous": 0,
                 "unknown": 0, "no_qty": 0, "error": 0},
        conflicts=(),
    )


def _presence_result(
    ref: str = REF_WYRM,
    *,
    name: str = "Вирм Прайм (Чертеж)",
    ocr_name: str = "Чертёж: Вирм Прайм",
    match_via: str = "ocr",
) -> InventoryScanResult:
    cell = ScannedCell(
        index=0, box=(0, 0, 10, 10), status="no_qty", name=ocr_name, qty=None,
        ref=ref, score=100.0, match_via=match_via,
    )
    presence = ScanPresence(
        ref=ref, name=name, cell_indices=(0,), score=100.0, ocr_name=ocr_name,
        match_via=match_via,
    )
    return InventoryScanResult(
        cells=(cell,),
        suggestions=(),
        summary={"scanned": 1, "empty": 0, "matched": 0, "ambiguous": 0,
                 "unknown": 0, "no_qty": 1, "error": 0},
        conflicts=(),
        presence=(presence,),
    )


def _new_item_result(
    ref: str = REF_WYRM,
    qty: int = 2,
    *,
    match_via: str = "ocr",
    provisional: bool = True,
) -> InventoryScanResult:
    """A quantity suggestion for a new (unseen catalog) item."""
    name = "Вирм Прайм (Чертеж)" if ref == REF_WYRM else ref.rsplit("/", 1)[-1]
    suggestion = ScanSuggestion(
        ref=ref, name=name, qty=qty, cell_indices=(0,), score=100.0,
        ocr_name="Чертёж: Вирм Прайм" if ref == REF_WYRM else name,
        match_via=match_via, provisional=provisional,
    )
    cell = ScannedCell(
        index=0, box=(0, 0, 10, 10), status="matched", name=name, qty=qty,
        ref=ref, score=100.0, match_via=match_via,
    )
    return InventoryScanResult(
        cells=(cell,),
        suggestions=(suggestion,),
        summary={"scanned": 1, "empty": 0, "matched": 1, "ambiguous": 0,
                 "unknown": 0, "no_qty": 0, "error": 0},
        conflicts=(),
    )


class _FakeEngine:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


def _install_monitor_fakes(
    monkeypatch, *, frames, ref: str = REF_A, qty: int = 3,
    foreground: bool = True, scan_error: Exception | None = None,
    ocr_name: str | None = None,
):
    state = {
        "captures": 0, "scans": 0, "engines": [], "badges": [],
        "scan_candidates": None, "grid": None, "scan_ocr": None,
        "scan_badge": None, "capture_thread": "", "scan_thread": "",
        "fg_calls": 0, "monitor_indices": [],
    }
    fg = {"name": "Warframe.x64.exe" if foreground else "explorer.exe"}

    def capture(monitor_index: int = 1):
        state["captures"] += 1
        state["monitor_indices"].append(monitor_index)
        state["capture_thread"] = threading.current_thread().name
        idx = min(state["captures"] - 1, len(frames) - 1)
        return frames[idx]

    def create_ocr():
        engine = _FakeEngine()
        state["engines"].append(engine)
        return engine

    def create_badge():
        engine = _FakeEngine()
        state["badges"].append(engine)
        return engine

    def scan(image, *, ocr=None, candidates=None, grid=None, badge_ocr=None):
        state["scans"] += 1
        state["scan_thread"] = threading.current_thread().name
        state["scan_candidates"] = tuple(candidates or ())
        state["grid"] = grid
        state["scan_ocr"] = ocr
        state["scan_badge"] = badge_ocr
        if scan_error is not None:
            raise scan_error
        return _result(ref, qty, ocr_name=ocr_name)

    def foreground_info():
        state["fg_calls"] += 1
        return {"name": fg["name"]}

    monkeypatch.setattr(app_module, "capture_screen", capture)
    monkeypatch.setattr(app_module, "create_ocr", create_ocr)
    monkeypatch.setattr(app_module, "_create_badge_ocr", create_badge)
    monkeypatch.setattr(app_module, "scan_inventory_stacks", scan)
    monkeypatch.setattr(app_module, "foreground_info", foreground_info)
    monkeypatch.setattr(app_module, "OCR_MONITOR_POLL_INTERVAL_S", 0.01)
    return state, fg


def _open_monitor(app: HavvFrameApp) -> None:
    app._handle_ocr_monitor_ee_event(EELogEvent("inventory_open", ""))


def _close_monitor(app: HavvFrameApp) -> None:
    app._handle_ocr_monitor_ee_event(EELogEvent("inventory_close", ""))


def _install_idle_worker(monkeypatch):
    """Replace the real monitor worker: no captures, no OCR, no threads."""
    created = []

    class _IdleWorker:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.ran = False
            created.append(self)

        def run(self):
            self.ran = True

    monkeypatch.setattr(app_module, "InventoryMonitorWorker", _IdleWorker)
    return created


def _append_lines_after_watcher_start(
    monkeypatch, log_path: Path, text: str
) -> None:
    """Feed the log right after the watcher captures its initial EOF boundary.

    Reproduces lines arriving between ``EELogWatcher.start()`` and the app's
    one-time replay read: they must be delivered only by the watcher.
    """
    real_watcher = app_module.EELogWatcher
    done = {"value": False}

    class _AppendOnStartWatcher(real_watcher):
        def start(self):
            watcher = super().start()
            if not done["value"]:
                done["value"] = True
                with log_path.open("a", encoding="utf-8") as fh:
                    fh.write(text)
            return watcher

    monkeypatch.setattr(app_module, "EELogWatcher", _AppendOnStartWatcher)


def _record_session(app: HavvFrameApp, observations: dict[str, int]) -> str:
    """Open a stack monitor session, record one observation per ref, close it."""
    _open_monitor(app)
    sid = str(app.ocr_monitor_status().get("session_id") or "")
    assert sid
    for ref, qty in observations.items():
        app.ocr_store.record_observation(
            "stack", ref, int(qty), session_id=sid, raw_name="engine"
        )
    _close_monitor(app)
    return sid


# --------------------------------------------------------------------------- monitor session (worker)
def test_monitor_session_records_suggestions_for_changed_frames_only(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2, REF_B: 5})
    frame1 = _frame()
    frame2 = _frame(offset=50)
    state, _fg = _install_monitor_fakes(
        monkeypatch, frames=[frame1, frame1.copy(), frame2],
        ocr_name="raw OCR Morphy",
    )
    notices: list[str] = []
    summaries: list[dict] = []
    app.notice.connect(notices.append)
    app.ocr_monitor_summary.connect(summaries.append)
    try:
        assert app._ocr_monitor_watcher is None
        _open_monitor(app)
        assert app._ocr_monitor_active is True
        status = app.ocr_monitor_status()
        assert status["active"] is True and status["token"] > 0
        assert status["session_id"].startswith("ocr-monitor-")
        session_id = status["session_id"]
        token = status["token"]
        # candidates come from the LedgerX stack token, never a dialog session
        assert app._stack_reconcile_session is None

        assert _wait_until(qapp, lambda: state["scans"] >= 2)
        assert _wait_until(qapp, lambda: state["captures"] >= 8)
        assert state["scans"] == 2  # initial frame + one changed frame, static ones skipped
        assert state["captures"] > state["scans"]
        assert _wait_until(
            qapp, lambda: app.ocr_store.observations("stack")
            and app.ocr_store.observations("stack")[0]["seen_count"] == 2
        )
        candidates = state["scan_candidates"]
        assert isinstance(candidates, tuple)
        assert all(isinstance(c, StackCandidate) and c.section == "stack" for c in candidates)
        # Owned positive stack rows keep their old candidates; the pool also
        # carries the catalog-backed unseen Prime discovery candidates.
        by_ref = {c.ref: c for c in candidates}
        assert set(by_ref) >= {REF_A, REF_B}
        assert {by_ref[ref].name for ref in (REF_A, REF_B)} == {"OcrMonA", "OcrMonB"}
        assert by_ref[REF_A].unseen is False and by_ref[REF_B].unseen is False
        assert all(c.unseen is True for ref, c in by_ref.items() if ref not in (REF_A, REF_B))
        assert state["grid"] == default_stack_grid(160, 90)
        assert state["scan_ocr"] is state["engines"][0]
        assert state["scan_badge"] is state["badges"][0]
        assert state["capture_thread"] == state["scan_thread"] == "havvframe-ocr-monitor"

        rows = app.ocr_store.observations("stack")
        assert len(rows) == 1
        row = rows[0]
        assert row["ref"] == REF_A and row["qty"] == 3 and row["conflict"] == 0
        assert row["seen_count"] == 2 and row["seen_sessions"] == 1
        assert row["last_session"] == session_id
        # raw_name prefers the raw OCR evidence, not the catalog display name
        assert row["raw_name"] == "raw OCR Morphy"
        live = app.ocr_monitor_status()
        assert live["active"] is True and live["total"] == 1
        assert live["changed_count"] == 1 and live["conflict_count"] == 0
        assert live["last_seen"] is not None

        stop_event = app._ocr_monitor_stop
        _close_monitor(app)
        assert stop_event is not None and stop_event.is_set()
        assert app._ocr_monitor_active is False
        closed = app.ocr_monitor_status()
        assert closed["active"] is False
        assert closed["total"] == 1 and closed["changed_count"] == 1
        assert closed["conflict_count"] == 0
        assert "изменений 1" in closed["last_summary"]
        assert "спорных 0" in closed["last_summary"]
        assert any(n == closed["last_summary"] for n in notices)
        assert summaries and summaries[-1]["text"] == closed["last_summary"]
        assert summaries[-1]["changed_count"] == 1
        assert _wait_until(
            qapp, lambda: state["engines"][0].closed and state["badges"][0].closed
        )
        scans_now = state["scans"]
        qapp.processEvents()
        time.sleep(0.05)
        qapp.processEvents()
        assert state["scans"] == scans_now  # no OCR after close

        # a late frame for the closed session token is ignored
        app._handle_ocr_monitor_frame(token, _result(REF_B, 9))
        qapp.processEvents()
        assert [r["ref"] for r in app.ocr_store.observations("stack")] == [REF_A]
        assert app.ocr_store.observations("stack")[0]["seen_count"] == 2
    finally:
        app.shutdown()


def test_monitor_foreground_gate_skips_capture_until_warframe_is_foreground(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2})
    state, fg = _install_monitor_fakes(
        monkeypatch, frames=[_frame()], foreground=False
    )
    try:
        _open_monitor(app)
        assert _wait_until(qapp, lambda: state["fg_calls"] >= 3)
        assert state["captures"] == 0 and state["scans"] == 0
        assert app.ocr_monitor_status()["active"] is True
        fg["name"] = "Warframe.x64.exe"
        assert _wait_until(qapp, lambda: state["scans"] >= 1)
        assert _wait_until(qapp, lambda: bool(app.ocr_store.observations("stack")))
        _close_monitor(app)
        assert _wait_until(qapp, lambda: bool(state["engines"] and state["engines"][0].closed))
    finally:
        app.shutdown()


_MONITORS = [
    {"left": -1920, "top": 0, "width": 4480, "height": 1440},  # 0: virtual union
    {"left": 0, "top": 0, "width": 2560, "height": 1440},  # 1: primary
    {"left": -1920, "top": 0, "width": 1920, "height": 1080},  # 2: left, negative x
]


def test_monitor_capture_uses_monitor_with_foreground_game_window(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2})
    state, _fg = _install_monitor_fakes(monkeypatch, frames=[_frame()])
    monkeypatch.setattr(app_module, "foreground_info", lambda: {
        "name": "Warframe.x64.exe", "hwnd": 222,
    })
    monkeypatch.setattr(
        app_module, "window_rect",
        lambda hwnd: (-1920, 0, 0, 1080) if hwnd == 222 else None,
    )
    monkeypatch.setattr(app_module, "screen_monitors", lambda: list(_MONITORS))
    try:
        _open_monitor(app)
        assert _wait_until(qapp, lambda: state["scans"] >= 1)
        assert state["monitor_indices"] and set(state["monitor_indices"]) == {2}
        _close_monitor(app)
        assert _wait_until(qapp, lambda: bool(state["engines"] and state["engines"][0].closed))
    finally:
        app.shutdown()


@pytest.mark.parametrize(
    "geometry", ["missing_hwnd", "missing_rect", "rect_error", "monitors_error"]
)
def test_monitor_capture_falls_back_to_primary_when_window_geometry_unknown(
    temp_data_dir, qapp, monkeypatch, geometry
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2})
    state, _fg = _install_monitor_fakes(monkeypatch, frames=[_frame()])
    info = {"name": "Warframe.x64.exe", "hwnd": 222}
    if geometry == "missing_hwnd":
        info.pop("hwnd")
    monkeypatch.setattr(app_module, "foreground_info", lambda: info)
    if geometry == "missing_rect":
        monkeypatch.setattr(app_module, "window_rect", lambda hwnd: None)
    elif geometry == "rect_error":
        def rect_error(hwnd):
            raise OSError("GetWindowRect failed")

        monkeypatch.setattr(app_module, "window_rect", rect_error)
    else:
        monkeypatch.setattr(app_module, "window_rect", lambda hwnd: (-1920, 0, 0, 1080))
    if geometry == "monitors_error":
        def monitors_error():
            raise RuntimeError("mss failed")

        monkeypatch.setattr(app_module, "screen_monitors", monitors_error)
    else:
        monkeypatch.setattr(app_module, "screen_monitors", lambda: list(_MONITORS))
    try:
        _open_monitor(app)
        assert _wait_until(qapp, lambda: state["scans"] >= 1)
        assert state["monitor_indices"] and set(state["monitor_indices"]) == {1}
        _close_monitor(app)
        assert _wait_until(qapp, lambda: bool(state["engines"] and state["engines"][0].closed))
    finally:
        app.shutdown()


def test_monitor_capture_uses_primary_when_foreground_is_not_warframe(monkeypatch):
    calls: list[int] = []
    rect_calls: list[int] = []
    monkeypatch.setattr(app_module, "foreground_info", lambda: {
        "name": "explorer.exe", "hwnd": 222,
    })

    def window_rect(hwnd):
        rect_calls.append(hwnd)
        return (-1920, 0, 0, 1080)

    monkeypatch.setattr(app_module, "window_rect", window_rect)
    monkeypatch.setattr(app_module, "screen_monitors", lambda: list(_MONITORS))
    monkeypatch.setattr(
        app_module, "capture_screen",
        lambda monitor_index=1: calls.append(monitor_index) or _frame(),
    )
    app_module._capture_ocr_monitor_frame()
    assert calls == [1]
    assert rect_calls == []  # a foreign window's monitor is never considered


def test_monitor_late_frames_ignored_after_disable_and_mode_switch(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2, REF_B: 5})
    state, _fg = _install_monitor_fakes(monkeypatch, frames=[_frame()])
    try:
        _open_monitor(app)
        assert _wait_until(qapp, lambda: state["scans"] >= 1)
        assert _wait_until(qapp, lambda: bool(app.ocr_store.observations("stack")))
        token1 = app.ocr_monitor_status()["token"]
        app.set_ocr_auto_monitor_enabled(False)
        assert app.ocr_auto_monitor_enabled() is False
        assert app._ocr_monitor_active is False
        app._handle_ocr_monitor_frame(token1, _result(REF_B, 7))
        qapp.processEvents()
        assert {r["ref"] for r in app.ocr_store.observations("stack")} == {REF_A}

        app.set_ocr_auto_monitor_enabled(True)
        assert app._ocr_monitor_watcher is not None
        _open_monitor(app)
        assert _wait_until(
            qapp, lambda: app._ocr_monitor_active
            and app.ocr_monitor_status()["token"] > token1
        )
        token2 = app.ocr_monitor_status()["token"]
        app.set_inventory_mode("alecaframe")
        assert app._ocr_monitor_active is False
        assert app._ocr_monitor_watcher is None
        app._handle_ocr_monitor_frame(token2, _result(REF_B, 8))
        qapp.processEvents()
        assert {r["ref"] for r in app.ocr_store.observations("stack")} == {REF_A}

        app.set_inventory_mode("ledgerx")  # config on -> watcher returns
        assert app._ocr_monitor_watcher is not None
    finally:
        app.shutdown()


def test_monitor_error_stops_session_emits_error_and_closes_engines(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2})
    state, _fg = _install_monitor_fakes(
        monkeypatch, frames=[_frame()], scan_error=RuntimeError("ocr boom")
    )
    errors: list[str] = []
    notices: list[str] = []
    summaries: list[dict] = []
    app.error.connect(errors.append)
    app.notice.connect(notices.append)
    app.ocr_monitor_summary.connect(summaries.append)
    try:
        _open_monitor(app)
        assert _wait_until(qapp, lambda: bool(errors))
        assert "OCR-монитор инвентаря остановлен" in errors[0]
        assert "ocr boom" in errors[0]
        status = app.ocr_monitor_status()
        assert status["active"] is False
        assert "остановлен" in status["last_summary"]
        assert not any("OCR-инвентарь" in n for n in notices)
        assert summaries == []
        assert _wait_until(
            qapp, lambda: bool(state["engines"]) and bool(state["badges"])
            and state["engines"][0].closed and state["badges"][0].closed
        )
        scans_now = state["scans"]
        qapp.processEvents()
        time.sleep(0.03)
        qapp.processEvents()
        assert state["scans"] == scans_now
    finally:
        app.shutdown()


def test_monitor_reset_event_stops_the_session_silently(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2})
    state, _fg = _install_monitor_fakes(monkeypatch, frames=[_frame()])
    notices: list[str] = []
    summaries: list[dict] = []
    app.notice.connect(notices.append)
    app.ocr_monitor_summary.connect(summaries.append)
    try:
        _open_monitor(app)
        assert _wait_until(qapp, lambda: state["scans"] >= 1)
        stop_event = app._ocr_monitor_stop
        app._handle_ocr_monitor_ee_event(
            EELogEvent("reset", "EE.log rotated or truncated")
        )
        assert stop_event is not None and stop_event.is_set()
        assert app._ocr_monitor_active is False
        assert not any("OCR-инвентарь" in n for n in notices)
        assert summaries == []
        assert _wait_until(qapp, lambda: bool(state["engines"]) and state["engines"][0].closed)
    finally:
        app.shutdown()


def test_shutdown_stops_monitor_session_and_late_frame_is_ignored(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2})
    state, _fg = _install_monitor_fakes(monkeypatch, frames=[_frame()])
    _open_monitor(app)
    assert _wait_until(qapp, lambda: state["scans"] >= 1)
    assert _wait_until(qapp, lambda: bool(app.ocr_store.observations("stack")))
    token = app.ocr_monitor_status()["token"]
    stop_event = app._ocr_monitor_stop
    app.shutdown()
    assert stop_event is not None and stop_event.is_set()
    assert app._ocr_monitor_active is False
    # must return at the shutdown guard, before touching the closed DB
    app._handle_ocr_monitor_frame(token, _result(REF_B, 9))
    assert _wait_until(
        qapp, lambda: bool(state["engines"]) and bool(state["badges"])
        and state["engines"][0].closed and state["badges"][0].closed
    )


# --------------------------------------------------------------------------- watcher / config lifecycle
def test_ocr_auto_monitor_setting_persists_and_controls_watcher(temp_data_dir):
    app = _app(temp_data_dir, monitor=False)
    try:
        assert app.ocr_auto_monitor_enabled() is False
        assert app.config.ocr_auto_monitor is False
        assert app._ocr_monitor_watcher is None
        app.set_ocr_auto_monitor_enabled(True)
        assert app.ocr_auto_monitor_enabled() is True
        assert app.config.ocr_auto_monitor is True
        assert load_config().ocr_auto_monitor is True
        watcher = app._ocr_monitor_watcher
        assert watcher is not None and watcher.is_running
        assert app._ee_watcher is None  # overlay is off in this test: monitor is independent
        app.set_ocr_auto_monitor_enabled(False)
        assert app.config.ocr_auto_monitor is False
        assert load_config().ocr_auto_monitor is False
        assert app._ocr_monitor_watcher is None
        assert watcher.is_running is False
    finally:
        app.shutdown()


def test_monitor_watcher_startup_and_mode_switch_gating(temp_data_dir):
    app = _app(temp_data_dir, monitor=True, mode="alecaframe")
    try:
        assert app._ocr_monitor_watcher is None
        app.start()
        assert app._ocr_monitor_watcher is None  # enabled but not LedgerX
        app.set_inventory_mode("ledgerx")
        watcher = app._ocr_monitor_watcher
        assert watcher is not None and watcher.is_running
        app.set_inventory_mode("alecaframe")
        assert app._ocr_monitor_watcher is None
        assert watcher.is_running is False
        app.set_inventory_mode("ledgerx")
        watcher2 = app._ocr_monitor_watcher
        assert watcher2 is not None and watcher2.is_running
    finally:
        app.shutdown()

    app2 = _app(temp_data_dir, monitor=True, mode="ledgerx")
    try:
        assert app2._ocr_monitor_watcher is None  # nothing before start()
        app2.start()
        assert app2._ee_watcher is None  # overlay disabled, monitor still starts
        assert app2._ocr_monitor_watcher is not None
        assert app2._ocr_monitor_watcher.is_running is True
    finally:
        app2.shutdown()


def test_recent_inventory_open_resumes_on_app_start_and_eof_close_stops_it(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2})
    created = _install_idle_worker(monkeypatch)
    notices: list[str] = []
    app.notice.connect(notices.append)
    log_path = Path(app._ee_log_file)
    log_path.write_bytes((_STACK_OPEN_LINE + "\n").encode("utf-8"))
    app.start()
    try:
        watcher = app._ocr_monitor_watcher
        assert watcher is not None and watcher.is_running
        assert app._ocr_monitor_active is True
        status = app.ocr_monitor_status()
        assert status["kind"] == "stack"
        assert status["session_id"].startswith("ocr-monitor-")
        assert _wait_until(qapp, lambda: bool(created) and created[0].ran)
        assert len(created) == 1
        # The watcher still tails from EOF: a line appended after start works.
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(_STACK_CLOSE_LINE + "\n")
        assert _wait_until(qapp, lambda: app._ocr_monitor_active is False)
        assert any("OCR-инвентарь" in n for n in notices)
        assert watcher.is_running
        assert len(created) == 1  # one-time replay, not a second session
    finally:
        app.shutdown()


def test_recent_inventory_open_resumes_on_enable_and_mode_switch(
    temp_data_dir, qapp, monkeypatch
):
    created = _install_idle_worker(monkeypatch)
    log_path = Path(temp_data_dir) / "test-ee.log"
    log_path.write_bytes((_STACK_OPEN_LINE + "\n").encode("utf-8"))

    app = _app(temp_data_dir, monitor=False)
    _seed(app, {REF_A: 2})
    app.start()
    try:
        assert app._ocr_monitor_watcher is None and created == []
        app.set_ocr_auto_monitor_enabled(True)
        assert app._ocr_monitor_active is True
        assert app.ocr_monitor_status()["kind"] == "stack"
        assert len(created) == 1
    finally:
        app.shutdown()

    app2 = _app(temp_data_dir, monitor=True, mode="alecaframe")
    _seed(app2, {REF_A: 2})
    app2.start()
    try:
        assert app2._ocr_monitor_watcher is None and len(created) == 1
        app2.set_inventory_mode("ledgerx")
        assert app2._ocr_monitor_active is True
        assert app2.ocr_monitor_status()["kind"] == "stack"
        assert len(created) == 2
    finally:
        app2.shutdown()


def test_recent_inventory_close_does_not_resume_but_new_open_does(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2})
    created = _install_idle_worker(monkeypatch)
    log_path = Path(app._ee_log_file)
    log_path.write_bytes(
        (_STACK_OPEN_LINE + "\n" + _STACK_CLOSE_LINE + "\n").encode("utf-8")
    )
    app.start()
    try:
        assert app._ocr_monitor_watcher is not None
        assert app._ocr_monitor_active is False and created == []
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(_STACK_OPEN_LINE + "\n")
        assert _wait_until(qapp, lambda: app._ocr_monitor_active is True)
        assert len(created) == 1
    finally:
        app.shutdown()


def test_stale_inventory_open_does_not_resume_but_new_open_does(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2})
    created = _install_idle_worker(monkeypatch)
    log_path = Path(app._ee_log_file)
    log_path.write_bytes((_STACK_OPEN_LINE + "\n").encode("utf-8"))
    old = time.time() - 3600
    os.utime(log_path, (old, old))
    app.start()
    try:
        assert app._ocr_monitor_watcher is not None
        assert app._ocr_monitor_active is False and created == []
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(_STACK_OPEN_LINE + "\n")
        assert _wait_until(qapp, lambda: app._ocr_monitor_active is True)
        assert len(created) == 1
    finally:
        app.shutdown()


def test_resumed_session_stops_silently_on_log_truncation_reset(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2})
    created = _install_idle_worker(monkeypatch)
    notices: list[str] = []
    app.notice.connect(notices.append)
    log_path = Path(app._ee_log_file)
    log_path.write_bytes((_STACK_OPEN_LINE + "\n").encode("utf-8"))
    app.start()
    try:
        assert app._ocr_monitor_active is True
        stop_event = app._ocr_monitor_stop
        log_path.write_bytes(b"")  # truncation -> watcher emits reset
        assert _wait_until(qapp, lambda: app._ocr_monitor_active is False)
        assert stop_event is not None and stop_event.is_set()
        assert not any("OCR-инвентарь" in n for n in notices)
        assert len(created) == 1
        watcher = app._ocr_monitor_watcher
        assert watcher is not None and watcher.is_running
    finally:
        app.shutdown()


def test_resumed_stack_ignores_relic_close_lines(temp_data_dir, qapp, monkeypatch):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2})
    created = _install_idle_worker(monkeypatch)
    log_path = Path(app._ee_log_file)
    log_path.write_bytes(
        (_STACK_OPEN_LINE + "\n" + _RELIC_CLOSE_LINE + "\n").encode("utf-8")
    )
    app.start()
    try:
        assert app._ocr_monitor_active is True
        assert app.ocr_monitor_status()["kind"] == "stack"
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(_RELIC_CLOSE_LINE + "\n")
        assert _wait_until(
            qapp, lambda: app._ocr_monitor_active is False, timeout=0.25
        ) is False
        assert app._ocr_monitor_active is True
        assert len(created) == 1
    finally:
        app.shutdown()


def test_lines_appended_after_eof_are_delivered_once_by_the_watcher(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2})
    created = _install_idle_worker(monkeypatch)
    notices: list[str] = []
    app.notice.connect(notices.append)
    log_path = Path(app._ee_log_file)
    log_path.write_bytes(b"")
    _append_lines_after_watcher_start(
        monkeypatch, log_path, _STACK_OPEN_LINE + "\n" + _RELIC_OPEN_LINE + "\n"
    )
    app.start()
    try:
        assert _wait_until(
            qapp,
            lambda: app._ocr_monitor_active is True
            and app.ocr_monitor_status()["kind"] == "relic",
        )
        assert _wait_until(
            qapp, lambda: len(created) == 2 and all(w.ran for w in created)
        )
        assert _wait_until(qapp, lambda: False, timeout=0.25) is False
        # One stack session then one relic session, each from its own watcher
        # event; the replay at the empty EOF boundary must not duplicate them.
        assert len(created) == 2
        assert notices == []
        assert app._ocr_monitor_active is True
        assert app.ocr_monitor_status()["kind"] == "relic"
    finally:
        app.shutdown()


def test_dedicated_ee_watcher_handles_inventory_open_close_and_ignores_false_markers(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True, mode="ledgerx")
    _seed(app, {REF_A: 2})
    log_path = Path(app._ee_log_file)
    log_path.write_text("", encoding="utf-8")
    state, _fg = _install_monitor_fakes(monkeypatch, frames=[_frame()])
    notices: list[str] = []
    app.notice.connect(notices.append)
    app.start()
    try:
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write("10500.000 Script [Info]: FocusManager.lua: DBG: HudVis 1\n")
            fh.write(
                "10499.900 Script [Info]: InventoryTest.lua: "
                "InventoryTest - CurrMode: Selecting Enemies\n"
            )
        assert _wait_until(qapp, lambda: False, timeout=0.35) is False
        assert app._ocr_monitor_active is False and state["scans"] == 0
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write("10501.000 Script [Info]: InventoryTest.lua: DBG: HudVis 1\n")
        assert _wait_until(qapp, lambda: app._ocr_monitor_active is True)
        assert _wait_until(qapp, lambda: state["scans"] >= 1)
        assert _wait_until(qapp, lambda: bool(app.ocr_store.observations("stack")))
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write("10502.000 Script [Info]: InventoryTest.lua: DBG: HudVis 0\n")
        assert _wait_until(qapp, lambda: bool(notices) and app._ocr_monitor_active is False)
        assert any("OCR-инвентарь: изменений 1, спорных 0" in n for n in notices)
        assert app.ocr_monitor_status()["active"] is False
        assert _wait_until(qapp, lambda: False, timeout=0.2) is False
        assert state["scans"] == 1
    finally:
        app.shutdown()


# --------------------------------------------------------------------------- settings + persistent label
def test_settings_ocr_auto_monitor_toggle_persists_syncs_and_is_ledgerx_only(
    temp_data_dir, qapp
):
    from havvframe.ui.pages_misc import SettingsPage

    app = _app(temp_data_dir, monitor=False, mode="ledgerx")
    widget = SettingsPage(app, None)
    widget.resize(1000, 800)
    widget.show()
    widget.set_tab("ledger")
    qapp.processEvents()
    try:
        cb = widget._ocr_auto_monitor_cb
        assert cb.isEnabled() is True
        assert cb.isChecked() is False
        assert "LedgerX" in widget._ocr_auto_monitor_hint.text()
        cb.setChecked(True)
        qapp.processEvents()
        assert app.ocr_auto_monitor_enabled() is True
        assert app.config.ocr_auto_monitor is True
        assert app._ocr_monitor_watcher is not None
        assert app._ocr_monitor_watcher.is_running is True

        app.set_ocr_auto_monitor_enabled(False)
        widget.sync_from_config()
        qapp.processEvents()
        assert cb.isChecked() is False
        assert app._ocr_monitor_watcher is None

        app.set_inventory_mode("alecaframe")
        widget.sync_from_config()
        qapp.processEvents()
        assert cb.isEnabled() is False
        assert "только" in widget._ocr_auto_monitor_hint.text().lower()
        app.set_inventory_mode("ledgerx")
        widget.sync_from_config()
        qapp.processEvents()
        assert cb.isEnabled() is True
    finally:
        widget.hide()
        widget.deleteLater()
        qapp.processEvents()
        app.shutdown()


# --------------------------------------------------------------------------- unseen registry discovery
def test_monitor_candidates_include_unseen_wyrm_prime_blueprint(temp_data_dir, qapp):
    from havvframe.core.game_items import get_game_items
    from havvframe.inventory.normalizer import is_registry_stack_item
    from havvframe.vision.inventory_scan import match_stack_name

    app = _app(temp_data_dir, monitor=False)
    _seed(app, {REF_A: 2})
    try:
        candidates = app._build_ocr_monitor_candidates({REF_A: 2})
        by_ref = {c.ref: c for c in candidates}
        assert len(by_ref) == len(candidates) <= MAX_SCAN_CANDIDATES
        wyrm = by_ref[REF_WYRM]
        assert wyrm.unseen is True
        # WFM Prime display names/aliases remain the established ones.
        assert wyrm.name == "Вирм Прайм (Чертеж)"
        assert "Wyrm Prime Blueprint" in wyrm.aliases
        assert "чертеж вирм прайм" in wyrm.aliases
        match = match_stack_name("Чертёж: Вирм Прайм", candidates)
        assert match.status == "matched" and match.ref == REF_WYRM
        # Existing owned candidate keeps its old name/aliases/unseen=False.
        owned = by_ref[REF_A]
        assert owned.unseen is False and owned.aliases == () and owned.name == "OcrMonA"
        # The discovery pool is the full conservative registry, not only Prime.
        unseen_refs = [c.ref for c in candidates if c.unseen]
        assert REF_WYRM in unseen_refs
        assert REF_A not in unseen_refs
        assert len(unseen_refs) == 3282
        registry_refs = {
            record.normalized_ref
            for record in get_game_items()
            if is_registry_stack_item(record)
        }
        assert set(unseen_refs) == registry_refs
        # Registry-only stack items (not in the WFM DB) are in the pool too.
        for ref in (
            "/Lotus/Types/Items/MiscItems/Forma",
            "/Lotus/Types/Items/MiscItems/Kuva",
            "/Lotus/Types/Items/MiscItems/OrokinCell",
            "/Lotus/Types/Recipes/WarframeRecipes/AshChassisComponent",
        ):
            assert ref in by_ref and by_ref[ref].unseen is True
        assert "/Lotus/StoreItems/Types/Items/MiscItems/Forma" not in by_ref
        # Non-stack registry collections/types are never candidates.
        for ref in (
            "/Lotus/Powersuits/Alchemist/Alchemist",
            "/Lotus/Powersuits/Alchemist/AlchemistPassiveAugmentCard",
            "/Lotus/Upgrades/CosmeticEnhancers/Defensive/ArmourOnDamage",
            "/Lotus/Types/Game/Projections/T0VoidProjection",
            "/Lotus/Weapons/Cephalon/Primary/CephPrimary/CephPrimary",
            "/Lotus/Types/Items/MiscItems/PhotoboothTile",
            "/Lotus/Types/Challenges/Seasons/Daily/SeasonDailyAimGlide",
            "/Lotus/Types/Items/ShipFeatureItems/AdvancedOrdisFeatureItem",
            "/Lotus/Powersuits/Berserker/BerserkerMelee",
            "/Lotus/Upgrades/Mods/FusionBundles/AlertFusionBundleLarge",
        ):
            assert ref not in by_ref
    finally:
        app.shutdown()


def test_monitor_registry_candidates_aliases_are_merged_and_allowed_refs_match(
    temp_data_dir, qapp
):
    from havvframe.app import _registry_stack_catalog_rows
    from havvframe.vision.inventory_scan import match_stack_name

    app = _app(temp_data_dir, monitor=False)
    _seed(app, {REF_A: 2})
    try:
        before_items = app.db.query(
            "SELECT game_ref, ru_name, en_name, category, is_blueprint "
            "FROM items ORDER BY game_ref"
        )
        registry_rows = _registry_stack_catalog_rows()
        assert len(registry_rows) == 3282
        # 18331 aliases on the canonical records + 2 StoreItems-only spellings.
        assert sum(len(row["aliases"]) for row in registry_rows) == 18333
        candidates = app._build_ocr_monitor_candidates({REF_A: 2})
        by_ref = {c.ref: c for c in candidates}
        assert len(candidates) == 1 + 3282 <= MAX_SCAN_CANDIDATES
        assert MAX_SCAN_CANDIDATES >= 6000
        # Canonical StoreItems dedupe + merged aliases.
        forma = by_ref["/Lotus/Types/Items/MiscItems/Forma"]
        assert forma.name == "Форма" and forma.unseen is True
        assert "форма" in forma.aliases and "forma" in forma.aliases
        assert "/Lotus/StoreItems/Types/Items/MiscItems/Forma" not in by_ref
        kuva = by_ref["/Lotus/Types/Items/MiscItems/Kuva"]
        assert kuva.name == "Кува"
        assert "кува" in kuva.aliases and "kuva" in kuva.aliases
        assert "/Lotus/StoreItems/Types/Items/MiscItems/Kuva" not in by_ref
        orofusex_ref = "/Lotus/Types/Items/FusionTreasures/OroFusexF"
        orofusex = by_ref[orofusex_ref]
        assert orofusex.name == "Скульптура Аятан: Анаса"
        assert "orofusexf" in orofusex.aliases
        assert "ayatan anasa sculpture" in orofusex.aliases
        assert "/Lotus/StoreItems/Types/Items/FusionTreasures/OroFusexF" not in by_ref
        unlocker = by_ref["/Lotus/Types/Items/MiscItems/UtilityUnlocker"]
        assert "utilityunlocker" in unlocker.aliases
        assert "exilus warframe adapter" in unlocker.aliases
        assert "/Lotus/StoreItems/Types/Items/MiscItems/UtilityUnlocker" not in by_ref
        # Ambiguous generic aliases never pick a component.
        for ambiguous in ("Каркас", "Система", "Форма"):
            match = match_stack_name(ambiguous, candidates)
            assert match.status == "ambiguous" and match.ref is None, ambiguous
        ash_chassis = "/Lotus/Types/Recipes/WarframeRecipes/AshChassisComponent"
        for text in ("Чертёж: Эш: Каркас", "Ash Chassis", "Эш Каркас"):
            match = match_stack_name(text, candidates)
            assert match.status == "matched" and match.ref == ash_chassis, text
        match = match_stack_name("Кува", candidates)
        assert match.status == "matched"
        assert match.ref == "/Lotus/Types/Items/MiscItems/Kuva"
        # allowed_refs is exactly the registry candidate universe.
        allowed = app._ocr_auto_add_allowed_refs()
        assert len(allowed) == 3282
        assert allowed == {c.ref for c in candidates if c.unseen}
        for ref in (
            forma.ref, kuva.ref, ash_chassis,
            "/Lotus/Types/Items/MiscItems/OrokinCell", REF_WYRM,
        ):
            assert ref in allowed
        for ref in (
            "/Lotus/Powersuits/Alchemist/Alchemist",
            "/Lotus/Powersuits/Alchemist/AlchemistPassiveAugmentCard",
            "/Lotus/Upgrades/CosmeticEnhancers/Defensive/ArmourOnDamage",
            "/Lotus/Types/Game/Projections/T0VoidProjection",
            "/Lotus/Weapons/Cephalon/Primary/CephPrimary/CephPrimary",
            "/Lotus/Types/Items/MiscItems/PhotoboothTile",
            "/Lotus/Types/Challenges/Seasons/Daily/SeasonDailyCompleteMissionPrimary",
            "/Lotus/Types/Items/ShipFeatureItems/AdvancedOrdisFeatureItem",
            "/Lotus/Powersuits/Berserker/BerserkerMelee",
            "/Lotus/Upgrades/Mods/FusionBundles/AlertFusionBundleLarge",
        ):
            assert ref not in allowed
        # The WFM catalog table is untouched: the registry is a read-only
        # search/candidate source and Forma stays absent from the local DB.
        after_items = app.db.query(
            "SELECT game_ref, ru_name, en_name, category, is_blueprint "
            "FROM items ORDER BY game_ref"
        )
        assert after_items == before_items
        assert app.db.query_one(
            "SELECT game_ref FROM items WHERE game_ref = ?",
            ("/Lotus/Types/Items/MiscItems/Forma",),
        ) is None
    finally:
        app.shutdown()


def test_monitor_owned_registry_item_keeps_prior_name_and_aliases_without_duplicate(
    temp_data_dir, qapp
):
    app = _app(temp_data_dir, monitor=False)
    cell = "/Lotus/Types/Items/MiscItems/OrokinCell"
    _seed(app, {REF_A: 2, cell: 7})
    try:
        candidates = app._build_ocr_monitor_candidates({REF_A: 2, cell: 7})
        by_ref = {c.ref: c for c in candidates}
        assert len(candidates) == 1 + 1 + 3281
        assert [c.ref for c in candidates[:2]] == [REF_A, cell]
        owned = by_ref[cell]
        assert owned.unseen is False
        # Owned rows keep exactly the old WFM-catalog-derived shape: a
        # registry-only item stays with its ref-basename fallback and no
        # registry aliases, so generic aliases cannot alter owned matching.
        assert owned.name == "OrokinCell"
        assert owned.aliases == ()
        assert cell not in {c.ref for c in candidates if c.unseen}
        # A StoreItems spelling of an owned ref dedupes by normalized ref.
        store_cell = "/Lotus/StoreItems/Types/Items/MiscItems/OrokinCell"
        candidates2 = app._build_ocr_monitor_candidates({store_cell: 3})
        by_ref2 = {c.ref: c for c in candidates2}
        assert store_cell in by_ref2 and by_ref2[store_cell].unseen is False
        assert by_ref2[store_cell].aliases == ()
        assert cell not in by_ref2
        assert len(candidates2) == 1 + 3281
    finally:
        app.shutdown()


def test_monitor_auto_adds_non_prime_registry_stack_item_after_two_sessions(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2})
    _install_idle_worker(monkeypatch)
    ref = "/Lotus/Types/Items/MiscItems/OrokinCell"
    try:
        assert ref in app._ocr_auto_add_allowed_refs()
        for session in range(2):
            _open_monitor(app)
            status = app.ocr_monitor_status()
            app._handle_ocr_monitor_frame(
                status["token"],
                _presence_result(
                    ref,
                    name="Элемент питания Орокин",
                    ocr_name="Элемент питания Орокин",
                ),
            )
            qapp.processEvents()
            _close_monitor(app)
            qapp.processEvents()
            if session == 0:
                assert app.ledger.state()["stack"] == {REF_A: 2}
                assert app.ocr_monitor_status()["last_auto_added"] == 0
            else:
                assert app.ledger.state()["stack"] == {REF_A: 2, ref: 1}
                status = app.ocr_monitor_status()
                assert status["last_auto_added"] == 1
                assert status["last_auto_targets"] == {ref: 1}
        row = {r["ref"]: r for r in app.ocr_store.observations("stack")}[ref]
        assert row["qty"] == 1 and row["provisional"] == 0
    finally:
        app.shutdown()


def test_monitor_candidates_fall_back_to_wfm_prime_rows_without_registry(
    temp_data_dir, qapp, monkeypatch
):
    import havvframe.app as app_module
    from havvframe.vision.inventory_scan import match_stack_name

    app = _app(temp_data_dir, monitor=False)
    _seed(app, {REF_A: 2})
    try:
        prime_refs = {
            str(row["game_ref"]) for row in app._prime_stack_catalog_rows()
        }
        assert REF_WYRM in prime_refs

        def broken_registry():
            raise RuntimeError("registry missing")

        monkeypatch.setattr(app_module, "get_game_items", broken_registry)
        candidates = app._build_ocr_monitor_candidates({REF_A: 2})
        by_ref = {c.ref: c for c in candidates}
        unseen = [c.ref for c in candidates if c.unseen]
        assert set(unseen) == prime_refs
        assert REF_WYRM in by_ref and by_ref[REF_WYRM].unseen is True
        assert by_ref[REF_WYRM].name == "Вирм Прайм (Чертеж)"
        assert "/Lotus/Types/Items/MiscItems/Forma" not in by_ref
        match = match_stack_name("Чертёж: Вирм Прайм", candidates)
        assert match.status == "matched" and match.ref == REF_WYRM
        assert app._ocr_auto_add_allowed_refs() == prime_refs
        # Search keeps working from the WFM catalog when the registry is absent.
        hits = app.stack_reconcile_search("Кува", limit=20)
        assert any(r["ref"] == "/Lotus/Types/Items/MiscItems/Kuva" for r in hits)
        assert all(r["ref"] for r in hits)
    finally:
        app.shutdown()


def test_monitor_allowed_refs_are_bounded_by_the_capped_session_universe(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    # Enough owned external rows that the unseen registry pool is capped.
    capped_unseen = 3000
    owned_count = MAX_SCAN_CANDIDATES - capped_unseen
    owned = {
        f"/Lotus/Types/Items/MiscItems/OwnedExternal{i}": 1
        for i in range(owned_count)
    }
    _seed(app, owned)
    _install_idle_worker(monkeypatch)
    try:
        catalog = app._ocr_stack_catalog_rows()
        assert len(catalog) == 3282
        assert len(catalog) > capped_unseen
        expected = {row["game_ref"] for row in catalog[:capped_unseen]}
        dropped = catalog[capped_unseen]["game_ref"]
        # The helper re-runs the same capped candidate pool from the token rows.
        allowed = app._ocr_auto_add_allowed_refs(owned)
        assert allowed == expected
        assert dropped not in allowed
        for session in range(2):
            if not app.ocr_monitor_status().get("active"):
                _open_monitor(app)
            status = app.ocr_monitor_status()
            assert app._ocr_monitor_unseen_refs is not None
            assert app._ocr_monitor_unseen_refs == expected
            assert dropped not in app._ocr_monitor_unseen_refs
            app._handle_ocr_monitor_frame(
                status["token"],
                _presence_result(
                    dropped,
                    name=dropped.rsplit("/", 1)[-1],
                    ocr_name=dropped.rsplit("/", 1)[-1],
                ),
            )
            qapp.processEvents()
            _close_monitor(app)
            qapp.processEvents()
            assert dropped not in app.ledger.state()["stack"]
        assert app.ledger.state()["stack"] == owned
        assert app.ocr_monitor_status()["last_auto_added"] == 0
        # The provisional sighting remains for the later unknown-item dialog.
        rows = {r["ref"]: r for r in app.ocr_store.observations("stack")}
        assert rows[dropped]["provisional"] == 1
        assert rows[dropped]["seen_sessions"] == 2
    finally:
        app.shutdown()


def test_monitor_auto_adds_reliable_presence_new_item_after_two_sessions(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2})
    _install_idle_worker(monkeypatch)
    notices: list[str] = []
    summaries: list[dict] = []
    app.notice.connect(notices.append)
    app.ocr_monitor_summary.connect(summaries.append)
    try:
        for session in range(2):
            _open_monitor(app)
            status = app.ocr_monitor_status()
            token = status["token"]
            session_id = status["session_id"]
            assert token and session_id
            app._handle_ocr_monitor_frame(token, _presence_result())
            qapp.processEvents()
            row = {
                r["ref"]: r for r in app.ocr_store.observations("stack")
            }[REF_WYRM]
            assert row["qty"] == 1 and row["provisional"] == 1
            assert row["source"] == "ocr_presence"
            assert row["raw_name"] == "Чертёж: Вирм Прайм"
            assert row["last_session"] == session_id
            live = app.ocr_monitor_status()
            assert live["active"] is True and live["new_count"] == 1
            assert "новых позиций: 1" in live["last_summary"]
            _close_monitor(app)
            qapp.processEvents()
            closed = app.ocr_monitor_status()
            if session == 0:
                # One session is only a draft: the item stays manual for now.
                assert app.ledger.state()["stack"] == {REF_A: 2}
                assert closed["last_auto_applied"] == 0
                assert closed["last_auto_added"] == 0
                assert closed["last_auto_targets"] == {}
                assert closed["new_count"] == 1
                assert "новых позиций: 1" in closed["last_summary"]
                assert notices[-1] == closed["last_summary"]
                assert summaries[-1]["new_count"] == 1
                assert [r["ref"] for r in summaries[-1]["new_items"]] == [REF_WYRM]
                opened = app.stack_reconcile_open()
                assert opened["ok"] is True
                assert opened["ocr_prefill"] == {}
                assert opened["ocr_conflicts"] == []
                assert opened["ocr_summary"]["new_count"] == 1
                assert opened["token"]["rows"] == {REF_A: 2}
                entries = opened["ocr_new_items"]
                assert len(entries) == 1
                entry = entries[0]
                assert entry["ref"] == REF_WYRM and entry["qty"] == 1
                assert entry["observed_qty"] == 1 and entry["placeholder"] is True
                assert entry["name"] == "Вирм Прайм (Чертеж)"
                assert entry["en_name"] == "Wyrm Prime Blueprint"
                assert entry["category"] == "prime_blueprint"
                app.stack_reconcile_close(opened["session_id"])
                continue
            # The second distinct clean session auto-adds the known catalog item
            # with the presence placeholder quantity (1).
            assert app.ledger.state()["stack"] == {REF_A: 2, REF_WYRM: 1}
            assert closed["last_auto_applied"] == 1
            assert closed["last_auto_added"] == 1
            assert closed["last_auto_targets"] == {REF_WYRM: 1}
            assert closed["new_count"] == 0
            assert closed["last_summary"] == (
                "OCR-инвентарь: авто-добавлено 1, обновлено 0 строк."
            )
            assert notices[-1] == closed["last_summary"]
            assert summaries[-1]["auto_added"] == 1
            assert summaries[-1]["auto_applied"] == 1
            assert summaries[-1]["new_count"] == 0

        row = {
            r["ref"]: r for r in app.ocr_store.observations("stack")
        }[REF_WYRM]
        assert row["qty"] == 1 and row["provisional"] == 0
        assert row["seen_count"] == 1 and row["seen_sessions"] == 1
        assert row["last_session"] == "" and row["conflict"] == 0
        event = app.db.query_one(
            "SELECT * FROM ledger_events WHERE section='stack' AND ref=? "
            "ORDER BY id DESC LIMIT 1",
            (REF_WYRM,),
        )
        assert event["delta"] == 1 and event["reason"] == "manual"
        assert event["source"] == "manual_reconcile"
        assert event["detail"] == "OCR-монитор (авто)" and event["resolved"] == 1
        opened = app.stack_reconcile_open()
        assert opened["ok"] is True
        assert opened["ocr_prefill"] == {}
        assert opened["ocr_conflicts"] == []
        assert opened["ocr_summary"]["new_count"] == 0
        assert opened["ocr_new_items"] == []
        assert opened["token"]["rows"] == {REF_A: 2, REF_WYRM: 1}
        app.stack_reconcile_close(opened["session_id"])
    finally:
        app.shutdown()


def test_monitor_auto_adds_measured_new_item_with_exact_qty_after_two_sessions(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2})
    _install_idle_worker(monkeypatch)
    try:
        for session in range(2):
            _open_monitor(app)
            status = app.ocr_monitor_status()
            app._handle_ocr_monitor_frame(
                status["token"], _new_item_result(REF_WYRM, 3)
            )
            qapp.processEvents()
            _close_monitor(app)
            qapp.processEvents()
            if session == 0:
                assert app.ledger.state()["stack"] == {REF_A: 2}
                row = {
                    r["ref"]: r for r in app.ocr_store.observations("stack")
                }[REF_WYRM]
                assert row["qty"] == 3 and row["provisional"] == 1
                assert row["source"] == "ocr" and row["seen_sessions"] == 1
                assert app.ocr_monitor_status()["last_auto_added"] == 0
        assert app.ledger.state()["stack"] == {REF_A: 2, REF_WYRM: 3}
        status = app.ocr_monitor_status()
        assert status["last_auto_added"] == 1
        assert status["last_auto_applied"] == 1
        assert status["last_auto_targets"] == {REF_WYRM: 3}
        assert status["last_summary"] == (
            "OCR-инвентарь: авто-добавлено 1, обновлено 0 строк."
        )
        row = {
            r["ref"]: r for r in app.ocr_store.observations("stack")
        }[REF_WYRM]
        assert row["qty"] == 3 and row["provisional"] == 0
        assert row["source"] == "ocr" and row["last_session"] == ""
    finally:
        app.shutdown()


def test_monitor_auto_adds_new_item_to_empty_ledger_after_two_sessions(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {})
    _install_idle_worker(monkeypatch)
    try:
        assert app.ledger.state()["stack"] == {}
        for session in range(2):
            _open_monitor(app)
            status = app.ocr_monitor_status()
            assert status["active"] is True
            app._handle_ocr_monitor_frame(status["token"], _presence_result())
            qapp.processEvents()
            _close_monitor(app)
            qapp.processEvents()
            if session == 0:
                assert app.ledger.state()["stack"] == {}
                assert app.ocr_monitor_status()["last_auto_added"] == 0
        assert app.ledger.state()["stack"] == {REF_WYRM: 1}
        status = app.ocr_monitor_status()
        assert status["last_auto_added"] == 1
        assert status["last_auto_applied"] == 1
        assert status["last_auto_targets"] == {REF_WYRM: 1}
        row = {
            r["ref"]: r for r in app.ocr_store.observations("stack")
        }[REF_WYRM]
        assert row["qty"] == 1 and row["provisional"] == 0
        assert row["seen_sessions"] == 1 and row["last_session"] == ""
    finally:
        app.shutdown()


def test_monitor_does_not_auto_add_one_session_or_disallowed_new_item(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2})
    _install_idle_worker(monkeypatch)
    try:
        # One clean session is only a manual new-item draft.
        _open_monitor(app)
        status = app.ocr_monitor_status()
        app._handle_ocr_monitor_frame(status["token"], _new_item_result(REF_WYRM, 2))
        qapp.processEvents()
        _close_monitor(app)
        qapp.processEvents()
        assert app.ledger.state()["stack"] == {REF_A: 2}
        assert app.ocr_monitor_status()["last_auto_added"] == 0
        # A ref outside the registry/Prime discovery universe is never
        # auto-added, even after two clean sessions with a measured quantity.
        for _ in range(2):
            _open_monitor(app)
            status = app.ocr_monitor_status()
            app._handle_ocr_monitor_frame(
                status["token"], _new_item_result(REF_ABSENT, 4)
            )
            qapp.processEvents()
            _close_monitor(app)
            qapp.processEvents()
        assert app.ledger.state()["stack"] == {REF_A: 2}
        rows = {r["ref"]: r for r in app.ocr_store.observations("stack")}
        assert rows[REF_ABSENT]["provisional"] == 1
        assert rows[REF_ABSENT]["seen_sessions"] == 2
        assert rows[REF_ABSENT]["qty"] == 4 and rows[REF_ABSENT]["conflict"] == 0
        assert app.ocr_monitor_status()["last_auto_added"] == 0
    finally:
        app.shutdown()


def test_monitor_never_auto_adds_icon_only_new_item(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2})
    _install_idle_worker(monkeypatch)
    try:
        for _ in range(2):
            _open_monitor(app)
            status = app.ocr_monitor_status()
            app._handle_ocr_monitor_frame(
                status["token"], _new_item_result(REF_WYRM, 2, match_via="icon")
            )
            qapp.processEvents()
            _close_monitor(app)
            qapp.processEvents()
        assert app.ledger.state()["stack"] == {REF_A: 2}
        row = {
            r["ref"]: r for r in app.ocr_store.observations("stack")
        }[REF_WYRM]
        assert row["provisional"] == 1 and row["source"] == "icon"
        assert row["qty"] == 2 and row["seen_sessions"] == 2
        assert row["conflict"] == 0
        # Icon-only presence evidence is tagged the same way and also stays manual.
        other = app.db.query_one(
            "SELECT game_ref FROM items WHERE category IN "
            "('prime_blueprint', 'prime_part') AND game_ref IS NOT NULL "
            "AND game_ref != '' AND game_ref != ? AND "
            "(COALESCE(ru_name, '') != '' OR COALESCE(en_name, '') != '') "
            "ORDER BY game_ref LIMIT 1",
            (REF_WYRM,),
        )
        assert other is not None
        other_ref = str(other["game_ref"])
        for _ in range(2):
            _open_monitor(app)
            status = app.ocr_monitor_status()
            app._handle_ocr_monitor_frame(
                status["token"],
                _presence_result(
                    ref=other_ref, name=other_ref, ocr_name=other_ref,
                    match_via="icon",
                ),
            )
            qapp.processEvents()
            _close_monitor(app)
            qapp.processEvents()
        assert app.ledger.state()["stack"] == {REF_A: 2}
        rows = {r["ref"]: r for r in app.ocr_store.observations("stack")}
        assert rows[other_ref]["provisional"] == 1
        assert rows[other_ref]["source"] == "icon_presence"
        assert rows[other_ref]["qty"] == 1 and rows[other_ref]["seen_sessions"] == 2
        status = app.ocr_monitor_status()
        assert status["last_auto_added"] == 0 and status["new_count"] == 2
        # Both remain available for explicit manual confirmation.
        opened = app.stack_reconcile_open()
        assert {entry["ref"] for entry in opened["ocr_new_items"]} == {
            REF_WYRM, other_ref
        }
        entries = {entry["ref"]: entry for entry in opened["ocr_new_items"]}
        assert entries[other_ref]["placeholder"] is True
        assert entries[REF_WYRM]["placeholder"] is False
        assert opened["ocr_prefill"] == {}
        app.stack_reconcile_close(opened["session_id"])
    finally:
        app.shutdown()


def test_monitor_icon_then_ocr_needs_two_ocr_sessions_for_auto_add(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2})
    _install_idle_worker(monkeypatch)

    def run_session(result):
        _open_monitor(app)
        status = app.ocr_monitor_status()
        app._handle_ocr_monitor_frame(status["token"], result)
        qapp.processEvents()
        _close_monitor(app)
        qapp.processEvents()

    def row():
        return {
            r["ref"]: r for r in app.ocr_store.observations("stack")
        }[REF_WYRM]

    try:
        run_session(_new_item_result(REF_WYRM, 2, match_via="icon"))
        assert app.ledger.state()["stack"] == {REF_A: 2}
        assert row()["source"] == "icon" and row()["seen_sessions"] == 1
        # The first OCR session replaces the icon evidence and starts OCR
        # counting at one; the earlier icon session is not OCR proof.
        run_session(_new_item_result(REF_WYRM, 2, match_via="ocr"))
        assert app.ledger.state()["stack"] == {REF_A: 2}
        assert row()["source"] == "ocr" and row()["qty"] == 2
        assert row()["seen_sessions"] == 1 and row()["conflict"] == 0
        assert app.ocr_monitor_status()["last_auto_added"] == 0
        # A later icon session with another qty neither counts nor conflicts.
        run_session(_new_item_result(REF_WYRM, 3, match_via="icon"))
        assert app.ledger.state()["stack"] == {REF_A: 2}
        assert row()["qty"] == 2 and row()["source"] == "ocr"
        assert row()["seen_sessions"] == 1 and row()["conflict"] == 0
        assert row()["alt_qty"] is None
        assert app.ocr_monitor_status()["last_auto_added"] == 0
        # Only the second OCR session reaches the two-session threshold.
        run_session(_new_item_result(REF_WYRM, 2, match_via="ocr"))
        assert app.ledger.state()["stack"] == {REF_A: 2, REF_WYRM: 2}
        status = app.ocr_monitor_status()
        assert status["last_auto_added"] == 1
        assert status["last_auto_targets"] == {REF_WYRM: 2}
        assert row()["qty"] == 2 and row()["provisional"] == 0
        assert row()["last_session"] == ""
    finally:
        app.shutdown()


def test_monitor_ocr_then_icon_needs_second_ocr_session_for_auto_add(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2})
    _install_idle_worker(monkeypatch)

    def run_session(result):
        _open_monitor(app)
        status = app.ocr_monitor_status()
        app._handle_ocr_monitor_frame(status["token"], result)
        qapp.processEvents()
        _close_monitor(app)
        qapp.processEvents()

    def row():
        return {
            r["ref"]: r for r in app.ocr_store.observations("stack")
        }[REF_WYRM]

    try:
        run_session(_new_item_result(REF_WYRM, 3, match_via="ocr"))
        assert app.ledger.state()["stack"] == {REF_A: 2}
        assert row()["source"] == "ocr" and row()["seen_sessions"] == 1
        # A differing icon-only reading is ignored: no conflict, no second session.
        run_session(_new_item_result(REF_WYRM, 5, match_via="icon"))
        assert app.ledger.state()["stack"] == {REF_A: 2}
        assert row()["qty"] == 3 and row()["source"] == "ocr"
        assert row()["seen_sessions"] == 1 and row()["conflict"] == 0
        assert row()["alt_qty"] is None
        assert app.ocr_monitor_status()["last_auto_added"] == 0
        # The second OCR session auto-adds the OCR measured quantity.
        run_session(_new_item_result(REF_WYRM, 3, match_via="ocr"))
        assert app.ledger.state()["stack"] == {REF_A: 2, REF_WYRM: 3}
        status = app.ocr_monitor_status()
        assert status["last_auto_added"] == 1
        assert status["last_auto_targets"] == {REF_WYRM: 3}
        assert row()["qty"] == 3 and row()["provisional"] == 0
    finally:
        app.shutdown()


def test_monitor_icon_placeholder_merges_cleanly_with_ocr_measured(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2})
    _install_idle_worker(monkeypatch)

    def run_session(result):
        _open_monitor(app)
        status = app.ocr_monitor_status()
        app._handle_ocr_monitor_frame(status["token"], result)
        qapp.processEvents()
        _close_monitor(app)
        qapp.processEvents()

    def row():
        return {
            r["ref"]: r for r in app.ocr_store.observations("stack")
        }[REF_WYRM]

    try:
        # Icon-only presence placeholder: manual, never OCR session proof.
        run_session(_presence_result(match_via="icon"))
        assert row()["source"] == "icon_presence" and row()["qty"] == 1
        assert row()["seen_sessions"] == 1 and row()["provisional"] == 1
        # The first measured OCR sighting (>1) replaces the placeholder without
        # a conflict and starts OCR session counting at one.
        run_session(_new_item_result(REF_WYRM, 3, match_via="ocr"))
        assert app.ledger.state()["stack"] == {REF_A: 2}
        assert row()["source"] == "ocr" and row()["qty"] == 3
        assert row()["seen_sessions"] == 1 and row()["conflict"] == 0
        assert row()["alt_qty"] is None and row()["provisional"] == 1
        # Another icon placeholder never downgrades or blocks the OCR evidence.
        run_session(_presence_result(match_via="icon"))
        assert app.ledger.state()["stack"] == {REF_A: 2}
        assert row()["source"] == "ocr" and row()["qty"] == 3
        assert row()["seen_sessions"] == 1 and row()["conflict"] == 0
        assert app.ocr_monitor_status()["last_auto_added"] == 0
        # After the second OCR session the exact measured qty is auto-added.
        run_session(_new_item_result(REF_WYRM, 3, match_via="ocr"))
        assert app.ledger.state()["stack"] == {REF_A: 2, REF_WYRM: 3}
        status = app.ocr_monitor_status()
        assert status["last_auto_added"] == 1
        assert status["last_auto_targets"] == {REF_WYRM: 3}
        assert row()["qty"] == 3 and row()["provisional"] == 0
    finally:
        app.shutdown()


def test_monitor_icon_placeholder_then_ocr_presence_counts_two_ocr_sessions(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2})
    _install_idle_worker(monkeypatch)

    def run_session(result):
        _open_monitor(app)
        status = app.ocr_monitor_status()
        app._handle_ocr_monitor_frame(status["token"], result)
        qapp.processEvents()
        _close_monitor(app)
        qapp.processEvents()

    def row():
        return {
            r["ref"]: r for r in app.ocr_store.observations("stack")
        }[REF_WYRM]

    try:
        run_session(_presence_result(match_via="icon"))
        assert row()["source"] == "icon_presence"
        # The first OCR-presence sighting after an icon placeholder must not be
        # dropped: it replaces the placeholder and counts as OCR session one.
        run_session(_presence_result(match_via="ocr"))
        assert app.ledger.state()["stack"] == {REF_A: 2}
        assert row()["source"] == "ocr_presence" and row()["qty"] == 1
        assert row()["seen_sessions"] == 1 and row()["conflict"] == 0
        assert row()["provisional"] == 1
        assert app.ocr_monitor_status()["last_auto_added"] == 0
        # The second OCR presence session completes the two-session proof.
        run_session(_presence_result(match_via="ocr"))
        assert app.ledger.state()["stack"] == {REF_A: 2, REF_WYRM: 1}
        status = app.ocr_monitor_status()
        assert status["last_auto_added"] == 1
        assert status["last_auto_targets"] == {REF_WYRM: 1}
        assert row()["qty"] == 1 and row()["provisional"] == 0
    finally:
        app.shutdown()


def test_monitor_never_auto_adds_conflicting_or_stale_provisional_new_item(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2})
    _install_idle_worker(monkeypatch)
    try:
        # Two clean old sessions, then the ending session sees both quantities.
        app.ocr_store.record_observation(
            "stack", REF_WYRM, 2, session_id="seed-s1", provisional=True
        )
        app.ocr_store.record_observation(
            "stack", REF_WYRM, 2, session_id="seed-s2", provisional=True
        )
        _open_monitor(app)
        sid = str(app.ocr_monitor_status()["session_id"])
        app.ocr_store.record_observation(
            "stack", REF_WYRM, 2, session_id=sid, provisional=True
        )
        app.ocr_store.record_observation(
            "stack", REF_WYRM, 3, session_id=sid, provisional=True
        )
        _close_monitor(app)
        qapp.processEvents()
        assert app.ledger.state()["stack"] == {REF_A: 2}
        row = {
            r["ref"]: r for r in app.ocr_store.observations("stack")
        }[REF_WYRM]
        assert row["provisional"] == 1 and row["conflict"] == 1
        assert row["seen_sessions"] == 3 and row["last_session"] == sid
        status = app.ocr_monitor_status()
        assert status["last_auto_added"] == 0 and status["new_count"] == 1

        # Stale: two clean sessions exist, but the ending session saw nothing.
        app.ocr_store.clear("stack")
        for old_sid in ("old-s1", "old-s2"):
            app.ocr_store.record_observation(
                "stack", REF_WYRM, 5, session_id=old_sid, provisional=True
            )
        _record_session(app, {})
        assert app.ledger.state()["stack"] == {REF_A: 2}
        row = {
            r["ref"]: r for r in app.ocr_store.observations("stack")
        }[REF_WYRM]
        assert row["provisional"] == 1 and row["conflict"] == 0
        assert row["seen_sessions"] == 2 and row["last_session"] == "old-s2"
        assert app.ocr_monitor_status()["last_auto_added"] == 0
    finally:
        app.shutdown()


def test_new_item_auto_add_respects_disabled_auto_apply(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True, auto_apply=False)
    _seed(app, {REF_A: 2})
    _install_idle_worker(monkeypatch)
    try:
        for _ in range(2):
            _open_monitor(app)
            status = app.ocr_monitor_status()
            app._handle_ocr_monitor_frame(status["token"], _presence_result())
            qapp.processEvents()
            _close_monitor(app)
            qapp.processEvents()
        assert app.ledger.state()["stack"] == {REF_A: 2}
        row = {
            r["ref"]: r for r in app.ocr_store.observations("stack")
        }[REF_WYRM]
        assert row["provisional"] == 1 and row["qty"] == 1
        assert row["seen_sessions"] == 2
        status = app.ocr_monitor_status()
        assert status["last_auto_added"] == 0 and status["new_count"] == 1
        # With auto-apply disabled the same two-session item stays manual.
        opened = app.stack_reconcile_open()
        assert [entry["ref"] for entry in opened["ocr_new_items"]] == [REF_WYRM]
        result = app.stack_reconcile_commit(opened["token"], {REF_A: 2, REF_WYRM: 1})
        assert result["ok"] is True
        assert app.ledger.state()["stack"] == {REF_A: 2, REF_WYRM: 1}
    finally:
        app.shutdown()


def test_new_item_auto_add_defers_when_manual_dialog_is_open(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2})
    _install_idle_worker(monkeypatch)
    try:
        app.ocr_store.record_observation(
            "stack", REF_WYRM, 1, session_id="seed-s1", source="ocr_presence"
        )
        _open_monitor(app)
        sid = str(app.ocr_monitor_status()["session_id"])
        app.ocr_store.record_observation(
            "stack", REF_WYRM, 1, session_id=sid, source="ocr_presence"
        )
        opened = app.stack_reconcile_open()
        assert opened["ok"] is True
        assert [entry["ref"] for entry in opened["ocr_new_items"]] == [REF_WYRM]
        manual_sid = app._stack_reconcile_session
        _close_monitor(app)
        qapp.processEvents()
        assert app._stack_reconcile_session == manual_sid
        assert app.ledger.state()["stack"] == {REF_A: 2}
        assert app.ocr_monitor_status()["last_auto_added"] == 0
        row = {
            r["ref"]: r for r in app.ocr_store.observations("stack")
        }[REF_WYRM]
        assert row["provisional"] == 1 and row["seen_sessions"] == 2
        # The still-open manual session commits the new item normally.
        result = app.stack_reconcile_commit(opened["token"], {REF_A: 2, REF_WYRM: 1})
        assert result["ok"] is True
        assert app.ledger.state()["stack"] == {REF_A: 2, REF_WYRM: 1}
        row = {
            r["ref"]: r for r in app.ocr_store.observations("stack")
        }[REF_WYRM]
        assert row["provisional"] == 0 and row["qty"] == 1
    finally:
        app.shutdown()


@pytest.mark.parametrize("action", ["reset", "disable", "mode"])
def test_new_item_auto_add_never_runs_on_silent_session_stops(
    temp_data_dir, qapp, monkeypatch, action
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2})
    _install_idle_worker(monkeypatch)
    try:
        app.ocr_store.record_observation(
            "stack", REF_WYRM, 1, session_id="seed-s1", source="ocr_presence"
        )
        _open_monitor(app)
        sid = str(app.ocr_monitor_status()["session_id"])
        app.ocr_store.record_observation(
            "stack", REF_WYRM, 1, session_id=sid, source="ocr_presence"
        )
        if action == "reset":
            app._handle_ocr_monitor_ee_event(EELogEvent("reset", "rotated"))
        elif action == "disable":
            app.set_ocr_auto_monitor_enabled(False)
        else:
            app.set_inventory_mode("alecaframe")
        assert app._ocr_monitor_active is False
        assert app.ledger.state()["stack"] == {REF_A: 2}
        assert app.ocr_monitor_status()["last_auto_added"] == 0
        row = {
            r["ref"]: r for r in app.ocr_store.observations("stack")
        }[REF_WYRM]
        assert row["provisional"] == 1 and row["qty"] == 1
        assert row["seen_sessions"] == 2 and row["last_session"] == sid
    finally:
        app.shutdown()


def test_auto_apply_combines_update_and_add_in_one_reconcile_commit(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2})
    _install_idle_worker(monkeypatch)
    try:
        # A has two old clean quantity sessions; W has two old provisional sessions.
        app.ocr_store.record_observation("stack", REF_A, 9, session_id="seed-a1")
        app.ocr_store.record_observation("stack", REF_A, 9, session_id="seed-a2")
        app.ocr_store.record_observation(
            "stack", REF_WYRM, 4, session_id="seed-w1", provisional=True
        )
        app.ocr_store.record_observation(
            "stack", REF_WYRM, 4, session_id="seed-w2", provisional=True
        )
        before_rev = app.ledger.stack_reconcile_token()["revision"]
        _open_monitor(app)
        sid = str(app.ocr_monitor_status()["session_id"])
        app.ocr_store.record_observation("stack", REF_A, 9, session_id=sid)
        app.ocr_store.record_observation(
            "stack", REF_WYRM, 4, session_id=sid, provisional=True
        )
        _close_monitor(app)
        qapp.processEvents()
        assert app.ledger.state()["stack"] == {REF_A: 9, REF_WYRM: 4}
        status = app.ocr_monitor_status()
        assert status["last_auto_added"] == 1
        assert status["last_auto_applied"] == 2
        assert status["last_auto_targets"] == {REF_A: 9, REF_WYRM: 4}
        assert status["last_summary"] == (
            "OCR-инвентарь: авто-добавлено 1, обновлено 1 строк."
        )
        assert status["last_auto_revision"] == before_rev + 1
        # Both the update and the addition were part of a single reconcile commit.
        confirmation = app.ledger.stack_reconcile_status()
        assert confirmation["revision"] == before_rev + 1
        assert confirmation["changed_count"] == 2
        for ref, delta in ((REF_A, 7), (REF_WYRM, 4)):
            event = app.db.query_one(
                "SELECT * FROM ledger_events WHERE section='stack' AND ref=? "
                "ORDER BY id DESC LIMIT 1",
                (ref,),
            )
            assert event["delta"] == delta
            assert event["detail"] == "OCR-монитор (авто)"
            assert event["source"] == "manual_reconcile"
        rows = {r["ref"]: r for r in app.ocr_store.observations("stack")}
        assert rows[REF_A]["qty"] == 9 and rows[REF_A]["provisional"] == 0
        assert rows[REF_WYRM]["qty"] == 4 and rows[REF_WYRM]["provisional"] == 0
        for ref in (REF_A, REF_WYRM):
            assert rows[ref]["last_session"] == ""
            assert rows[ref]["seen_sessions"] == 1
        assert app.ocr_monitor_status()["new_count"] == 0
        opened = app.stack_reconcile_open()
        assert opened["ocr_prefill"] == {}
        assert opened["ocr_new_items"] == []
        app.stack_reconcile_close(opened["session_id"])
    finally:
        app.shutdown()


def test_auto_add_failure_keeps_ledger_and_new_observation_unconfirmed(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2})
    _install_idle_worker(monkeypatch)
    try:
        app.ocr_store.record_observation(
            "stack", REF_WYRM, 2, session_id="seed-w1", provisional=True
        )

        def boom(*_args, **_kwargs):
            raise RuntimeError("ledger offline")

        monkeypatch.setattr(app.ledger, "reconcile_stack", boom)
        _open_monitor(app)
        sid = str(app.ocr_monitor_status()["session_id"])
        app.ocr_store.record_observation(
            "stack", REF_WYRM, 2, session_id=sid, provisional=True
        )
        pending = {
            r["ref"]: r for r in app.ocr_store.observations("stack")
        }[REF_WYRM]
        _close_monitor(app)
        qapp.processEvents()

        assert app.ledger.state()["stack"] == {REF_A: 2}
        row = {
            r["ref"]: r for r in app.ocr_store.observations("stack")
        }[REF_WYRM]
        assert row == pending  # only the record was written, never a confirmation
        assert row["provisional"] == 1 and row["qty"] == 2
        assert row["seen_sessions"] == 2 and row["last_session"] == sid
        assert row["conflict"] == 0
        status = app.ocr_monitor_status()
        assert status["last_auto_added"] == 0 and status["last_auto_applied"] == 0
        assert status["last_auto_targets"] == {}
        assert status["new_count"] == 1
        # The reliable sighting is still eligible for a later close.
        assert app.ocr_store.auto_add_targets(
            app._ocr_current_stack_rows(),
            session_id=sid,
            allowed_refs=app._ocr_auto_add_allowed_refs(),
            section="stack",
        ) == {REF_WYRM: 2}
    finally:
        app.shutdown()


def test_dialog_ocr_new_item_prefill_commit_adds_ref_with_manual_event(
    temp_data_dir, qapp
):
    from havvframe.ui.stack_reconcile_dialog import StackReconcileDialog

    app = _app(temp_data_dir, monitor=False)
    _seed(app, {REF_A: 2})
    app.ocr_store.record_observation(
        "stack", REF_WYRM, 1, ts=100.0, session_id="s1",
        raw_name="Чертёж: Вирм Прайм", source="ocr_presence",
    )
    dlg = StackReconcileDialog(app)
    try:
        info = dlg._row_info[REF_WYRM]
        assert info["base"] == 0 and info["new"] is True and info["dirty"] is False
        assert info["spin"].value() == 1
        label = info["name_item"].text()
        assert "Вирм Прайм (Чертеж)" in label
        assert "OCR" in label and "предвар" in label
        assert "Новых: 1" in dlg._counters_label.text()
        assert "Новых позиций OCR: 1" in dlg._scan_label.text()
        assert dlg._draft_added == {REF_WYRM}
        assert dlg._targets() == {REF_A: 2, REF_WYRM: 1}
        # The user can adjust the provisional qty; that marks the row dirty.
        info["spin"].setValue(3)
        assert info["dirty"] is True and dlg._targets()[REF_WYRM] == 3
        dlg._submit()
        qapp.processEvents()
        assert dlg._result is not None and dlg._result["ok"] is True
        assert app.ledger.state()["stack"] == {REF_A: 2, REF_WYRM: 3}
        event = app.db.query_one(
            "SELECT * FROM ledger_events WHERE section='stack' AND ref=? "
            "ORDER BY id DESC LIMIT 1",
            (REF_WYRM,),
        )
        assert event["delta"] == 3 and event["reason"] == "manual"
        assert event["source"] == "manual_reconcile"
        assert event["detail"] == "ручная сверка стеков"
        assert event["resolved"] == 1
        row = {
            r["ref"]: r for r in app.ocr_store.observations("stack")
        }[REF_WYRM]
        assert row["qty"] == 3 and row["provisional"] == 0
        assert row["conflict"] == 0 and row["alt_qty"] is None
        assert row["seen_count"] == 1 and row["seen_sessions"] == 1
        assert row["last_session"] == ""
        reopened = app.stack_reconcile_open()
        assert reopened["token"]["rows"] == {REF_A: 2, REF_WYRM: 3}
        assert reopened["ocr_prefill"] == {}
        assert reopened["ocr_new_items"] == []
        assert reopened["ocr_summary"]["new_count"] == 0
        app.stack_reconcile_close(reopened["session_id"])
    finally:
        dlg.deleteLater()
        qapp.processEvents()
        app.shutdown()


def test_dialog_removed_ocr_new_item_is_dismissed_and_not_readded(temp_data_dir, qapp):
    from havvframe.ui.stack_reconcile_dialog import StackReconcileDialog

    app = _app(temp_data_dir, monitor=False)
    _seed(app, {REF_A: 2})
    app.ocr_store.record_observation(
        "stack", REF_WYRM, 1, ts=100.0, session_id="s1",
        raw_name="Чертёж: Вирм Прайм", source="ocr_presence",
    )
    dlg = StackReconcileDialog(app)
    try:
        assert REF_WYRM in dlg._row_info
        dlg._row_info[REF_WYRM]["spin"].setValue(0)  # remove the new draft row
        dlg._submit()
        qapp.processEvents()
        assert dlg._result is not None and dlg._result["ok"] is True
        assert app.ledger.state()["stack"] == {REF_A: 2}
        assert app.ocr_store.observations("stack") == []
        reopened = app.stack_reconcile_open()
        assert reopened["ocr_new_items"] == []
        assert reopened["ocr_summary"]["new_count"] == 0
        app.stack_reconcile_close(reopened["session_id"])
    finally:
        dlg.deleteLater()
        qapp.processEvents()
        app.shutdown()


def test_dialog_new_item_conflict_keeps_draft_and_observation_then_retry(
    temp_data_dir, qapp
):
    from havvframe.ui.stack_reconcile_dialog import StackReconcileDialog

    app = _app(temp_data_dir, monitor=False)
    _seed(app, {REF_A: 2})
    app.ocr_store.record_observation(
        "stack", REF_WYRM, 1, ts=100.0, session_id="s1",
        raw_name="Чертёж: Вирм Прайм", source="ocr_presence",
    )
    dlg = StackReconcileDialog(app)
    try:
        dlg._row_info[REF_WYRM]["spin"].setValue(2)
        # A concurrent ledger event invalidates the token while the dialog is open.
        assert app.ledger.add_event("stack", REF_B, 1, "reward", "ee_log") is True
        dlg._submit()
        qapp.processEvents()
        assert dlg._result is None and dlg._conflict is True
        assert app.ledger.state()["stack"] == {REF_A: 2, REF_B: 1}
        row = {
            r["ref"]: r for r in app.ocr_store.observations("stack")
        }[REF_WYRM]
        assert row["qty"] == 1 and row["provisional"] == 1  # rolled back / not confirmed
        assert dlg._row_info[REF_WYRM]["spin"].value() == 2
        assert dlg._row_info[REF_WYRM]["dirty"] is True
        assert dlg._error_label.text()
        dlg._refresh_current_token()
        qapp.processEvents()
        assert dlg._conflict is False
        assert dlg._row_info[REF_WYRM]["spin"].value() == 2
        assert "OCR" in dlg._row_info[REF_WYRM]["name_item"].text()
        dlg._submit()
        qapp.processEvents()
        assert dlg._result is not None and dlg._result["ok"] is True
        assert app.ledger.state()["stack"] == {REF_A: 2, REF_B: 1, REF_WYRM: 2}
        row = {
            r["ref"]: r for r in app.ocr_store.observations("stack")
        }[REF_WYRM]
        assert row["qty"] == 2 and row["provisional"] == 0
    finally:
        dlg.deleteLater()
        qapp.processEvents()
        app.shutdown()


def test_inventory_page_label_shows_provisional_new_count(temp_data_dir, qapp):
    from havvframe.ui.pages_inventory import InventoryPage

    app = _app(temp_data_dir, monitor=False, mode="ledgerx")
    _seed(app, {REF_A: 2})
    page = InventoryPage(app)
    page.show()
    qapp.processEvents()
    try:
        label = page._ocr_monitor_label
        app._ocr_monitor_status.update({
            "active": False, "enabled": True, "changed_count": 0,
            "conflict_count": 0, "new_count": 2,
            "last_summary": (
                "OCR-инвентарь: изменений 0, спорных 0, новых позиций: 2. "
                "Откройте «Сверить стеки»."
            ),
        })
        app.ocr_monitor_changed.emit()
        qapp.processEvents()
        assert "новых позиций: 2" in label.text()
        assert "Сверить стеки" in label.text()
        app._ocr_monitor_status.update({"active": True})
        app.ocr_monitor_changed.emit()
        qapp.processEvents()
        assert "новых позиций: 2" in label.text()
        app._ocr_monitor_status.update({"active": False, "new_count": 0})
        app.ocr_monitor_changed.emit()
        qapp.processEvents()
        assert "новых позиций" not in label.text()
    finally:
        try:
            page._timer.stop()
            page.hide()
            page.deleteLater()
            qapp.processEvents()
        except Exception:  # noqa: BLE001
            pass
        app.shutdown()


def test_monitor_never_records_presence_for_owned_or_already_suggested_refs(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2})
    _install_idle_worker(monkeypatch)
    try:
        _open_monitor(app)
        token = app.ocr_monitor_status()["token"]
        # Defensive: even a forged presence entry for an owned ref is ignored;
        # qty=1 is never inferred for an existing row.
        app._handle_ocr_monitor_frame(
            token, _presence_result(ref=REF_A, name="OcrMonA", ocr_name="OcrMonA")
        )
        qapp.processEvents()
        assert app.ocr_store.observations("stack") == []
        # A presence entry for a ref that also has a quantity suggestion in the
        # same frame is superseded by that suggestion (qty 2, not qty 1).
        suggestion = ScanSuggestion(
            ref=REF_WYRM, name="Вирм Прайм (Чертеж)", qty=2, cell_indices=(0,),
            score=100.0, ocr_name="Чертёж: Вирм Прайм", match_via="ocr",
            provisional=True,
        )
        presence_result = _presence_result()
        mixed = InventoryScanResult(
            cells=presence_result.cells,
            suggestions=(suggestion,),
            summary=presence_result.summary,
            conflicts=(),
            presence=presence_result.presence,
        )
        app._handle_ocr_monitor_frame(token, mixed)
        qapp.processEvents()
        rows = app.ocr_store.observations("stack")
        assert len(rows) == 1 and rows[0]["ref"] == REF_WYRM
        assert rows[0]["qty"] == 2 and rows[0]["provisional"] == 1
        assert rows[0]["source"] == "ocr"
        _close_monitor(app)
        assert app.ledger.state()["stack"] == {REF_A: 2}
    finally:
        app.shutdown()


def test_inventory_page_persistent_ocr_monitor_label_states(temp_data_dir, qapp):
    from havvframe.ui.pages_inventory import InventoryPage

    app = _app(temp_data_dir, monitor=False, mode="ledgerx")
    _seed(app, {REF_A: 2})
    page = InventoryPage(app)
    page.show()
    qapp.processEvents()
    try:
        label = page._ocr_monitor_label
        assert label.isVisible() is False
        app.set_ocr_auto_monitor_enabled(True)
        qapp.processEvents()
        assert label.isVisible() is True
        assert "ждёт открытия инвентаря" in label.text()

        app._ocr_monitor_status.update({"active": True, "enabled": True})
        app.ocr_monitor_changed.emit()
        qapp.processEvents()
        assert label.text() == "OCR-инвентарь: идёт наблюдение…"

        app._ocr_monitor_status.update({
            "active": False, "enabled": True, "changed_count": 2,
            "conflict_count": 1,
            "last_summary": "OCR-инвентарь: изменений 2, спорных 1. Откройте «Сверить стеки».",
        })
        app.ocr_monitor_changed.emit()
        qapp.processEvents()
        assert "изменений 2" in label.text() and "спорных 1" in label.text()
        assert "Сверить стеки" in label.text()

        app._ocr_monitor_status.update({
            "changed_count": 0, "conflict_count": 0,
            "last_summary": "OCR-инвентарь: новых изменений нет.",
        })
        app.ocr_monitor_changed.emit()
        qapp.processEvents()
        assert label.text() == "OCR-инвентарь: новых изменений нет"

        # Stage 21: the persistent label reflects an automatic apply; remaining
        # conflicts keep pointing to the manual dialog.
        app._ocr_monitor_status.update({
            "changed_count": 0, "conflict_count": 1, "last_auto_applied": 1,
            "last_summary": "OCR-инвентарь: авто-обновлено 1 строк.",
        })
        app.ocr_monitor_changed.emit()
        qapp.processEvents()
        assert label.text() == (
            "OCR-инвентарь: авто-обновлено 1 строк; осталось изменений 0, "
            "спорных 1 — «Сверить стеки»"
        )
        app._ocr_monitor_status.update({
            "conflict_count": 0, "last_summary": "OCR-инвентарь: авто-обновлено 1 строк.",
        })
        app.ocr_monitor_changed.emit()
        qapp.processEvents()
        assert label.text() == "OCR-инвентарь: авто-обновлено 1 строк"
        # A reliable new known item reports the auto-added part separately.
        app._ocr_monitor_status.update({
            "changed_count": 0, "conflict_count": 0, "new_count": 0,
            "last_auto_applied": 2, "last_auto_added": 1,
            "last_summary": (
                "OCR-инвентарь: авто-добавлено 1, обновлено 1 строк."
            ),
        })
        app.ocr_monitor_changed.emit()
        qapp.processEvents()
        assert label.text() == (
            "OCR-инвентарь: авто-добавлено 1, обновлено 1 строк"
        )
        app._ocr_monitor_status.update({
            "last_auto_applied": 0, "last_auto_added": 0,
            "last_summary": "OCR-инвентарь: новых изменений нет.",
        })
        app.ocr_monitor_changed.emit()
        qapp.processEvents()
        assert label.text() == "OCR-инвентарь: новых изменений нет"

        app.set_inventory_mode("alecaframe")
        qapp.processEvents()
        assert label.isVisible() is False

        sig = page._ocr_monitor_signal
        assert sig is not None
        page.close()
        qapp.processEvents()
        assert page._ocr_monitor_signal is None
    finally:
        try:
            page._timer.stop()
            page.hide()
            page.deleteLater()
            qapp.processEvents()
        except Exception:  # noqa: BLE001
            pass
        app.shutdown()


# --------------------------------------------------------------------------- reconcile prefill / confirm
def _observed_app(data_dir) -> HavvFrameApp:
    app = _app(data_dir, monitor=False)
    _seed(app, {REF_A: 2, REF_B: 5, REF_C: 1})
    app.ocr_store.record_observation(
        "stack", REF_A, 9, ts=100.0, session_id="s1", raw_name="OcrMonA"
    )
    app.ocr_store.record_observation(
        "stack", REF_B, 6, ts=100.0, session_id="s1", raw_name="OcrMonB"
    )
    app.ocr_store.record_observation(
        "stack", REF_B, 7, ts=101.0, session_id="s1", raw_name="OcrMonB"
    )
    # unchanged C observed twice (seen_count 2) so we can detect an unwanted confirm reset
    app.ocr_store.record_observation(
        "stack", REF_C, 1, ts=100.0, session_id="s1", raw_name="OcrMonC"
    )
    app.ocr_store.record_observation(
        "stack", REF_C, 1, ts=101.0, session_id="s2", raw_name="OcrMonC"
    )
    app.ocr_store.record_observation(
        "stack", REF_ABSENT, 4, ts=100.0, session_id="s1", raw_name="OcrMonAbsent"
    )
    return app


def test_stack_reconcile_open_includes_ocr_prefill_and_dialog_applies_safe_rows_only(
    temp_data_dir, qapp
):
    from havvframe.ui.stack_reconcile_dialog import StackReconcileDialog

    app = _observed_app(temp_data_dir)
    try:
        opened = app.stack_reconcile_open()
        assert opened["ok"] is True
        assert opened["ocr_prefill"] == {REF_A: 9}
        assert opened["ocr_conflicts"] == [REF_B]
        assert opened["ocr_summary"]["changed_count"] == 1
        assert opened["ocr_summary"]["conflict_count"] == 1
        assert opened["ocr_summary"]["total"] == 4
        assert opened["ocr_summary"]["absent_count"] == 1

        dlg = StackReconcileDialog(app)
        try:
            assert dlg._row_info[REF_A]["spin"].value() == 9  # prefilled
            assert dlg._row_info[REF_A]["dirty"] is False  # prefill is not a manual edit
            assert dlg._row_info[REF_B]["spin"].value() == 5  # conflict left untouched
            assert dlg._row_info[REF_C]["spin"].value() == 1  # unchanged untouched
            assert REF_ABSENT not in dlg._row_info  # absent never added
            assert dlg._table.rowCount() == 3
            assert dlg._targets() == {REF_A: 9, REF_B: 5, REF_C: 1}
            assert "OCR-наблюдения подставлены: 1 (спорных 1 — не подставлены)" in (
                dlg._scan_label.text()
            )
            assert "Применить" in dlg._scan_label.text()
            assert app.ocr_store.observations("stack")  # still there; nothing committed
            assert app.ledger.state()["stack"] == {REF_A: 2, REF_B: 5, REF_C: 1}
            assert dlg._conflict is False
        finally:
            dlg.reject()
            dlg.deleteLater()
            qapp.processEvents()
    finally:
        app.shutdown()


def test_dialog_ocr_prefill_does_not_overwrite_dirty_manual_edit_on_refresh(
    temp_data_dir, qapp
):
    from havvframe.ui.stack_reconcile_dialog import StackReconcileDialog

    app = _observed_app(temp_data_dir)
    try:
        dlg = StackReconcileDialog(app)
        try:
            assert dlg._row_info[REF_A]["spin"].value() == 9
            dlg._row_info[REF_A]["spin"].setValue(4)  # manual edit -> dirty
            assert dlg._row_info[REF_A]["dirty"] is True
            dlg._refresh_current_token()  # re-reads store + payload with ocr_prefill
            qapp.processEvents()
            assert dlg._row_info[REF_A]["spin"].value() == 4
            assert dlg._row_info[REF_A]["dirty"] is True
            assert dlg._row_info[REF_B]["spin"].value() == 5
        finally:
            dlg.reject()
            dlg.deleteLater()
            qapp.processEvents()
    finally:
        app.shutdown()


def test_dialog_ocr_prefill_status_clears_on_refresh_to_zero(temp_data_dir, qapp):
    from havvframe.ui.stack_reconcile_dialog import StackReconcileDialog

    app = _observed_app(temp_data_dir)
    try:
        dlg = StackReconcileDialog(app)
        try:
            assert "OCR-наблюдения подставлены: 1" in dlg._scan_label.text()
            assert dlg._scan_label.toolTip()
            app.ocr_store.clear(section="stack")
            dlg._refresh_current_token()
            qapp.processEvents()
            assert dlg._scan_label.text() == ""
            assert dlg._scan_label.toolTip() == ""
            assert dlg._row_info[REF_A]["spin"].value() == 9  # draft is kept
        finally:
            dlg.reject()
            dlg.deleteLater()
            qapp.processEvents()
    finally:
        app.shutdown()


def test_stack_reconcile_open_reads_observation_summary_once(temp_data_dir, qapp):
    app = _observed_app(temp_data_dir)
    try:
        calls: list[int] = []
        original_summary = app.ocr_store.summary

        def counting_summary(*args, **kwargs):
            calls.append(1)
            return original_summary(*args, **kwargs)

        def forbidden_prefill(*_args, **_kwargs):
            raise AssertionError("prefill_targets must not be called separately")

        app.ocr_store.summary = counting_summary
        app.ocr_store.prefill_targets = forbidden_prefill
        opened = app.stack_reconcile_open()
        assert opened["ok"] is True
        assert opened["ocr_prefill"] == {REF_A: 9}
        assert len(calls) == 1
    finally:
        app.shutdown()


def test_commit_confirms_only_changed_refs_and_keeps_unresolved_conflict(
    temp_data_dir, qapp
):
    app = _observed_app(temp_data_dir)
    try:
        opened = app.stack_reconcile_open()
        token = opened["token"]
        # A gets the OCR prefill (2 -> 9); B conflict left at current value 5;
        # C is unchanged (1 -> 1).  Only A is an accepted changed target.
        result = app.stack_reconcile_commit(token, {REF_A: 9, REF_B: 5, REF_C: 1})
        assert result["ok"] is True and result["changed_count"] == 1
        rows = {r["ref"]: r for r in app.ocr_store.observations("stack")}
        assert rows[REF_A]["qty"] == 9 and rows[REF_A]["conflict"] == 0
        assert rows[REF_A]["seen_count"] == 1 and rows[REF_A]["alt_qty"] is None
        assert rows[REF_B]["qty"] == 6 and rows[REF_B]["alt_qty"] == 7
        assert rows[REF_B]["conflict"] == 1  # unresolved conflict not silently confirmed
        assert rows[REF_C]["seen_count"] == 2  # unchanged ref not confirmed
        assert rows[REF_ABSENT]["qty"] == 4  # absent observation untouched
        status = app.ocr_monitor_status()
        assert status["changed_count"] == 0
        assert status["conflict_count"] == 1
    finally:
        app.shutdown()


def test_commit_clears_a_conflict_when_user_applies_a_changed_target(
    temp_data_dir, qapp
):
    app = _observed_app(temp_data_dir)
    try:
        opened = app.stack_reconcile_open()
        token = opened["token"]
        result = app.stack_reconcile_commit(token, {REF_A: 9, REF_B: 7, REF_C: 1})
        assert result["ok"] is True and result["changed_count"] == 2
        rows = {r["ref"]: r for r in app.ocr_store.observations("stack")}
        assert rows[REF_A]["qty"] == 9 and rows[REF_A]["conflict"] == 0
        assert rows[REF_B]["qty"] == 7 and rows[REF_B]["conflict"] == 0
        assert rows[REF_B]["alt_qty"] is None and rows[REF_B]["alt_count"] == 0
        assert rows[REF_C]["seen_count"] == 2  # unchanged ref still not confirmed
        status = app.ocr_monitor_status()
        assert status["changed_count"] == 0
        assert status["conflict_count"] == 0
    finally:
        app.shutdown()


# --------------------------------------------------------------------------- stage 21: auto-apply
def test_auto_apply_after_two_announced_sessions_updates_ledger_confirms_and_notifies(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2})
    created = _install_idle_worker(monkeypatch)
    notices: list[str] = []
    summaries: list[dict] = []
    changed: list[object] = []
    app.notice.connect(notices.append)
    app.ocr_monitor_summary.connect(summaries.append)
    app.inventory_changed.connect(changed.append)
    try:
        _record_session(app, {REF_A: 9})
        assert len(created) == 1
        assert app.ledger.state()["stack"] == {REF_A: 2}
        assert app.ocr_monitor_status()["last_auto_applied"] == 0
        assert "изменений 1, спорных 0" in app.ocr_monitor_status()["last_summary"]
        # One session is never enough, even though the summary already shows it.
        assert app.ocr_store.observations("stack")[0]["seen_sessions"] == 1

        _open_monitor(app)
        sid2 = str(app.ocr_monitor_status()["session_id"])
        assert sid2 and sid2 != app.ocr_store.observations("stack")[0]["last_session"]
        app.ocr_store.record_observation(
            "stack", REF_A, 9, session_id=sid2, raw_name="engine"
        )
        before_token = app.ledger.stack_reconcile_token()
        assert len(created) == 2
        changed.clear()
        _close_monitor(app)

        assert app.ledger.state()["stack"] == {REF_A: 9}
        assert changed, "normal stack reconcile refreshes the live inventory view"
        status = app.ocr_monitor_status()
        assert status["last_auto_applied"] == 1
        assert status["last_auto_targets"] == {REF_A: 9}
        assert status["last_auto_revision"] == before_token["revision"] + 1
        assert status["changed_count"] == 0 and status["conflict_count"] == 0
        assert status["last_summary"].startswith("OCR-инвентарь: авто-обновлено 1 строк")
        assert notices[-1] == status["last_summary"]
        assert summaries[-1]["text"] == status["last_summary"]
        assert summaries[-1]["auto_applied"] == 1

        row = app.ocr_store.observations("stack")[0]
        assert row["qty"] == 9 and row["conflict"] == 0
        assert row["seen_sessions"] == 1 and row["seen_count"] == 1
        assert row["alt_qty"] is None and row["last_session"] == ""
        event = app.db.query_one(
            "SELECT * FROM ledger_events WHERE section='stack' AND ref=? "
            "ORDER BY id DESC LIMIT 1",
            (REF_A,),
        )
        assert event["delta"] == 7 and event["detail"] == "OCR-монитор (авто)"
        assert event["resolved"] == 1
        confirmation = app.ledger.stack_reconcile_status()
        assert confirmation["changed_count"] == 1
        assert confirmation["revision"] == before_token["revision"] + 1

        opened = app.stack_reconcile_open()
        assert opened is not None and opened["ok"] is True
        assert opened["ocr_prefill"] == {}
        assert opened["ocr_conflicts"] == []
        assert opened["ocr_summary"]["changed_count"] == 0
        assert app.ledger.state()["stack"] == {REF_A: 9}
    finally:
        app.shutdown()


def test_auto_apply_disabled_keeps_ledger_unchanged_and_manual_prefill_works(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True, auto_apply=False)
    _seed(app, {REF_A: 2})
    _install_idle_worker(monkeypatch)
    notices: list[str] = []
    app.notice.connect(notices.append)
    try:
        assert app.ocr_auto_apply_enabled() is False
        _record_session(app, {REF_A: 9})
        last_sid = _record_session(app, {REF_A: 9})
        assert app.ledger.state()["stack"] == {REF_A: 2}
        status = app.ocr_monitor_status()
        assert status["last_auto_applied"] == 0
        assert status["last_auto_targets"] == {}
        assert "изменений 1, спорных 0" in status["last_summary"]
        row = app.ocr_store.observations("stack")[0]
        assert row["qty"] == 9 and row["conflict"] == 0
        assert row["seen_sessions"] == 2 and row["last_session"] == last_sid
        assert notices[-1] == status["last_summary"]

        opened = app.stack_reconcile_open()
        assert opened is not None and opened["ok"] is True
        assert opened["ocr_prefill"] == {REF_A: 9}
        result = app.stack_reconcile_commit(opened["token"], {REF_A: 9})
        assert result["ok"] is True and result["changed_count"] == 1
        assert app.ledger.state()["stack"] == {REF_A: 9}
    finally:
        app.shutdown()


def test_auto_apply_skips_ambiguous_conflict_and_implausible_outlier(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 3, REF_B: 2})
    _install_idle_worker(monkeypatch)
    try:
        # Both A values have two old sessions each -> ambiguous conflict.
        app.ocr_store.record_observation("stack", REF_A, 5, session_id="seed-s1")
        app.ocr_store.record_observation("stack", REF_A, 5, session_id="seed-s2")
        app.ocr_store.record_observation("stack", REF_A, 7, session_id="seed-s1")
        app.ocr_store.record_observation("stack", REF_A, 7, session_id="seed-s2")
        # B is clean and two-session, but 2 -> 201 is OCR-like noise.
        app.ocr_store.record_observation("stack", REF_B, 201, session_id="seed-s1")
        app.ocr_store.record_observation("stack", REF_B, 201, session_id="seed-s2")
        row_a = next(
            r for r in app.ocr_store.observations("stack") if r["ref"] == REF_A
        )
        assert row_a["conflict"] == 1
        assert row_a["seen_sessions"] == 2 and row_a["alt_sessions"] == 2

        # The ending session observes A's primary again (row-level last_session
        # is fresh, but the row stays a conflict) and B again (so B is clean
        # and fresh, while its 2 -> 201 outlier is still implausible).
        _open_monitor(app)
        ending_sid = str(app.ocr_monitor_status()["session_id"])
        app.ocr_store.record_observation("stack", REF_A, 5, session_id=ending_sid)
        app.ocr_store.record_observation("stack", REF_B, 201, session_id=ending_sid)
        _close_monitor(app)

        assert app.ledger.state()["stack"] == {REF_A: 3, REF_B: 2}
        status = app.ocr_monitor_status()
        assert status["last_auto_applied"] == 0
        assert status["last_auto_targets"] == {}
        assert status["changed_count"] == 1 and status["conflict_count"] == 1
        assert "изменений 1, спорных 1" in status["last_summary"]
        rows = {r["ref"]: r for r in app.ocr_store.observations("stack")}
        assert rows[REF_A]["conflict"] == 1
        assert rows[REF_A]["qty"] == 5 and rows[REF_A]["alt_qty"] == 7
        assert rows[REF_A]["seen_sessions"] == 3 and rows[REF_A]["alt_sessions"] == 2
        assert rows[REF_A]["last_session"] == ending_sid
        assert rows[REF_B]["conflict"] == 0 and rows[REF_B]["seen_sessions"] == 3
        assert rows[REF_B]["last_session"] == ending_sid
        assert rows[REF_B]["qty"] == 201
    finally:
        app.shutdown()


def test_auto_apply_ignores_old_two_session_row_on_fresh_unrelated_close(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2})
    _install_idle_worker(monkeypatch)
    try:
        app.ocr_store.record_observation("stack", REF_A, 9, session_id="seed-s1")
        app.ocr_store.record_observation("stack", REF_A, 9, session_id="seed-s2")
        ending_sid = _record_session(app, {})
        assert ending_sid and ending_sid != "seed-s2"

        assert app.ledger.state()["stack"] == {REF_A: 2}
        assert app.ocr_monitor_status()["last_auto_applied"] == 0
        row = app.ocr_store.observations("stack")[0]
        assert row["qty"] == 9 and row["conflict"] == 0
        assert row["seen_sessions"] == 2 and row["last_session"] == "seed-s2"
        # Old reliable observations stay available to the manual reconcile flow.
        opened = app.stack_reconcile_open()
        assert opened is not None and opened["ok"] is True
        assert opened["ocr_prefill"] == {REF_A: 9}
    finally:
        app.shutdown()


def test_auto_apply_applies_fresh_clean_row_observed_in_ending_session(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2})
    _install_idle_worker(monkeypatch)
    try:
        first_sid = _record_session(app, {REF_A: 9})
        assert app.ledger.state()["stack"] == {REF_A: 2}  # one session is not enough
        assert app.ocr_store.observations("stack")[0]["last_session"] == first_sid

        ending_sid = _record_session(app, {REF_A: 9})
        assert ending_sid and ending_sid != first_sid
        assert app.ledger.state()["stack"] == {REF_A: 9}
        status = app.ocr_monitor_status()
        assert status["last_auto_applied"] == 1
        assert status["last_auto_targets"] == {REF_A: 9}
        row = app.ocr_store.observations("stack")[0]
        assert row["qty"] == 9 and row["conflict"] == 0
        assert row["seen_sessions"] == 1 and row["last_session"] == ""
    finally:
        app.shutdown()


def test_auto_apply_does_not_apply_a_fresh_conflict_row(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 3})
    _install_idle_worker(monkeypatch)
    try:
        # Two old primary sessions make the primary candidate pass the session
        # threshold; the ending session observes both primary and alternate.
        app.ocr_store.record_observation("stack", REF_A, 5, session_id="seed-s1")
        app.ocr_store.record_observation("stack", REF_A, 5, session_id="seed-s2")
        _open_monitor(app)
        ending_sid = str(app.ocr_monitor_status()["session_id"])
        app.ocr_store.record_observation("stack", REF_A, 5, session_id=ending_sid)
        app.ocr_store.record_observation("stack", REF_A, 7, session_id=ending_sid)
        _close_monitor(app)

        assert app.ledger.state()["stack"] == {REF_A: 3}
        assert app.ocr_monitor_status()["last_auto_applied"] == 0
        row = app.ocr_store.observations("stack")[0]
        assert row["conflict"] == 1 and row["qty"] == 5 and row["alt_qty"] == 7
        assert row["seen_sessions"] == 3 and row["alt_sessions"] == 1
        assert row["last_session"] == ending_sid
        # The conflict remains visible to and confirmable from manual reconcile.
        opened = app.stack_reconcile_open()
        assert opened is not None and opened["ok"] is True
        assert opened["ocr_prefill"] == {}
        assert opened["ocr_conflicts"] == [REF_A]
        result = app.stack_reconcile_commit(opened["token"], {REF_A: 5})
        assert result["ok"] is True and result["changed_count"] == 1
        assert app.ledger.state()["stack"] == {REF_A: 5}
        row = app.ocr_store.observations("stack")[0]
        assert row["qty"] == 5 and row["conflict"] == 0
        assert row["alt_qty"] is None and row["last_session"] == ""
    finally:
        app.shutdown()


def test_auto_apply_ignores_old_primary_refreshed_only_by_current_alt(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 3})
    _install_idle_worker(monkeypatch)
    try:
        app.ocr_store.record_observation("stack", REF_A, 5, session_id="seed-s1")
        app.ocr_store.record_observation("stack", REF_A, 5, session_id="seed-s2")
        _open_monitor(app)
        ending_sid = str(app.ocr_monitor_status()["session_id"])
        app.ocr_store.record_observation("stack", REF_A, 7, session_id=ending_sid)
        _close_monitor(app)

        assert app.ledger.state()["stack"] == {REF_A: 3}
        assert app.ocr_monitor_status()["last_auto_applied"] == 0
        row = app.ocr_store.observations("stack")[0]
        assert row["conflict"] == 1 and row["qty"] == 5 and row["alt_qty"] == 7
        assert row["seen_sessions"] == 2 and row["alt_sessions"] == 1
        # Row-level last_session is current only because of the alternate.
        assert row["last_session"] == ending_sid
        opened = app.stack_reconcile_open()
        assert opened is not None and opened["ok"] is True
        assert opened["ocr_prefill"] == {}
        assert opened["ocr_conflicts"] == [REF_A]
    finally:
        app.shutdown()


def test_auto_apply_defers_when_manual_stack_reconcile_session_is_open(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2})
    _install_idle_worker(monkeypatch)
    try:
        _record_session(app, {REF_A: 9})
        _open_monitor(app)
        sid2 = str(app.ocr_monitor_status()["session_id"])
        app.ocr_store.record_observation(
            "stack", REF_A, 9, session_id=sid2, raw_name="engine"
        )
        opened = app.stack_reconcile_open()
        assert opened is not None and opened["ok"] is True
        assert opened["ocr_prefill"] == {REF_A: 9}
        manual_sid = app._stack_reconcile_session
        assert manual_sid

        _close_monitor(app)
        assert app._stack_reconcile_session == manual_sid  # auto path never consumed it
        assert app.ledger.state()["stack"] == {REF_A: 2}
        assert app.ocr_monitor_status()["last_auto_applied"] == 0
        row = app.ocr_store.observations("stack")[0]
        assert row["qty"] == 9 and row["conflict"] == 0
        assert row["seen_sessions"] == 2

        result = app.stack_reconcile_commit(opened["token"], {REF_A: 9})
        assert result["ok"] is True and result["changed_count"] == 1
        assert app.ledger.state()["stack"] == {REF_A: 9}
        assert app.ocr_monitor_status()["conflict_count"] == 0
        assert app.ocr_store.observations("stack")[0]["qty"] == 9
    finally:
        app.shutdown()


def test_auto_apply_stale_token_conflict_leaves_observations_unconfirmed(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2, REF_B: 5})
    _install_idle_worker(monkeypatch)
    try:
        _record_session(app, {REF_A: 9})
        original = app.ocr_store.auto_apply_targets
        raced = {"done": False}
        conflicts: list[str] = []
        real_reconcile = app.ledger.reconcile_stack

        def recording_reconcile(*args, **kwargs):
            try:
                return real_reconcile(*args, **kwargs)
            except StackReconcileConflict as exc:
                conflicts.append(str(exc))
                raise

        monkeypatch.setattr(app.ledger, "reconcile_stack", recording_reconcile)

        def racing_targets(rows, **kwargs):
            targets = original(rows, **kwargs)
            assert targets == {REF_A: 9}
            if not raced["done"]:
                raced["done"] = True
                # Simulate another writer changing the book after the token read.
                snap = InventorySnapshot()
                snap.stacks = {REF_A: 2, REF_B: 6}
                snap.platinum = 1
                app.ledger.apply_snapshot(snap, "race", ts=20.0)
            return targets

        monkeypatch.setattr(app.ocr_store, "auto_apply_targets", racing_targets)
        _open_monitor(app)
        sid2 = str(app.ocr_monitor_status()["session_id"])
        app.ocr_store.record_observation(
            "stack", REF_A, 9, session_id=sid2, raw_name="engine"
        )
        before = app.ocr_store.observations("stack")
        _close_monitor(app)

        assert raced["done"] is True
        assert conflicts, "the stale token must fail the optimistic check"
        assert app.ledger.state()["stack"] == {REF_A: 2, REF_B: 6}
        status = app.ocr_monitor_status()
        assert status["last_auto_applied"] == 0
        assert status["last_auto_targets"] == {}
        assert "изменений 1, спорных 0" in status["last_summary"]
        after = app.ocr_store.observations("stack")
        assert after[0]["qty"] == 9 and after[0]["conflict"] == 0
        assert after[0]["seen_sessions"] == 2
        assert after[0]["first_seen"] == before[0]["first_seen"]
        assert after[0]["last_seen"] == before[0]["last_seen"]
    finally:
        app.shutdown()


def test_auto_apply_ledger_error_is_swallowed_and_keeps_observations(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2})
    _install_idle_worker(monkeypatch)
    try:
        _record_session(app, {REF_A: 9})

        def boom(*_args, **_kwargs):
            raise RuntimeError("ledger offline")

        monkeypatch.setattr(app.ledger, "reconcile_stack", boom)
        _open_monitor(app)
        sid2 = str(app.ocr_monitor_status()["session_id"])
        app.ocr_store.record_observation(
            "stack", REF_A, 9, session_id=sid2, raw_name="engine"
        )
        before = app.ocr_store.observations("stack")
        _close_monitor(app)

        assert app.ledger.state()["stack"] == {REF_A: 2}
        status = app.ocr_monitor_status()
        assert status["last_auto_applied"] == 0
        assert "изменений 1, спорных 0" in status["last_summary"]
        after = app.ocr_store.observations("stack")
        assert after[0]["qty"] == 9 and after[0]["conflict"] == 0
        assert after[0]["seen_sessions"] == 2
        assert after[0]["last_seen"] == before[0]["last_seen"]
    finally:
        app.shutdown()


@pytest.mark.parametrize("action", ["reset", "disable", "mode"])
def test_auto_apply_never_runs_on_silent_session_stops(
    temp_data_dir, qapp, monkeypatch, action
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2})
    created = _install_idle_worker(monkeypatch)
    notices: list[str] = []
    app.notice.connect(notices.append)
    try:
        # Eligible observations are already accumulated before the silent stop.
        app.ocr_store.record_observation("stack", REF_A, 9, session_id="seed-s1")
        app.ocr_store.record_observation("stack", REF_A, 9, session_id="seed-s2")
        _open_monitor(app)
        assert len(created) == 1 and app._ocr_monitor_active is True
        if action == "reset":
            app._handle_ocr_monitor_ee_event(EELogEvent("reset", "rotated"))
        elif action == "disable":
            app.set_ocr_auto_monitor_enabled(False)
        else:
            app.set_inventory_mode("alecaframe")
        assert app._ocr_monitor_active is False
        assert app.ledger.state()["stack"] == {REF_A: 2}
        assert app.ocr_monitor_status()["last_auto_applied"] == 0
        row = app.ocr_store.observations("stack")[0]
        assert row["qty"] == 9 and row["conflict"] == 0
        assert row["seen_sessions"] == 2
        assert not any("авто-обновлено" in n for n in notices)
    finally:
        app.shutdown()


def test_auto_apply_partial_result_reports_remaining_conflicts(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2, REF_B: 3})
    _install_idle_worker(monkeypatch)
    notices: list[str] = []
    app.notice.connect(notices.append)
    try:
        # A is clean with old history and a fresh observation in the ending
        # session; both B values have two old sessions and B's primary is seen
        # again in the ending session (the fresh conflict must stay untouched).
        app.ocr_store.record_observation("stack", REF_A, 9, session_id="seed-s1")
        app.ocr_store.record_observation("stack", REF_A, 9, session_id="seed-s2")
        app.ocr_store.record_observation("stack", REF_B, 5, session_id="seed-s1")
        app.ocr_store.record_observation("stack", REF_B, 5, session_id="seed-s2")
        app.ocr_store.record_observation("stack", REF_B, 7, session_id="seed-s1")
        app.ocr_store.record_observation("stack", REF_B, 7, session_id="seed-s2")
        row_b = next(
            r for r in app.ocr_store.observations("stack") if r["ref"] == REF_B
        )
        assert row_b["conflict"] == 1
        assert row_b["seen_sessions"] == 2 and row_b["alt_sessions"] == 2

        _open_monitor(app)
        ending_sid = str(app.ocr_monitor_status()["session_id"])
        app.ocr_store.record_observation("stack", REF_A, 9, session_id=ending_sid)
        app.ocr_store.record_observation("stack", REF_B, 5, session_id=ending_sid)
        _close_monitor(app)

        assert app.ledger.state()["stack"] == {REF_A: 9, REF_B: 3}
        status = app.ocr_monitor_status()
        assert status["last_auto_applied"] == 1
        assert status["last_auto_targets"] == {REF_A: 9}
        assert status["changed_count"] == 0 and status["conflict_count"] == 1
        assert status["last_summary"] == (
            "OCR-инвентарь: авто-обновлено 1 строк; осталось изменений 0, "
            "спорных 1 — «Сверить стеки»."
        )
        assert notices[-1] == status["last_summary"]
        rows = {r["ref"]: r for r in app.ocr_store.observations("stack")}
        assert rows[REF_A]["qty"] == 9 and rows[REF_A]["conflict"] == 0
        assert rows[REF_A]["seen_sessions"] == 1
        assert rows[REF_B]["conflict"] == 1
        assert rows[REF_B]["qty"] == 5 and rows[REF_B]["alt_qty"] == 7
    finally:
        app.shutdown()


def test_ocr_auto_apply_config_default_getter_setter_and_persistence(temp_data_dir, tmp_path):
    assert AppConfig().ocr_auto_apply is True
    app = _app(temp_data_dir, monitor=False)
    try:
        assert app.ocr_auto_apply_enabled() is True
        assert app.config.ocr_auto_apply is True
        app.set_ocr_auto_apply_enabled(False)
        assert app.ocr_auto_apply_enabled() is False
        assert app.config.ocr_auto_apply is False
        assert load_config().ocr_auto_apply is False
        app.set_ocr_auto_apply_enabled(False)  # idempotent
        app.set_ocr_auto_apply_enabled(True)
        assert app.ocr_auto_apply_enabled() is True
        assert load_config().ocr_auto_apply is True
        assert app.ocr_monitor_status()["auto_apply"] is True
    finally:
        app.shutdown()

    # Old config without the key -> default ON; strings are coerced; invalid -> ON.
    path = tmp_path / "old.json"
    path.write_text('{"inventory_mode": "alecaframe"}', encoding="utf-8")
    assert load_config(path).ocr_auto_apply is True
    path.write_text('{"ocr_auto_apply": "off"}', encoding="utf-8")
    assert load_config(path).ocr_auto_apply is False
    path.write_text('{"ocr_auto_apply": "maybe"}', encoding="utf-8")
    assert load_config(path).ocr_auto_apply is True
    cfg = AppConfig(ocr_auto_apply=False)
    save_config(cfg, path)
    assert load_config(path).ocr_auto_apply is False


def test_settings_ocr_auto_apply_checkbox_syncs_default_and_is_gated(
    temp_data_dir, qapp
):
    from havvframe.ui.pages_misc import SettingsPage

    app = _app(temp_data_dir, monitor=True, mode="ledgerx")
    widget = SettingsPage(app, None)
    widget.resize(1000, 800)
    widget.show()
    widget.set_tab("ledger")
    qapp.processEvents()
    try:
        cb = widget._ocr_auto_apply_cb
        assert cb.isChecked() is True  # default ON
        assert cb.isEnabled() is True
        tip = cb.toolTip().casefold()
        assert "двух" in tip and "сесси" in tip and "сверить стеки" in tip
        assert "3" in tip and "10" in tip

        cb.setChecked(False)
        qapp.processEvents()
        assert app.ocr_auto_apply_enabled() is False
        assert app.config.ocr_auto_apply is False
        assert load_config().ocr_auto_apply is False

        app.set_ocr_auto_apply_enabled(True)
        widget.sync_from_config()
        qapp.processEvents()
        assert cb.isChecked() is True

        app.set_ocr_auto_monitor_enabled(False)
        widget.sync_from_config()
        qapp.processEvents()
        assert cb.isEnabled() is False
        assert "монитор" in widget._ocr_auto_apply_hint.text().casefold()
        assert cb.isChecked() is True  # the stored preference is not lost

        app.set_ocr_auto_monitor_enabled(True)
        app.set_inventory_mode("alecaframe")
        widget.sync_from_config()
        qapp.processEvents()
        assert cb.isEnabled() is False
        assert "LedgerX" in widget._ocr_auto_apply_hint.text()
        app.set_inventory_mode("ledgerx")
        widget.sync_from_config()
        qapp.processEvents()
        assert cb.isEnabled() is True
        assert widget._ocr_auto_apply_hint.text() == ""
    finally:
        widget.hide()
        widget.deleteLater()
        qapp.processEvents()
        app.shutdown()


# --------------------------------------------------------------------------- unknown/ambiguous OCR queue
def _unknown_scan_cell(text: str, status: str = "unknown", **extra) -> ScannedCell:
    return ScannedCell(
        index=extra.pop("index", 0),
        box=(0, 0, 10, 10),
        status=status,
        text=text,
        name=extra.pop("name", ""),
        **extra,
    )


def _unknown_only_result(cells) -> InventoryScanResult:
    cells = tuple(cells)
    return InventoryScanResult(
        cells=cells,
        suggestions=(),
        summary={
            "scanned": len(cells),
            "empty": 0,
            "matched": 0,
            "ambiguous": sum(1 for c in cells if c.status == "ambiguous"),
            "unknown": sum(1 for c in cells if c.status == "unknown"),
            "no_qty": 0,
            "error": 0,
        },
        conflicts=(),
    )


def test_monitor_records_unknown_and_ambiguous_texts_without_observations(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    _seed(app, {REF_A: 2})
    _install_idle_worker(monkeypatch)
    try:
        _open_monitor(app)
        token = app.ocr_monitor_status()["token"]
        result = _unknown_only_result(
            [
                _unknown_scan_cell("Новый чертёж", "unknown", name="Новый чертёж"),
                _unknown_scan_cell(
                    "Непонятный предмет",
                    "ambiguous",
                    name="Непонятный предмет",
                    alternatives=(("ref:x", 80.0),),
                ),
                _unknown_scan_cell("12345", "unknown"),
                _unknown_scan_cell("аб", "unknown"),
            ]
        )
        app._handle_ocr_monitor_frame(token, result)
        qapp.processEvents()
        rows = app.ocr_store.unknowns("stack")
        assert {r["raw_text"] for r in rows} == {
            "Новый чертёж",
            "Непонятный предмет",
        }
        assert {r["status"] for r in rows} == {"unknown", "ambiguous"}
        # Unknown/ambiguous text is a hint only: no observation, no ledger write.
        assert app.ocr_store.observations("stack") == []
        assert app.ledger.state()["stack"] == {REF_A: 2}
        live = app.ocr_monitor_status()
        assert live["unknown_count"] == 2
        assert app._ocr_monitor_status["unknown_count"] == 2
        assert "нераспознанных OCR-текстов: 2" not in live["last_summary"]
        app._handle_ocr_monitor_frame(token, result)
        assert app.ocr_store.unknown_count("stack") == 2
        assert all(r["seen_count"] == 2 for r in app.ocr_store.unknowns("stack"))

        opened = app.stack_reconcile_open()
        try:
            assert opened["ok"] is True
            unknowns = opened["ocr_unknowns"]
            assert len(unknowns) == 2
            by_text = {u["raw_text"]: u for u in unknowns}
            assert by_text["Новый чертёж"]["status"] == "unknown"
            assert by_text["Новый чертёж"]["seen_count"] == 2
            assert by_text["Непонятный предмет"]["status"] == "ambiguous"
            assert opened["ocr_new_items"] == []
            assert opened["ocr_prefill"] == {}
        finally:
            app.stack_reconcile_close(opened["session_id"])
        _close_monitor(app)
        closed = app.ocr_monitor_status()
        assert "нераспознанных OCR-текстов: 2" in closed["last_summary"]
        assert "Сверить стеки" in closed["last_summary"]
        assert closed["new_count"] == 0
        assert app.ledger.state()["stack"] == {REF_A: 2}
        assert app.ocr_store.observations("stack") == []
    finally:
        app.shutdown()


def test_dialog_unknown_chip_uses_registry_search_and_commit_removes_mapped_hint(
    temp_data_dir, qapp
):
    from PySide6.QtCore import Qt

    from havvframe.ui.stack_reconcile_dialog import StackReconcileDialog

    app = _app(temp_data_dir)
    _seed(app, {REF_A: 2})
    try:
        app.ocr_store.record_unknown_cells(
            [{"status": "ambiguous", "text": "Морфиды", "name": "Морфиды"}],
            section="stack",
            ts=100.0,
            session_id="s1",
        )
        dlg = StackReconcileDialog(app)
        try:
            assert dlg._ocr_unknown_list.count() == 1
            assert not dlg._ocr_unknown_title.isHidden()
            assert "OCR не распознал" in dlg._ocr_unknown_title.text()
            item = dlg._ocr_unknown_list.item(0)
            assert "Морфиды" in item.text() and "неоднозначно" in item.text()
            assert "OCR не распознал" in dlg._counters_label.text()
            rows_before = dlg._table.rowCount()
            ledger_before = dict(app.ledger.state()["stack"])

            dlg._on_unknown_clicked(item)
            qapp.processEvents()
            assert dlg._catalog_edit.text() == "Морфиды"
            assert dlg._catalog_list.count() > 0
            first = dlg._catalog_list.item(0)
            data = first.data(Qt.ItemDataRole.UserRole)
            assert isinstance(data, dict) and data.get("ref")
            ref = str(data["ref"])
            # The real registry-aware search found the item; nothing was added yet.
            assert dlg._table.rowCount() == rows_before
            assert ref not in dlg._row_info
            assert app.ledger.state()["stack"] == ledger_before
            assert app.ocr_store.unknown_count("stack") == 1

            dlg._add_selected()
            assert ref in dlg._draft_added
            assert ref in dlg._row_info and dlg._row_info[ref]["spin"].value() == 0
            assert app.ledger.state()["stack"] == ledger_before
            assert app.ocr_store.unknown_count("stack") == 1  # still needs «Применить»
            dlg._row_info[ref]["spin"].setValue(7)
            dlg._submit()
            qapp.processEvents()
            assert app.ledger.state()["stack"] == {**ledger_before, ref: 7}
            assert app.ocr_store.unknown_count("stack") == 0
            assert dlg._ocr_unknowns == []
        finally:
            if dlg._token is not None:
                dlg.reject()
            dlg.deleteLater()
            qapp.processEvents()
    finally:
        app.shutdown()


def test_manual_scan_records_unknown_queue_without_observations(
    temp_data_dir, qapp
):
    app = _app(temp_data_dir)
    _seed(app, {REF_A: 2})
    try:
        app._inventory_scan_token = 7
        result = _unknown_only_result(
            [
                _unknown_scan_cell("Новый предмет", "unknown", name="Новый предмет"),
                _unknown_scan_cell(
                    "Спорный предмет", "ambiguous", name="Спорный предмет"
                ),
                _unknown_scan_cell("123456", "unknown"),
                _unknown_scan_cell("???", "unknown"),
            ]
        )
        app._handle_inventory_stack_scan_done(7, result)
        qapp.processEvents()
        rows = app.ocr_store.unknowns("stack")
        assert {r["raw_text"] for r in rows} == {"Новый предмет", "Спорный предмет"}
        assert {r["status"] for r in rows} == {"unknown", "ambiguous"}
        assert app.ocr_store.observations("stack") == []
        assert app.ledger.state()["stack"] == {REF_A: 2}
        opened = app.stack_reconcile_open()
        try:
            assert {u["raw_text"] for u in opened["ocr_unknowns"]} == {
                "Новый предмет",
                "Спорный предмет",
            }
        finally:
            app.stack_reconcile_close(opened["session_id"])
        # A stale manual-scan result must not touch the queue.
        app._handle_inventory_stack_scan_done(6, result)
        assert app.ocr_store.unknown_count("stack") == 2
    finally:
        app.shutdown()


def test_monitor_status_label_mentions_unrecognized_count():
    from havvframe.ui.pages_inventory import InventoryPage

    base = {
        "active": False,
        "kind": "stack",
        "last_summary": "OCR-инвентарь: новых изменений нет.",
        "enabled": True,
    }
    assert InventoryPage._ocr_monitor_label_text(base) == (
        "OCR-инвентарь: новых изменений нет"
    )
    text = InventoryPage._ocr_monitor_label_text(dict(base, unknown_count=2))
    assert "нераспознанных OCR-текстов: 2" in text
    assert "Сверить стеки" in text
    active = {"active": True, "kind": "stack", "unknown_count": 1}
    assert InventoryPage._ocr_monitor_label_text(active) == (
        "OCR-инвентарь: идёт наблюдение…; нераспознанных OCR-текстов: 1"
    )


def test_relic_stop_does_not_hide_new_stack_unknown_count(temp_data_dir, qapp):
    from havvframe.ui.pages_inventory import InventoryPage

    app = _app(temp_data_dir)
    _seed(app, {REF_A: 2})
    try:
        # State after a finished relic session: kind stays "relic" but no
        # relic session is active anymore.  A later manual stack scan adds a tip.
        app._ocr_monitor_kind = "relic"
        app._ocr_monitor_active = False
        app._ocr_monitor_status["kind"] = "relic"
        app._ocr_monitor_status["active"] = False
        app._inventory_scan_token = 11
        app._handle_inventory_stack_scan_done(
            11,
            _unknown_only_result(
                [
                    _unknown_scan_cell(
                        "Новый предмет", "unknown", name="Новый предмет"
                    )
                ]
            ),
        )
        qapp.processEvents()
        status = app.ocr_monitor_status()
        assert status["kind"] == "relic" and status["active"] is False
        assert status["unknown_count"] == 1
        label = InventoryPage._ocr_monitor_label_text(status)
        assert "нераспознанных OCR-текстов: 1" in label
        assert "Сверить стеки" in label
        # Only an actually active relic screen hides the stack-only counter.
        assert "нераспознанных" not in InventoryPage._ocr_monitor_label_text(
            dict(status, active=True, last_summary="")
        )
        # The computed summary carries the live stack queue count after a relic
        # session ended; relic summary wording itself stays stack-tip-free.
        summary = app._compute_ocr_monitor_summary()
        assert summary["unknown_count"] == 1
        assert "нераспознанных" in app._ocr_monitor_summary_text(summary, "stack")
        assert "нераспознанных" not in app._ocr_monitor_summary_text(
            summary, "relic"
        )
    finally:
        app.shutdown()


def test_commit_dismisses_only_hints_for_actually_changed_refs(
    temp_data_dir, qapp
):
    from PySide6.QtCore import Qt

    from havvframe.ui.stack_reconcile_dialog import StackReconcileDialog

    app = _app(temp_data_dir)
    _seed(app, {REF_A: 2})
    try:
        app.ocr_store.record_unknown_cells(
            [
                {"status": "ambiguous", "text": "Морфиды", "name": "Морфиды"},
                {"status": "unknown", "text": "Нейроды", "name": "Нейроды"},
            ],
            section="stack",
            ts=100.0,
            session_id="s1",
        )
        dlg = StackReconcileDialog(app)
        try:
            assert dlg._ocr_unknown_list.count() == 2

            def item_for(text: str):
                for index in range(dlg._ocr_unknown_list.count()):
                    item = dlg._ocr_unknown_list.item(index)
                    if text in item.text():
                        return item
                raise AssertionError(text)

            dlg._on_unknown_clicked(item_for("Морфиды"))
            qapp.processEvents()
            ref_changed = str(
                dlg._catalog_list.item(0)
                .data(Qt.ItemDataRole.UserRole)["ref"]
            )
            dlg._add_selected()
            dlg._row_info[ref_changed]["spin"].setValue(7)

            dlg._on_unknown_clicked(item_for("Нейроды"))
            qapp.processEvents()
            ref_left_zero = str(
                dlg._catalog_list.item(0)
                .data(Qt.ItemDataRole.UserRole)["ref"]
            )
            assert ref_left_zero != ref_changed
            dlg._add_selected()
            assert dlg._row_info[ref_left_zero]["spin"].value() == 0
            dlg._submit()
            qapp.processEvents()
            assert app.ledger.state()["stack"] == {
                REF_A: 2,
                ref_changed: 7,
            }
            remaining = app.ocr_store.unknowns("stack")
            assert {row["raw_text"] for row in remaining} == {"Нейроды"}
            assert [entry["text"] for entry in dlg._ocr_unknowns] == [
                "Нейроды"
            ]
            assert dlg._ocr_unknown_list.count() == 1
        finally:
            if dlg._token is not None:
                dlg.reject()
            dlg.deleteLater()
            qapp.processEvents()
    finally:
        app.shutdown()


def test_commit_keeps_mapped_hint_for_retry_when_dismissal_fails(
    temp_data_dir, qapp, monkeypatch
):
    from PySide6.QtCore import Qt

    from havvframe.ui.stack_reconcile_dialog import StackReconcileDialog

    app = _app(temp_data_dir)
    _seed(app, {REF_A: 2})
    try:
        app.ocr_store.record_unknown_cells(
            [{"status": "ambiguous", "text": "Морфиды", "name": "Морфиды"}],
            section="stack",
            ts=100.0,
            session_id="s1",
        )
        dlg = StackReconcileDialog(app)
        try:
            dlg._on_unknown_clicked(dlg._ocr_unknown_list.item(0))
            qapp.processEvents()
            ref = str(
                dlg._catalog_list.item(0)
                .data(Qt.ItemDataRole.UserRole)["ref"]
            )
            dlg._add_selected()
            dlg._row_info[ref]["spin"].setValue(5)
            original = app.dismiss_stack_ocr_unknowns
            monkeypatch.setattr(
                app, "dismiss_stack_ocr_unknowns", lambda _texts: 0
            )
            dlg._submit()
            qapp.processEvents()
            assert app.ledger.state()["stack"] == {REF_A: 2, ref: 5}
            # Deletion failed: the persisted hint and the mapping stay for retry.
            assert app.ocr_store.unknown_count("stack") == 1
            assert dlg._ocr_unknown_mapped
            assert [entry["text"] for entry in dlg._ocr_unknowns] == [
                "Морфиды"
            ]
            monkeypatch.setattr(app, "dismiss_stack_ocr_unknowns", original)
            assert dlg._dismiss_mapped_ocr_unknowns({ref}) is True
            assert app.ocr_store.unknown_count("stack") == 0
            assert dlg._ocr_unknowns == []
            assert dlg._ocr_unknown_mapped == {}
        finally:
            if dlg._token is not None:
                dlg.reject()
            dlg.deleteLater()
            qapp.processEvents()
    finally:
        app.shutdown()
