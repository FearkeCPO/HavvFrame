"""HUD must follow a display resolution change while HavvFrame is running.

Live scenario (2026-12-20): HavvFrame was started on 2560x1440, then the user
switched the monitor to 1920x1080 while the app kept running.  The overlay was
created as a 2560x1440 window and stayed that size → plates computed for 1440p
were drawn at the wrong place on the 1080p screen.  `show_overlay()`/`showEvent`
and the primary screen's `geometryChanged` signal now re-place the overlay.
"""
from __future__ import annotations

import os

# Offscreen Qt only for this module; restored when its QApplication is torn down.
_PREV_QT_PLATFORM = os.environ.get("QT_QPA_PLATFORM")
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import pytest
from PySide6.QtGui import QGuiApplication

from havvframe.core.models import RewardCard


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    created = QApplication.instance() is None
    app = QApplication.instance() or QApplication(["pytest-hud-screen-change"])
    yield app
    if created:
        try:
            app.quit()
            app.shutdown()
        except Exception:  # noqa: BLE001
            pass
    if _PREV_QT_PLATFORM is None:
        os.environ.pop("QT_QPA_PLATFORM", None)
    else:
        os.environ["QT_QPA_PLATFORM"] = _PREV_QT_PLATFORM


def _overlay():
    from havvframe.overlay.hud import HudOverlay

    return HudOverlay(catalog=None, auto_show=False, foreground_watch=False)


def test_place_on_screen_uses_primary_geometry(qapp):
    ov = _overlay()
    try:
        assert ov.geometry() == QGuiApplication.primaryScreen().geometry()
    finally:
        ov.close()


def test_show_overlay_repositions_stale_geometry(qapp, monkeypatch):
    ov = _overlay()
    try:
        calls = []
        original = ov._place_on_screen

        def spy():
            calls.append(1)
            original()

        monkeypatch.setattr(ov, "_place_on_screen", spy)
        # Simulate an overlay left at 2560x1440 after the screen became smaller.
        ov.setGeometry(0, 0, 2560, 1440)
        assert ov.geometry().width() == 2560

        ov.set_cards([RewardCard(index=0, status="ok")])  # auto_show=False -> stays hidden
        assert not ov.isVisible()

        ov.show_overlay()
        assert calls, "show_overlay must re-place the overlay on the current screen"
        assert ov.geometry() == QGuiApplication.primaryScreen().geometry()
        ov.hide_overlay()
    finally:
        ov.close()


def test_screen_geometry_changed_repositions(qapp):
    ov = _overlay()
    try:
        ov.setGeometry(0, 0, 2560, 1440)
        ov._on_screen_geometry_changed()
        assert ov.geometry() == QGuiApplication.primaryScreen().geometry()
    finally:
        ov.close()


def test_place_on_screen_is_idempotent(qapp):
    ov = _overlay()
    try:
        before = ov.geometry()
        ov._place_on_screen()
        ov._place_on_screen()
        assert ov.geometry() == before
    finally:
        ov.close()
