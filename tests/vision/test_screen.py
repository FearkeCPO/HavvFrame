"""Pure monitor selection for capturing the foreground game window (OCR monitor)."""
from __future__ import annotations

import pytest

from havvframe.vision.screen import monitor_index_for_rect


def _mon(left: int, top: int, width: int, height: int) -> dict[str, int]:
    return {"left": left, "top": top, "width": width, "height": height}


VIRTUAL = _mon(-1920, 0, 4480, 1440)  # index 0: mss virtual union, never a target
PRIMARY = _mon(0, 0, 2560, 1440)  # index 1
LEFT = _mon(-1920, 0, 1920, 1080)  # index 2, negative coordinates
MONITORS = [VIRTUAL, PRIMARY, LEFT]


def test_single_monitor_selects_monitor_1():
    assert monitor_index_for_rect((100, 100, 1900, 1000), [VIRTUAL, PRIMARY]) == 1


def test_monitor_2_with_negative_coordinates_is_selected():
    assert monitor_index_for_rect((-1900, 50, -200, 1000), MONITORS) == 2
    assert monitor_index_for_rect((-1920, 0, -1, 1080), MONITORS) == 2


def test_virtual_union_at_index_zero_is_skipped():
    # A rect inside the virtual union but not matching any physical monitor is unknown.
    assert monitor_index_for_rect((10, 10, 20, 20), [VIRTUAL], fallback=7) == 7
    assert monitor_index_for_rect((10, 10, 20, 20), MONITORS) == 1


@pytest.mark.parametrize(
    "rect",
    [
        None,
        (),
        (0, 0, 100),
        (0, 0, 10, 20, 30),
        "0,0,100,100",
        {"left": 0, "top": 0, "right": 100, "bottom": 100},
        (0, 0, "100", 100),
        (0, 0, 100.0, None),
        (0, 0, 100, float("nan")),
        (0, 0, 100, float("inf")),
        (100, 0, 100, 100),  # zero width
        (0, 100, 100, 100),  # zero height
        (200, 0, 100, 100),  # inverted
    ],
)
def test_unknown_or_broken_rect_returns_fallback(rect):
    assert monitor_index_for_rect(rect, MONITORS, fallback=1) == 1
    assert monitor_index_for_rect(rect, MONITORS, fallback=2) == 2


def test_rect_without_intersection_returns_fallback():
    assert monitor_index_for_rect((5000, 5000, 6000, 6000), MONITORS, fallback=1) == 1
    # A rect entirely in the gap between two monitors intersects neither.
    gapped = [VIRTUAL, _mon(0, 0, 1000, 1000), _mon(2000, 0, 1000, 1000)]
    assert monitor_index_for_rect((1100, 100, 1900, 900), gapped, fallback=1) == 1


def test_huge_integer_rect_and_monitor_values_fall_back():
    huge = 10**400
    assert monitor_index_for_rect((0, 0, huge, 100), MONITORS, fallback=1) == 1
    assert monitor_index_for_rect((-huge, 0, 100, 100), MONITORS, fallback=1) == 1
    assert monitor_index_for_rect((huge, 0, huge + 10, 100), MONITORS, fallback=1) == 1
    bad = [VIRTUAL, _mon(0, 0, huge, 1440)]
    assert monitor_index_for_rect((100, 100, 500, 500), bad, fallback=3) == 3
    assert monitor_index_for_rect(
        (100, 100, 500, 500),
        [VIRTUAL, _mon(-huge, 0, huge, 1440), PRIMARY],
        fallback=9,
    ) == 2


@pytest.mark.parametrize(
    "monitors",
    [
        None,
        [],
        {},
        "monitors",
        [VIRTUAL],
        [VIRTUAL, None],
        [VIRTUAL, "monitor"],
        [VIRTUAL, {}],
        [VIRTUAL, {"left": 0, "top": 0, "width": 2560}],
        [VIRTUAL, {"left": "0", "top": 0, "width": 2560, "height": 1440}],
        [VIRTUAL, {"left": 0, "top": 0, "width": 0, "height": 1440}],
        [VIRTUAL, {"left": 0, "top": 0, "width": 2560, "height": -1}],
        [VIRTUAL, {"left": float("nan"), "top": 0, "width": 2560, "height": 1440}],
        [VIRTUAL, {"left": 0, "top": 0, "width": True, "height": 1440}],
    ],
)
def test_bad_monitors_fall_back(monitors):
    assert monitor_index_for_rect((100, 100, 500, 500), monitors, fallback=3) == 3


def test_one_bad_monitor_entry_does_not_hide_valid_neighbours():
    breaks = "bad"
    # A skipped entry still occupies its list position: PRIMARY is now index 2.
    assert monitor_index_for_rect(
        (100, 100, 500, 500), [VIRTUAL, {"left": breaks}, PRIMARY]
    ) == 2
    assert monitor_index_for_rect(
        (-1900, 50, -200, 1000), [VIRTUAL, {"left": breaks}, LEFT]
    ) == 2


def test_max_intersection_area_beats_rect_centre():
    low = _mon(0, 0, 1920, 1080)
    tall = _mon(1920, 0, 1920, 1440)
    rect = (1000, 0, 2700, 1440)  # centre (1850, 720) lies on `low`
    assert monitor_index_for_rect(rect, [VIRTUAL, low, tall]) == 2


def test_equal_area_tie_prefers_closest_monitor_centre():
    big_right = _mon(1000, 0, 2000, 2000)
    small_left = _mon(0, 0, 1000, 1000)
    rect = (500, 0, 1500, 1000)  # equal 500x1000 overlap, centre (1000, 500)
    assert monitor_index_for_rect(rect, [VIRTUAL, big_right, small_left]) == 2


def test_full_tie_prefers_lowest_monitor_index():
    side = _mon(0, 0, 1920, 1080)
    other = _mon(1920, 0, 1920, 1080)
    rect = (1820, 100, 2020, 1000)  # equal overlap; centre exactly on the seam
    assert monitor_index_for_rect(rect, [VIRTUAL, side, other]) == 1
    mirrored = [VIRTUAL, _mon(0, 0, 1920, 1080), _mon(0, 0, 1920, 1080)]
    assert monitor_index_for_rect((10, 10, 20, 20), mirrored) == 1
