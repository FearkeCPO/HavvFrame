"""Offline tests: assisted OCR/icon stack scan (controller worker + dialog)."""
from __future__ import annotations

import threading
import time
import weakref

import pytest
from PIL import Image
from PySide6.QtCore import QObject, Signal

import havvframe.app as app_module
from havvframe.app import HavvFrameApp
from havvframe.core.config import AppConfig
from havvframe.core.models import InventorySnapshot
from havvframe.vision.inventory_scan import (
    MAX_SCAN_CANDIDATES,
    InventoryGridGeometry,
    InventoryScanResult,
    ScanSuggestion,
    ScannedCell,
    StackCandidate,
    default_stack_grid,
)
from havvframe.vision.ocr import OcrError


# --------------------------------------------------------------------------- helpers
def _app(mode: str = "ledgerx") -> HavvFrameApp:
    cfg = AppConfig(inventory_mode=mode)
    cfg.overlay_enabled = False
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


def _candidates() -> list[StackCandidate]:
    return [
        StackCandidate("ref:a", "Морфиды", aliases=("Morphics",)),
        StackCandidate("ref:b", "Нейроды", aliases=("Neurodes",)),
    ]


def _scan_result(
    *, suggestion_qty: int = 3, scanned: int = 2, errors: int = 0
) -> InventoryScanResult:
    if errors:
        cell = ScannedCell(
            index=0, box=(0, 0, 10, 10), status="error", error="ocr boom"
        )
    else:
        cell = ScannedCell(
            index=0, box=(0, 0, 10, 10), status="matched",
            text="Морфиды 3", name="Морфиды", qty=suggestion_qty, ref="ref:a",
            score=100.0, match_via="ocr",
        )
    summary = {
        "scanned": scanned, "empty": 0,
        "matched": 0 if errors else 1, "ambiguous": 0, "unknown": 0,
        "no_qty": 0, "error": errors,
    }
    suggestions = () if errors else (
        ScanSuggestion(
            ref="ref:a", name="Морфиды", qty=suggestion_qty, cell_indices=(0,),
            score=100.0, ocr_name="Морфиды", match_via="ocr",
        ),
    )
    return InventoryScanResult(
        cells=(cell,), suggestions=suggestions, summary=summary, conflicts=()
    )


# --------------------------------------------------------------------------- controller worker
def test_worker_scans_candidates_on_a_thread_and_emits_done_on_main(
    temp_data_dir, qapp, monkeypatch
):
    app = _app()
    try:
        app.ledger.clear()
        snap = InventorySnapshot()
        snap.stacks = {"ref:a": 2}
        snap.platinum = 5
        app.ledger.apply_snapshot(snap, "seed", ts=10.0)
        app._apply_inventory_view()
        state_before = app.ledger.state()
        events_before = app.db.query("SELECT id, ref, delta FROM ledger_events ORDER BY id")
        meta_before = app.db.query("SELECT key, value FROM ledger_meta ORDER BY key")

        results: list[tuple[int, object, bool]] = []
        failures: list[tuple[int, str]] = []
        app.inventory_scan_done.connect(
            lambda token, result: results.append(
                (token, result, threading.current_thread() is threading.main_thread())
            )
        )
        app.inventory_scan_failed.connect(
            lambda token, message: failures.append((token, message))
        )
        got: list[tuple[tuple, bool]] = []

        def fake_job(cands):
            got.append((tuple(cands), threading.current_thread() is threading.main_thread()))
            return _scan_result(suggestion_qty=4)

        monkeypatch.setattr(app, "_inventory_stack_scan_job", fake_job)
        token = app.start_inventory_stack_scan(
            [
                {"ref": "ref:a", "name": "Морфиды", "aliases": ["Morphics"]},
                {"ref": "ref:b", "name": "Нейроды"},
            ]
        )
        assert isinstance(token, int) and token > 0
        assert _wait_until(qapp, lambda: bool(results))
        assert failures == []
        got_token, result, on_main = results[0]
        assert got_token == token and on_main is True
        assert isinstance(result, InventoryScanResult)
        assert result.suggestions[0].qty == 4
        assert len(got) == 1
        cands, worker_on_main = got[0]
        assert worker_on_main is False  # worker thread, not the GUI thread
        assert [(c.ref, c.name, c.aliases, c.section) for c in cands] == [
            ("ref:a", "Морфиды", ("Morphics",), "stack"),
            ("ref:b", "Нейроды", (), "stack"),
        ]
        # Scan only: no state/event/meta write and no reconcile confirmation.
        assert app.ledger.state() == state_before
        assert app.db.query("SELECT id, ref, delta FROM ledger_events ORDER BY id") == events_before
        assert app.db.query("SELECT key, value FROM ledger_meta ORDER BY key") == meta_before
        assert app.ledger.stack_reconcile_status() is None
        assert app._stack_reconcile_session is None
    finally:
        app.shutdown()


class _FakeEngine:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


def test_worker_job_captures_builds_ocr_scans_with_default_or_env_grid(
    temp_data_dir, qapp, monkeypatch
):
    app = _app()
    try:
        monkeypatch.setattr(app_module, "SCAN_CAPTURE_DELAY_S", 0.0)
        calls: dict = {}
        image = Image.new("RGB", (128, 128), (1, 2, 3))
        engine = _FakeEngine()
        badge_engine = _FakeEngine()

        def fake_capture():
            calls["capture"] = calls.get("capture", 0) + 1
            return image

        def fake_create_ocr():
            calls["create_ocr"] = calls.get("create_ocr", 0) + 1
            return engine

        def fake_create_badge_ocr():
            calls["create_badge_ocr"] = calls.get("create_badge_ocr", 0) + 1
            return badge_engine

        def fake_scan(
            img, *, ocr=None, candidates=None, grid=None, icon_index=None,
            badge_ocr=None,
        ):
            calls["scan"] = {
                "image": img, "ocr": ocr, "candidates": candidates,
                "grid": grid, "icon_index": icon_index, "badge_ocr": badge_ocr,
            }
            return _scan_result()

        monkeypatch.setattr(app_module, "capture_screen", fake_capture)
        monkeypatch.setattr(app_module, "create_ocr", fake_create_ocr)
        monkeypatch.setattr(app_module, "_create_badge_ocr", fake_create_badge_ocr)
        monkeypatch.setattr(app_module, "scan_inventory_stacks", fake_scan)
        monkeypatch.delenv("HAVVFRAME_SCAN_GRID", raising=False)
        results: list[tuple[int, object]] = []
        app.inventory_scan_done.connect(lambda token, result: results.append((token, result)))

        token = app.start_inventory_stack_scan(_candidates())
        assert token > 0
        assert _wait_until(qapp, lambda: bool(results))
        assert calls["capture"] == 1 and calls["create_ocr"] == 1
        assert calls["create_badge_ocr"] == 1
        scan_call = calls["scan"]
        assert scan_call["image"] is image and scan_call["ocr"] is engine
        assert scan_call["badge_ocr"] is badge_engine
        assert tuple(scan_call["candidates"]) == tuple(_candidates())
        assert scan_call["icon_index"] is None
        assert scan_call["grid"] == default_stack_grid(128, 128)
        assert engine.closed is True
        assert badge_engine.closed is True
        assert results[0][0] == token

        # Geometry is calibratable without code changes via HAVVFRAME_SCAN_GRID.
        monkeypatch.setenv("HAVVFRAME_SCAN_GRID", "2,1,0,0,64,64,0,0")
        results.clear()
        engine.closed = False
        badge_engine.closed = False
        token2 = app.start_inventory_stack_scan(_candidates())
        assert token2 > token
        assert _wait_until(qapp, lambda: len(results) == 1 and results[0][0] == token2)
        assert calls["scan"]["grid"] == InventoryGridGeometry(2, 1, 0, 0, 64, 64, 0, 0)
        assert engine.closed is True
        assert badge_engine.closed is True
        assert calls["scan"]["badge_ocr"] is badge_engine
    finally:
        app.shutdown()


def test_create_badge_ocr_uses_tesseract_psm10_only_when_available(monkeypatch):
    created: list[dict] = []

    class Unavailable:
        @staticmethod
        def is_available():
            return False

        def __init__(self, **kwargs):
            created.append(kwargs)
            raise AssertionError("must not be constructed when unavailable")

    monkeypatch.setattr(app_module, "TesseractOcr", Unavailable)
    assert app_module._create_badge_ocr() is None
    assert created == []

    class Available:
        @staticmethod
        def is_available():
            return True

        def __init__(self, **kwargs):
            created.append(kwargs)
            self.kwargs = kwargs

    monkeypatch.setattr(app_module, "TesseractOcr", Available)
    engine = app_module._create_badge_ocr()
    assert isinstance(engine, Available)
    assert created == [{"psm": "10"}]

    class Broken:
        @staticmethod
        def is_available():
            return True

        def __init__(self, **kwargs):
            raise RuntimeError("tesseract boom")

    monkeypatch.setattr(app_module, "TesseractOcr", Broken)
    assert app_module._create_badge_ocr() is None


def test_worker_job_tolerates_missing_badge_engine_and_closes_both_on_error(
    temp_data_dir, qapp, monkeypatch
):
    app = _app()
    try:
        monkeypatch.setattr(app_module, "SCAN_CAPTURE_DELAY_S", 0.0)
        image = Image.new("RGB", (64, 64))
        engine = _FakeEngine()
        badge_engine = _FakeEngine()
        seen: dict = {}
        monkeypatch.setattr(app_module, "capture_screen", lambda: image)
        monkeypatch.setattr(app_module, "create_ocr", lambda: engine)
        results: list[int] = []
        failures: list[tuple[int, str]] = []
        app.inventory_scan_done.connect(lambda token, result: results.append(token))
        app.inventory_scan_failed.connect(
            lambda token, msg: failures.append((token, msg))
        )

        def fake_scan(
            img, *, ocr=None, candidates=None, grid=None, icon_index=None,
            badge_ocr=None,
        ):
            seen["badge_ocr"] = badge_ocr
            return _scan_result()

        monkeypatch.setattr(app_module, "scan_inventory_stacks", fake_scan)

        # Badge engine helper raising must not fail the scan: badge_ocr=None.
        def broken_badge():
            raise RuntimeError("badge engine constructor boom")

        monkeypatch.setattr(app_module, "_create_badge_ocr", broken_badge)
        token = app.start_inventory_stack_scan(_candidates())
        assert token > 0
        assert _wait_until(qapp, lambda: results == [token])
        assert failures == []
        assert seen["badge_ocr"] is None
        assert engine.closed is True

        # Helper returning None (Tesseract unavailable) is passed through too.
        monkeypatch.setattr(app_module, "_create_badge_ocr", lambda: None)
        engine.closed = False
        results.clear()
        token2 = app.start_inventory_stack_scan(_candidates())
        assert token2 > token
        assert _wait_until(qapp, lambda: results == [token2])
        assert failures == []
        assert seen["badge_ocr"] is None
        assert engine.closed is True

        # Both engines are closed in finally even when the scan itself raises.
        monkeypatch.setattr(app_module, "_create_badge_ocr", lambda: badge_engine)

        def boom_scan(*_args, **_kwargs):
            raise RuntimeError("scan boom")

        monkeypatch.setattr(app_module, "scan_inventory_stacks", boom_scan)
        engine.closed = False
        badge_engine.closed = False
        token3 = app.start_inventory_stack_scan(_candidates())
        assert token3 > token2
        assert _wait_until(qapp, lambda: len(failures) == 1)
        assert failures[0][0] == token3 and "RuntimeError: scan boom" in failures[0][1]
        assert engine.closed is True and badge_engine.closed is True
    finally:
        app.shutdown()


def test_worker_sleeps_before_capture_off_the_ui_thread(temp_data_dir, qapp, monkeypatch):
    import time as real_time

    app = _app()
    entered = threading.Event()
    gate = threading.Event()
    try:
        assert app_module.SCAN_CAPTURE_DELAY_S == pytest.approx(0.5)
        calls: list[str] = []
        sleep_calls: list[float] = []
        image = Image.new("RGB", (64, 64))
        engine = _FakeEngine()

        class _BlockingTime:
            def sleep(self, seconds):
                sleep_calls.append(seconds)
                calls.append("sleep")
                entered.set()
                assert gate.wait(10.0)

            def __getattr__(self, name):
                return getattr(real_time, name)

        monkeypatch.setattr(app_module, "time", _BlockingTime())
        monkeypatch.setattr(app_module, "SCAN_CAPTURE_DELAY_S", 0.5)
        monkeypatch.setattr(app_module, "_create_badge_ocr", lambda: None)

        def fake_capture():
            calls.append("capture")
            return image

        def fake_scan(*_args, **_kwargs):
            calls.append("scan")
            return _scan_result()

        monkeypatch.setattr(app_module, "capture_screen", fake_capture)
        monkeypatch.setattr(app_module, "create_ocr", lambda: engine)
        monkeypatch.setattr(app_module, "scan_inventory_stacks", fake_scan)
        results: list[int] = []
        app.inventory_scan_done.connect(lambda token, result: results.append(token))

        started = real_time.monotonic()
        token = app.start_inventory_stack_scan(_candidates())
        # The UI thread returned while the worker is still blocked in the sleep.
        assert token > 0 and real_time.monotonic() - started < 2.0
        assert entered.wait(5.0)
        assert calls == ["sleep"] and sleep_calls == [0.5]
        assert results == []
        gate.set()
        assert _wait_until(qapp, lambda: results == [token])
        assert calls == ["sleep", "capture", "scan"]
        assert engine.closed is True
    finally:
        gate.set()
        app.shutdown()


def test_latest_request_wins_and_stale_result_is_dropped(
    temp_data_dir, qapp, monkeypatch
):
    app = _app()
    results: list[tuple[int, object]] = []
    failures: list[tuple[int, str]] = []
    app.inventory_scan_done.connect(lambda token, result: results.append((token, result)))
    app.inventory_scan_failed.connect(lambda token, msg: failures.append((token, msg)))
    entered = [threading.Event(), threading.Event()]
    gates = [threading.Event(), threading.Event()]
    jobs: list[int] = []

    def fake_job(cands):
        idx = len(jobs)
        jobs.append(idx)
        entered[idx].set()
        assert gates[idx].wait(10.0)
        return _scan_result(suggestion_qty=idx + 1)

    monkeypatch.setattr(app, "_inventory_stack_scan_job", fake_job)
    try:
        first = app.start_inventory_stack_scan(_candidates())
        assert first > 0 and entered[0].wait(5.0)
        second = app.start_inventory_stack_scan(_candidates())
        assert second > first and entered[1].wait(5.0)
        gates[1].set()
        assert _wait_until(qapp, lambda: bool(results))
        assert [token for token, _result in results] == [second]
        gates[0].set()
        assert _wait_until(qapp, lambda: False, timeout=0.3) is False
        assert [token for token, _result in results] == [second]
        assert failures == []
        assert jobs == [0, 1]
    finally:
        gates[0].set()
        gates[1].set()
        app.shutdown()


def test_cancel_drops_in_flight_results_and_a_stale_token_cannot_cancel_newer(
    temp_data_dir, qapp, monkeypatch
):
    app = _app()
    results: list[int] = []
    app.inventory_scan_done.connect(lambda token, _result: results.append(token))
    entered = threading.Event()
    gate = threading.Event()

    def fake_job(cands):
        entered.set()
        gate.wait(10.0)
        return _scan_result()

    monkeypatch.setattr(app, "_inventory_stack_scan_job", fake_job)
    try:
        token = app.start_inventory_stack_scan(_candidates())
        assert token > 0 and entered.wait(5.0)
        app.cancel_inventory_stack_scan(token - 1)  # stale token: no effect
        gate.set()
        assert _wait_until(qapp, lambda: results == [token])

        entered.clear()
        gate.clear()
        results.clear()
        token2 = app.start_inventory_stack_scan(_candidates())
        assert token2 > token and entered.wait(5.0)
        app.cancel_inventory_stack_scan()  # cancel all in-flight
        gate.set()
        assert _wait_until(qapp, lambda: False, timeout=0.3) is False
        assert results == []

        entered.clear()
        gate.clear()
        token3 = app.start_inventory_stack_scan(_candidates())
        assert token3 > token2 and entered.wait(5.0)
        app.cancel_inventory_stack_scan(token3)
        gate.set()
        assert _wait_until(qapp, lambda: False, timeout=0.3) is False
        assert results == []
    finally:
        gate.set()
        app.shutdown()


def test_worker_failure_and_all_error_result_emit_failed_then_retry_works(
    temp_data_dir, qapp, monkeypatch
):
    app = _app()
    failures: list[tuple[int, str]] = []
    done: list[int] = []
    app.inventory_scan_failed.connect(lambda token, msg: failures.append((token, msg)))
    app.inventory_scan_done.connect(lambda token, _result: done.append(token))
    calls: list[int] = []

    def fake_job(cands):
        calls.append(1)
        if len(calls) == 1:
            raise OcrError("no OCR language pack")
        if len(calls) == 2:
            return _scan_result(scanned=2, errors=2)
        return _scan_result(suggestion_qty=5)

    monkeypatch.setattr(app, "_inventory_stack_scan_job", fake_job)
    try:
        t1 = app.start_inventory_stack_scan(_candidates())
        assert t1 > 0
        assert _wait_until(qapp, lambda: len(failures) == 1)
        assert failures[0][0] == t1
        assert "OcrError" in failures[0][1] and "no OCR language pack" in failures[0][1]
        t2 = app.start_inventory_stack_scan(_candidates())
        assert t2 > t1
        assert _wait_until(qapp, lambda: len(failures) == 2)
        assert failures[1][0] == t2
        assert "OCR" in failures[1][1] and "ocr boom" in failures[1][1]
        assert done == []
        t3 = app.start_inventory_stack_scan(_candidates())
        assert t3 > t2
        assert _wait_until(qapp, lambda: done == [t3])
        assert len(failures) == 2
    finally:
        app.shutdown()


def test_capture_failure_is_reported_via_signal_not_raised(
    temp_data_dir, qapp, monkeypatch
):
    app = _app()
    monkeypatch.setattr(app_module, "SCAN_CAPTURE_DELAY_S", 0.0)
    failures: list[tuple[int, str]] = []
    done: list[int] = []
    app.inventory_scan_failed.connect(lambda token, msg: failures.append((token, msg)))
    app.inventory_scan_done.connect(lambda token, _result: done.append(token))

    def broken_capture():
        raise RuntimeError("mss boom")

    monkeypatch.setattr(app_module, "capture_screen", broken_capture)
    try:
        token = app.start_inventory_stack_scan(_candidates())
        assert token > 0
        assert _wait_until(qapp, lambda: len(failures) == 1)
        assert failures[0][0] == token
        assert "RuntimeError: mss boom" in failures[0][1]
        assert done == []
    finally:
        app.shutdown()


def test_scan_is_refused_outside_ledgerx_or_with_invalid_candidates(
    temp_data_dir, qapp, monkeypatch
):
    app = _app()
    called: list[object] = []

    def fake_job(cands):
        called.append(cands)
        return _scan_result()

    monkeypatch.setattr(app, "_inventory_stack_scan_job", fake_job)
    events: list[object] = []
    app.inventory_scan_failed.connect(lambda *args: events.append(args))
    app.inventory_scan_done.connect(lambda *args: events.append(args))
    bad_inputs = [
        [], None, "abc",
        [{"ref": "r", "name": "n", "section": "equip"}],
        [{"ref": "", "name": "n"}],
        [{"ref": "r", "name": "n"}, {"ref": "r", "name": "n"}],
        [
            {"ref": f"r{i}", "name": f"n{i}"}
            for i in range(MAX_SCAN_CANDIDATES + 1)
        ],
    ]
    other = _app("alecaframe")
    try:
        for bad in bad_inputs:
            assert app.start_inventory_stack_scan(bad) == 0
        monkeypatch.setattr(
            other,
            "_inventory_stack_scan_job",
            lambda cands: pytest.fail("scan worker must not start outside LedgerX"),
        )
        assert other.start_inventory_stack_scan(_candidates()) == 0
        assert called == []
        assert _wait_until(qapp, lambda: False, timeout=0.15) is False
        assert events == []
        # valid candidates still work after the refusals
        token = app.start_inventory_stack_scan(_candidates())
        assert token > 0
        assert _wait_until(qapp, lambda: bool(events))
        assert len(called) == 1
    finally:
        app.shutdown()
        other.shutdown()


def test_shutdown_drops_late_worker_result_and_refuses_new_scans(
    temp_data_dir, qapp, monkeypatch
):
    app = _app()
    results: list[object] = []
    app.inventory_scan_done.connect(lambda *args: results.append(args))
    entered = threading.Event()
    gate = threading.Event()

    def fake_job(cands):
        entered.set()
        gate.wait(10.0)
        return _scan_result()

    monkeypatch.setattr(app, "_inventory_stack_scan_job", fake_job)
    token = app.start_inventory_stack_scan(_candidates())
    assert token > 0 and entered.wait(5.0)
    app.shutdown()
    assert app._inventory_scan_token != token
    gate.set()
    assert _wait_until(qapp, lambda: False, timeout=0.3) is False
    assert results == []
    assert app.start_inventory_stack_scan(_candidates()) == 0


def test_mode_switch_invalidates_in_flight_scan_and_drops_late_result_or_error(
    temp_data_dir, qapp, monkeypatch
):
    app = _app()
    results: list[object] = []
    failures: list[object] = []
    app.inventory_scan_done.connect(lambda *args: results.append(args))
    app.inventory_scan_failed.connect(lambda *args: failures.append(args))
    entered = threading.Event()
    gate = threading.Event()
    fail = {"on": False}

    def fake_job(cands):
        entered.set()
        gate.wait(10.0)
        if fail["on"]:
            raise RuntimeError("late capture error")
        return _scan_result()

    monkeypatch.setattr(app, "_inventory_stack_scan_job", fake_job)
    try:
        token = app.start_inventory_stack_scan(_candidates())
        assert token > 0 and entered.wait(5.0)
        before = app._inventory_scan_token
        app.set_inventory_mode("alecaframe")
        assert app.inventory_mode() == "alecaframe"
        assert app._inventory_scan_token > before
        gate.set()
        assert _wait_until(qapp, lambda: False, timeout=0.3) is False
        assert results == [] and failures == []

        # A late worker error started in LedgerX is dropped after the switch too.
        gate.clear()
        entered.clear()
        fail["on"] = True
        app.set_inventory_mode("ledgerx")
        token2 = app.start_inventory_stack_scan(_candidates())
        assert token2 > token and entered.wait(5.0)
        app.set_inventory_mode("alecaframe")
        gate.set()
        assert _wait_until(qapp, lambda: False, timeout=0.3) is False
        assert results == [] and failures == []
        # no scan can be started while AlecaFrame is the active source
        assert app.start_inventory_stack_scan(_candidates()) == 0
    finally:
        gate.set()
        app.shutdown()


# --------------------------------------------------------------------------- dialog fakes
def _ui_rows() -> list[dict]:
    return [
        {"ref": "ref:a", "name": "Морфиды", "en_name": "Morphics", "category": "Ресурсы", "qty": 2},
        {"ref": "ref:b", "name": "Нейроды", "en_name": "Neurodes", "category": "Ресурсы", "qty": 5},
        {"ref": "ref:c", "name": "Орокин Катализатор", "en_name": "Orokin Catalyst", "category": "Компоненты", "qty": 1},
        {"ref": "ref:d", "name": "Галлий", "en_name": "Gallium", "category": "Ресурсы", "qty": 7},
    ]


def _open_payload(rows: list[dict], session_id: str) -> dict:
    rows_map = {
        str(r["ref"]): int(r.get("qty") or 0)
        for r in rows
        if int(r.get("qty") or 0) > 0
    }
    token = {
        "rows": rows_map, "session_id": session_id, "event_hi": 1, "revision": 0,
        "epoch": 0,
    }
    return {
        "ok": True, "token": token, "rows": [dict(r) for r in rows],
        "event_hi": 1, "revision": 0,
    }


class _ScanController(QObject):
    inventory_changed = Signal(object)
    inventory_scan_done = Signal(int, object)
    inventory_scan_failed = Signal(int, str)

    def __init__(self, rows: list[dict] | None = None, *, mode: str = "ledgerx"):
        super().__init__()
        self.rows = [dict(r) for r in (rows if rows is not None else _ui_rows())]
        self.mode = mode
        self.scan_calls: list[list[StackCandidate]] = []
        self.cancel_calls: list[object] = []
        self.commit_calls: list[tuple[object, dict]] = []
        self.open_count = 0
        self._token_seq = 0

    def inventory_mode(self) -> str:
        return self.mode

    def stack_reconcile_open(self):
        self.open_count += 1
        return _open_payload(self.rows, f"s{self.open_count}")

    def stack_reconcile_close(self, session_id: str) -> bool:
        return True

    def stack_reconcile_commit(self, token, targets):
        self.commit_calls.append((token, dict(targets)))
        return {"ok": False, "conflict": True, "error": "stale"}

    def start_inventory_stack_scan(self, candidates):
        self.scan_calls.append(list(candidates))
        self._token_seq += 1
        return self._token_seq

    def cancel_inventory_stack_scan(self, token=None):
        self.cancel_calls.append(token)


class _OldController:
    """A pre-scan controller: no start method and no scan signals."""

    def __init__(self, rows: list[dict]):
        self.rows = list(rows)
        self.commit_calls: list[object] = []

    def inventory_mode(self) -> str:
        return "ledgerx"

    def stack_reconcile_open(self):
        return _open_payload(self.rows, "old")

    def stack_reconcile_close(self, session_id: str) -> bool:
        return True

    def stack_reconcile_commit(self, token, targets):
        self.commit_calls.append((token, dict(targets)))
        return {"ok": False, "conflict": True, "error": "stale"}


def _sug(ref: str, qty: int, *, name: str = "X", ocr_name: str = "", via: str = "ocr",
         score: float = 100.0) -> ScanSuggestion:
    return ScanSuggestion(
        ref=ref, name=name, qty=qty, cell_indices=(0,), score=score,
        ocr_name=ocr_name or name, match_via=via,
    )


def _ui_result(suggestions=(), *, conflicts=(), summary=None) -> InventoryScanResult:
    if summary is None:
        summary = {
            "scanned": 5, "empty": 1, "matched": 2, "ambiguous": 1,
            "unknown": 1, "no_qty": 0, "error": 0,
        }
    return InventoryScanResult(
        cells=(), suggestions=tuple(suggestions), summary=summary,
        conflicts=tuple(conflicts),
    )


def _dialog(controller):
    from havvframe.ui.stack_reconcile_dialog import StackReconcileDialog

    return StackReconcileDialog(controller)


def _close_dialog(qapp, dlg) -> None:
    try:
        dlg.reject()
    except Exception:  # noqa: BLE001
        pass
    dlg.deleteLater()
    qapp.processEvents()


# --------------------------------------------------------------------------- dialog
def test_dialog_scan_uses_session_candidates_and_prefills_only_existing_positive_rows(qapp):
    controller = _ScanController(
        _ui_rows()
        + [{"ref": "ref:zero", "name": "Ноль", "en_name": "", "category": "", "qty": 0}]
    )
    dlg = _dialog(controller)
    try:
        assert dlg._scan_supported is True
        assert dlg._btn_scan.isEnabled() is True
        assert dlg._table.rowCount() == 4
        dlg._btn_scan.click()
        assert len(controller.scan_calls) == 1
        cands = controller.scan_calls[0]
        assert [c.ref for c in cands] == ["ref:a", "ref:b", "ref:c", "ref:d"]
        assert all(isinstance(c, StackCandidate) and c.section == "stack" for c in cands)
        assert cands[0].name == "Морфиды"
        assert cands[0].aliases == ("Morphics",)  # en_name becomes an alias
        assert dlg._scan_inflight is True
        assert dlg._btn_scan.isEnabled() is False  # disabled while in flight
        token = dlg._scan_token
        assert token == controller._token_seq and token is not None

        result = _ui_result(
            [
                _sug("ref:a", 9, name="Морфиды", ocr_name="Морфиды", score=97.0),
                _sug("ref:b", 5, name="Нейроды", ocr_name="Нейроды"),
                _sug("ref:new", 4, name="Новый", ocr_name="Новый"),  # not in the book
                _sug("ref:c", 0, name="Орокин Катализатор"),  # non-positive: ignored
            ]
        )
        controller.inventory_scan_done.emit(token, result)
        qapp.processEvents()

        assert dlg._scan_inflight is False and dlg._scan_token is None
        assert dlg._btn_scan.isEnabled() is True
        assert dlg._row_info["ref:a"]["spin"].value() == 9
        assert dlg._row_info["ref:a"]["target"] == 9
        assert dlg._row_info["ref:a"]["delta_item"].text() == "+7"
        assert dlg._row_info["ref:b"]["spin"].value() == 5
        assert dlg._row_info["ref:c"]["spin"].value() == 1
        assert dlg._row_info["ref:d"]["spin"].value() == 7
        assert "ref:new" not in dlg._row_info
        assert dlg._table.rowCount() == 4
        assert dlg._targets() == {"ref:a": 9, "ref:b": 5, "ref:c": 1, "ref:d": 7}
        assert controller.commit_calls == []  # the scan never commits

        text = dlg._scan_label.text()
        assert "OCR" in text and "совпало" in text and "неоднозначно" in text
        assert "без количества" in text and "неизвестно" in text
        assert "Подставлено строк: 2" in text
        assert "пропущено (изменены вручную): 0" in text
        assert "предложение OCR" in text and "проверьте и нажмите «Применить»" in text
        tip = dlg._table.item(dlg._row_info["ref:a"]["row"], 0).toolTip()
        assert "OCR: Морфиды" in tip and "97%" in tip
        assert "OCR:" not in dlg._table.item(dlg._row_info["ref:c"]["row"], 0).toolTip()
        assert dlg._error_label.text() == ""
        assert dlg._conflict is False
    finally:
        _close_dialog(qapp, dlg)


def test_scan_skips_rows_edited_manually_before_or_during_the_scan(qapp):
    controller = _ScanController()
    dlg = _dialog(controller)
    try:
        dlg._row_info["ref:a"]["spin"].setValue(4)  # manual edit before scanning
        dlg._btn_scan.click()
        token = dlg._scan_token
        assert token is not None
        dlg._row_info["ref:b"]["spin"].setValue(6)  # manual edit while in flight
        controller.inventory_scan_done.emit(
            token,
            _ui_result(
                [
                    _sug("ref:a", 9, ocr_name="Морфиды"),
                    _sug("ref:b", 8, ocr_name="Нейроды"),
                    _sug("ref:d", 2, ocr_name="Галлий"),
                ]
            ),
        )
        qapp.processEvents()
        assert dlg._row_info["ref:a"]["spin"].value() == 4  # untouched draft edit
        assert dlg._row_info["ref:b"]["spin"].value() == 6  # untouched in-flight edit
        assert dlg._row_info["ref:d"]["spin"].value() == 2  # clean row prefilled
        text = dlg._scan_label.text()
        assert "Подставлено строк: 1" in text
        assert "пропущено (изменены вручную): 2" in text
        # a clean OCR-prefilled row can be replaced by a newer scan; dirty rows stay
        dlg._btn_scan.click()
        token2 = dlg._scan_token
        controller.inventory_scan_done.emit(
            token2,
            _ui_result(
                [
                    _sug("ref:d", 3, ocr_name="Галлий"),
                    _sug("ref:a", 1, ocr_name="Морфиды"),
                ]
            ),
        )
        qapp.processEvents()
        assert dlg._row_info["ref:d"]["spin"].value() == 3
        assert dlg._row_info["ref:a"]["spin"].value() == 4
        assert controller.commit_calls == []
    finally:
        _close_dialog(qapp, dlg)


def test_scan_failure_keeps_draft_re_enables_and_late_results_are_ignored(qapp):
    controller = _ScanController()
    dlg = _dialog(controller)
    try:
        info_a = dlg._row_info["ref:a"]
        info_b = dlg._row_info["ref:b"]
        info_a["spin"].setValue(4)
        dlg._btn_scan.click()
        t1 = dlg._scan_token
        assert t1 is not None
        controller.inventory_scan_failed.emit(t1, "OCR недоступен: boom")
        qapp.processEvents()
        assert info_a["spin"].value() == 4 and info_b["spin"].value() == 5
        assert "Не удалось просканировать экран: OCR недоступен: boom" in dlg._scan_label.text()
        assert dlg._btn_scan.isEnabled() is True and dlg._scan_inflight is False

        # a late done for the failed token is ignored
        controller.inventory_scan_done.emit(
            t1, _ui_result([_sug("ref:b", 9, ocr_name="Нейроды")])
        )
        qapp.processEvents()
        assert info_b["spin"].value() == 5

        # the next scan gets a new token; results for the old token are ignored
        dlg._btn_scan.click()
        t2 = dlg._scan_token
        assert t2 == t1 + 1
        controller.inventory_scan_done.emit(
            t1, _ui_result([_sug("ref:b", 9, ocr_name="Нейроды")])
        )
        qapp.processEvents()
        assert info_b["spin"].value() == 5
        assert dlg._scan_inflight is True and dlg._scan_token == t2

        controller.inventory_scan_done.emit(
            t2, _ui_result([_sug("ref:b", 6, ocr_name="Нейроды")])
        )
        qapp.processEvents()
        assert info_b["spin"].value() == 6
        assert info_a["spin"].value() == 4  # dirty row was not suggested anyway

        # a second done for an already consumed token is ignored
        controller.inventory_scan_done.emit(
            t2, _ui_result([_sug("ref:b", 9, ocr_name="Нейроды")])
        )
        qapp.processEvents()
        assert info_b["spin"].value() == 6
        assert controller.commit_calls == []
    finally:
        _close_dialog(qapp, dlg)


def test_dialog_reject_cancels_in_flight_scan_disconnects_and_ignores_late_results(qapp):
    controller = _ScanController()
    dlg = _dialog(controller)
    dlg._btn_scan.click()
    token = dlg._scan_token
    info = dlg._row_info["ref:a"]
    assert token is not None and controller.cancel_calls == []
    dlg.reject()
    qapp.processEvents()
    assert dlg._closed is True
    assert controller.cancel_calls == [token]
    assert dlg._scan_inflight is False and dlg._scan_token is None
    assert dlg._scan_signal_done is None and dlg._scan_signal_failed is None
    # late signals no longer reach the closed dialog
    controller.inventory_scan_done.emit(token, _ui_result([_sug("ref:a", 9)]))
    controller.inventory_scan_failed.emit(token, "late")
    qapp.processEvents()
    assert info["spin"].value() == 2
    dlg.deleteLater()
    qapp.processEvents()


def test_closed_dialog_is_freed_after_disconnecting_scan_signals(qapp):
    import gc

    from PySide6.QtCore import QCoreApplication, QEvent

    controller = _ScanController()
    dlg = _dialog(controller)
    reference = weakref.ref(dlg)
    dlg._btn_scan.click()
    dlg.reject()
    dlg.deleteLater()
    del dlg
    qapp.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()
    gc.collect()
    qapp.processEvents()
    assert reference() is None


def test_refresh_cancels_in_flight_scan_and_ignores_its_result(qapp):
    controller = _ScanController()
    dlg = _dialog(controller)
    try:
        dlg._btn_scan.click()
        token = dlg._scan_token
        assert token is not None
        dlg._refresh_current_token()  # gets a new token -> old scan is cancelled
        qapp.processEvents()
        assert controller.cancel_calls == [token]
        assert dlg._scan_inflight is False and dlg._scan_token is None
        assert dlg._scan_label.text() == ""
        controller.inventory_scan_done.emit(token, _ui_result([_sug("ref:a", 9)]))
        qapp.processEvents()
        assert dlg._row_info["ref:a"]["spin"].value() == 2
        assert dlg._scan_supported is True and dlg._btn_scan.isEnabled() is True
    finally:
        _close_dialog(qapp, dlg)


def test_refresh_failure_cancels_in_flight_scan_and_ignores_results_while_stale(qapp):
    controller = _ScanController()
    dlg = _dialog(controller)
    try:
        dlg._btn_scan.click()
        token = dlg._scan_token
        assert token is not None

        def failed_open():
            return {"ok": False, "error": "boom"}

        controller.stack_reconcile_open = failed_open
        dlg._refresh_current_token()  # _open() fails before _apply_payload
        qapp.processEvents()
        assert controller.cancel_calls == [token]
        assert dlg._scan_inflight is False and dlg._scan_token is None
        assert dlg._needs_refresh is True
        assert dlg._btn_scan.isEnabled() is False
        assert dlg._token is not None  # the previous token is kept for display
        assert "boom" in dlg._error_label.text()

        # a late signal for the cancelled token is ignored
        controller.inventory_scan_done.emit(token, _ui_result([_sug("ref:a", 9)]))
        qapp.processEvents()
        assert dlg._row_info["ref:a"]["spin"].value() == 2
        # even a direct result is not applied while the draft needs a refresh
        dlg._apply_scan_result(_ui_result([_sug("ref:a", 9)]))
        assert dlg._row_info["ref:a"]["spin"].value() == 2
        assert "устарели" in dlg._scan_label.text().lower()
        assert controller.commit_calls == []
    finally:
        _close_dialog(qapp, dlg)


def test_mode_switch_closes_dialog_and_cancels_scan(qapp):
    controller = _ScanController()
    dlg = _dialog(controller)
    dlg._btn_scan.click()
    token = dlg._scan_token
    assert token is not None
    controller.mode = "alecaframe"
    controller.inventory_changed.emit(None)
    qapp.processEvents()
    assert dlg._closed is True and dlg._token is None
    assert token in controller.cancel_calls
    dlg.deleteLater()
    qapp.processEvents()


def test_dialog_disables_scan_for_a_controller_without_the_scan_api(qapp):
    controller = _OldController(_ui_rows())
    dlg = _dialog(controller)
    try:
        assert dlg._scan_supported is False
        assert dlg._btn_scan.isEnabled() is False
        assert "недоступно" in dlg._scan_label.text().lower()
        dlg._on_scan_clicked()  # safe no-op
        qapp.processEvents()
        assert dlg._scan_token is None and dlg._scan_inflight is False
        assert dlg._row_info["ref:a"]["spin"].value() == 2
    finally:
        _close_dialog(qapp, dlg)


def test_scan_start_refused_or_empty_candidates_show_error_and_re_enable(qapp):
    controller = _ScanController()
    dlg = _dialog(controller)
    try:
        original = controller.start_inventory_stack_scan
        controller.start_inventory_stack_scan = lambda candidates: 0
        dlg._btn_scan.click()
        qapp.processEvents()
        assert dlg._scan_inflight is False and dlg._scan_token is None
        assert "Не удалось запустить сканирование" in dlg._scan_label.text()
        assert dlg._btn_scan.isEnabled() is True

        def boom(candidates):
            raise RuntimeError("boom")

        controller.start_inventory_stack_scan = boom
        dlg._btn_scan.click()
        qapp.processEvents()
        assert dlg._scan_inflight is False and dlg._scan_token is None
        assert "RuntimeError: boom" in dlg._scan_label.text()
        assert dlg._btn_scan.isEnabled() is True

        # no positive stack rows in the current token -> no controller call
        controller.start_inventory_stack_scan = original
        controller.rows = [
            {"ref": "ref:z", "name": "Ноль", "en_name": "", "category": "", "qty": 0}
        ]
        dlg._refresh_current_token()
        assert dlg._scan_candidates() == []
        calls_before = len(controller.scan_calls)
        dlg._btn_scan.click()
        qapp.processEvents()
        assert len(controller.scan_calls) == calls_before
        assert "Нет положительных строк" in dlg._scan_label.text()
        assert dlg._scan_inflight is False
    finally:
        _close_dialog(qapp, dlg)


def test_scan_result_emitted_before_start_returns_is_still_applied(qapp):
    class _ImmediateController(_ScanController):
        def start_inventory_stack_scan(self, candidates):
            self.scan_calls.append(list(candidates))
            self._token_seq += 1
            token = self._token_seq
            self.inventory_scan_done.emit(
                token, _ui_result([_sug("ref:a", 8, ocr_name="Морфиды")])
            )
            return token

    controller = _ImmediateController()
    dlg = _dialog(controller)
    try:
        dlg._btn_scan.click()
        assert dlg._row_info["ref:a"]["spin"].value() == 8
        assert dlg._scan_inflight is False and dlg._scan_token is None
        assert dlg._btn_scan.isEnabled() is True
        assert controller.commit_calls == []
    finally:
        _close_dialog(qapp, dlg)


def test_invalid_scan_payload_keeps_draft_and_re_enables(qapp):
    controller = _ScanController()
    dlg = _dialog(controller)
    try:
        dlg._btn_scan.click()
        token = dlg._scan_token
        controller.inventory_scan_done.emit(token, {"not": "a result"})
        qapp.processEvents()
        assert dlg._row_info["ref:a"]["spin"].value() == 2
        assert "некорректный результат" in dlg._scan_label.text().lower()
        assert dlg._scan_inflight is False
        assert dlg._btn_scan.isEnabled() is True
        assert controller.commit_calls == []
    finally:
        _close_dialog(qapp, dlg)


# --------------------------------------------------------------------------- auto-hide for screen capture
def _windowed_dialog(qapp, controller, *, maximized: bool = False):
    from PySide6.QtWidgets import QMainWindow

    from havvframe.ui.stack_reconcile_dialog import StackReconcileDialog

    main = QMainWindow()
    main.resize(640, 480)
    if maximized:
        main.showMaximized()
    else:
        main.show()
    dlg = StackReconcileDialog(controller, main)
    dlg.show()
    qapp.processEvents()
    return main, dlg


def _close_windowed(qapp, main, dlg) -> None:
    try:
        _close_dialog(qapp, dlg)
    finally:
        try:
            main.close()
        except Exception:  # noqa: BLE001
            pass
        main.deleteLater()
        qapp.processEvents()


def test_dialog_hides_dialog_and_parent_window_before_start_then_restores_on_done(qapp):
    controller = _ScanController()
    main, dlg = _windowed_dialog(qapp, controller)
    try:
        assert dlg.isVisible() is True and main.isVisible() is True
        original_start = controller.start_inventory_stack_scan
        visibility_during_start: list[tuple[bool, bool]] = []

        def start_spy(candidates):
            # The hide must already have happened when controller.start is called.
            visibility_during_start.append((dlg.isVisible(), main.isVisible()))
            return original_start(candidates)

        controller.start_inventory_stack_scan = start_spy
        dlg._btn_scan.click()
        token = dlg._scan_token
        assert token is not None and dlg._scan_inflight is True
        assert visibility_during_start == [(False, False)]
        assert dlg.isVisible() is False and main.isVisible() is False
        assert len(dlg._scan_hidden_windows) == 2
        hidden = dlg._scan_hidden_windows
        assert [entry[0] for entry in hidden] == [dlg, main]  # dialog, then main
        assert all(entry[1] is False and entry[2] is True for entry in hidden)

        controller.inventory_scan_done.emit(
            token, _ui_result([_sug("ref:a", 9, ocr_name="Морфиды")])
        )
        qapp.processEvents()
        assert dlg.isVisible() is True and main.isVisible() is True
        assert dlg._scan_hidden_windows == []
        assert dlg._row_info["ref:a"]["spin"].value() == 9
        assert controller.commit_calls == []
    finally:
        _close_windowed(qapp, main, dlg)


def test_dialog_hides_until_failure_then_restores_both_windows(qapp):
    controller = _ScanController()
    main, dlg = _windowed_dialog(qapp, controller)
    try:
        dlg._btn_scan.click()
        token = dlg._scan_token
        assert dlg.isVisible() is False and main.isVisible() is False
        controller.inventory_scan_failed.emit(token, "OCR boom")
        qapp.processEvents()
        assert dlg.isVisible() is True and main.isVisible() is True
        assert dlg._scan_hidden_windows == []
        assert "Не удалось просканировать экран: OCR boom" in dlg._scan_label.text()
        assert dlg._btn_scan.isEnabled() is True
    finally:
        _close_windowed(qapp, main, dlg)


def test_dialog_restores_immediately_when_start_is_refused_or_raises(qapp):
    controller = _ScanController()
    main, dlg = _windowed_dialog(qapp, controller)
    try:
        original_start = controller.start_inventory_stack_scan
        controller.start_inventory_stack_scan = lambda candidates: 0
        dlg._btn_scan.click()
        qapp.processEvents()
        assert dlg.isVisible() is True and main.isVisible() is True
        assert dlg._scan_hidden_windows == []
        assert dlg._scan_inflight is False and dlg._scan_token is None
        assert "Не удалось запустить сканирование" in dlg._scan_label.text()

        def boom(candidates):
            raise RuntimeError("boom")

        controller.start_inventory_stack_scan = boom
        dlg._btn_scan.click()
        qapp.processEvents()
        assert dlg.isVisible() is True and main.isVisible() is True
        assert dlg._scan_hidden_windows == []
        assert dlg._scan_inflight is False
        assert "RuntimeError: boom" in dlg._scan_label.text()
        controller.start_inventory_stack_scan = original_start
    finally:
        _close_windowed(qapp, main, dlg)


def test_dialog_restores_right_away_for_an_immediate_in_process_result(qapp):
    class _ImmediateController(_ScanController):
        def start_inventory_stack_scan(self, candidates):
            self.scan_calls.append(list(candidates))
            self._token_seq += 1
            token = self._token_seq
            self.inventory_scan_done.emit(
                token, _ui_result([_sug("ref:a", 8, ocr_name="Морфиды")])
            )
            return token

    controller = _ImmediateController()
    main, dlg = _windowed_dialog(qapp, controller)
    try:
        dlg._btn_scan.click()
        qapp.processEvents()
        assert dlg._row_info["ref:a"]["spin"].value() == 8
        assert dlg.isVisible() is True and main.isVisible() is True
        assert dlg._scan_hidden_windows == []
        assert dlg._scan_inflight is False and dlg._btn_scan.isEnabled() is True
    finally:
        _close_windowed(qapp, main, dlg)


def test_dialog_reject_while_hidden_restores_main_but_not_the_closed_dialog(qapp):
    controller = _ScanController()
    main, dlg = _windowed_dialog(qapp, controller)
    try:
        dlg._btn_scan.click()
        token = dlg._scan_token
        assert dlg.isVisible() is False and main.isVisible() is False
        assert token is not None
        dlg.reject()
        qapp.processEvents()
        assert main.isVisible() is True
        assert dlg.isVisible() is False and dlg._closed is True
        assert dlg._scan_hidden_windows == []
        assert token in controller.cancel_calls
    finally:
        _close_windowed(qapp, main, dlg)


def test_dialog_close_event_while_hidden_restores_main_window(qapp):
    controller = _ScanController()
    main, dlg = _windowed_dialog(qapp, controller)
    try:
        dlg._btn_scan.click()
        assert dlg.isVisible() is False and main.isVisible() is False
        dlg.close()
        qapp.processEvents()
        assert main.isVisible() is True
        assert dlg.isVisible() is False
        assert dlg._scan_hidden_windows == []
    finally:
        _close_windowed(qapp, main, dlg)


def test_dialog_refresh_while_hidden_restores_dialog_and_main_window(qapp):
    controller = _ScanController()
    main, dlg = _windowed_dialog(qapp, controller)
    try:
        dlg._btn_scan.click()
        token = dlg._scan_token
        assert dlg.isVisible() is False and main.isVisible() is False
        dlg._refresh_current_token()
        qapp.processEvents()
        assert dlg.isVisible() is True and main.isVisible() is True
        assert dlg._scan_hidden_windows == []
        assert dlg._scan_inflight is False and dlg._scan_token is None
        assert token in controller.cancel_calls
    finally:
        _close_windowed(qapp, main, dlg)


def test_dialog_mode_switch_while_hidden_restores_main_window(qapp):
    controller = _ScanController()
    main, dlg = _windowed_dialog(qapp, controller)
    try:
        dlg._btn_scan.click()
        token = dlg._scan_token
        assert main.isVisible() is False
        controller.mode = "alecaframe"
        controller.inventory_changed.emit(None)
        qapp.processEvents()
        assert dlg._closed is True and dlg.isVisible() is False
        assert main.isVisible() is True
        assert dlg._scan_hidden_windows == []
        assert token in controller.cancel_calls
    finally:
        _close_windowed(qapp, main, dlg)


def test_dialog_restores_a_maximized_main_window_after_scan(qapp):
    controller = _ScanController()
    main, dlg = _windowed_dialog(qapp, controller, maximized=True)
    try:
        assert main.isMaximized() is True
        dlg._btn_scan.click()
        token = dlg._scan_token
        assert main.isVisible() is False and dlg.isVisible() is False
        main_entry = [entry for entry in dlg._scan_hidden_windows if entry[0] is main]
        assert len(main_entry) == 1 and main_entry[0][1] is True  # was_maximized
        controller.inventory_scan_done.emit(token, _ui_result([]))
        qapp.processEvents()
        assert main.isVisible() is True and main.isMaximized() is True
        assert dlg.isVisible() is True
        assert dlg._scan_hidden_windows == []
    finally:
        _close_windowed(qapp, main, dlg)


def test_dialog_does_not_hide_windows_when_scan_is_unsupported(qapp):
    controller = _OldController(_ui_rows())
    main, dlg = _windowed_dialog(qapp, controller)
    try:
        assert dlg._scan_supported is False
        dlg._btn_scan.click()  # disabled
        dlg._on_scan_clicked()  # explicit no-op guard
        qapp.processEvents()
        assert dlg.isVisible() is True and main.isVisible() is True
        assert dlg._scan_hidden_windows == []
        assert dlg._scan_token is None and dlg._scan_inflight is False
    finally:
        _close_windowed(qapp, main, dlg)


def test_dialog_restores_a_minimized_main_window_after_scan(qapp):
    controller = _ScanController()
    main, dlg = _windowed_dialog(qapp, controller)
    try:
        main.showMinimized()
        dlg.show()
        qapp.processEvents()
        assert main.isMinimized() is True and dlg.isVisible() is True
        dlg._btn_scan.click()
        token = dlg._scan_token
        assert main.isVisible() is False and dlg.isVisible() is False
        main_entry = [entry for entry in dlg._scan_hidden_windows if entry[0] is main]
        assert len(main_entry) == 1 and main_entry[0][3] is True  # was_minimized
        controller.inventory_scan_done.emit(token, _ui_result([]))
        qapp.processEvents()
        assert main.isVisible() is True and main.isMinimized() is True
        assert dlg.isVisible() is True
        assert dlg._scan_hidden_windows == []
    finally:
        _close_windowed(qapp, main, dlg)
