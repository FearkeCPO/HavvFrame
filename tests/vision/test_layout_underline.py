"""Underline-based card-count detection for mod-only reward screens.

Live 2026-12-20 14:57 (3 Requiem mods, 125% UI): the cards have no text labels,
the text-mass fit failed -> fallback 4 columns -> 4 HUD plates on 3 cards.
The orange underline under the cards still encodes the layout width
(1 card 312 px, 2 cards 634, 3 cards 956, 4 cards 1277 at 2560x1440/100%).
"""
from __future__ import annotations

import numpy as np
import pytest

from havvframe.vision.layout_detect import detect_cards
from havvframe.vision.screen import ScreenLayout

ORANGE = (180, 110, 70)


def _frame_with_underline(w: int = 2560, h: int = 1440, *, n: int = 3, ui_scale: float = 1.0,
                          speck: bool = False) -> np.ndarray:
    """Black frame with only the orange reward underline for an N-card layout."""
    arr = np.zeros((h, w, 3), dtype=np.uint8)
    layout = ScreenLayout.for_size(w, h, ui_scale=ui_scale, card_count=n)
    y0 = int(round(635 * layout.scale))
    for (_x0, _y0, _x1, _y1) in layout.columns:
        arr[y0:y0 + 6, _x0:_x1] = ORANGE
    if speck:
        # stray orange pixels elsewhere in the band (live 14:57 capture had one at x=658)
        arr[y0:y0 + 4, 640:670] = ORANGE
    return arr


@pytest.mark.parametrize("n", [1, 2, 3, 4])
def test_detects_card_count_from_underline_without_any_text(n: int):
    res = detect_cards(_frame_with_underline(n=n), ui_scale=1.0)
    assert res.ok, res.reason
    assert res.card_count == n
    assert res.ui_scale == 1.0
    assert res.layout is not None and res.layout.auto_detected is True
    assert res.layout.card_count == n
    assert "underline" in res.reason


def test_underline_ignores_stray_orange_pixels():
    res = detect_cards(_frame_with_underline(n=3, speck=True), ui_scale=1.0)
    assert res.ok and res.card_count == 3, res.reason


def test_underline_rescues_wrong_configured_ui_scale():
    # 125% in EE.cfg, but the reward screen is laid out at 100% (observed live):
    # the underline is looked for at every 5% step and the winning scale is reported.
    res = detect_cards(_frame_with_underline(n=3, ui_scale=1.0), ui_scale=1.25)
    assert res.ok and res.card_count == 3
    assert res.ui_scale == 1.0 and res.scale_search is True


def test_underline_detects_1080p_layout():
    res = detect_cards(_frame_with_underline(1920, 1080, n=3), ui_scale=1.0)
    assert res.ok and res.card_count == 3
    assert res.layout is not None and res.layout.width == 1920


def test_blank_frame_still_falls_back():
    res = detect_cards(np.zeros((1440, 2560, 3), dtype=np.uint8), ui_scale=1.0)
    assert res.ok is False
    assert res.card_count == 4 and res.layout is None
