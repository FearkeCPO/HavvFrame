"""Screen capture and reward-screen geometry for HavvFrame.

Reference geometry (2560x1440, UI 100%, borderless; measured on live frames,
``docs/research/relic-ocr-overlay.md`` §3.2):

===============  =========================================================
Card columns     x = 637–949, 958–1270, 1281–1592, 1601–1914
OCR ROI (name)   y = 540–622 (two-line names span 553–611)
HUD plates       y = 730–... below the player names (670–701)
===============  =========================================================

Scaling model (v0.1.1, aligned with WFInfo's ``ScreenScaling`` + UI scale):

* uniform scale ``s = min(width / 2560, height / 1440) * ui_scale`` — the
  smaller axis constrains the reward UI, so 16:10 scales by width and 21:9 by
  height;
* the whole layout is anchored at the **screen centre**:
  ``x' = W/2 + (x - 1280) * s``, ``y' = H/2 + (y - 720) * s``.

For 16:9 at UI 100% this is mathematically identical to the old
``round(x * W / 2560)`` / ``round(y * H / 1440)`` formula (so 1920x1080,
2560x1440, 3840x2160 keep the verified 4-column geometry).  For 16:10, 21:9
and UI scale != 100% the centre-anchored model is *best-effort* (taken from
WFInfo, which uses exactly this anchor and scale for 4:3/21:9/UI scale); it is
verified here on synthetic frames until live captures arrive — see
``docs/dev/compat_011.md``.

Card count 1..4 (solo / 2 / 3 / 4 players): 4 cards keep the measured
asymmetric columns; 1–3 cards are centred on the screen centre with the same
card width and column pitch (WFInfo's ``FilterAndSeparatePartsFromPartBox`` /
``startX`` logic).  The recognizer auto-detects the count from the frame
(:mod:`havvframe.vision.layout_detect`); :func:`ScreenLayout.for_size` with
``card_count=N`` gives the matching geometry for the HUD.

Aspect ratios other than 16:9, 16:10 and 21:9 (4:3, 5:4, 32:9 …) and an
unreadable/out-of-range UI scale are marked ``supported=False`` with a
human-readable ``warning``; the recognizer then returns ``unknown`` cards
(``?``) instead of guessing.
"""
from __future__ import annotations

import math
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Optional

from PIL import Image

from .ui_scale import UiScaleInfo, resolve_ui_scale

__all__ = [
    "REF_WIDTH",
    "REF_HEIGHT",
    "REF_COLUMN_X",
    "REF_ROI_Y",
    "REF_PLATE_TOP",
    "REF_PLATE_HEIGHT",
    "REF_STEP",
    "REF_CARD_WIDTH",
    "REF_PLATE_INSET",
    "CARD_COUNT",
    "SUPPORTED_ASPECTS",
    "classify_aspect",
    "ScreenLayout",
    "capture_screen",
    "screen_monitors",
    "monitor_index_for_rect",
    "primary_screen_size",
    "resolve_ui_scale",
    "UiScaleInfo",
]

REF_WIDTH = 2560
REF_HEIGHT = 1440
REF_COLUMN_X: tuple[tuple[int, int], ...] = (
    (637, 949),
    (958, 1270),
    (1281, 1592),
    (1601, 1914),
)
REF_ROI_Y: tuple[int, int] = (540, 622)
REF_PLATE_TOP = 730
#: Plate height in reference pixels: name + big platinum price + ducats + 2 mark lines.
REF_PLATE_HEIGHT = 132
#: Reference card width and column pitch (average of the four measured columns).
REF_CARD_WIDTH = 312.0
REF_STEP = 321.67
#: Horizontal inset of a HUD plate inside its card column (reference px).
REF_PLATE_INSET = 5
CARD_COUNT = len(REF_COLUMN_X)
SUPPORTED_ASPECTS: tuple[str, ...] = ("16:9", "16:10", "21:9")


def classify_aspect(width: int, height: int) -> str:
    """Classify a screen aspect ratio: ``16:9``, ``16:10``, ``21:9`` or ``other``."""
    if width <= 0 or height <= 0:
        return "other"
    ratio = float(width) / float(height)
    if 1.75 <= ratio <= 1.81:
        return "16:9"
    if 1.55 <= ratio <= 1.67:
        return "16:10"
    if 2.25 <= ratio <= 2.50:
        return "21:9"
    return "other"


@dataclass(frozen=True)
class ScreenLayout:
    """Pixel geometry for one screen capture.

    ``columns`` holds one OCR crop box ``(x0, y0, x1, y1)`` per reward card
    (``card_count`` boxes, 1..4).  ``scale_x``/``scale_y`` are the uniform
    layout scale ``s`` (reference px → screen px, including the UI scale).
    """

    width: int
    height: int
    columns: tuple[tuple[int, int, int, int], ...]
    plate_top: int
    plate_height: int
    scale_x: float
    scale_y: float
    supported: bool = True
    warning: str = ""
    ui_scale: float = 1.0
    card_count: int = CARD_COUNT
    aspect: str = "16:9"
    scale: float = 1.0
    ui_scale_source: str = "default"
    auto_detected: bool = False

    @property
    def is_reference(self) -> bool:
        return (
            self.width == REF_WIDTH
            and self.height == REF_HEIGHT
            and abs(self.ui_scale - 1.0) < 1e-6
            and self.card_count == CARD_COUNT
        )

    def crop_box(self, index: int) -> tuple[int, int, int, int]:
        if not 0 <= index < len(self.columns):
            raise IndexError(index)
        return self.columns[index]

    def plate_rect(self, index: int, *, plate_height: Optional[int] = None) -> tuple[int, int, int, int]:
        """(x, y, w, h) of the HUD plate for a card column (reference: 5 px inset)."""
        if not 0 <= index < len(self.columns):
            raise IndexError(index)
        x0, _y0, x1, _y1 = self.columns[index]
        inset = int(round(REF_PLATE_INSET * self.scale_x))
        left = x0 + inset
        width = max(1, (x1 - x0) - 2 * inset)
        h = int(plate_height if plate_height is not None else self.plate_height)
        return (left, self.plate_top, width, h)

    @classmethod
    def for_size(
        cls,
        width: int,
        height: int,
        *,
        ui_scale: Optional[float] = None,
        plate_height: int = REF_PLATE_HEIGHT,
        card_count: Optional[int] = None,
        ui_scale_info: Optional[UiScaleInfo] = None,
    ) -> "ScreenLayout":
        """Build the layout for a ``width`` x ``height`` capture.

        ``ui_scale=None`` resolves the UI scale from ``HAVVFRAME_UI_SCALE`` /
        ``EE.cfg`` (default 1.0).  Pass an explicit float (e.g. ``1.0``) for a
        deterministic layout, or a pre-resolved :class:`UiScaleInfo` via
        ``ui_scale_info`` (the recognizer does that to keep ``source``/warnings).
        ``card_count=None`` means 4 (the verified default); the recognizer
        passes the auto-detected count.
        """
        w, h = int(width), int(height)
        info = ui_scale_info if ui_scale_info is not None else resolve_ui_scale(ui_scale)
        ui = float(info.scale)
        n = CARD_COUNT if card_count is None else int(card_count)
        warnings: list[str] = []
        supported = True
        aspect = classify_aspect(w, h)
        if w <= 0 or h <= 0:
            return cls(
                width=max(0, w), height=max(0, h),
                columns=((0, 0, 0, 0),) * CARD_COUNT,
                plate_top=0, plate_height=0, scale_x=0.0, scale_y=0.0,
                supported=False, warning=f"invalid screen size {w}x{h}",
                ui_scale=ui, card_count=CARD_COUNT, aspect="other", scale=0.0,
                ui_scale_source=info.source,
            )
        if aspect == "other":
            supported = False
            warnings.append(
                f"aspect {w}x{h} ({w / h:.2f}) is not 16:9/16:10/21:9; "
                "layout is unverified — cards shown as '?'"
            )
        if not info.ok:
            supported = False
            warnings.append(info.warning or "UI scale is unknown")
        elif info.warning:
            warnings.append(info.warning)
        if not 1 <= n <= CARD_COUNT:
            warnings.append(f"card_count {n} is out of range 1..{CARD_COUNT}; using {CARD_COUNT}")
            n = CARD_COUNT
            supported = False

        s = min(w / REF_WIDTH, h / REF_HEIGHT) * ui
        cx, cy = w / 2.0, h / 2.0

        def x_at(xref: float) -> int:
            return int(round(cx + (xref - REF_WIDTH / 2.0) * s))

        def y_at(yref: float) -> int:
            return int(round(cy + (yref - REF_HEIGHT / 2.0) * s))

        y0, y1 = y_at(REF_ROI_Y[0]), y_at(REF_ROI_Y[1])
        if n == CARD_COUNT:
            # Measured 4-column geometry (slightly asymmetric); do not re-centre it.
            columns = tuple((x_at(x0), y0, x_at(x1), y1) for x0, x1 in REF_COLUMN_X)
        else:
            # 1..3 cards: centred grid, same card width and pitch as 4-player layout.
            step = REF_STEP * s
            card_w = REF_CARD_WIDTH * s
            cols: list[tuple[int, int, int, int]] = []
            for i in range(n):
                center = cx + (i - (n - 1) / 2.0) * step
                cols.append((
                    int(round(center - card_w / 2.0)), y0,
                    int(round(center + card_w / 2.0)), y1,
                ))
            columns = tuple(cols)
        plate_top = y_at(REF_PLATE_TOP)
        plate_h = max(1, int(round(plate_height * s)))
        return cls(
            width=w,
            height=h,
            columns=columns,
            plate_top=plate_top,
            plate_height=plate_h,
            scale_x=s,
            scale_y=s,
            supported=supported,
            warning="; ".join(warnings),
            ui_scale=ui,
            card_count=n,
            aspect=aspect,
            scale=s,
            ui_scale_source=info.source,
        )

    @classmethod
    def from_screen(
        cls,
        *,
        monitor_index: int = 1,
        ui_scale: Optional[float] = None,
        card_count: Optional[int] = None,
    ) -> "ScreenLayout":
        w, h = primary_screen_size(monitor_index=monitor_index)
        return cls.for_size(w, h, ui_scale=ui_scale, card_count=card_count)

    def as_dict(self) -> dict[str, object]:
        """JSON-friendly description (used by the debug capture / layout probe)."""
        return {
            "width": self.width,
            "height": self.height,
            "aspect": self.aspect,
            "ui_scale": self.ui_scale,
            "ui_scale_source": self.ui_scale_source,
            "card_count": self.card_count,
            "supported": self.supported,
            "warning": self.warning,
            "scale": round(self.scale, 5),
            "columns": [list(c) for c in self.columns],
            "plate_top": self.plate_top,
            "plate_height": self.plate_height,
            "plates": [list(self.plate_rect(i)) for i in range(len(self.columns))],
            "auto_detected": self.auto_detected,
        }


def primary_screen_size(monitor_index: int = 1) -> tuple[int, int]:
    """Size of an mss monitor (1 = primary, 0 = all monitors combined)."""
    import mss

    with mss.mss() as sct:
        monitors = sct.monitors
        idx = monitor_index if 0 <= monitor_index < len(monitors) else 1
        mon = monitors[idx]
        return int(mon["width"]), int(mon["height"])


def screen_monitors() -> list[dict[str, int]]:
    """Snapshot of mss monitors: index 0 is the virtual desktop, 1..N physical."""
    import mss

    with mss.mss() as sct:
        return [dict(mon) for mon in sct.monitors]


def _finite_number(value: object) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError, TypeError):
        return None
    return number if math.isfinite(number) else None


def monitor_index_for_rect(
    rect: object,
    monitors: object,
    fallback: int = 1,
) -> int:
    """Pick the mss monitor index that should be captured for a window rect.

    ``rect`` is ``(left, top, right, bottom)`` in physical pixels and
    ``monitors`` is the mss list (index 0 is the virtual union and is skipped).
    The monitor with the largest intersection area wins; ties prefer the
    closest monitor centre and then the lowest index.  An unknown/malformed
    rect, a missing/empty monitor list, malformed monitor entries or no
    overlap at all all fall back to ``fallback`` (the primary monitor).
    """
    if not isinstance(rect, (list, tuple)) or len(rect) != 4:
        return fallback
    if not isinstance(monitors, (list, tuple)):
        return fallback
    left, top, right, bottom = (_finite_number(value) for value in rect)
    if left is None or top is None or right is None or bottom is None:
        return fallback
    if right <= left or bottom <= top:
        return fallback
    centre_x, centre_y = (left + right) / 2.0, (top + bottom) / 2.0
    best_key: Optional[tuple[float, float, int]] = None
    best_index = fallback
    for index, monitor in enumerate(monitors):
        if index == 0 or not isinstance(monitor, Mapping):
            continue
        try:
            raw = (monitor["left"], monitor["top"], monitor["width"], monitor["height"])
        except (KeyError, TypeError):
            continue
        m_left, m_top, m_width, m_height = (
            _finite_number(value) for value in raw
        )
        if m_left is None or m_top is None or m_width is None or m_height is None:
            continue
        if m_width <= 0 or m_height <= 0:
            continue
        overlap_w = min(right, m_left + m_width) - max(left, m_left)
        overlap_h = min(bottom, m_top + m_height) - max(top, m_top)
        if overlap_w <= 0 or overlap_h <= 0:
            continue
        area = overlap_w * overlap_h
        distance = (
            (centre_x - (m_left + m_width / 2.0)) ** 2
            + (centre_y - (m_top + m_height / 2.0)) ** 2
        )
        key = (-area, distance, index)
        if best_key is None or key < best_key:
            best_key = key
            best_index = index
    return best_index


def capture_screen(monitor_index: int = 1) -> Image.Image:
    """Grab the screen (or one monitor) as an RGB PIL image via mss."""
    import mss

    with mss.mss() as sct:
        monitors = sct.monitors
        idx = monitor_index if 0 <= monitor_index < len(monitors) else 1
        shot = sct.grab(monitors[idx])
        return Image.frombytes("RGB", (shot.width, shot.height), shot.rgb)


def _warn_once(msg: str) -> None:
    try:
        print(f"[havvframe.vision] {msg}", file=sys.stderr)
    except Exception:  # noqa: BLE001
        pass
