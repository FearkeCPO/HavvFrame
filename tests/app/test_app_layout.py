"""App ↔ overlay layout propagation (v0.1.2 integration).

The recognizer returns 1–4 cards and a ``ScreenLayout`` (columns, matched UI scale,
auto-detected card count).  The app must hand that exact layout to the HUD so the
plates sit under the columns that were actually read — including when the UI scale
was auto-detected and differs from ``EE.cfg``.
"""
from __future__ import annotations

from typing import Any, Optional

import pytest

from havvframe.core.config import AppConfig
from havvframe.core.models import RewardCard
from havvframe.vision.screen import ScreenLayout


@pytest.fixture
def make_app(qapp, temp_data_dir):
    created: list[Any] = []

    def _make():
        from havvframe.app import HavvFrameApp

        app = HavvFrameApp(AppConfig(), create_overlay=False)
        created.append(app)
        return app

    yield _make
    for app in created:
        try:
            app.shutdown()
        except Exception:  # noqa: BLE001
            pass


class LayoutOverlay:
    """Fake overlay recording ``set_cards`` calls (optionally a legacy signature)."""

    def __init__(self, accept_layout: bool = True) -> None:
        self.accept_layout = accept_layout
        self.calls: list[tuple[list[Any], Any]] = []
        self.cards: list[Any] = []
        self.hidden = 0
        self.cleared = 0
        self.updates = 0
        self.closed = 0

    def set_cards(self, cards, **kw: Any) -> None:
        if kw and not self.accept_layout:
            raise TypeError("set_cards() got an unexpected keyword argument 'layout'")
        self.cards = list(cards)
        self.calls.append((list(cards), kw.get("layout", "<omitted>")))

    def hide_overlay(self) -> None:
        self.hidden += 1

    def show_overlay(self) -> None:
        pass

    def clear(self) -> None:
        self.cleared += 1

    def update(self) -> None:
        self.updates += 1

    def close(self) -> None:
        self.closed += 1

    def deleteLater(self) -> None:
        pass


def _cards(n: int = 4, status: str = "ok") -> list[RewardCard]:
    return [RewardCard(index=i, status=status) for i in range(n)]


def _layout(card_count: int = 4, ui_scale: float = 1.0) -> ScreenLayout:
    return ScreenLayout.for_size(2560, 1440, ui_scale=ui_scale, card_count=card_count)


def test_ocr_done_passes_matched_layout_to_overlay(make_app):
    app = make_app()
    ov = LayoutOverlay()
    app._overlay = ov
    app._demo_active = True
    cards = _cards(2)
    lay = _layout(2, ui_scale=1.25)
    app._last_layout = lay

    app._handle_ocr_done(app._session, cards)

    assert ov.calls, "overlay.set_cards was not called"
    shown, layout = ov.calls[-1]
    assert [c.index for c in shown] == [0, 1]
    assert layout is lay
    assert layout.card_count == 2 and layout.ui_scale == 1.25


def test_legacy_overlay_without_layout_kwarg_still_gets_cards(make_app):
    app = make_app()
    ov = LayoutOverlay(accept_layout=False)
    app._overlay = ov
    app._demo_active = True
    app._cards = _cards(4)
    app._last_layout = _layout(4)

    app._sync_overlay()

    assert ov.calls, "legacy fallback did not call set_cards"
    assert ov.calls[-1][1] == "<omitted>"
    assert len(ov.calls[-1][0]) == 4


def test_unrelated_set_cards_type_error_is_not_swallowed(make_app):
    class BrokenOverlay(LayoutOverlay):
        def set_cards(self, cards, **kw: Any) -> None:
            raise TypeError("set_cards() takes 2 positional arguments but 3 were given")

    app = make_app()
    app._overlay = BrokenOverlay()
    app._demo_active = True
    app._cards = _cards(4)
    app._last_layout = _layout(4)

    with pytest.raises(TypeError):
        app._sync_overlay()


def test_close_and_demo_end_reset_layout(make_app):
    app = make_app()
    app._overlay = LayoutOverlay()

    app._last_layout = _layout(4)
    app._on_close()
    assert app._last_layout is None

    app._last_layout = _layout(4)
    app._demo_active = True
    app._end_demo()
    assert app._last_layout is None
    assert app._demo_active is False


def test_ocr_failed_falls_back_to_auto_layout(make_app):
    app = make_app()
    ov = LayoutOverlay()
    app._overlay = ov
    app._demo_active = True
    app._last_layout = _layout(2)

    app._handle_ocr_failed(app._session, "boom")

    assert app._last_layout is None
    # 4 unknown cards, layout omitted → overlay uses its auto layout again.
    assert [c.status for c in ov.calls[-1][0]] == ["unknown"] * 4
    assert ov.calls[-1][1] == "<omitted>"


def test_demo_uses_recognizer_layout(make_app, monkeypatch, wait_until):
    from pathlib import Path

    class FakeRecognizer:
        def __init__(self) -> None:
            self.calls = 0
            self.last_layout: Optional[ScreenLayout] = None

        def recognize(self, **kw: Any):
            self.calls += 1
            self.last_layout = _layout(2, ui_scale=1.0)
            return _cards(2)

    fake = FakeRecognizer()
    app = make_app()
    ov = LayoutOverlay()
    app._overlay = ov
    monkeypatch.setattr(app, "_get_recognizer", lambda: fake)
    # Any existing image path passes the is_file() check.
    img = Path(__file__)
    app.run_demo(seconds=10.0, image=img)
    assert wait_until(lambda: bool(ov.calls), timeout=8.0)

    shown, layout = ov.calls[-1]
    assert len(shown) == 2
    assert layout is fake.last_layout
    assert app._last_layout is layout
    app._end_demo()
