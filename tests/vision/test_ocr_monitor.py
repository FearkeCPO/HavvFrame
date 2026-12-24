"""Offline tests for the automatic OCR-monitor worker and frame-diff helpers."""
from __future__ import annotations

import threading

import pytest
from PIL import Image, ImageDraw

from havvframe.inventory.ocr_monitor import (
    FRAME_DIFF_THRESHOLD,
    FRAME_SIGNATURE_SIZE,
    InventoryMonitorWorker,
    frame_changed,
    frame_difference,
    frame_signature,
)


def _pattern(offset: int = 0) -> Image.Image:
    image = Image.new("RGB", (160, 90), (8, 8, 8))
    draw = ImageDraw.Draw(image)
    draw.rectangle((10 + offset, 10, 50 + offset, 60), fill=(255, 255, 255))
    draw.rectangle((80, 15, 150, 75), fill=(70, 140, 230))
    draw.ellipse((55 + offset, 25, 75 + offset, 45), fill=(230, 90, 60))
    return image


def test_frame_signature_and_change_detection():
    a = _pattern()
    a2 = _pattern().copy()  # identical content, separate object
    b = _pattern(offset=40)
    sig_a = frame_signature(a)
    assert len(sig_a) == FRAME_SIGNATURE_SIZE[0] * FRAME_SIGNATURE_SIZE[1]
    assert sig_a == frame_signature(a2)
    assert frame_difference(sig_a, sig_a) == 0.0
    assert frame_difference(None, sig_a) == 1.0

    changed, sig_b = frame_changed(sig_a, b)
    assert changed is True
    assert sig_b == frame_signature(b)
    assert frame_difference(sig_a, sig_b) > FRAME_DIFF_THRESHOLD

    # the initial frame is always processed; an identical one is skipped
    assert frame_changed(None, a)[0] is True
    assert frame_changed(sig_a, a2)[0] is False
    # a custom threshold can force the identical frame through
    assert frame_changed(sig_a, a2, threshold=0.0)[0] is True
    assert frame_changed(sig_a, b, threshold=1.0)[0] is False


def test_frame_helpers_validate_inputs():
    image = Image.new("RGB", (20, 20))
    sig = frame_signature(image)
    with pytest.raises(TypeError):
        frame_signature("not-an-image")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        frame_signature(Image.new("RGB", (20, 20)), size=(0, 10))
    with pytest.raises(ValueError):
        frame_signature(Image.new("RGB", (20, 20)), size=(10,))
    with pytest.raises(ValueError):
        frame_difference(b"a", b"ab")
    with pytest.raises(TypeError):
        frame_difference(b"a", "not-bytes")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        frame_changed(sig, image, threshold=-0.1)
    with pytest.raises(ValueError):
        frame_changed(sig, image, threshold=True)  # type: ignore[arg-type]


class _Engine:
    def __init__(self, name: str, *, fail_close: bool = False):
        self.name = name
        self.closed = 0
        self.fail_close = fail_close

    def close(self):
        self.closed += 1
        if self.fail_close:
            raise RuntimeError("close failed")


def _make_worker(
    frames,
    *,
    engine=None,
    badge_engine=None,
    scan=None,
    foreground=None,
    create_ocr=None,
    create_badge=None,
    capture=None,
    on_error=None,
    stop_after_scans=2,
):
    """Build a worker whose capture replays ``frames`` (last frame repeats)."""
    state = {"index": 0, "captures": 0, "scans": 0, "frames": [], "errors": []}
    stop = threading.Event()
    sleeps = []
    scan_results = []

    def default_capture():
        state["captures"] += 1
        i = min(state["index"], len(frames) - 1)
        state["index"] += 1
        return frames[i]

    def default_scan(image, *, ocr, candidates, grid, badge_ocr):
        state["scans"] += 1
        result = {"scan": state["scans"], "ocr": ocr, "badge_ocr": badge_ocr,
                  "candidates": list(candidates), "grid": grid, "image": image}
        scan_results.append(result)
        return result

    def on_frame(result):
        state["frames"].append(result)

    def fake_sleep(seconds):
        sleeps.append(seconds)
        if state["scans"] >= stop_after_scans or state["errors"]:
            stop.set()

    def error_cb(message):
        state["errors"].append(message)
        if on_error is not None:
            on_error(message)
        stop.set()

    if create_ocr is None and engine is not None:
        create_ocr = lambda: engine  # noqa: E731
    worker = InventoryMonitorWorker(
        stop_event=stop,
        candidates=("cand",),
        capture=capture or default_capture,
        create_ocr=create_ocr,
        create_badge_ocr=create_badge or (lambda: badge_engine),
        scan=scan or default_scan,
        foreground_active=foreground or (lambda: True),
        grid_provider=lambda image: "GRID",
        on_frame=on_frame,
        on_error=error_cb,
        poll_interval=0.01,
        sleep=fake_sleep,
    )
    return worker, stop, state, sleeps, scan_results


def test_worker_processes_only_changed_frames_and_closes_engines():
    a = _pattern()
    b = _pattern(offset=40)
    engine = _Engine("name")
    badge = _Engine("badge")
    worker, stop, state, sleeps, scans = _make_worker(
        [a, a.copy(), b, b.copy()], engine=engine, badge_engine=badge
    )
    worker.run()

    assert state["scans"] == 2  # initial a + changed b; the identical copies are skipped
    assert state["captures"] == 3  # a, a(copy), b; loop stopped right after the second scan
    assert len(state["frames"]) == 2
    assert [s["scan"] for s in scans] == [1, 2]
    assert scans[0]["ocr"] is engine and scans[0]["badge_ocr"] is badge
    assert scans[0]["grid"] == "GRID" and scans[0]["candidates"] == ["cand"]
    assert state["errors"] == []
    assert engine.closed == 1 and badge.closed == 1
    assert sleeps and all(seconds == 0.01 for seconds in sleeps)


def test_worker_respects_the_foreground_gate_before_capture():
    a = _pattern()
    answer = {"foreground": False, "calls": 0}
    engine = _Engine("name")

    def foreground():
        answer["calls"] += 1
        if answer["calls"] >= 3:
            answer["foreground"] = True
        return answer["foreground"]

    worker, stop, state, _sleeps, scans = _make_worker(
        [a], engine=engine, foreground=foreground, stop_after_scans=1
    )
    worker.run()
    assert answer["calls"] >= 3
    assert state["scans"] == 1
    assert engine.closed == 1
    assert state["errors"] == []


def test_worker_badge_creation_failure_is_optional_and_not_retried():
    a = _pattern()
    engine = _Engine("name")
    badge_calls = []

    def broken_badge():
        badge_calls.append(1)
        raise RuntimeError("no tesseract")

    worker, stop, state, _sleeps, scans = _make_worker(
        [a], engine=engine, create_badge=broken_badge, stop_after_scans=1
    )
    worker.run()
    assert state["scans"] == 1
    assert scans[0]["badge_ocr"] is None
    assert len(badge_calls) == 1
    assert state["errors"] == []
    assert engine.closed == 1


def test_worker_reports_capture_or_scan_errors_once_and_closes_engines():
    def broken_capture():
        raise RuntimeError("capture boom")

    worker, stop, state, _sleeps, _scans = _make_worker(
        [_pattern()], capture=broken_capture
    )
    worker.run()
    assert len(state["errors"]) == 1
    assert "capture boom" in state["errors"][0]
    assert state["scans"] == 0

    engine = _Engine("name")
    badge = _Engine("badge")

    def broken_scan(*_args, **_kwargs):
        raise RuntimeError("scan boom")

    worker, stop, state, _sleeps, _scans = _make_worker(
        [_pattern()], engine=engine, badge_engine=badge, scan=broken_scan
    )
    worker.run()
    assert len(state["errors"]) == 1 and "scan boom" in state["errors"][0]
    assert state["frames"] == []
    assert engine.closed == 1 and badge.closed == 1


def test_worker_engine_creation_error_is_reported_and_runner_returns():
    def broken_create():
        raise RuntimeError("no ocr")

    worker, stop, state, _sleeps, scans = _make_worker(
        [_pattern()], create_ocr=broken_create
    )
    worker.run()
    assert state["scans"] == 0
    assert len(state["errors"]) == 1 and "no ocr" in state["errors"][0]


def test_worker_close_errors_do_not_crash_cleanup():
    engine = _Engine("name", fail_close=True)
    worker, stop, state, _sleeps, scans = _make_worker(
        [_pattern()], engine=engine, badge_engine=None, stop_after_scans=1
    )
    worker.run()
    assert state["scans"] == 1
    assert engine.closed == 1
