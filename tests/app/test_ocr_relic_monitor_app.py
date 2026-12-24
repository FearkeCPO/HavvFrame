"""Stage 20B offline tests: relic screen OCR monitor wiring + conservative tiers."""
from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

import havvframe.app as app_module
from havvframe.app import HavvFrameApp
from havvframe.core.config import AppConfig
from havvframe.core.models import InventorySnapshot
from havvframe.game.ee_log import EELogEvent, parse_ee_line
from havvframe.vision.inventory_relic_scan import RelicCandidate, default_relic_grid
from havvframe.vision.inventory_scan import (
    InventoryScanResult,
    ScanSuggestion,
    ScannedCell,
)

# Real catalog bases/tier uids (catalog is part of the shipped read-only asset).
V10_BRONZE = "/Lotus/Types/Game/Projections/T2VoidProjectionXakuPrimeDBronze"
V10_SILVER = "/Lotus/Types/Game/Projections/T2VoidProjectionXakuPrimeDSilver"
V10_GOLD = "/Lotus/Types/Game/Projections/T2VoidProjectionXakuPrimeDGold"
V10_PLATINUM = "/Lotus/Types/Game/Projections/T2VoidProjectionXakuPrimeDPlatinum"
T9_BRONZE = "/Lotus/Types/Game/Projections/T1VoidProjectionHarrowPrimeDBronze"
Y2_BRONZE = "/Lotus/Types/Game/Projections/T2VoidProjectionStyanaxPrimeBBronze"
REF_A = "/Lotus/Types/Items/MiscItems/OcrRelicMonA"
_RELIC_OPEN_LINE = "10520.000 Script [Info]: ThemedProjectionManager.lua: PopulateInventoryGrid"
_RELIC_CLOSE_LINE = "10520.100 Script [Info]: Created /Lotus/Interface/TopMenu.swf"


def _app(data_dir, *, monitor: bool = True, mode: str = "ledgerx") -> HavvFrameApp:
    cfg = AppConfig(
        inventory_mode=mode,
        ocr_auto_monitor=monitor,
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
    return image


def _result(ref: str, qty: int, *, ocr_name: str | None = None,
            conflicts: tuple[str, ...] = ()) -> InventoryScanResult:
    suggestion = ScanSuggestion(
        ref=ref,
        name=ref,
        qty=qty,
        cell_indices=(0,),
        score=100.0,
        ocr_name=ocr_name if ocr_name is not None else ref,
        match_via="fused",
    )
    cell = ScannedCell(
        index=0,
        box=(0, 0, 10, 10),
        status="matched",
        name=ref,
        qty=qty,
        ref=ref,
        score=100.0,
        match_via="fused",
    )
    return InventoryScanResult(
        cells=(cell,),
        suggestions=(suggestion,),
        summary={
            "scanned": 1, "empty": 0, "matched": 1, "ambiguous": 0,
            "unknown": 0, "no_qty": 0, "error": 0,
        },
        conflicts=tuple(conflicts),
    )


def _multi_result(
    items: list[tuple[str, int]], *, conflicts: tuple[str, ...] = ()
) -> InventoryScanResult:
    suggestions = []
    cells = []
    for i, (ref, qty) in enumerate(items):
        suggestions.append(ScanSuggestion(
            ref=ref, name=ref, qty=qty, cell_indices=(i,), score=100.0,
            ocr_name=f"raw {ref}", match_via="fused",
        ))
        cells.append(ScannedCell(
            index=i, box=(0, 0, 10, 10), status="matched", name=ref, qty=qty,
            ref=ref, score=100.0, match_via="fused",
        ))
    return InventoryScanResult(
        cells=tuple(cells),
        suggestions=tuple(suggestions),
        summary={
            "scanned": len(cells), "empty": 0, "matched": len(cells),
            "ambiguous": 0, "unknown": 0, "no_qty": 0, "error": 0,
        },
        conflicts=tuple(conflicts),
    )


class _FakeEngine:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


def _install_fake_worker(monkeypatch):
    created = []

    class _FakeWorker:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.ran = False
            created.append(self)

        def run(self):
            self.ran = True

    monkeypatch.setattr(app_module, "InventoryMonitorWorker", _FakeWorker)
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


def _install_worker_fakes(
    monkeypatch, *, frames, ref: str = "Meso V10", qty: int = 18,
    ocr_name: str = "raw relic Meso V10",
):
    state = {
        "captures": 0, "scans": 0, "engines": [], "badges": [],
        "scan_kwargs": [], "capture_thread": "", "scan_thread": "",
        "monitor_indices": [],
    }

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

    def create_text_ocr():
        engine = _FakeEngine()
        state["badges"].append(engine)
        return engine

    def scan_relics(image, *, text_ocr=None, fast_ocr=None, candidates=None, grid=None):
        state["scans"] += 1
        state["scan_thread"] = threading.current_thread().name
        state["scan_kwargs"].append({
            "image": image, "text_ocr": text_ocr, "fast_ocr": fast_ocr,
            "candidates": candidates, "grid": grid,
        })
        return _result(ref, qty, ocr_name=ocr_name)

    def foreground_info():
        return {"name": "Warframe.x64.exe"}

    monkeypatch.setattr(app_module, "capture_screen", capture)
    monkeypatch.setattr(app_module, "create_ocr", create_ocr)
    monkeypatch.setattr(app_module, "_create_relic_text_ocr", create_text_ocr)
    monkeypatch.setattr(app_module, "scan_inventory_relics", scan_relics)
    monkeypatch.setattr(app_module, "foreground_info", foreground_info)
    monkeypatch.setattr(app_module, "OCR_MONITOR_POLL_INTERVAL_S", 0.01)
    return state


# --------------------------------------------------------------------------- start / adapter / factory
def test_relic_open_starts_relic_session_candidates_adapter_and_grid(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir)
    created = _install_fake_worker(monkeypatch)
    fast_marker = object()
    text_marker = object()
    monkeypatch.setattr(app_module, "capture_screen", lambda monitor_index=1: _frame())
    monkeypatch.setattr(app_module, "create_ocr", lambda: fast_marker)
    monkeypatch.setattr(app_module, "_create_relic_text_ocr", lambda: text_marker)
    try:
        app._handle_ocr_monitor_ee_event(EELogEvent("relic_open", ""))
        assert app._ocr_monitor_active is True
        status = app.ocr_monitor_status()
        assert status["active"] is True and status["kind"] == "relic"
        assert status["session_id"].startswith("ocr-relic-monitor-")
        assert app._stack_reconcile_session is None
        assert _wait_until(qapp, lambda: bool(created) and created[0].ran)

        work = created[0]
        kwargs = work.kwargs
        assert kwargs["stop_event"] is app._ocr_monitor_stop
        assert callable(kwargs["capture"])
        assert kwargs["capture"] is not app_module.capture_screen
        assert kwargs["create_ocr"] is app_module.create_ocr
        assert kwargs["create_badge_ocr"] is app_module._create_relic_text_ocr

        candidates = kwargs["candidates"]
        assert isinstance(candidates, tuple) and len(candidates) >= 800
        assert all(isinstance(c, RelicCandidate) for c in candidates)
        by_ref = {c.ref: c for c in candidates}
        v10 = by_ref["Meso V10"]
        assert v10.name == "Реликвия Мезо V10"
        assert "Meso V10 Relic" in v10.aliases and "Meso V10" in v10.aliases
        assert by_ref["Requiem III"].name == "Реликвия Реквием III"
        assert app._stack_reconcile_session is None

        frame = _frame()
        assert kwargs["grid_provider"](frame) == default_relic_grid(frame.width, frame.height)
        monkeypatch.setenv("HAVVFRAME_RELIC_SCAN_GRID", "2,2,1,2,30,40,2,3")
        env_grid = kwargs["grid_provider"](frame)
        assert (env_grid.columns, env_grid.rows, env_grid.left, env_grid.top,
                env_grid.cell_width, env_grid.cell_height, env_grid.gap_x,
                env_grid.gap_y) == (2, 2, 1, 2, 30, 40, 2, 3)

        seen: dict = {}

        def spy(image, *, text_ocr=None, fast_ocr=None, candidates=None, grid=None):
            seen.update(image=image, text_ocr=text_ocr, fast_ocr=fast_ocr,
                        candidates=candidates, grid=grid)
            return _result("Meso V10", 18)

        monkeypatch.setattr(app_module, "scan_inventory_relics", spy)
        marker_grid = object()
        out = kwargs["scan"](
            frame, ocr=fast_marker, candidates=candidates, grid=marker_grid,
            badge_ocr=text_marker,
        )
        assert out.suggestions[0].ref == "Meso V10"
        assert seen == {
            "image": frame, "text_ocr": text_marker, "fast_ocr": fast_marker,
            "candidates": candidates, "grid": marker_grid,
        }
    finally:
        app.shutdown()


def test_recent_relic_open_resumes_relic_session_on_app_start_and_close_stops_it(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    created = _install_fake_worker(monkeypatch)
    notices: list[str] = []
    app.notice.connect(notices.append)
    log_path = Path(app._ee_log_file)
    log_path.write_bytes((_RELIC_OPEN_LINE + "\n").encode("utf-8"))
    app.start()
    try:
        watcher = app._ocr_monitor_watcher
        assert watcher is not None and watcher.is_running
        assert app._ocr_monitor_active is True
        status = app.ocr_monitor_status()
        assert status["kind"] == "relic"
        assert status["session_id"].startswith("ocr-relic-monitor-")
        assert _wait_until(qapp, lambda: bool(created) and created[0].ran)
        assert len(created) == 1
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(_RELIC_CLOSE_LINE + "\n")
        assert _wait_until(qapp, lambda: app._ocr_monitor_active is False)
        assert any(n.startswith("OCR-реликвии") for n in notices)
        assert app.ocr_monitor_status()["kind"] == "relic"
        assert watcher.is_running
        assert len(created) == 1
    finally:
        app.shutdown()


def test_recent_closed_relic_log_does_not_resume(temp_data_dir, qapp, monkeypatch):
    app = _app(temp_data_dir, monitor=True)
    created = _install_fake_worker(monkeypatch)
    log_path = Path(app._ee_log_file)
    log_path.write_bytes(
        (_RELIC_OPEN_LINE + "\n" + _RELIC_CLOSE_LINE + "\n").encode("utf-8")
    )
    app.start()
    try:
        assert app._ocr_monitor_watcher is not None
        assert app._ocr_monitor_active is False and created == []
    finally:
        app.shutdown()


def test_post_eof_relic_open_is_delivered_only_by_the_watcher(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    created = _install_fake_worker(monkeypatch)
    notices: list[str] = []
    app.notice.connect(notices.append)
    log_path = Path(app._ee_log_file)
    log_path.write_bytes(b"")
    _append_lines_after_watcher_start(
        monkeypatch, log_path, _RELIC_OPEN_LINE + "\n"
    )
    app.start()
    try:
        assert _wait_until(qapp, lambda: app._ocr_monitor_active is True)
        assert app.ocr_monitor_status()["kind"] == "relic"
        assert _wait_until(qapp, lambda: bool(created) and created[0].ran)
        assert _wait_until(qapp, lambda: False, timeout=0.25) is False
        assert len(created) == 1
        assert notices == []
    finally:
        app.shutdown()


def test_replay_stops_at_watcher_eof_boundary_and_close_is_seen_once(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir, monitor=True)
    created = _install_fake_worker(monkeypatch)
    notices: list[str] = []
    app.notice.connect(notices.append)
    log_path = Path(app._ee_log_file)
    log_path.write_bytes((_RELIC_OPEN_LINE + "\n").encode("utf-8"))
    _append_lines_after_watcher_start(
        monkeypatch, log_path, _RELIC_CLOSE_LINE + "\n"
    )
    app.start()
    try:
        # The line already present before start() is replayed synchronously...
        assert app._ocr_monitor_active is True
        assert app.ocr_monitor_status()["kind"] == "relic"
        # ...and the line appended after the EOF boundary only arrives once.
        assert _wait_until(qapp, lambda: app._ocr_monitor_active is False)
        assert _wait_until(qapp, lambda: False, timeout=0.2) is False
        assert len(created) == 1
        assert len(notices) == 1 and notices[0].startswith("OCR-реликвии")
        assert app.ocr_monitor_status()["last_summary"].startswith("OCR-реликвии")
    finally:
        app.shutdown()


def test_create_relic_text_ocr_uses_tesseract_psm6(monkeypatch):
    made: list[str] = []

    class _FakeTess:
        @staticmethod
        def is_available():
            return True

        def __init__(self, *, psm):
            made.append(psm)

    monkeypatch.setattr(app_module, "TesseractOcr", _FakeTess)
    engine = app_module._create_relic_text_ocr()
    assert isinstance(engine, _FakeTess) and made == ["6"]

    class _Unavailable:
        @staticmethod
        def is_available():
            return False

        def __init__(self, **_kwargs):
            raise AssertionError("engine must not be created when unavailable")

    monkeypatch.setattr(app_module, "TesseractOcr", _Unavailable)
    assert app_module._create_relic_text_ocr() is None


# --------------------------------------------------------------------------- real worker pipeline
def test_real_worker_relic_pipeline_maps_summarizes_and_closes(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir)
    _seed(app, {V10_BRONZE: 10})
    frame = _frame()
    state = _install_worker_fakes(monkeypatch, frames=[frame])
    notices: list[str] = []
    summaries: list[dict] = []
    app.notice.connect(notices.append)
    app.ocr_monitor_summary.connect(summaries.append)
    try:
        app._handle_ocr_monitor_ee_event(EELogEvent("relic_open", ""))
        assert app._ocr_monitor_active is True
        token = app._ocr_monitor_token
        assert _wait_until(
            qapp,
            lambda: state["scans"] >= 1 and bool(app.ocr_store.observations("stack")),
        )
        assert state["scans"] == 1
        call = state["scan_kwargs"][0]
        assert call["text_ocr"] is state["badges"][0]
        assert call["fast_ocr"] is state["engines"][0]
        assert call["grid"] == default_relic_grid(frame.width, frame.height)
        assert isinstance(call["candidates"], tuple) and len(call["candidates"]) >= 800
        assert state["capture_thread"] == state["scan_thread"] == "havvframe-ocr-relic-monitor"

        rows = app.ocr_store.observations("stack")
        assert len(rows) == 1
        row = rows[0]
        assert row["ref"] == V10_BRONZE and row["qty"] == 18
        assert row["raw_name"] == "raw relic Meso V10"
        assert row["source"] == "ocr"
        live = app.ocr_monitor_status()
        assert live["kind"] == "relic" and live["active"] is True
        assert live["changed_count"] == 1 and live["skipped_count"] == 0
        assert live["last_summary"].startswith("OCR-реликвии: изменений 1")

        app._handle_ocr_monitor_ee_event(EELogEvent("relic_close", ""))
        assert app._ocr_monitor_active is False
        closed = app.ocr_monitor_status()
        assert closed["active"] is False and closed["kind"] == "relic"
        assert closed["last_summary"].startswith("OCR-реликвии: изменений 1")
        assert any(n == closed["last_summary"] for n in notices)
        assert summaries and summaries[-1]["text"] == closed["last_summary"]
        assert _wait_until(
            qapp,
            lambda: state["engines"][0].closed and state["badges"][0].closed,
        )
        # Late frame for the closed session token is ignored.
        app._handle_ocr_monitor_frame(token, _result("Meso V10", 99))
        qapp.processEvents()
        rows2 = app.ocr_store.observations("stack")
        assert len(rows2) == 1 and rows2[0]["qty"] == 18
    finally:
        app.shutdown()


_MONITORS = [
    {"left": -1920, "top": 0, "width": 4480, "height": 1440},  # 0: virtual union
    {"left": 0, "top": 0, "width": 2560, "height": 1440},  # 1: primary
    {"left": -1920, "top": 0, "width": 1920, "height": 1080},  # 2: left, negative x
]


def test_relic_monitor_capture_uses_monitor_with_foreground_game_window(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir)
    _seed(app, {V10_BRONZE: 10})
    state = _install_worker_fakes(monkeypatch, frames=[_frame()])
    monkeypatch.setattr(app_module, "foreground_info", lambda: {
        "name": "Warframe.x64.exe", "hwnd": 222,
    })
    monkeypatch.setattr(
        app_module, "window_rect",
        lambda hwnd: (-1920, 0, 0, 1080) if hwnd == 222 else None,
    )
    monkeypatch.setattr(app_module, "screen_monitors", lambda: list(_MONITORS))
    try:
        app._handle_ocr_monitor_ee_event(EELogEvent("relic_open", ""))
        assert _wait_until(qapp, lambda: state["scans"] >= 1)
        assert state["monitor_indices"] and set(state["monitor_indices"]) == {2}
        app._handle_ocr_monitor_ee_event(EELogEvent("relic_close", ""))
        assert _wait_until(qapp, lambda: bool(state["engines"] and state["engines"][0].closed))
    finally:
        app.shutdown()


@pytest.mark.parametrize(
    "geometry", ["missing_hwnd", "missing_rect", "rect_error", "monitors_error"]
)
def test_relic_monitor_capture_falls_back_to_primary_when_window_geometry_unknown(
    temp_data_dir, qapp, monkeypatch, geometry
):
    app = _app(temp_data_dir)
    _seed(app, {V10_BRONZE: 10})
    state = _install_worker_fakes(monkeypatch, frames=[_frame()])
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
        app._handle_ocr_monitor_ee_event(EELogEvent("relic_open", ""))
        assert _wait_until(qapp, lambda: state["scans"] >= 1)
        assert state["monitor_indices"] and set(state["monitor_indices"]) == {1}
        app._handle_ocr_monitor_ee_event(EELogEvent("relic_close", ""))
        assert _wait_until(qapp, lambda: bool(state["engines"] and state["engines"][0].closed))
    finally:
        app.shutdown()


# --------------------------------------------------------------------------- conservative mapping
def test_relic_frame_maps_only_single_owned_tier_and_skips_ambiguous_zero(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir)
    created = _install_fake_worker(monkeypatch)
    _seed(app, {V10_BRONZE: 18, V10_SILVER: 4, T9_BRONZE: 3})
    try:
        app._handle_ocr_monitor_ee_event(EELogEvent("relic_open", ""))
        assert _wait_until(qapp, lambda: bool(created) and created[0].ran)
        token = app._ocr_monitor_token
        session_id = app._ocr_monitor_session_id
        result = _multi_result([
            ("Meso V10", 18),   # owned Bronze + Silver -> ambiguous tier -> skip
            ("Lith T9", 12),    # owned Bronze only -> map to that tier
            ("Meso Y2", 15),    # no owned tier -> skip
        ])
        app._handle_ocr_monitor_frame(token, result)
        rows = app.ocr_store.observations("stack")
        assert [r["ref"] for r in rows] == [T9_BRONZE]
        assert rows[0]["qty"] == 12 and rows[0]["last_session"] == session_id
        assert app._stack_reconcile_session is None  # read-only token never opens a dialog
        status = app.ocr_monitor_status()
        assert status["kind"] == "relic"
        assert status["skipped_count"] == 2
        assert status["total"] == 1 and status["changed_count"] == 1
        assert status["conflict_count"] == 0
        assert status["last_summary"].startswith("OCR-реликвии: изменений 1")

        # A scanner-reported conflict is skipped too; duplicate base qty conflict is
        # defensive (scanner normally removes those suggestions already).
        result2 = _multi_result(
            [("Meso V10", 18), ("Meso V10", 17), ("Lith T9", 12)],
            conflicts=("Meso V10",),
        )
        app._handle_ocr_monitor_frame(token, result2)
        rows2 = app.ocr_store.observations("stack")
        assert len(rows2) == 1 and rows2[0]["ref"] == T9_BRONZE
        assert app.ocr_monitor_status()["skipped_count"] == 3
    finally:
        app.shutdown()


# --------------------------------------------------------------------------- close/switch/silent stops
def test_relic_close_via_topmenu_and_episodestatus_emits_relic_notice(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir)
    created = _install_fake_worker(monkeypatch)
    notices: list[str] = []
    app.notice.connect(notices.append)
    try:
        for raw in (
            "10520.100 Script [Info]: Created /Lotus/Interface/TopMenu.swf",
            "10521.100 Script [Info]: Created /Lotus/Interface/EpisodeStatus.swf",
        ):
            ev = parse_ee_line(raw)
            assert ev is not None and ev.kind == "relic_close"
            expected = len(created) + 1
            app._handle_ocr_monitor_ee_event(EELogEvent("relic_open", ""))
            assert _wait_until(qapp, lambda n=expected: len(created) >= n)
            stop_event = app._ocr_monitor_stop
            app._handle_ocr_monitor_ee_event(ev)
            assert app._ocr_monitor_active is False
            assert stop_event is not None and stop_event.is_set()
            status = app.ocr_monitor_status()
            assert status["kind"] == "relic" and status["active"] is False
            assert status["last_summary"].startswith("OCR-реликвии")
            assert any(n == status["last_summary"] for n in notices)
    finally:
        app.shutdown()


def test_inventory_open_switches_active_relic_session_to_stack_then_close_stops_it(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir)
    created = _install_fake_worker(monkeypatch)
    _seed(app, {REF_A: 2})
    try:
        app._handle_ocr_monitor_ee_event(EELogEvent("relic_open", ""))
        assert _wait_until(qapp, lambda: len(created) == 1)
        relic_stop = app._ocr_monitor_stop
        relic_token = app._ocr_monitor_token
        app._handle_ocr_monitor_ee_event(EELogEvent("inventory_open", ""))
        assert relic_stop is not None and relic_stop.is_set()
        assert _wait_until(qapp, lambda: len(created) == 2)
        assert app._ocr_monitor_active is True
        assert app.ocr_monitor_status()["kind"] == "stack"
        assert app._ocr_monitor_token != relic_token
        app._handle_ocr_monitor_ee_event(EELogEvent("inventory_close", ""))
        assert app._ocr_monitor_active is False
        assert app.ocr_monitor_status()["last_summary"].startswith("OCR-инвентарь")
    finally:
        app.shutdown()


def test_inventory_close_while_relic_active_stops_relic_with_relic_summary(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir)
    created = _install_fake_worker(monkeypatch)
    notices: list[str] = []
    app.notice.connect(notices.append)
    try:
        app._handle_ocr_monitor_ee_event(EELogEvent("relic_open", ""))
        assert _wait_until(qapp, lambda: len(created) == 1)
        app._handle_ocr_monitor_ee_event(EELogEvent("inventory_close", ""))
        assert app._ocr_monitor_active is False
        status = app.ocr_monitor_status()
        assert status["kind"] == "relic"
        assert status["last_summary"].startswith("OCR-реликвии")
        assert any(n == status["last_summary"] for n in notices)
        assert len(created) == 1  # no stack session was started
    finally:
        app.shutdown()


@pytest.mark.parametrize("action", ["disable", "mode", "shutdown"])
def test_relic_session_stops_silently_on_disable_mode_or_shutdown(
    temp_data_dir, qapp, monkeypatch, action
):
    app = _app(temp_data_dir)
    created = _install_fake_worker(monkeypatch)
    summaries: list[dict] = []
    app.ocr_monitor_summary.connect(summaries.append)
    try:
        app._handle_ocr_monitor_ee_event(EELogEvent("relic_open", ""))
        assert _wait_until(qapp, lambda: len(created) == 1)
        token = app._ocr_monitor_token
        stop_event = app._ocr_monitor_stop
        if action == "disable":
            app.set_ocr_auto_monitor_enabled(False)
        elif action == "mode":
            app.set_inventory_mode("alecaframe")
        else:
            app.shutdown()
        assert stop_event is not None and stop_event.is_set()
        assert app._ocr_monitor_active is False
        assert app.ocr_monitor_status()["active"] is False
        assert summaries == []
        app._handle_ocr_monitor_frame(token, _result("Meso V10", 18))
        qapp.processEvents()
        if action != "shutdown":  # DB is closed after shutdown; the guard returns first
            assert app.ocr_store.observations("stack") == []
    finally:
        if action != "shutdown":
            app.shutdown()


def test_relic_open_while_active_restarts_cleanly(temp_data_dir, qapp, monkeypatch):
    app = _app(temp_data_dir)
    created = _install_fake_worker(monkeypatch)
    try:
        app._handle_ocr_monitor_ee_event(EELogEvent("relic_open", ""))
        assert _wait_until(qapp, lambda: len(created) == 1)
        old_stop = app._ocr_monitor_stop
        old_token = app._ocr_monitor_token
        old_sid = app._ocr_monitor_session_id
        app._handle_ocr_monitor_ee_event(EELogEvent("relic_open", ""))
        assert old_stop is not None and old_stop.is_set()
        assert _wait_until(qapp, lambda: len(created) == 2)
        assert app._ocr_monitor_active is True
        assert app.ocr_monitor_status()["kind"] == "relic"
        assert app._ocr_monitor_token != old_token
        assert app._ocr_monitor_session_id != old_sid
    finally:
        app.shutdown()


# --------------------------------------------------------------------------- names / UI / prefill
def test_stack_rows_meta_relic_tier_friendly_names(temp_data_dir, qapp):
    app = _app(temp_data_dir, monitor=False)
    try:
        meta = {
            r["ref"]: r
            for r in app._stack_rows_meta({
                V10_BRONZE: 18, V10_GOLD: 2, V10_PLATINUM: 1,
                T9_BRONZE: 3, REF_A: 2,
            })
        }
        bronze = meta[V10_BRONZE]
        assert bronze["name"] == "Реликвия Мезо V10 · Неповреждённая"
        assert bronze["category"] == "relic" and bronze["known"] is True
        assert bronze["en_name"] == "Meso V10 Relic"
        assert meta[V10_GOLD]["name"] == "Реликвия Мезо V10 · Безупречная"
        assert meta[V10_PLATINUM]["name"] == "Реликвия Мезо V10 · Сияющая"
        assert meta[T9_BRONZE]["name"] == "Реликвия Лит T9 · Неповреждённая"
        # Non-relic refs keep the existing basename fallback/category behavior.
        assert meta[REF_A]["category"] == "" and meta[REF_A]["known"] is False
    finally:
        app.shutdown()


def test_inventory_page_ocr_label_uses_relic_wording():
    from havvframe.ui.pages_inventory import InventoryPage

    assert InventoryPage._ocr_monitor_label_text(
        {"active": True, "kind": "relic"}
    ) == "OCR-реликвии: идёт наблюдение…"
    assert InventoryPage._ocr_monitor_label_text(
        {"active": False, "kind": "relic", "changed_count": 2,
         "conflict_count": 1, "last_summary": "OCR-реликвии: изменений 2"}
    ) == "OCR-реликвии: изменений 2, спорных 1 — «Сверить стеки»"
    assert InventoryPage._ocr_monitor_label_text(
        {"active": True, "kind": "stack"}
    ) == "OCR-инвентарь: идёт наблюдение…"
    assert InventoryPage._ocr_monitor_label_text(
        {"active": False, "kind": "relic", "changed_count": 0,
         "conflict_count": 0, "last_auto_applied": 1,
         "last_summary": "OCR-реликвии: авто-обновлено 1 строк."}
    ) == "OCR-реликвии: авто-обновлено 1 строк"


def test_overlay_handler_ignores_relic_screen_kinds(temp_data_dir, qapp, monkeypatch):
    app = _app(temp_data_dir, monitor=False)
    try:
        def boom(*_args, **_kwargs):
            raise AssertionError("overlay must not process relic screen kinds")

        monkeypatch.setattr(app_module, "event_timestamp", boom)
        app._handle_ee_event(EELogEvent("relic_open", "10520.000 Script [Info]: ThemedProjectionManager.lua: PopulateInventoryGrid"))
        app._handle_ee_event(EELogEvent("relic_close", "10520.100 Script [Info]: Created /Lotus/Interface/TopMenu.swf"))
    finally:
        app.shutdown()


def test_relic_tier_observation_prefills_and_confirm_works_via_stack_commit(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir)
    _seed(app, {V10_BRONZE: 10})
    created = _install_fake_worker(monkeypatch)
    try:
        app._handle_ocr_monitor_ee_event(EELogEvent("relic_open", ""))
        assert _wait_until(qapp, lambda: bool(created) and created[0].ran)
        token = app._ocr_monitor_token
        app._handle_ocr_monitor_frame(token, _result("Meso V10", 18, ocr_name="raw relic"))
        assert [r["ref"] for r in app.ocr_store.observations("stack")] == [V10_BRONZE]
        app._handle_ocr_monitor_ee_event(EELogEvent("relic_close", ""))

        opened = app.stack_reconcile_open()
        assert opened is not None and opened["ok"] is True
        assert opened["ocr_prefill"] == {V10_BRONZE: 18}
        assert opened["ocr_conflicts"] == []
        rows = {r["ref"]: r for r in opened["rows"]}
        assert rows[V10_BRONZE]["name"] == "Реликвия Мезо V10 · Неповреждённая"
        assert rows[V10_BRONZE]["category"] == "relic"
        # Nothing was auto-applied.
        assert app.ledger.state()["stack"][V10_BRONZE] == 10

        result = app.stack_reconcile_commit(opened["token"], {V10_BRONZE: 18})
        assert result["ok"] is True and result["changed_count"] == 1
        assert app.ledger.state()["stack"][V10_BRONZE] == 18
        status = app.ocr_monitor_status()
        assert status["kind"] == "relic"
        assert status["changed_count"] == 0 and status["conflict_count"] == 0
        assert status["last_summary"].startswith("OCR-реликвии")

        opened2 = app.stack_reconcile_open()
        assert opened2 is not None and opened2["ok"] is True
        assert opened2["ocr_prefill"] == {}
        assert opened2["ocr_conflicts"] == []
    finally:
        app.shutdown()


def test_relic_conflict_observation_is_excluded_from_prefill(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir)
    _seed(app, {V10_BRONZE: 10})
    created = _install_fake_worker(monkeypatch)
    try:
        app._handle_ocr_monitor_ee_event(EELogEvent("relic_open", ""))
        assert _wait_until(qapp, lambda: bool(created) and created[0].ran)
        token = app._ocr_monitor_token
        app._handle_ocr_monitor_frame(token, _result("Meso V10", 18))
        app._handle_ocr_monitor_frame(token, _result("Meso V10", 17))
        rows = app.ocr_store.observations("stack")
        assert len(rows) == 1 and rows[0]["conflict"] == 1
        app._handle_ocr_monitor_ee_event(EELogEvent("relic_close", ""))
        opened = app.stack_reconcile_open()
        assert opened is not None and opened["ok"] is True
        assert opened["ocr_prefill"] == {}
        assert opened["ocr_conflicts"] == [V10_BRONZE]
        assert app.ledger.state()["stack"][V10_BRONZE] == 10
    finally:
        app.shutdown()


def test_relic_single_tier_auto_applies_after_two_sessions_multi_tier_stays_skipped(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir)
    _seed(app, {T9_BRONZE: 3, V10_BRONZE: 10, V10_SILVER: 4})
    created = _install_fake_worker(monkeypatch)
    notices: list[str] = []
    app.notice.connect(notices.append)
    try:
        for index in (1, 2):
            app._handle_ocr_monitor_ee_event(EELogEvent("relic_open", ""))
            assert _wait_until(qapp, lambda n=index: len(created) >= n)
            token = app._ocr_monitor_token
            app._handle_ocr_monitor_frame(
                token,
                _multi_result([("Lith T9", 12), ("Meso V10", 18)]),
            )
            rows = app.ocr_store.observations("stack")
            # The single-owned-tier base maps to T9_BRONZE; the two-owned-tier
            # Meso V10 base is skipped on every frame and never observed.
            assert [r["ref"] for r in rows] == [T9_BRONZE]
            assert rows[0]["qty"] == 12 and rows[0]["seen_sessions"] == index
            assert app.ocr_monitor_status()["skipped_count"] == 1
            assert app.ledger.state()["stack"][T9_BRONZE] == 3  # no write mid-session

            app._handle_ocr_monitor_ee_event(EELogEvent("relic_close", ""))
            if index == 1:
                assert app.ledger.state()["stack"][T9_BRONZE] == 3  # one session: skip
                assert app.ocr_monitor_status()["last_auto_applied"] == 0
                assert notices[-1].startswith("OCR-реликвии: изменений 1")
            else:
                assert app.ledger.state()["stack"][T9_BRONZE] == 12
                assert app.ocr_monitor_status()["last_auto_applied"] == 1

        assert app.ledger.state()["stack"] == {
            T9_BRONZE: 12, V10_BRONZE: 10, V10_SILVER: 4,
        }
        status = app.ocr_monitor_status()
        assert status["kind"] == "relic" and status["active"] is False
        assert status["last_auto_targets"] == {T9_BRONZE: 12}
        assert status["total"] == 1 and status["changed_count"] == 0
        assert status["conflict_count"] == 0
        assert status["last_summary"].startswith("OCR-реликвии: авто-обновлено 1 строк")
        assert notices[-1] == status["last_summary"]
        assert [r["ref"] for r in app.ocr_store.observations("stack")] == [T9_BRONZE]
        row = app.ocr_store.observations("stack")[0]
        assert row["qty"] == 12 and row["conflict"] == 0 and row["seen_sessions"] == 1
        opened = app.stack_reconcile_open()
        assert opened is not None and opened["ok"] is True
        assert opened["ocr_prefill"] == {} and opened["ocr_conflicts"] == []
    finally:
        app.shutdown()


def test_relic_fresh_close_does_not_auto_apply_old_two_session_rows(
    temp_data_dir, qapp, monkeypatch
):
    app = _app(temp_data_dir)
    _seed(app, {T9_BRONZE: 3})
    created = _install_fake_worker(monkeypatch)
    try:
        app.ocr_store.record_observation(
            "stack", T9_BRONZE, 12, session_id="seed-s1"
        )
        app.ocr_store.record_observation(
            "stack", T9_BRONZE, 12, session_id="seed-s2"
        )
        app._handle_ocr_monitor_ee_event(EELogEvent("relic_open", ""))
        assert _wait_until(qapp, lambda: len(created) >= 1)
        ending_sid = app._ocr_monitor_session_id
        assert ending_sid and ending_sid != "seed-s2"
        # This relic session records no observation: the old row must not apply.
        app._handle_ocr_monitor_ee_event(EELogEvent("relic_close", ""))

        assert app.ledger.state()["stack"][T9_BRONZE] == 3
        status = app.ocr_monitor_status()
        assert status["kind"] == "relic" and status["active"] is False
        assert status["last_auto_applied"] == 0
        assert status["last_auto_targets"] == {}
        row = app.ocr_store.observations("stack")[0]
        assert row["qty"] == 12 and row["conflict"] == 0
        assert row["seen_sessions"] == 2 and row["last_session"] == "seed-s2"
        opened = app.stack_reconcile_open()
        assert opened is not None and opened["ok"] is True
        assert opened["ocr_prefill"] == {T9_BRONZE: 12}
    finally:
        app.shutdown()
