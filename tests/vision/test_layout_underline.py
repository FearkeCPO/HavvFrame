"""Underline-based card-count detection for mod-only reward screens.

Live 2026-12-20 14:57 (3 Requiem mods, 125% UI): the cards have no text labels,
the text-mass fit failed -> fallback 4 columns -> 4 HUD plates on 3 cards.
The underline under the cards encodes the layout width even without text.
Live 15:18 (1080p, 3 players, cards WITH names): the text fit worked (n=3) but
only ONE underline was orange ("Создано"), the other two were grey ("в наличии");
an orange-only span looked like a 1-card layout -> 1 plate.  So the line mask
combines the orange test with a luminance-contrast test, and the underline fit
is only a FALLBACK used when the text-mass fit finds nothing.
"""
from __future__ import annotations

import numpy as np
import pytest

from havvframe.vision.layout_detect import _detect_by_underline, detect_cards
from havvframe.vision.screen import ScreenLayout

ORANGE = (180, 110, 70)
GREY = (120, 120, 120)


def _frame_with_underline(
    w: int = 2560, h: int = 1440, *, n: int = 3, ui_scale: float = 1.0,
    speck: bool = False, middle_orange_only: bool = False,
) -> np.ndarray:
    """Black frame with only the underline for an N-card layout (no text at all)."""
    arr = np.zeros((h, w, 3), dtype=np.uint8)
    layout = ScreenLayout.for_size(w, h, ui_scale=ui_scale, card_count=n)
    y0 = int(round(635 * layout.scale))
    for i, (_x0, _y0, _x1, _y1) in enumerate(layout.columns):
        colour = GREY if (middle_orange_only and i != n // 2) else ORANGE
        arr[y0:y0 + 6, _x0:_x1] = colour
    if speck:
        # stray orange pixels elsewhere in the band (live 14:57 capture had one at x=658)
        arr[y0:y0 + 4, 640:670] = ORANGE
    return arr


def _fit(arr: np.ndarray, ui: float = 1.0, counts=(4, 3, 2, 1)):
    h, w = arr.shape[:2]
    return _detect_by_underline(arr, w, h, ui, counts, (ui,))


@pytest.mark.parametrize("n", [1, 2, 3, 4])
def test_detects_card_count_from_underline_without_any_text(n: int):
    res = _fit(_frame_with_underline(n=n))
    assert res is not None and res.ok, res
    assert res.card_count == n
    assert res.ui_scale == 1.0
    assert res.layout is not None and res.layout.auto_detected is True
    assert res.layout.card_count == n
    assert "underline" in res.reason


def test_grey_underlines_count_too_only_the_middle_one_is_orange():
    # live 15:18 1080p: "в наличии" cards have grey lines, "Создано" an orange one;
    # the orange-only view matched a 1-card layout -> 1 plate on 3 cards.
    res = _fit(_frame_with_underline(n=3, middle_orange_only=True))
    assert res is not None and res.ok
    assert res.card_count == 3


def test_underline_ignores_stray_orange_pixels():
    res = _fit(_frame_with_underline(n=3, speck=True))
    assert res is not None and res.ok and res.card_count == 3, res


def test_underline_fit_uses_the_configured_scale_only():
    # At a wrong scale another layout can "cover" a long line; the fit is only
    # tried at the configured scale (a wrong EE.cfg is rescued by the text fit).
    assert _fit(_frame_with_underline(n=3, ui_scale=1.0), ui=1.25) is None


def test_underline_detects_1080p_layout():
    res = _fit(_frame_with_underline(1920, 1080, n=3))
    assert res is not None and res.ok and res.card_count == 3
    assert res.layout is not None and res.layout.width == 1920


def test_blank_frame_still_falls_back():
    blank = np.zeros((1440, 2560, 3), dtype=np.uint8)
    assert _fit(blank) is None
    res = detect_cards(blank, ui_scale=1.0)
    assert res.ok is False
    assert res.card_count == 4 and res.layout is None
