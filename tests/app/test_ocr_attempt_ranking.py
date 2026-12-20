"""OCR attempt ranking: never let a 4-column fallback beat a correct detected layout.

Regression for the live bug 2026-12-20 14:45 (2 cards: blueprint + mod without a
text label):
  attempt 1: detection failed -> fallback 4 columns -> 2/4 ok (score 200)
  attempt 2: bogus detected 3 cards @ ui_scale 0.60 -> 1/3 ok
  attempt 3: correct detected 2 cards @ ui_scale 1.00 -> 1/2 ok
The old `(ok, score)` ranking chose attempt 1 -> 4 HUD plates on 2 items.
"""
from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from havvframe.app import ocr_attempt_rank
from havvframe.core.config import AppConfig
from havvframe.core.models import RewardCard
from havvframe.vision.screen import ScreenLayout


# --------------------------------------------------------------------------- unit
def test_ranking_prefers_detected_layout_over_fallback():
    fallback = ocr_attempt_rank(auto_detected=False, ok=2, total=4, confidence=0.0, score=200.0)
    detected = ocr_attempt_rank(auto_detected=True, ok=1, total=2, confidence=0.99, score=100.0)
    assert detected > fallback


def test_ranking_prefers_config_scale_over_bogus_detected_scale():
    bogus = ocr_attempt_rank(
        auto_detected=True, scale_matches_config=False, ok=1, total=3, confidence=0.97, score=100
    )
    correct = ocr_attempt_rank(
        auto_detected=True, scale_matches_config=True, ok=1, total=2, confidence=0.99, score=100
    )
    assert correct > bogus


def test_ranking_uses_ratio_confidence_then_counts():
    # ratio tie (2/4 == 1/2 == 0.5) -> higher detection confidence wins
    low = ocr_attempt_rank(auto_detected=True, ok=2, total=4, confidence=0.90, score=400)
    high = ocr_attempt_rank(auto_detected=True, ok=1, total=2, confidence=0.99, score=100)
    assert high > low
    # ratio & confidence tie -> the later (more settled) attempt wins over a
    # 4-column one with more "ok" cards
    later = ocr_attempt_rank(auto_detected=True, ok=1, total=2, confidence=0.99, score=100, attempt=2)
    earlier = ocr_attempt_rank(auto_detected=True, ok=2, total=4, confidence=0.99, score=200, attempt=0)
    assert later > earlier
    a = ocr_attempt_rank(auto_detected=True, ok=2, total=2, confidence=0.97, score=200, attempt=0)
    b = ocr_attempt_rank(auto_detected=True, ok=2, total=2, confidence=0.99, score=200, attempt=1)
    assert b > a


# --------------------------------------------------------------------------- integration
class _FakeOverlay:
    def __init__(self) -> None:
        self.calls: list[Any] = []
        self.shows = 0

    def set_cards(self, cards, **kw: Any) -> None:
        self.calls.append((list(cards), kw.get("layout", "<omitted>")))

    def hide_overlay(self) -> None:
        pass

    def show_overlay(self) -> None:
        self.shows += 1

    def clear(self) -> None:
        pass

    def close(self) -> None:
        pass

    def deleteLater(self) -> None:
        pass


class _SeqRecognizer:
    """Three attempts exactly like the 14:45 live screen."""

    def __init__(self) -> None:
        base = ScreenLayout.for_size(2560, 1440, ui_scale=1.0)
        self.last_layout = base
        self.last_detection = None
        self.last_run: dict[str, Any] = {}
        self.calls = 0
        # attempt 1: fallback 4 columns (auto_detected False), 2 ok (same label twice)
        four = ScreenLayout.for_size(2560, 1440, ui_scale=1.0, card_count=4)
        ok4 = RewardCard(index=0, status="ok", ru_name="Чертёж: Адаптер Эксилус для оружия")
        ok4b = RewardCard(index=1, status="ok", ru_name="Чертёж: Адаптер Эксилус для оружия")
        self.attempts = [
            (four, SimpleNamespace(ok=False, confidence=0.0),
             [ok4, ok4b, RewardCard(index=2, status="unknown"), RewardCard(index=3, status="unknown")]),
            # attempt 2: bogus detected 3 cards @ 0.60
            (replace(ScreenLayout.for_size(2560, 1440, ui_scale=0.6, card_count=3),
                     auto_detected=True, ui_scale_source="detected"),
             SimpleNamespace(ok=True, confidence=0.97),
             [RewardCard(index=0, status="ok", ru_name="Чертёж: Адаптер Эксилус для оружия"),
              RewardCard(index=1, status="unknown"), RewardCard(index=2, status="unknown")]),
            # attempt 3: correct detected 2 cards @ 1.00
            (replace(ScreenLayout.for_size(2560, 1440, ui_scale=1.0, card_count=2),
                     auto_detected=True, ui_scale_source="default"),
             SimpleNamespace(ok=True, confidence=0.992),
             [RewardCard(index=0, status="ok", ru_name="Чертёж: Адаптер Эксилус для оружия"),
              RewardCard(index=1, status="unknown")]),
        ]
        self.returned: list[list[RewardCard]] = []

    def recognize(self, **kw: Any) -> list[RewardCard]:
        i = min(self.calls, len(self.attempts) - 1)
        self.calls += 1
        layout, det, cards = self.attempts[i]
        self.last_layout = layout
        self.last_detection = det
        self.returned.append(list(cards))
        return list(cards)


@pytest.fixture
def make_app(qapp, temp_data_dir):
    created: list[Any] = []

    def _make():
        from havvframe.app import HavvFrameApp

        app = HavvFrameApp(AppConfig(), create_overlay=False)
        app._overlay = _FakeOverlay()
        app.ocr_initial_delay = 0.0
        app.ocr_retry_delay = 0.0
        app.ocr_max_attempts = 3
        app.ocr_watch_attempts = 0  # watch loop has its own tests
        created.append(app)
        return app

    yield _make
    for app in created:
        try:
            app.shutdown()
        except Exception:  # noqa: BLE001
            pass


def test_live_1445_sequence_picks_the_two_card_layout(make_app, wait_until):
    from havvframe.game.ee_log import EELogEvent

    app = make_app()
    rec = _SeqRecognizer()
    app._get_recognizer = lambda: rec  # type: ignore[method-assign]

    ev = EELogEvent("ready", "2099.874 Script [Info]: ProjectionRewardChoice.lua: Got rewards")
    object.__setattr__(ev, "batch_age", 0.05)
    app._handle_ee_event(ev)

    assert wait_until(lambda: len(app._cards) > 0, timeout=6.0)
    assert rec.calls == 3, "all three attempts should run until the end"
    assert len(app._cards) == 2, f"expected 2 cards, got {len(app._cards)}"
    assert app._last_layout is not None and app._last_layout.card_count == 2
    shown, _layout = app._overlay.calls[-1]
    assert len(shown) == 2
    assert shown[0].ru_name == "Чертёж: Адаптер Эксилус для оружия"
    assert shown[1].status == "unknown"
    assert app._overlay.calls[-1][1] is app._last_layout


# --------------------------------------------------------------------------- fallback guard
def _four_cards(ok: int) -> list[RewardCard]:
    cards = [RewardCard(index=0, status="ok", ru_name="Кхра")]
    cards += [RewardCard(index=i, status="unknown") for i in range(1, 4)]
    if ok >= 2:
        cards[1] = RewardCard(index=1, status="ok", ru_name="Нетра")
    return cards


def test_fallback_layout_with_one_ok_card_stays_hidden(make_app):
    # live 14:57: 3 mod cards, no text -> fallback 4 columns, only the local reward
    # (from EE.log) was known -> the guessed 4-plate overlay must NOT be shown.
    app = make_app()
    app._overlay = _FakeOverlay()
    app._demo_active = True
    app._last_layout = ScreenLayout.for_size(2560, 1440, ui_scale=1.0, card_count=4)
    assert app._last_layout.auto_detected is False

    app._handle_ocr_done(app._session, _four_cards(1))

    assert app._cards == []
    assert app._last_layout is None
    assert app._overlay.calls == []


def test_fallback_layout_with_two_ok_cards_is_shown(make_app):
    app = make_app()
    app._overlay = _FakeOverlay()
    app._demo_active = True
    app._last_layout = ScreenLayout.for_size(2560, 1440, ui_scale=1.0, card_count=4)

    app._handle_ocr_done(app._session, _four_cards(2))

    assert len(app._cards) == 4
    assert len(app._overlay.calls) >= 1
    assert len(app._overlay.calls[-1][0]) == 4


def test_detected_layout_with_one_ok_card_is_shown(make_app):
    app = make_app()
    app._overlay = _FakeOverlay()
    app._demo_active = True
    layout = replace(
        ScreenLayout.for_size(2560, 1440, ui_scale=1.0, card_count=3),
        auto_detected=True,
    )
    app._last_layout = layout
    cards = [
        RewardCard(index=0, status="ok", ru_name="Кхра"),
        RewardCard(index=1, status="unknown"),
        RewardCard(index=2, status="unknown"),
    ]

    app._handle_ocr_done(app._session, cards)

    assert len(app._cards) == 3
    shown, shown_layout = app._overlay.calls[-1]
    assert len(shown) == 3
    assert shown_layout is layout


def test_watchdog_detected_layout_with_zero_ok_shows_question_plates(make_app):
    # live 15:01: 3 Requiem mods, local_reward line lost (DBWIN) -> 0 ok; the
    # underline still detects 3 cards, so show three "?" plates instead of nothing.
    app = make_app()
    app._overlay = _FakeOverlay()
    app._demo_active = True
    app._watchdog_mode = True
    layout = replace(
        ScreenLayout.for_size(2560, 1440, ui_scale=1.0, card_count=3),
        auto_detected=True,
    )
    app._last_layout = layout
    app._last_detect_method = "underline"  # the underline geometry proved it is a reward screen
    cards = [RewardCard(index=i, status="unknown") for i in range(3)]

    app._handle_ocr_done(app._session, cards)

    assert app._watchdog_mode is False
    assert len(app._cards) == 3
    shown, shown_layout = app._overlay.calls[-1]
    assert len(shown) == 3 and all(c.status == "unknown" for c in shown)
    assert shown_layout is layout


def test_watchdog_text_fit_zero_ok_is_not_a_reward_screen(make_app):
    """0.3.9 live solo: the End-of-Mission summary looked like 3 cards (text fit).

    Solo relic opening has no reward-choice screen (the reward is auto-granted), so
    the HUD must not pop 3 empty "?" plates on the summary screen.  A text-fit
    layout with 0 recognised cards is not proof of a reward screen; only the
    reward underline geometry is (Requiem mods case above).
    """
    app = make_app()
    app._overlay = _FakeOverlay()
    app._demo_active = True
    app._watchdog_mode = True
    layout = replace(
        ScreenLayout.for_size(2560, 1440, ui_scale=1.0, card_count=3),
        auto_detected=True,
    )
    app._last_layout = layout
    app._last_detect_method = "text"
    cards = [RewardCard(index=i, status="unknown") for i in range(3)]

    app._handle_ocr_done(app._session, cards)

    assert app._watchdog_mode is False
    assert app._cards == []
    assert app._last_layout is None
    assert app._overlay.calls == []


def test_auto_text_layout_zero_ok_hidden_without_watchdog(make_app):
    """Same guard on the normal `Got rewards` path (if solo ever emits it)."""
    app = make_app()
    app._overlay = _FakeOverlay()
    app._demo_active = True
    layout = replace(
        ScreenLayout.for_size(2560, 1440, ui_scale=1.0, card_count=3),
        auto_detected=True,
    )
    app._last_layout = layout
    app._last_detect_method = "text"
    cards = [RewardCard(index=i, status="unknown") for i in range(3)]

    app._handle_ocr_done(app._session, cards)

    assert app._cards == []
    assert app._last_layout is None
    assert app._overlay.calls == []


def test_special_reward_without_market_slug_gets_unavailable_quote(make_app):
    # live 15:30: "Чертёж: Форма" showed "уточняется…" forever — a special reward
    # has no market slug, so no quote was ever fetched.  It must show "не продаётся".
    from havvframe.overlay.hud import price_parts

    app = make_app()
    card = RewardCard(index=2, status="ok", item_id="__special_forma_blueprint", ru_name="Чертёж: Форма")
    app._enrich_card(card)
    assert card.quote is not None
    assert card.quote.error == "no market slug"
    big, _suffix, _tail, kind = price_parts(card)
    assert (big, kind) == ("не продаётся", "unavailable")


def test_on_show_is_forwarded_even_before_cards(make_app):
    # on_show must reach the overlay even when no cards are loaded yet: it clears
    # a stale focus flag (alt-tab during a previous screen).
    app = make_app()
    app._overlay = _FakeOverlay()
    app._cards = []
    app._on_show()
    assert app._overlay.shows == 1


# --------------------------------------------------------------------------- 0.3.13: single-card underline guard
def test_single_card_underline_zero_ok_is_hidden_watchdog(make_app):
    """A lone 1-card underline fit with 0 ok is a half-rendered screen, not a reward.

    Live 23:25: 4 cards on screen; a transitional frame gave an auto underline
    layout of 1 card with 0 ok -> the HUD showed one "?" plate.  A 0-ok "?" plate
    from the underline geometry is now trusted only for 2+ cards (Requiem mods are
    3-card screens).
    """
    from types import SimpleNamespace

    app = make_app()
    app._overlay = _FakeOverlay()
    app._demo_active = True
    app._watchdog_mode = True
    layout = replace(
        ScreenLayout.for_size(1920, 1080, ui_scale=1.0, card_count=1),
        auto_detected=True,
    )
    app._last_layout = layout
    app._last_detect_method = "underline"
    det = SimpleNamespace(method="underline", confidence=0.90)
    app._last_detection = det

    app._handle_ocr_done(app._session, [RewardCard(index=0, status="unknown")])

    assert app._watchdog_mode is False
    assert app._cards == []
    assert app._last_layout is None
    assert app._overlay.calls == []


def test_single_card_underline_zero_ok_is_hidden_normal_path(make_app):
    from types import SimpleNamespace

    app = make_app()
    app._overlay = _FakeOverlay()
    app._demo_active = True
    layout = replace(
        ScreenLayout.for_size(1920, 1080, ui_scale=1.0, card_count=1),
        auto_detected=True,
    )
    app._last_layout = layout
    app._last_detect_method = "underline"
    app._last_detection = SimpleNamespace(method="underline", confidence=0.90)
    app._handle_ocr_done(app._session, [RewardCard(index=0, status="unknown")])
    assert app._cards == []
    assert app._overlay.calls == []


def test_two_card_underline_zero_ok_still_shows_question_plates(make_app):
    from types import SimpleNamespace

    app = make_app()
    app._overlay = _FakeOverlay()
    app._demo_active = True
    layout = replace(
        ScreenLayout.for_size(1920, 1080, ui_scale=1.0, card_count=2),
        auto_detected=True,
    )
    app._last_layout = layout
    app._last_detect_method = "underline"
    app._last_detection = SimpleNamespace(method="underline", confidence=0.90)
    app._handle_ocr_done(app._session, [RewardCard(index=i, status="unknown") for i in range(2)])
    assert len(app._cards) == 2
    assert app._overlay.calls
