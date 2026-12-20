"""Per-card OCR merge + re-scan watch loop (0.2.2).

Idea (user, 2026-12-20): if the mouse hovers a reward card the game's tooltip
covers the name; an OCR attempt taken at that moment reads garbage.  Instead of
one shot, keep capturing every ~1 s while the screen is open and merge results
per card: a later capture after the mouse moved fills only the missing slot,
already-known cards (and their prices) are never downgraded.
"""
from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import Any

from havvframe.app import merge_cards
from havvframe.core.config import AppConfig
from havvframe.core.models import PriceQuote, RewardCard
from havvframe.vision.screen import ScreenLayout


# --------------------------------------------------------------------------- unit: merge
def _card(i: int, status: str, name: str = "", score: float = 0.0) -> RewardCard:
    return RewardCard(index=i, status=status, ru_name=name, score=score)


def test_merge_keeps_best_known_card_per_column():
    base = [_card(0, "ok", "Бёрстон Прайм: Приёмник", 100.0), _card(1, "ambiguous", "Ортос", 80.0)]
    new = [_card(0, "unknown", "", 0.0), _card(1, "ok", "Ортос Прайм: Рукоять", 100.0)]
    merged, changed = merge_cards(base, new)
    assert changed is True
    assert [c.status for c in merged] == ["ok", "ok"]
    assert merged[1].ru_name == "Ортос Прайм: Рукоять"
    # the already-ok card object (with its quote/marks) is kept, not replaced
    assert merged[0] is base[0]


def test_merge_never_downgrades_and_keeps_old_on_tie():
    base = [_card(0, "ok", "Бёрстон", 100.0), _card(1, "ok", "Ортос", 95.0)]
    new = [_card(0, "unknown", "", 0.0), _card(1, "ok", "Ортос", 95.0)]
    merged, changed = merge_cards(base, new)
    assert changed is False
    assert merged == base
    assert merged[0] is base[0] and merged[1] is base[1]


def test_merge_replaces_only_with_better_result():
    base = [_card(0, "ok", "А", 94.0), _card(1, "ambiguous", "Б", 90.0)]
    new = [_card(0, "ok", "А", 100.0), _card(1, "ambiguous", "Б", 91.0)]
    merged, changed = merge_cards(base, new)
    assert changed is True
    assert merged[0].score == 100.0 and merged[1].score == 91.0
    # a different card count is a layout change, not a merge
    other, c2 = merge_cards(base, [_card(0, "ok")])
    assert c2 is True and len(other) == 1


# --------------------------------------------------------------------------- integration
class _FakeOverlay:
    def __init__(self) -> None:
        self.calls: list[list[Any]] = []
        self.loading_calls = 0

    def set_cards(self, cards, **kw: Any) -> None:
        self.calls.append(list(cards))

    def hide_overlay(self) -> None:
        pass

    def show_overlay(self) -> None:
        pass

    def show_loading(self, *args: Any, **kw: Any) -> None:
        self.loading_calls += 1

    def clear(self) -> None:
        pass

    def close(self) -> None:
        pass

    def deleteLater(self) -> None:
        pass


class _SeqRecognizer:
    """Returns the given per-call card lists (last one repeats)."""

    def __init__(self, seq: list[list[RewardCard]], layout: ScreenLayout) -> None:
        self.seq = [list(x) for x in seq]
        self.layout = layout
        self.last_layout = layout
        self.last_detection = SimpleNamespace(ok=True, confidence=0.99)
        self.calls = 0

    def recognize(self, **kw: Any) -> list[RewardCard]:
        i = min(self.calls, len(self.seq) - 1)
        self.calls += 1
        self.last_layout = self.layout
        self.last_detection = SimpleNamespace(ok=True, confidence=0.99)
        return [replace(c) for c in self.seq[i]]


def _layout2() -> ScreenLayout:
    return replace(ScreenLayout.for_size(2560, 1440, ui_scale=1.0, card_count=2), auto_detected=True)


def _make(tmp_path, seq, *, watch=6, interval=0.05):
    from havvframe.app import HavvFrameApp

    app = HavvFrameApp(AppConfig(), create_overlay=False)
    app._overlay = _FakeOverlay()
    app.ocr_initial_delay = 0.0
    app.ocr_retry_delay = 0.0
    app.ocr_max_attempts = 1
    app.ocr_watch_attempts = watch
    app.ocr_watch_interval = interval
    rec = _SeqRecognizer(seq, _layout2())
    app._get_recognizer = lambda: rec  # type: ignore[method-assign]
    return app, rec


def _ready():
    from havvframe.game.ee_log import EELogEvent

    ev = EELogEvent("ready", "100.0 Script [Info]: ProjectionRewardChoice.lua: Got rewards")
    object.__setattr__(ev, "batch_age", 0.05)
    return ev


def test_watch_fills_the_card_spoiled_by_a_tooltip(wait_until, temp_data_dir, qapp):
    # attempt 1 (mouse hovered a card): card 1 unreadable -> "?" plate.
    # watch capture (mouse moved): card 1 reads ok; card 0 already ok is kept.
    ok0 = RewardCard(index=0, status="ok", ru_name="Бёрстон Прайм: Приёмник", score=100.0)
    bad1 = RewardCard(index=1, status="ambiguous", ru_name="Ортос", score=80.0)
    good1 = RewardCard(index=1, status="ok", ru_name="Ортос Прайм: Рукоять", score=100.0)
    app, rec = _make(None, [[ok0, bad1], [RewardCard(index=0, status="unknown"), good1]], watch=5)
    try:
        app._handle_ee_event(_ready())
        assert wait_until(lambda: len(app._cards) == 2 and app._cards[1].status == "ok", timeout=5.0)
        assert [c.status for c in app._cards] == ["ok", "ok"]
        assert app._cards[1].ru_name == "Ортос Прайм: Рукоять"
        assert rec.calls == 2, "watch must stop once all cards are ok"
        assert len(app._overlay.calls) >= 2
    finally:
        app.shutdown()


def test_watch_keeps_known_quote_of_the_other_card(wait_until, temp_data_dir, qapp):
    ok0 = RewardCard(index=0, status="ok", ru_name="Бёрстон Прайм: Приёмник", score=100.0)
    bad1 = RewardCard(index=1, status="ambiguous", ru_name="Ортос", score=80.0)
    good1 = RewardCard(index=1, status="ok", ru_name="Ортос Прайм: Рукоять", score=100.0)
    app, rec = _make(None, [[ok0, bad1], [RewardCard(index=0, status="unknown"), good1]], watch=5)
    quote = PriceQuote(item_id="x", available=True, platinum=2, fetched_at=1)
    try:
        app._handle_ee_event(_ready())
        assert wait_until(lambda: len(app._cards) == 2, timeout=5.0)
        app._cards[0].quote = quote
        assert wait_until(lambda: app._cards[1].status == "ok", timeout=5.0)
        assert app._cards[0].quote is quote, "a known price must survive the re-scan merge"
    finally:
        app.shutdown()


def test_watch_not_started_when_all_cards_are_ok(wait_until, temp_data_dir, qapp):
    seq = [[RewardCard(index=0, status="ok", ru_name="А", score=100.0),
            RewardCard(index=1, status="ok", ru_name="Б", score=100.0)]]
    app, rec = _make(None, seq, watch=5)
    try:
        app._handle_ee_event(_ready())
        assert wait_until(lambda: len(app._cards) == 2, timeout=5.0)
        assert rec.calls == 1
    finally:
        app.shutdown()


def test_loading_pill_requested_on_ready(wait_until, temp_data_dir, qapp):
    seq = [[RewardCard(index=0, status="ok", ru_name="А", score=100.0),
            RewardCard(index=1, status="ok", ru_name="Б", score=100.0)]]
    app, rec = _make(None, seq, watch=0)
    try:
        app._handle_ee_event(_ready())
        assert wait_until(lambda: len(app._cards) == 2, timeout=5.0)
        assert app._overlay.loading_calls >= 1
    finally:
        app.shutdown()


def test_watchdog_does_not_show_the_loading_pill(wait_until, temp_data_dir, qapp):
    """0.3.12: the «идёт подсчёт» pill only for a confirmed reward screen (`Got rewards`).

    The watchdog fires on `open` alone; in solo that is the End-of-Mission summary
    (no reward-choice screen), where the pill lingered after the empty plates had
    been hidden.  In watchdog mode the pill is not requested at all; recognised
    cards are still shown once OCR finishes.
    """
    from havvframe.game.ee_log import EELogEvent

    seq = [[RewardCard(index=0, status="ok", ru_name="А", score=100.0),
            RewardCard(index=1, status="ok", ru_name="Б", score=100.0)]]
    app, rec = _make(None, seq, watch=0)
    try:
        app._handle_ee_event(EELogEvent("open", "100.0 Script [Info]: ProjectionRewardChoice.lua: Relic rewards initialized"))
        assert app._open_watchdog.isActive() and app._watchdog_mode is False
        app._on_open_watchdog()
        assert app._watchdog_mode is True
        assert wait_until(lambda: len(app._cards) == 2, timeout=5.0)
        assert app._overlay.loading_calls == 0, "no «идёт подсчёт» pill in watchdog mode"
        assert app._overlay.calls, "recognised cards are still shown"
    finally:
        app.shutdown()


def test_watchdog_zero_ok_no_pill_no_plates(wait_until, temp_data_dir, qapp):
    """Solo (watchdog, text-fit 0 ok): neither the pill nor «?» plates appear."""
    from havvframe.game.ee_log import EELogEvent

    seq = [[RewardCard(index=0, status="unknown"), RewardCard(index=1, status="unknown")]]
    app, rec = _make(None, seq, watch=0)
    try:
        app._handle_ee_event(EELogEvent("open", "100.0 Script [Info]: ProjectionRewardChoice.lua: Relic rewards initialized"))
        app._on_open_watchdog()
        assert wait_until(lambda: app._watchdog_mode is False, timeout=5.0)
        assert app._cards == []
        assert app._overlay.loading_calls == 0
        assert app._overlay.calls == []
    finally:
        app.shutdown()


def test_watch_stops_when_the_screen_closes(wait_until, temp_data_dir, qapp):
    from havvframe.game.ee_log import EELogEvent

    ok0 = RewardCard(index=0, status="ok", ru_name="А", score=100.0)
    bad1 = RewardCard(index=1, status="ambiguous", ru_name="Б", score=80.0)
    app, rec = _make(None, [[ok0, bad1]], watch=20, interval=0.05)  # would run for 1 s
    try:
        app._handle_ee_event(_ready())
        assert wait_until(lambda: rec.calls >= 2, timeout=5.0)
        app._handle_ee_event(
            EELogEvent("close", "103.0 Script [Info]: ProjectionRewardChoice.lua: Relic reward screen shut down")
        )
        calls_after_close = rec.calls
        import time as _t
        _t.sleep(0.3)
        assert rec.calls == calls_after_close, "watch must stop after close"
    finally:
        app.shutdown()


# --------------------------------------------------------------------------- 0.3.13: layout switch in watch
class _LayoutSwitchRecognizer:
    """First call: false 1-card auto "underline" layout; later: real 4-card text layout."""

    def __init__(self) -> None:
        self.calls = 0
        self.layout1 = replace(
            ScreenLayout.for_size(1920, 1080, ui_scale=1.0, card_count=1), auto_detected=True
        )
        self.layout4 = replace(
            ScreenLayout.for_size(1920, 1080, ui_scale=1.0, card_count=4), auto_detected=True
        )
        self.det1 = SimpleNamespace(ok=True, confidence=0.90, method="underline")
        self.det4 = SimpleNamespace(ok=True, confidence=0.99, method="text")
        self.last_layout = self.layout1
        self.last_detection = self.det1
        self.last_run: dict[str, Any] = {}

    def recognize(self, **kw: Any) -> list[RewardCard]:
        self.calls += 1
        if self.calls == 1:
            self.last_layout, self.last_detection = self.layout1, self.det1
            return [RewardCard(index=0, status="unknown")]
        self.last_layout, self.last_detection = self.layout4, self.det4
        return [RewardCard(index=i, status="ok", ru_name=f"Итем {i}", score=100.0) for i in range(4)]


def test_watch_adopts_a_better_layout_after_a_false_single_card_start(
    wait_until, temp_data_dir, qapp
):
    """0.3.13: a too-early first OCR may lock a false 1-card layout; the watch must fix it.

    Live 23:25: watchdog OCR (RMI pre-announcement) got 0/1 with an auto "underline"
    1-card layout -> one "?" plate; the real 4-card text layout seen by every watch
    attempt was ignored ("card count 4 != 1") until the deadline.  Now the watch
    adopts the clearly better layout (more cards, auto, all ok).
    """
    from havvframe.app import HavvFrameApp
    from havvframe.game.ee_log import EELogEvent

    app = HavvFrameApp(AppConfig(), create_overlay=False)
    app._overlay = _FakeOverlay()
    app.ocr_initial_delay = 0.0
    app.ocr_retry_delay = 0.0
    app.ocr_max_attempts = 1
    app.ocr_watch_attempts = 4
    app.ocr_watch_interval = 0.05
    rec = _LayoutSwitchRecognizer()
    app._get_recognizer = lambda: rec  # type: ignore[method-assign]
    try:
        app._handle_ee_event(
            EELogEvent("open", "100.0 Script [Info]: ProjectionRewardChoice.lua: Relic rewards initialized")
        )
        app._on_open_watchdog()
        assert wait_until(lambda: len(app._cards) == 4, timeout=5.0)
        assert rec.calls >= 2
        assert app._last_layout is not None and app._last_layout.card_count == 4
        shown = app._overlay.calls[-1]
        assert len(shown) == 4 and all(c.status == "ok" for c in shown)
    finally:
        app.shutdown()


class _WorseLayoutRecognizer:
    """4 cards (2 ok) first; later a 3-card 2-ok layout must NOT replace it."""

    def __init__(self) -> None:
        self.calls = 0
        self.layout4 = replace(
            ScreenLayout.for_size(1920, 1080, ui_scale=1.0, card_count=4), auto_detected=True
        )
        self.layout3 = replace(
            ScreenLayout.for_size(1920, 1080, ui_scale=1.0, card_count=3), auto_detected=True
        )
        self.last_layout = self.layout4
        self.last_detection = SimpleNamespace(ok=True, confidence=0.95, method="text")
        self.last_run: dict[str, Any] = {}

    def recognize(self, **kw: Any) -> list[RewardCard]:
        self.calls += 1
        if self.calls == 1:
            self.last_layout = self.layout4
            return [
                RewardCard(index=0, status="ok", ru_name="А", score=100.0),
                RewardCard(index=1, status="ok", ru_name="Б", score=100.0),
                RewardCard(index=2, status="unknown"),
                RewardCard(index=3, status="unknown"),
            ]
        self.last_layout = self.layout3
        return [
            RewardCard(index=0, status="ok", ru_name="А", score=100.0),
            RewardCard(index=1, status="ok", ru_name="Б", score=100.0),
            RewardCard(index=2, status="unknown"),
        ]


def test_watch_does_not_adopt_a_smaller_layout_with_same_ok(wait_until, temp_data_dir, qapp):
    """Guard: 4 cards (2 ok) must not be replaced by a 3-card detection with 2 ok."""
    from havvframe.app import HavvFrameApp
    from havvframe.game.ee_log import EELogEvent

    app = HavvFrameApp(AppConfig(), create_overlay=False)
    app._overlay = _FakeOverlay()
    app.ocr_initial_delay = 0.0
    app.ocr_retry_delay = 0.0
    app.ocr_max_attempts = 1
    app.ocr_watch_attempts = 3
    app.ocr_watch_interval = 0.05
    rec = _WorseLayoutRecognizer()
    app._get_recognizer = lambda: rec  # type: ignore[method-assign]
    try:
        app._handle_ee_event(
            EELogEvent("open", "100.0 Script [Info]: ProjectionRewardChoice.lua: Relic rewards initialized")
        )
        app._on_open_watchdog()
        assert wait_until(lambda: len(app._cards) == 4, timeout=5.0)
        # let all watch attempts run
        import time as _t

        _t.sleep(0.4)
        qapp.processEvents()
        assert len(app._cards) == 4, "the 3-card lower/equal-quality layout must be ignored"
        assert app._last_layout is not None and app._last_layout.card_count == 4
        assert rec.calls >= 2
    finally:
        app.shutdown()


def test_late_got_rewards_after_watchdog_restarts_ocr(wait_until, temp_data_dir, qapp):
    """0.3.13: real `Got rewards` after a watchdog-forced READY restarts the OCR pass.

    Live 23:25: watchdog OCR got a false 1-card layout (now hidden by the
    single-card underline guard); when the real `Got rewards` arrived 0.3 s later
    the state machine ignored it ("already READY") and no new OCR ran.  Now the
    late marker restarts the session with a new token and a fresh deadline.
    """
    from havvframe.app import HavvFrameApp
    from havvframe.game.ee_log import EELogEvent

    app = HavvFrameApp(AppConfig(), create_overlay=False)
    app._overlay = _FakeOverlay()
    app.ocr_initial_delay = 0.0
    app.ocr_retry_delay = 0.0
    app.ocr_max_attempts = 1
    app.ocr_watch_attempts = 0
    rec = _LayoutSwitchRecognizer()  # call 1: 1-card underline; call 2: 4 ok cards
    app._get_recognizer = lambda: rec  # type: ignore[method-assign]
    try:
        app._handle_ee_event(
            EELogEvent("open", "100.0 Script [Info]: ProjectionRewardChoice.lua: Relic rewards initialized")
        )
        app._on_open_watchdog()
        assert wait_until(lambda: app._watchdog_mode is False, timeout=5.0)
        assert app._watchdog_ready is True
        assert app._cards == [], "single-card 0-ok underline must stay hidden"
        assert rec.calls == 1
        import time as _t

        _t.sleep(0.05)  # Windows monotonic() ticks ~15.6 ms: let the clock advance
        qapp.processEvents()
        old_deadline = app.state_machine.deadline
        old_session = app._session

        # the real `Got rewards` finally arrives (late)
        app._handle_ee_event(
            EELogEvent("ready", "101.0 Script [Info]: ProjectionRewardChoice.lua: Got rewards"),
            source="dbwin",
        )
        assert wait_until(lambda: len(app._cards) == 4, timeout=5.0)
        assert all(c.status == "ok" for c in app._cards)
        assert app._watchdog_ready is False
        assert app._session > old_session
        assert app.state_machine.deadline is not None and app.state_machine.deadline > old_deadline
        assert rec.calls == 2

        # a duplicate `Got rewards` must NOT restart the OCR again
        app._handle_ee_event(
            EELogEvent("ready", "101.0 Script [Info]: ProjectionRewardChoice.lua: Got rewards"),
            source="dbwin",
        )
        qapp.processEvents()
        assert rec.calls == 2
    finally:
        app.shutdown()


def test_late_got_rewards_without_watchdog_does_not_restart(wait_until, temp_data_dir, qapp):
    """A normal `Got rewards` (no watchdog READY) must not restart anything."""
    from havvframe.app import HavvFrameApp
    from havvframe.game.ee_log import EELogEvent

    app = HavvFrameApp(AppConfig(), create_overlay=False)
    app._overlay = _FakeOverlay()
    app.ocr_initial_delay = 0.0
    app.ocr_retry_delay = 0.0
    app.ocr_max_attempts = 1
    app.ocr_watch_attempts = 0
    rec = _LayoutSwitchRecognizer()
    app._get_recognizer = lambda: rec  # type: ignore[method-assign]
    try:
        app._handle_ee_event(
            EELogEvent("open", "100.0 Script [Info]: ProjectionRewardChoice.lua: Relic rewards initialized")
        )
        app._handle_ee_event(
            EELogEvent("ready", "100.4 Script [Info]: ProjectionRewardChoice.lua: Got rewards"),
            source="dbwin",
        )
        assert wait_until(lambda: rec.calls == 1, timeout=5.0)
        assert app._watchdog_ready is False
        calls = rec.calls
        # duplicate ready -> SM ignores, no restart
        app._handle_ee_event(
            EELogEvent("ready", "100.4 Script [Info]: ProjectionRewardChoice.lua: Got rewards"),
            source="dbwin",
        )
        qapp.processEvents()
        assert rec.calls == calls
    finally:
        app.shutdown()


class _ShrinkForOneMoreOkRecognizer:
    """4 cards (2 ok) first; later 3 cards (3 ok) — must NOT shrink the layout."""

    def __init__(self) -> None:
        self.calls = 0
        self.layout4 = replace(
            ScreenLayout.for_size(1920, 1080, ui_scale=1.0, card_count=4), auto_detected=True
        )
        self.layout3 = replace(
            ScreenLayout.for_size(1920, 1080, ui_scale=1.0, card_count=3), auto_detected=True
        )
        self.last_layout = self.layout4
        self.last_detection = SimpleNamespace(ok=True, confidence=0.95, method="text")
        self.last_run: dict[str, Any] = {}

    def recognize(self, **kw: Any) -> list[RewardCard]:
        self.calls += 1
        if self.calls == 1:
            self.last_layout = self.layout4
            return [
                RewardCard(index=0, status="ok", ru_name="А", score=100.0),
                RewardCard(index=1, status="ok", ru_name="Б", score=100.0),
                RewardCard(index=2, status="unknown"),
                RewardCard(index=3, status="unknown"),
            ]
        self.last_layout = self.layout3
        return [
            RewardCard(index=0, status="ok", ru_name="А", score=100.0),
            RewardCard(index=1, status="ok", ru_name="Б", score=100.0),
            RewardCard(index=2, status="ok", ru_name="В", score=100.0),
        ]


def test_watch_does_not_shrink_4_to_3_for_one_extra_ok(wait_until, temp_data_dir, qapp):
    """0.3.13 hardening: 4x2 ok -> 3x3 ok keeps the 4-card layout (needs +2 ok to shrink)."""
    from havvframe.app import HavvFrameApp
    from havvframe.game.ee_log import EELogEvent

    app = HavvFrameApp(AppConfig(), create_overlay=False)
    app._overlay = _FakeOverlay()
    app.ocr_initial_delay = 0.0
    app.ocr_retry_delay = 0.0
    app.ocr_max_attempts = 1
    app.ocr_watch_attempts = 3
    app.ocr_watch_interval = 0.05
    rec = _ShrinkForOneMoreOkRecognizer()
    app._get_recognizer = lambda: rec  # type: ignore[method-assign]
    try:
        app._handle_ee_event(
            EELogEvent("open", "100.0 Script [Info]: ProjectionRewardChoice.lua: Relic rewards initialized")
        )
        app._on_open_watchdog()
        assert wait_until(lambda: len(app._cards) == 4, timeout=5.0)
        import time as _t

        _t.sleep(0.4)
        qapp.processEvents()
        assert len(app._cards) == 4
        assert app._last_layout is not None and app._last_layout.card_count == 4
        assert rec.calls >= 2
    finally:
        app.shutdown()


class _ThreeToFourUnknownRecognizer:
    """Solo-like: 3 unknown text cards first, then 4 unknown text cards (adopt but hide)."""

    def __init__(self) -> None:
        self.calls = 0
        self.layout3 = replace(
            ScreenLayout.for_size(1920, 1080, ui_scale=1.0, card_count=3), auto_detected=True
        )
        self.layout4 = replace(
            ScreenLayout.for_size(1920, 1080, ui_scale=1.0, card_count=4), auto_detected=True
        )
        self.last_layout = self.layout3
        self.last_detection = SimpleNamespace(ok=True, confidence=0.93, method="text")
        self.last_run: dict[str, Any] = {}

    def recognize(self, **kw: Any) -> list[RewardCard]:
        self.calls += 1
        if self.calls == 1:
            self.last_layout = self.layout3
            return [RewardCard(index=i, status="unknown") for i in range(3)]
        self.last_layout = self.layout4
        return [RewardCard(index=i, status="unknown") for i in range(4)]


def test_solo_three_to_four_zero_ok_stays_hidden(wait_until, temp_data_dir, qapp):
    """0.3.13 regression: adopting 4 unknown cards must NOT show 4 "?" plates (solo)."""
    from havvframe.app import HavvFrameApp
    from havvframe.game.ee_log import EELogEvent

    app = HavvFrameApp(AppConfig(), create_overlay=False)
    app._overlay = _FakeOverlay()
    app.ocr_initial_delay = 0.0
    app.ocr_retry_delay = 0.0
    app.ocr_max_attempts = 1
    app.ocr_watch_attempts = 4
    app.ocr_watch_interval = 0.05
    rec = _ThreeToFourUnknownRecognizer()
    app._get_recognizer = lambda: rec  # type: ignore[method-assign]
    try:
        app._handle_ee_event(
            EELogEvent("open", "100.0 Script [Info]: ProjectionRewardChoice.lua: Relic rewards initialized")
        )
        app._on_open_watchdog()
        assert wait_until(lambda: rec.calls >= 2, timeout=5.0)
        import time as _t

        _t.sleep(0.3)
        qapp.processEvents()
        assert app._cards == []
        assert app._overlay.calls == [], "no ? plates for 0-ok text layouts"
        assert app._overlay.loading_calls == 0
    finally:
        app.shutdown()


class _RequiemProtectedRecognizer:
    """3-card underline (0 ok) HUD, then a false 4-card text 0-ok frame, then 3 underline again."""

    def __init__(self) -> None:
        self.calls = 0
        self.layout3 = replace(
            ScreenLayout.for_size(1920, 1080, ui_scale=1.0, card_count=3), auto_detected=True
        )
        self.layout4 = replace(
            ScreenLayout.for_size(1920, 1080, ui_scale=1.0, card_count=4), auto_detected=True
        )
        self.last_layout = self.layout3
        self.last_detection = SimpleNamespace(ok=True, confidence=0.90, method="underline")
        self.last_run: dict[str, Any] = {}

    def recognize(self, **kw: Any) -> list[RewardCard]:
        self.calls += 1
        if self.calls == 1 or self.calls >= 3:
            self.last_layout = self.layout3
            self.last_detection = SimpleNamespace(ok=True, confidence=0.90, method="underline")
            return [RewardCard(index=i, status="unknown") for i in range(3)]
        self.last_layout = self.layout4
        self.last_detection = SimpleNamespace(ok=True, confidence=0.80, method="text")
        return [RewardCard(index=i, status="unknown") for i in range(4)]


def test_watch_keeps_underline_hud_when_zero_ok_text_layout_appears(
    wait_until, temp_data_dir, qapp
):
    """Review R1: 3-card underline "?" HUD (Requiem) must not be wiped by a false 4-card text fit.

    A known frame (live/three_cards_1453.png) gives a false 4-card text-fit @0.80 with
    0 ok; adopting it would hide the valid HUD for the rest of the screen (3 < 4 and
    still 0 ok, so it can never come back).
    """
    from havvframe.app import HavvFrameApp
    from havvframe.game.ee_log import EELogEvent

    app = HavvFrameApp(AppConfig(), create_overlay=False)
    app._overlay = _FakeOverlay()
    app.ocr_initial_delay = 0.0
    app.ocr_retry_delay = 0.0
    app.ocr_max_attempts = 1
    app.ocr_watch_attempts = 4
    app.ocr_watch_interval = 0.05
    rec = _RequiemProtectedRecognizer()
    app._get_recognizer = lambda: rec  # type: ignore[method-assign]
    try:
        app._handle_ee_event(
            EELogEvent("open", "100.0 Script [Info]: ProjectionRewardChoice.lua: Relic rewards initialized")
        )
        app._on_open_watchdog()
        assert wait_until(lambda: len(app._cards) == 3, timeout=5.0)
        assert app._last_layout is not None and app._last_layout.card_count == 3
        assert wait_until(lambda: rec.calls >= 3, timeout=5.0)
        import time as _t

        _t.sleep(0.3)
        qapp.processEvents()
        assert len(app._cards) == 3, "the 3-card underline ? HUD must stay"
        assert app._last_layout is not None and app._last_layout.card_count == 3
        assert app._overlay.loading_calls == 0
    finally:
        app.shutdown()
