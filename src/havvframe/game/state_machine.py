"""Relic reward screen state machine (see docs/research/relic-ocr-overlay.md §2.5).

::

    IDLE --open--> SCREEN_OPEN --ready--> READY --close/reset/timeout--> IDLE
    READY --focus_lost--> hidden (still READY) --focus_gained--> shown again

The machine is deliberately free of Qt / OCR / network code: feed it
:class:`~havvframe.game.ee_log.EELogEvent` objects (or raw lines) and call
:meth:`tick` periodically.  The application wires the callbacks to the recognizer
and the overlay::

    sm = RewardStateMachine(
        on_ready=lambda pool, local: start_ocr(pool, local),
        on_show=lambda: overlay.show_overlay(),
        on_hide=lambda: overlay.hide_overlay(),
        on_close=lambda: cancel_workers(),
    )

Events:
* ``relic_uid``    - collected (unique, newest :data:`max_pool`) for the mission pool;
* ``local_reward`` - remembered as the local player's ground-truth reward;
* ``open``         - ignored while READY (duplicate marker of the same screen);
* ``ready``        - fires ``on_ready`` once per screen, then ``on_show`` if focused;
* ``close`` / ``reset`` - back to IDLE, clears the pool, fires ``on_hide`` + ``on_close``
  when the screen was READY;
* ``end_of_match`` - ignored for state transitions.  The game emits
  ``EndOfMatch.lua: Initialize`` spuriously mid-mission in endless/Requiem fissures
  (observed live 2026-12-20: Dakata Requiem, Orokin Defense wave/squad changes), so it
  must neither close a screen nor clear the relic pool.  Closing is driven by the
  dedicated markers (``Relic reward screen shut down`` / ``CloseVoidProjectionRewardScreen``)
  with the 15.8 s deadline as the safety net;
* ``focus_lost`` / ``focus_gained`` - hide/show the HUD while READY; the screen stays
  READY so a focus return before the deadline restores the overlay;
* ``tick``         - 15.8 s safety deadline after ``ready`` and 20 s for a stuck
  ``SCREEN_OPEN`` (``Relic rewards initialized`` that never reached ``Got rewards``).
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Callable, Optional, Union

from .ee_log import EELogEvent, parse_ee_line

logger = logging.getLogger("havvframe.game.state_machine")

__all__ = ["IDLE", "OPEN", "READY", "RewardStateMachine", "StateSnapshot"]

IDLE = "idle"
OPEN = "screen_open"
READY = "ready"

_ReadyCb = Callable[[list[str], Optional[str]], None]
_VoidCb = Callable[[], None]


@dataclass
class StateSnapshot:
    state: str
    focused: bool
    visible: bool
    relic_uids: list[str]
    local_reward: Optional[str]
    t_open: Optional[float] = None
    t_ready: Optional[float] = None
    deadline: Optional[float] = None


class RewardStateMachine:
    """Consume EE.log events; drive OCR / HUD through callbacks."""

    def __init__(
        self,
        *,
        on_ready: Optional[_ReadyCb] = None,
        on_show: Optional[_VoidCb] = None,
        on_hide: Optional[_VoidCb] = None,
        on_close: Optional[_VoidCb] = None,
        ready_timeout: float = 15.8,
        open_timeout: float = 20.0,
        ready_debounce: float = 1.0,
        max_pool: int = 8,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.on_ready = on_ready
        self.on_show = on_show
        self.on_hide = on_hide
        self.on_close = on_close
        self.ready_timeout = ready_timeout
        self.open_timeout = open_timeout
        self.ready_debounce = ready_debounce
        self.max_pool = max_pool
        self.clock = clock

        self.state: str = IDLE
        self.focused: bool = True
        self.relic_uids: list[str] = []
        self.local_reward: Optional[str] = None
        self.t_open: Optional[float] = None
        self.t_ready: Optional[float] = None
        self.deadline: Optional[float] = None
        self._visible: bool = False
        self._last_ready: Optional[float] = None

    # ------------------------------------------------------------------ helpers
    @property
    def visible(self) -> bool:
        """True when the machine last told the HUD to show and has not hidden it."""
        return self._visible

    @property
    def is_ready(self) -> bool:
        return self.state == READY

    @property
    def is_open(self) -> bool:
        return self.state == OPEN

    @property
    def active(self) -> bool:
        return self.state != IDLE

    def snapshot(self) -> StateSnapshot:
        return StateSnapshot(
            state=self.state,
            focused=self.focused,
            visible=self._visible,
            relic_uids=list(self.relic_uids),
            local_reward=self.local_reward,
            t_open=self.t_open,
            t_ready=self.t_ready,
            deadline=self.deadline,
        )

    def reset(self) -> None:
        """Force back to IDLE without firing callbacks (shutdown / hard reset)."""
        self.state = IDLE
        self.relic_uids = []
        self.local_reward = None
        self.t_open = None
        self.t_ready = None
        self.deadline = None
        self._visible = False
        self._last_ready = None

    # ------------------------------------------------------------------ events
    def handle_event(self, event: Optional[Union[EELogEvent, str]], now: Optional[float] = None) -> str:
        """Apply one event (or a raw EE.log line). Returns the new state.

        ``None`` and non-marker lines are ignored (so callers may pass
        ``parse_ee_line(line)`` unconditionally).
        """
        now = self.clock() if now is None else float(now)
        self._expire(now)
        ev = event
        if ev is None:
            return self.state
        if isinstance(ev, str):
            ev = parse_ee_line(ev)
            if ev is None:
                return self.state
        kind = ev.kind

        if kind == "relic_uid":
            uid = ev.uid or ""
            if uid and uid not in self.relic_uids:
                self.relic_uids.append(uid)
                if len(self.relic_uids) > self.max_pool:
                    del self.relic_uids[: len(self.relic_uids) - self.max_pool]
            return self.state

        if kind == "local_reward":
            self.local_reward = ev.uid or ev.text or None
            return self.state

        if kind == "focus_lost":
            self.focused = False
            if self.state == READY and self._visible:
                self._visible = False
                self._call(self.on_hide)
            return self.state

        if kind == "focus_gained":
            self.focused = True
            if self.state == READY and not self._visible:
                self._visible = True
                self._call(self.on_show)
            return self.state

        if kind in ("open", "open_rmi"):  # 0.3.13: RMI pre-announcement counts as open
            if self.state == IDLE:
                self.state = OPEN
                self.t_open = now
            elif self.state == OPEN and kind == "open":
                # 0.3.13: an RMI can pre-announce the screen by seconds — the real
                # `open` starts the 20 s OPEN budget, not the RMI.
                self.t_open = now
            # A duplicate open marker (RMI + "Relic rewards initialized", or a
            # "Created ...swf" echo) while OPEN/READY must not restart anything.
            return self.state

        if kind == "ready":
            if self.state == READY:
                logger.info("SM ready ignored: already READY")
                return self.state  # already showing this screen; debounce duplicate
            if self._last_ready is not None and now - self._last_ready < self.ready_debounce:
                logger.info("SM ready ignored: debounce (%.3fs since last ready)", now - self._last_ready)
                return self.state
            self.state = READY
            self.t_ready = now
            self._last_ready = now
            self.deadline = now + self.ready_timeout
            logger.info("SM ready: now=%.3f deadline=%.3f state=READY", now, self.deadline)
            self._visible = False
            pool = list(self.relic_uids)
            local = self.local_reward
            self._call(self.on_ready, pool, local)
            if self.focused:
                self._visible = True
                self._call(self.on_show)
            return self.state

        if kind == "end_of_match":
            # "EndOfMatch.lua: Initialize" is emitted spuriously mid-mission in
            # endless/Requiem fissures (observed live) - never let it close the HUD
            # or clear the relic pool; dedicated close markers + deadline handle it.
            return self.state

        if kind in ("close", "reset"):
            was_ready = self.state == READY
            logger.warning(
                "SM close/reset: kind=%s was_ready=%s state_before=%s now=%.3f text=%r",
                kind,
                was_ready,
                self.state,
                now,
                str(getattr(ev, "text", ""))[:140],
            )
            self.state = IDLE
            if was_ready:
                # Debounce a stray "Got rewards" right after the close marker.
                self._last_ready = now
            self.relic_uids = []
            self.local_reward = None
            self.t_open = None
            self.t_ready = None
            self.deadline = None
            if was_ready:
                if self._visible:
                    self._visible = False
                    self._call(self.on_hide)
                self._call(self.on_close)
            return self.state

        return self.state

    def refresh_ready(self, now: Optional[float] = None) -> bool:
        """0.3.13: the real `Got rewards` came after a watchdog-forced READY.

        The screen is only now fully populated, so restart the 15.8 s deadline.
        Returns True when the machine was READY (otherwise nothing is changed).
        """
        if self.state != READY:
            return False
        now = self.clock() if now is None else float(now)
        self.t_ready = now
        self.deadline = now + self.ready_timeout
        self._last_ready = now
        logger.info("SM ready refreshed (late Got rewards): now=%.3f deadline=%.3f", now, self.deadline)
        return True

    def tick(self, now: Optional[float] = None) -> str:
        """Expire a stale READY / SCREEN_OPEN screen; returns the state."""
        now = self.clock() if now is None else float(now)
        self._expire(now)
        return self.state

    # ------------------------------------------------------------------ internals
    def _expire(self, now: float) -> None:
        if self.state == READY and self.deadline is not None and now >= self.deadline:
            # Safety hide: the close line may have been lost (EE.log flush delay etc.).
            logger.warning("SM deadline expired: now=%.3f deadline=%.3f", now, self.deadline)
            self._last_ready = now
            if self._visible:
                self._visible = False
                self._call(self.on_hide)
            self.state = IDLE
            self.relic_uids = []
            self.local_reward = None
            self.t_open = None
            self.t_ready = None
            self.deadline = None
            self._call(self.on_close)
        elif (
            self.state == OPEN
            and self.t_open is not None
            and now - self.t_open >= self.open_timeout
        ):
            # "Relic rewards initialized" without "Got rewards" for too long.
            self.state = IDLE
            self.relic_uids = []
            self.local_reward = None
            self.t_open = None

    def _call(self, cb: Optional[Callable], *args: object) -> None:
        if cb is not None:
            cb(*args)
