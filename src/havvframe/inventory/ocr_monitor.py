"""Worker-side loop for the automatic LedgerX OCR inventory monitor (stage 19B).

This module is deliberately pure: no Qt, no database and no UI imports.  The
application starts one :class:`InventoryMonitorWorker` while the Warframe
inventory is open (``EE.log`` ``inventory_open``), feeds it the positive stack
candidates, and receives results through callbacks that only emit a private
queued Qt signal.  Suggestions are persisted/accumulated by the main thread's
``OcrObservationStore``; this module never commits LedgerX changes.

The loop:
* checks the game-foreground gate before every capture;
* grabs the screen only while the game owns the foreground;
* compares a cheap 64x36 grayscale thumbnail with the last OCR'd frame and
  calls OCR only on the initial frame or when the frame actually changed
  (mean absolute difference >= ``FRAME_DIFF_THRESHOLD``);
* creates the name/badge OCR engines lazily, keeps them alive for the session
  and always closes them in ``finally`` (optional badge engine failures only
  drop badge evidence);
* calls ``on_error`` once and returns gracefully on capture/OCR/setup errors.

Screenshots are never stored anywhere (only the in-memory result of OCR is
passed to the callback).
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable, Optional

from PIL import Image

__all__ = [
    "FRAME_SIGNATURE_SIZE",
    "FRAME_DIFF_THRESHOLD",
    "frame_signature",
    "frame_difference",
    "frame_changed",
    "InventoryMonitorWorker",
]

#: Grayscale thumbnail size for the cheap frame-change signature.
FRAME_SIGNATURE_SIZE = (64, 36)
#: Mean absolute grayscale difference (0..1) that counts as a changed frame.
FRAME_DIFF_THRESHOLD = 0.012


def _positive_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return int(value)


def frame_signature(
    image: Image.Image, *, size: tuple[int, int] = FRAME_SIGNATURE_SIZE
) -> bytes:
    """Return a cheap 64x36 grayscale thumbnail signature of ``image``."""
    if not isinstance(image, Image.Image):
        raise TypeError("image must be a PIL.Image.Image")
    if image.width <= 0 or image.height <= 0:
        raise ValueError("image has an empty size")
    if not isinstance(size, (tuple, list)) or len(size) != 2:
        raise ValueError("size must be a (width, height) pair")
    width = _positive_int(size[0], "size width")
    height = _positive_int(size[1], "size height")
    gray = image.convert("L").resize((width, height), Image.Resampling.BILINEAR)
    return gray.tobytes()


def frame_difference(
    previous: Optional[bytes], current: bytes
) -> float:
    """Normalized mean absolute difference of two signatures (0..1).

    ``previous=None`` means "no frame processed yet" and returns ``1.0``.
    """
    if not isinstance(current, (bytes, bytearray)):
        raise TypeError("current signature must be bytes")
    if previous is None:
        return 1.0
    if not isinstance(previous, (bytes, bytearray)):
        raise TypeError("previous signature must be bytes or None")
    if len(previous) != len(current):
        raise ValueError("frame signatures must have the same size")
    if not current:
        return 0.0
    total = sum(abs(a - b) for a, b in zip(previous, current))
    return total / (255.0 * len(current))


def frame_changed(
    previous: Optional[bytes],
    image: Image.Image,
    *,
    threshold: float = FRAME_DIFF_THRESHOLD,
    size: tuple[int, int] = FRAME_SIGNATURE_SIZE,
) -> tuple[bool, bytes]:
    """Return ``(changed, signature)`` for ``image`` against ``previous``.

    The initial frame (``previous=None``) is always changed.  A non-negative
    ``threshold`` is compared with the normalized mean absolute difference.
    """
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)):
        raise ValueError("threshold must be a non-negative number")
    if float(threshold) < 0.0:
        raise ValueError("threshold must be a non-negative number")
    signature = frame_signature(image, size=size)
    return frame_difference(previous, signature) >= float(threshold), signature


class InventoryMonitorWorker:
    """Capture/diff/OCR loop for one open inventory session (worker thread).

    ``on_frame(result)`` is called after every OCR pass on a changed frame;
    ``on_error(message)`` is called once before returning on a fatal
    capture/OCR/setup error.  ``on_frame``/``on_error`` must only hand the
    data to a queued signal (never touch widgets or the database here).
    """

    def __init__(
        self,
        *,
        stop_event: threading.Event,
        candidates: Any,
        capture: Callable[[], Any],
        create_ocr: Callable[[], Any],
        create_badge_ocr: Callable[[], Any],
        scan: Callable[..., Any],
        foreground_active: Callable[[], bool],
        grid_provider: Callable[[Any], Any],
        on_frame: Callable[[Any], None],
        on_error: Callable[[str], None],
        poll_interval: float = 0.35,
        diff_threshold: float = FRAME_DIFF_THRESHOLD,
        signature_size: tuple[int, int] = FRAME_SIGNATURE_SIZE,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.stop_event = stop_event
        self.candidates = candidates
        self.capture = capture
        self.create_ocr = create_ocr
        self.create_badge_ocr = create_badge_ocr
        self.scan = scan
        self.foreground_active = foreground_active
        self.grid_provider = grid_provider
        self.on_frame = on_frame
        self.on_error = on_error
        self.poll_interval = max(0.0, float(poll_interval))
        self.diff_threshold = float(diff_threshold)
        self.signature_size = signature_size
        self.sleep = sleep

    def run(self) -> None:
        """Run until stopped, a fatal error occurs, or the session ends."""
        ocr: Any = None
        badge_ocr: Any = None
        badge_attempted = False
        last_signature: Optional[bytes] = None
        try:
            while not self.stop_event.is_set():
                if not self._foreground_active():
                    self.sleep(self.poll_interval)
                    continue
                if self.stop_event.is_set():
                    break
                try:
                    image = self.capture()
                except Exception as exc:  # noqa: BLE001 - stop gracefully, report once
                    self._report_error(
                        f"Не удалось снять экран: {type(exc).__name__}: {exc}"
                    )
                    return
                try:
                    changed, signature = frame_changed(
                        last_signature,
                        image,
                        threshold=self.diff_threshold,
                        size=self.signature_size,
                    )
                except Exception as exc:  # noqa: BLE001
                    self._report_error(
                        f"Ошибка сравнения кадров: {type(exc).__name__}: {exc}"
                    )
                    return
                if not changed:
                    self.sleep(self.poll_interval)
                    continue
                if self.stop_event.is_set():
                    break
                if ocr is None:
                    try:
                        ocr = self.create_ocr()
                    except Exception as exc:  # noqa: BLE001
                        self._report_error(
                            f"Не удалось создать OCR: {type(exc).__name__}: {exc}"
                        )
                        return
                if badge_ocr is None and not badge_attempted:
                    badge_attempted = True
                    try:
                        badge_ocr = self.create_badge_ocr()
                    except Exception:  # noqa: BLE001 - badge OCR is optional
                        badge_ocr = None
                try:
                    grid = self.grid_provider(image)
                    result = self.scan(
                        image,
                        ocr=ocr,
                        candidates=self.candidates,
                        grid=grid,
                        badge_ocr=badge_ocr,
                    )
                except Exception as exc:  # noqa: BLE001
                    self._report_error(
                        f"OCR не удался: {type(exc).__name__}: {exc}"
                    )
                    return
                last_signature = signature
                if self.stop_event.is_set():
                    break
                try:
                    self.on_frame(result)
                except Exception as exc:  # noqa: BLE001
                    self._report_error(
                        f"Не удалось передать результат OCR: "
                        f"{type(exc).__name__}: {exc}"
                    )
                    return
                self.sleep(self.poll_interval)
        finally:
            self._close_engine(badge_ocr)
            self._close_engine(ocr)

    def _foreground_active(self) -> bool:
        try:
            return bool(self.foreground_active())
        except Exception:  # noqa: BLE001 - unknown foreground = not the game
            return False

    def _report_error(self, message: str) -> None:
        try:
            self.on_error(str(message or "ошибка OCR-монитора"))
        except Exception:  # noqa: BLE001 - a bad callback must not kill the thread
            pass

    @staticmethod
    def _close_engine(engine: Any) -> None:
        if engine is None:
            return
        close = getattr(engine, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001 - best-effort cleanup of private engines
                pass
