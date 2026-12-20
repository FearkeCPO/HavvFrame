"""v0.1.2 resilience: stale EE.log bursts + 'open' watchdog when DBWIN loses lines.

Live evidence (2026-12-20 14:09): DBWIN delivered only ``open``; the EE.log file
flushed 15 s late at screen close and delivered ``local_reward``, ``ready``,
``focus_*`` and ``close`` in ONE batch.  The app started a session on the stale
``ready`` and immediately closed it -> OCR aborted.  Two protections are tested
here:

* ``EELogWatcher._feed`` annotates each event with ``batch_age`` (age relative to
  the newest line in the same read); the app ignores stale state-changing events.
* an ``open`` event arms a 1 s watchdog: if no ``ready`` arrives (DBWIN lost it),
  OCR starts from ``open``; the HUD is shown only when >= 1 card is recognised.
"""
from __future__ import annotations

from typing import Any

import pytest

from havvframe.core.config import AppConfig
from havvframe.core.models import RewardCard
from havvframe.game.ee_log import EELogEvent, EELogWatcher


# --------------------------------------------------------------------------- helpers
class FakeOverlay:
    def __init__(self) -> None:
        self.calls: list[Any] = []
        self.hidden = 0
        self.cleared = 0

    def set_cards(self, cards, **kw: Any) -> None:
        self.calls.append((list(cards), kw.get("layout", "<omitted>")))

    def hide_overlay(self) -> None:
        self.hidden += 1

    def show_overlay(self) -> None:
        pass

    def clear(self) -> None:
        self.cleared += 1

    def close(self) -> None:
        pass

    def deleteLater(self) -> None:
        pass


@pytest.fixture
def make_app(qapp, temp_data_dir):
    created: list[Any] = []

    def _make():
        from havvframe.app import HavvFrameApp

        app = HavvFrameApp(AppConfig(), create_overlay=False)
        app._overlay = FakeOverlay()
        app.ocr_initial_delay = 0.0
        app.ocr_retry_delay = 0.0
        app.ocr_max_attempts = 1
        app.ocr_watch_attempts = 0  # watch loop has its own tests
        # Never run the real screen capture / OCR from these unit tests.
        app._get_recognizer = lambda: FakeRecognizer([RewardCard(index=0, status="ok")])  # type: ignore[method-assign]
        created.append(app)
        return app

    yield _make
    for app in created:
        try:
            app.shutdown()
        except Exception:  # noqa: BLE001
            pass


class FakeRecognizer:
    def __init__(self, cards: list[RewardCard]) -> None:
        self._cards = cards
        self.last_layout = None
        self.last_run: dict[str, Any] = {}
        self.calls = 0

    def recognize(self, **kw: Any) -> list[RewardCard]:
        self.calls += 1
        return list(self._cards)


def _ready_line(ts: float = 937.102) -> EELogEvent:
    return EELogEvent("ready", f"{ts} Script [Info]: ProjectionRewardChoice.lua: Got rewards")


def _open_line(ts: float = 936.577) -> EELogEvent:
    return EELogEvent(
        "open", f"{ts} Script [Info]: ProjectionRewardChoice.lua: Relic rewards initialized"
    )


def _close_line(ts: float = 952.103) -> EELogEvent:
    return EELogEvent(
        "close",
        f"{ts} Script [Info]: ProjectionRewardChoice.lua: Relic reward screen shut down",
    )


# --------------------------------------------------------------------------- batch_age
def test_watcher_feed_annotates_batch_age():
    got: list[EELogEvent] = []
    w = EELogWatcher("unused.log", got.append, start_at_end=False)
    data = (
        b"936.577 Script [Info]: ProjectionRewardChoice.lua: Relic rewards initialized\n"
        b"937.102 Script [Info]: ProjectionRewardChoice.lua: Got rewards\n"
        b"952.103 Script [Info]: ProjectionRewardChoice.lua: Relic reward screen shut down\n"
    )
    w._feed(data)
    assert [e.kind for e in got] == ["open", "ready", "close"]
    assert got[0].batch_age == pytest.approx(952.103 - 936.577)
    assert got[1].batch_age == pytest.approx(952.103 - 937.102)
    assert got[2].batch_age == pytest.approx(0.0)


def test_batch_age_is_none_without_timestamp():
    got: list[EELogEvent] = []
    w = EELogWatcher("unused.log", got.append, start_at_end=False)
    w._emit(EELogEvent("reset", "EE.log rotated or truncated"))  # direct emit -> no batch_age
    assert getattr(got[0], "batch_age", None) is None


# --------------------------------------------------------------------------- stale filter
def test_fresh_file_ready_is_accepted(make_app):
    app = make_app()
    ev = _ready_line()
    object.__setattr__(ev, "batch_age", 0.2)
    app._handle_ee_event(ev, source="file")
    assert app.state_machine.state == "ready"
    assert app._session == 1


def test_stale_file_ready_is_ignored(make_app):
    app = make_app()
    ev = _ready_line()
    object.__setattr__(ev, "batch_age", 15.1)  # ready flushed together with close
    app._handle_ee_event(ev, source="file")
    assert app.state_machine.state == "idle"
    assert app._session == 0


def test_stale_batch_ready_plus_close_does_not_start_a_session(make_app):
    """Exactly the 14:09 live batch: ready (age 15 s) + close (age 0 s)."""
    app = make_app()
    rec = FakeRecognizer([RewardCard(index=0, status="ok", ru_name="X")])
    app._get_recognizer = lambda: rec  # type: ignore[method-assign]

    stale_ready = _ready_line()
    object.__setattr__(stale_ready, "batch_age", 15.001)
    close = _close_line()
    object.__setattr__(close, "batch_age", 0.0)

    app._handle_ee_event(stale_ready, source="file")
    app._handle_ee_event(close, source="file")

    assert app.state_machine.state == "idle"
    assert app._session == 0
    assert rec.calls == 0
    assert app._overlay.calls == []


def test_stale_open_does_not_arm_watchdog(make_app):
    app = make_app()
    ev = _open_line()
    object.__setattr__(ev, "batch_age", 15.5)
    app._handle_ee_event(ev, source="file")
    assert app.state_machine.state == "idle"
    assert not app._open_watchdog.isActive()


# --------------------------------------------------------------------------- open watchdog
def test_open_arms_watchdog_and_fresh_ready_cancels_it(make_app):
    app = make_app()
    app._handle_ee_event(_open_line(), source="dbwin")
    assert app.state_machine.state == "screen_open"
    assert app._open_watchdog.isActive()

    ev = _ready_line()
    object.__setattr__(ev, "batch_age", 0.1)
    app._handle_ee_event(ev, source="dbwin")
    assert app.state_machine.state == "ready"
    assert not app._open_watchdog.isActive()


def test_watchdog_starts_ocr_from_open_and_shows_hud(make_app, wait_until):
    app = make_app()
    card = RewardCard(index=0, status="ok", ru_name="Лекс Прайм (Чертеж)")
    rec = FakeRecognizer([card])
    app._get_recognizer = lambda: rec  # type: ignore[method-assign]

    app._handle_ee_event(_open_line(), source="dbwin")
    assert app._open_watchdog.isActive()
    app._on_open_watchdog()  # fire the timer manually

    assert app.state_machine.state == "ready"
    assert app._watchdog_mode is True
    assert wait_until(lambda: len(app._cards) == 1, timeout=5.0)
    assert rec.calls == 1
    assert app._overlay.calls, "overlay.set_cards must be called for recognised cards"
    assert app._overlay.calls[-1][0][0].ru_name == "Лекс Прайм (Чертеж)"
    assert app._watchdog_mode is False


def test_watchdog_suppresses_hud_when_no_cards_are_recognised(make_app, wait_until):
    app = make_app()
    rec = FakeRecognizer([RewardCard(index=i, status="unknown") for i in range(4)])
    app._get_recognizer = lambda: rec  # type: ignore[method-assign]

    app._handle_ee_event(_open_line(), source="dbwin")
    app._on_open_watchdog()

    assert app.state_machine.state == "ready"
    assert wait_until(lambda: rec.calls == 1, timeout=5.0)
    # wait until the worker's result has been processed (watchdog mode cleared)
    assert wait_until(lambda: app._watchdog_mode is False, timeout=5.0)
    assert app._overlay.calls == []
    assert app._overlay.cleared >= 1
    assert app._cards == []


def test_watchdog_does_nothing_when_already_ready(make_app):
    app = make_app()
    rec = FakeRecognizer([RewardCard(index=0, status="ok")])
    app._get_recognizer = lambda: rec  # type: ignore[method-assign]
    # The machine is already READY (e.g. a real ready arrived first).
    app.state_machine.state = "ready"
    app._on_open_watchdog()
    assert app._watchdog_mode is False
    assert rec.calls == 0


# --------------------------------------------------------------------------- 0.3.13: RMI pre-announcement
def test_open_rmi_does_not_arm_watchdog_but_opens_state(make_app):
    """OpenVoidProjectionRewardScreenRMI is a pre-announcement, not a screen.

    Live 23:25:46.805 RMI -> real init only at 23:25:51.011 (`Relic rewards
    initialized`) -> `Got rewards` 23:25:51.309.  Arming the 1 s watchdog on the
    RMI made OCR run on the previous screen / card animation.  The RMI still opens
    the state machine; the watchdog is armed only by the real `open` marker.
    """
    from havvframe.game.ee_log import EELogEvent

    app = make_app()
    rmi = EELogEvent(
        "open_rmi", "39288.820 Sys [Info]: VoidProjections: OpenVoidProjectionRewardScreenRMI"
    )
    app._handle_ee_event(rmi, source="file")
    assert app.state_machine.state == "screen_open"
    assert app._open_watchdog.isActive(), "RMI arms only the LONG fallback"
    assert app._open_watchdog.interval() == 8000, "RMI must not arm the short 2 s watchdog"

    init = EELogEvent(
        "open", "39293.828 Script [Info]: ProjectionRewardChoice.lua: Relic rewards initialized"
    )
    app._handle_ee_event(init, source="file")
    assert app._open_watchdog.isActive(), "the real open marker arms the watchdog"
    assert app._open_watchdog.interval() == 2000

    app._handle_ee_event(
        EELogEvent("ready", "39294.348 Script [Info]: ProjectionRewardChoice.lua: Got rewards"),
        source="dbwin",
    )
    assert app.state_machine.state == "ready"
    assert not app._open_watchdog.isActive()


def test_rmi_then_real_open_is_not_stale_and_ready_arrives_normally(make_app, wait_until):
    """Full 23:25 sequence: RMI ignored for timing, init -> ready -> OCR happens once."""
    from havvframe.game.ee_log import EELogEvent

    app = make_app()
    cards = [
        RewardCard(index=0, status="ok", ru_name="А", score=100.0),
        RewardCard(index=1, status="ok", ru_name="Б", score=100.0),
    ]
    rec = FakeRecognizer(cards)
    app._get_recognizer = lambda: rec  # type: ignore[method-assign]
    app.ocr_initial_delay = 0.0
    app.ocr_retry_delay = 0.0
    app.ocr_max_attempts = 1
    app.ocr_watch_attempts = 0

    app._handle_ee_event(
        EELogEvent("open_rmi", "39288.820 Sys [Info]: VoidProjections: OpenVoidProjectionRewardScreenRMI"),
        source="file",
    )
    assert app.state_machine.state == "screen_open"
    assert app._open_watchdog.interval() == 8000  # long RMI fallback only

    app._handle_ee_event(
        EELogEvent("open", "39293.828 Script [Info]: ProjectionRewardChoice.lua: Relic rewards initialized"),
        source="file",
    )
    app._handle_ee_event(
        EELogEvent("ready", "39294.348 Script [Info]: ProjectionRewardChoice.lua: Got rewards"),
        source="dbwin",
    )
    assert wait_until(lambda: len(app._cards) == 2, timeout=5.0)
    assert app.state_machine.state == "ready"
    assert app._watchdog_mode is False


def test_ready_without_open_triggers_ocr(make_app, wait_until):
    """0.3.13: a real `Got rewards` from IDLE starts OCR even without an `open` marker."""
    app = make_app()
    cards = [
        RewardCard(index=0, status="ok", ru_name="А", score=100.0),
        RewardCard(index=1, status="ok", ru_name="Б", score=100.0),
    ]
    rec = FakeRecognizer(cards)
    app._get_recognizer = lambda: rec  # type: ignore[method-assign]
    app._handle_ee_event(_ready_line(), source="dbwin")
    assert app.state_machine.state == "ready"
    assert wait_until(lambda: len(app._cards) == 2, timeout=5.0)
    assert rec.calls == 1


def test_rmi_then_got_rewards_without_init_triggers_ocr(make_app, wait_until):
    """RMI (no watchdog) -> Got rewards: ready from OPEN still starts OCR once."""
    from havvframe.game.ee_log import EELogEvent

    app = make_app()
    cards = [
        RewardCard(index=0, status="ok", ru_name="А", score=100.0),
        RewardCard(index=1, status="ok", ru_name="Б", score=100.0),
    ]
    rec = FakeRecognizer(cards)
    app._get_recognizer = lambda: rec  # type: ignore[method-assign]
    app._handle_ee_event(
        EELogEvent("open_rmi", "39288.820 Sys [Info]: VoidProjections: OpenVoidProjectionRewardScreenRMI"),
        source="file",
    )
    assert app.state_machine.state == "screen_open"
    assert app._open_watchdog.interval() == 8000  # long RMI fallback only
    app._handle_ee_event(_ready_line(), source="dbwin")
    assert app.state_machine.state == "ready"
    assert wait_until(lambda: len(app._cards) == 2, timeout=5.0)
    assert app._watchdog_mode is False
    assert rec.calls == 1


def test_watchdog_delay_is_two_seconds(make_app):
    """0.3.13: init -> Got took 1.117 s once (22:10); the watchdog must wait 2.0 s."""
    app = make_app()
    assert app.open_watchdog_delay == 2.0
    app._handle_ee_event(_open_line(), source="dbwin")
    assert app._open_watchdog.isActive()
    assert app._open_watchdog.interval() == 2000


def test_rmi_only_long_fallback_starts_ocr(make_app, wait_until):
    """Review R2: RMI with lost init+Got still gets OCR via the 6 s fallback."""
    from havvframe.game.ee_log import EELogEvent

    app = make_app()
    cards = [
        RewardCard(index=0, status="ok", ru_name="А", score=100.0),
        RewardCard(index=1, status="ok", ru_name="Б", score=100.0),
    ]
    rec = FakeRecognizer(cards)
    app._get_recognizer = lambda: rec  # type: ignore[method-assign]
    app._handle_ee_event(
        EELogEvent("open_rmi", "39288.820 Sys [Info]: VoidProjections: OpenVoidProjectionRewardScreenRMI"),
        source="file",
    )
    assert app._open_watchdog.isActive() and app._open_watchdog.interval() == 8000
    app._on_open_watchdog()  # simulate the long timer firing while still OPEN
    assert app.state_machine.state == "ready" and app._watchdog_mode is True
    assert wait_until(lambda: len(app._cards) == 2, timeout=5.0)
    assert rec.calls == 1
