"""HavvFrame application controller.

Wires the safe-by-design pieces together:

* ``AlecaFrameWatcher`` (local cache, passive read) -> ``InventoryService`` -> marks;
* ``EELogWatcher`` -> ``RewardStateMachine`` -> ``RewardRecognizer`` (screen + OCR) ->
  ``MarketClient`` (public API, cheapest online price) -> ``HudOverlay``.

It never intercepts network traffic, never touches game memory and never modifies
game files (see ``docs/SAFETY.md``).
"""
from __future__ import annotations

import logging
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Optional

from PySide6.QtCore import QObject, QTimer, Signal

from . import __version__, launcher
from .core import paths, selfcheck
from .core.catalog import Catalog
from .core.config import AppConfig, clamp_hud_offset, load_config, save_config
from .core.db import Database
from .core.matching import RewardMatcher
from .core.models import InventorySnapshot, RewardCard
from .game.ee_log import EELogEvent, EELogWatcher
from .game.debug_output import DebugOutputWatcher, event_timestamp
from .game.state_machine import OPEN, READY, RewardStateMachine
from .inventory.alecaframe import AlecaFrameWatcher, read_alecaframe
from .inventory.ledger import InventoryLedger
from .inventory.service import InventoryService
from .market.account import MarketAccount
from .market.client import MarketClient
from .overlay.hud import HudOverlay
from .vision.reward_parser import RewardRecognizer
from .vision.screen import ScreenLayout

log = logging.getLogger("havvframe.app")


def ocr_attempt_rank(
    *,
    auto_detected: bool,
    scale_matches_config: bool = True,
    ok: int = 0,
    total: int = 0,
    confidence: float = 0.0,
    score: float = 0.0,
    attempt: int = 0,
) -> tuple[float, ...]:
    """Rank OCR attempts: a correct detected layout must beat a 4-column fallback.

    Live bug 2026-12-20 14:45: on a 2-card screen (one blueprint + one mod without
    a text label) attempt 1 failed auto-detection and fell back to 4 columns,
    reading one label -> ``2/4 ok``; the correct 2-card detection a second later
    read ``1/2 ok`` (the other name was covered by a hover tooltip).  The old
    ``(ok, score)`` ranking picked the fallback -> 4 plates on 2 items.

    Rank: detected layout first, then whether the UI scale matches EE.cfg
    (a bogus "detected" 3-card layout at scale 0.60 lost to the config-scale
    2-card layout), then share of recognised cards, confidence and counts.
    """
    ratio = (ok / total) if total else 0.0
    return (
        1.0 if auto_detected else 0.0,
        1.0 if scale_matches_config else 0.0,
        round(ratio, 4),
        round(float(confidence or 0.0), 4),
        int(attempt),
        int(ok),
        float(score),
    )

DEMO_IMAGE_NAME = "reward_user_0324.png"

_CARD_STATUS_RANK = {"ok": 2, "ambiguous": 1, "unknown": 0}


def card_quality(card: RewardCard) -> tuple[int, float, float]:
    """Rank one recognised card: ok > ambiguous > unknown, then score/margin."""
    status = str(getattr(card, "status", "") or "").lower()
    return (
        _CARD_STATUS_RANK.get(status, 0),
        float(getattr(card, "score", 0.0) or 0.0),
        float(getattr(card, "margin", 0.0) or 0.0),
    )


def merge_cards(
    base: Optional[list[RewardCard]], new: list[RewardCard]
) -> tuple[list[RewardCard], bool]:
    """Per-card merge of two OCR attempts with the same card count.

    Keeps the best-known result for every column: an already ``ok`` card is never
    downgraded, an ``ambiguous``/``unknown`` slot is replaced only by a better
    read.  Old card objects are kept when they win — they already carry the
    quote/marks attached by ``_handle_ocr_done``, so a later re-scan does not
    reset a known price.  Returns ``(merged, changed)``.
    """
    if not new:
        return list(base or []), False
    if base is None or len(base) != len(new):
        return list(new), True
    out = list(base)
    changed = False
    for i, new_card in enumerate(new):
        if card_quality(new_card) > card_quality(base[i]):
            out[i] = new_card
            changed = True
    return out, changed


class HavvFrameApp(QObject):
    """Long-lived controller; lives on the Qt main thread."""

    status_changed = Signal()
    notice = Signal(str)
    error = Signal(str)
    inventory_changed = Signal(object)
    #: 0.4.0: Warframe.Market account state changed (login/logout/own orders).
    account_changed = Signal()
    #: 0.4.3: a sell-order action finished (action, ok, message) — for the sell dialog.
    order_action_done = Signal(str, bool, str)
    #: 0.4.4: a single item's quote was force-refreshed (item_id, PriceQuote|None).
    item_price_updated = Signal(str, object)
    #: 0.4.6: bulk sell progress (done, total, name) / final results (list of dicts).
    batch_progress = Signal(int, int, str)
    batch_sell_done = Signal(object)
    #: 0.8.2: bulk hide/cancel of own orders finished:
    #: {"action": "hide_all"|"cancel_all", "ok", "total", "failed", "ok_ids"}.
    orders_bulk_done = Signal(object)
    #: 0.5.0: Tesseract download/install finished (ok).
    tesseract_done = Signal(bool)
    #: Emitted on the Qt main thread when a background readiness check finishes.
    selfcheck_done = Signal(object)

    # Internal signals used to hop from worker threads to the Qt main thread.
    _ee_event = Signal(object)
    _dbg_event = Signal(object)
    _aleca_payload = Signal(object)
    _aleca_error = Signal(object)
    _import_payload = Signal(object)
    _ocr_done = Signal(int, object)
    _ocr_failed = Signal(int, str)
    _quote_ready = Signal(int, int, object)
    _quote_failed = Signal(int, int, str)
    _selfcheck_done = Signal(int, object)
    #: 0.4.0: worker -> main thread for account calls (kind, payload).
    _account_result = Signal(str, object)

    def __init__(
        self,
        config: Optional[AppConfig] = None,
        *,
        create_overlay: bool = True,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self.config = config if config is not None else load_config()
        self._shutdown = False

        self.db = Database()
        self.catalog = Catalog(self.db)
        self.matcher = RewardMatcher(self.catalog)
        self.inventory = InventoryService(self.db, self.catalog)
        self.snapshot: InventorySnapshot = self.inventory.load_snapshot()
        # 0.6.0 LedgerX: собственный учёт инвентаря (shadow ledger) + переключение источника.
        self.ledger = InventoryLedger(self.db)
        # 0.6.3: рецепты крафта (assets/recipes.json) для авто-списания ингредиентов.
        try:
            from .core.recipes import load_recipes

            self.recipes = load_recipes()
        except Exception:  # noqa: BLE001
            self.recipes = {}
        self._aleca_last_error_ts = 0.0
        self._health_key: tuple[Any, ...] = ()
        self._last_health_check = 0.0
        try:
            # 0.6.7: история баланса платины — если пусто, заложить точку из последнего снимка.
            self.ledger.seed_balance_from_meta()
        except Exception:  # noqa: BLE001
            log.debug("balance seed failed", exc_info=True)
        try:
            # 0.7.1: старые плюсы из очереди сверки (лут/награды) — принять как приход.
            moved = self.ledger.resolve_positive_backlog()
            if moved:
                log.info("LedgerX: %d positive reconcile row(s) auto-classified as drop", moved)
        except Exception:  # noqa: BLE001
            log.debug("ledger backlog migration failed", exc_info=True)
        try:
            # 0.6.0: первый запуск после обновления — заложить базу LedgerX из уже
            # сохранённого снимка инвентаря (из БД), чтобы LedgerX сразу был не пуст.
            if not self.ledger.stats().get("has_state") and not self.snapshot.is_empty():
                self.ledger.apply_snapshot(self.snapshot, source="seed")
                log.info("LedgerX seeded from stored inventory snapshot")
        except Exception:  # noqa: BLE001
            log.debug("ledger seed failed", exc_info=True)
        try:
            if self.inventory_mode() == "ledgerx":
                view = self.ledger.to_snapshot()
                if not view.is_empty():
                    self.inventory.replace_snapshot(view)
                    self.snapshot = view
        except Exception:  # noqa: BLE001
            log.debug("ledger view at startup failed", exc_info=True)
        self.market = MarketClient(
            self.db,
            self.catalog,
            crossplay=bool(self.config.crossplay),
            ttl=float(self.config.market_ttl_seconds or 45),
            timeout=8.0,
            max_retries=1,
        )
        # 0.4.0: Warframe.Market account (sign-in + own orders, read-only).  Optional:
        # any failure here must never break the price client / HUD.
        self.account: Optional[MarketAccount] = None
        self._account_user: Optional[dict[str, Any]] = None
        self._my_orders: list[dict[str, Any]] = []
        self._orders_fetched_at: Optional[int] = None
        self._orders_quiet = False
        # 0.6.4: продажи WFM → LedgerX; какие ордера сняли мы сами (не продажа)
        self._wf_order_removed: set[str] = set()
        # 0.6.10: pending-наборы по id (раньше был один слот — параллельные действия путались);
        # pending значит «операция в полёте»: детектор продаж такие id не трогает.
        self._wf_delete_pending: set[str] = set()
        # 0.6.5/0.6.10: «Продано» — id → {"order": снимок ордера, "sold": сколько продано}
        self._wf_sold_pending: dict[str, dict[str, Any]] = {}
        # 0.6.10: наши PATCH количества («Изменить» / частичная продажа) — id → ожидаемое qty;
        # такое изменение количества продажей не считается.
        self._wf_update_expected: dict[str, int] = {}
        self._last_orders_poll = 0.0
        self._last_report_notice_check = 0.0
        try:
            self.account = MarketAccount(
                limiter=getattr(self.market, "limiter", None),
                user_agent=getattr(self.market, "user_agent", ""),
            )
            if self.account.is_logged_in:
                self._account_user = self.account.user
        except Exception:  # noqa: BLE001 - account is optional
            log.debug("market account unavailable", exc_info=True)
        # Lazy item/relic icons for the user UI (downloaded on demand from
        # Warframe.Market static assets; same 3 req/s limiter as price requests).
        self.icons: Optional[Any] = None
        try:
            from .core.paths import icons_cache_dir
            from .ui.item_icons import ItemIconCache

            self.icons = ItemIconCache(
                icons_cache_dir(),
                limiter=getattr(self.market, "limiter", None),
                user_agent=getattr(self.market, "user_agent", ""),
            )
        except Exception:  # noqa: BLE001 - icons are cosmetic; never break startup
            log.debug("icon cache unavailable", exc_info=True)

        self._recognizer: Optional[RewardRecognizer] = None
        self._recognizer_lock = threading.Lock()
        # The reward cards animate in for a fraction of a second after "Got rewards";
        # OCR taken immediately can read garbage (observed live 2026-12-20: cards 2/4
        # matched to the wrong item because the labels were still animating).
        self.ocr_initial_delay = 0.6
        self.ocr_retry_delay = 0.5
        self.ocr_max_attempts = 3
        #: After the quick attempts: while the screen is open and at least one card
        #: is not confidently recognised ("?"), re-capture every ~1 s and merge the
        #: result per card (a hover tooltip may have spoiled one attempt; a later
        #: capture after the mouse moved picks the name up).  Tests set this to 0.
        # 0.3.13: 8 instead of 6 — the watchdog can start up to ~2 s before the
        # cards are populated and a slow host `Got rewards` is documented at 15.4 s;
        # the READY deadline (15.8 s) stops the loop anyway.
        self.ocr_watch_attempts = 8
        self.ocr_watch_interval = 1.0
        # EE.log file events older than this (vs the newest line in the same read)
        # are ignored: the log flushes in bursts, sometimes all at close time.
        self.stale_event_age = 2.5
        # "open" watchdog: DBWIN loses ~half of the lines on some systems and the
        # EE.log can flush 15 s late; `Relic rewards initialized` arrives ~0.5-0.8 s
        # before `Got rewards`.  If no ready arrives in time, start OCR from open
        # (the HUD is shown only if at least one card is read - see _handle_ocr_done).
        # 0.3.13: `Got rewards` normally comes 0.30-0.45 s after the screen init,
        # but live 22:10 it took 1.115 s — a 1.0 s watchdog fired 0.1 s early and
        # OCR started on the card-reveal animation.  2.0 s leaves headroom.
        self.open_watchdog_delay = 2.0
        #: 0.3.13: `open_rmi` is a pre-announcement — it only arms this LONG fallback
        #: (normally init/Got arrive well within it; covers RMI with lost init+Got).
        self.rmi_watchdog_delay = 8.0
        self._watchdog_mode = False
        #: 0.3.13: READY came from the open watchdog (no real `Got rewards` yet).
        #: Kept until a real `Got rewards` arrives (restart OCR once) or on close.
        self._watchdog_ready = False
        self._overlay: Optional[HudOverlay] = None
        self._overlay_offset_kwargs = False
        if create_overlay:
            self._overlay = self._build_overlay()
        self._cards: list[RewardCard] = []
        # Layout that matched the cards of the current screen (columns, UI scale,
        # auto-detected card count) — passed to the overlay so HUD plates always
        # sit under the columns the recognizer actually read (v0.1.2).
        self._last_layout: Optional[ScreenLayout] = None
        #: How the last layout was detected: "text" | "underline" (empty = unknown).
        #: 0.3.9: 0 ok cards + a *text-fit* layout is not a reward screen (solo
        #: End-of-Mission summary looked like 3 cards -> empty "?" plates).
        self._last_detect_method: str = ""
        self._session = 0
        self._demo_active = False
        self._demo_timer: Optional[QTimer] = None
        self._selfcheck_token = 0

        self._ee_watcher: Optional[EELogWatcher] = None
        self._dbwin: Optional[DebugOutputWatcher] = None
        self._dbwin_last_ts: float = 0.0
        self._aleca_watcher: Optional[AlecaFrameWatcher] = None
        self._ee_log_file = (
            Path(self.config.ee_log_path) if self.config.ee_log_path else paths.ee_log_path()
        )
        self._aleca_file = paths.alecaframe_data_path()

        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(200)
        self._tick_timer.timeout.connect(self._on_tick)
        self._open_watchdog = QTimer(self)
        self._open_watchdog.setSingleShot(True)
        self._open_watchdog.timeout.connect(self._on_open_watchdog)

        self.state_machine = RewardStateMachine(
            on_ready=self._on_screen_ready,
            on_show=self._on_show,
            on_hide=self._on_hide,
            on_close=self._on_close,
        )

        self._ee_event.connect(self._handle_ee_event)
        self._dbg_event.connect(self._handle_dbg_event)
        self._aleca_payload.connect(self._handle_aleca_payload)
        self._aleca_error.connect(self._handle_aleca_error)
        self._import_payload.connect(self._handle_import_payload)
        self._ocr_done.connect(self._handle_ocr_done)
        self._ocr_failed.connect(self._handle_ocr_failed)
        self._quote_ready.connect(self._handle_quote_ready)
        self._quote_failed.connect(self._handle_quote_failed)
        self._selfcheck_done.connect(self._handle_selfcheck_done)
        self._account_result.connect(self._handle_account_result)

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        """Start watchers and timers (call after the QApplication exists)."""
        self._tick_timer.start()
        self._apply_tesseract_env()
        if self.config.overlay_enabled:
            self._start_ee_watcher()
        if self.config.inventory_source in ("auto", "alecaframe"):
            self._start_aleca_watcher()
        if self.account is not None and self.account.is_logged_in:
            self.refresh_my_orders(quiet=True)  # 0.4.0: own orders for the badges
        self.status_changed.emit()

    def shutdown(self) -> None:
        if self._shutdown:
            return
        self._shutdown = True
        self._selfcheck_token += 1
        self._tick_timer.stop()
        self._open_watchdog.stop()
        if self._demo_timer is not None:
            self._demo_timer.stop()
            self._demo_timer = None
        self.stop_ee_watcher()
        watcher = self._aleca_watcher
        self._aleca_watcher = None
        if watcher is not None:
            try:
                watcher.stop()
            except Exception:  # noqa: BLE001
                pass
        try:
            self.market.close()
        except Exception:  # noqa: BLE001
            pass
        if self.account is not None:
            try:
                self.account.close()
            except Exception:  # noqa: BLE001
                pass
        if self.icons is not None:
            try:
                self.icons.close()
            except Exception:  # noqa: BLE001
                pass
        if self._overlay is not None:
            try:
                self._overlay.close()
            except Exception:  # noqa: BLE001
                pass
        try:
            self.db.close()
        except Exception:  # noqa: BLE001
            pass

    def _start_ee_watcher(self) -> None:
        if self._ee_watcher is not None:
            return
        self._ee_watcher = EELogWatcher(
            self._ee_log_file, self._on_ee_event_thread, start_at_end=True
        )
        self._ee_watcher.start()
        log.info("EE.log watcher started (%s)", self._ee_log_file)
        # DBWIN (OutputDebugString) delivers the same lines without the EE.log
        # flush delay (observed 0.3-15 s).  Best-effort; the file watcher remains
        # the fallback and covers events before DBWIN started.
        if self._dbwin is None:
            try:
                dbwin = DebugOutputWatcher(self._on_dbg_event_thread)
                if dbwin.start():
                    self._dbwin = dbwin
                    log.info("DBWIN listener started (zero-delay EE.log lines)")
                else:
                    log.info("DBWIN listener unavailable (%s); using EE.log file only", dbwin.last_error)
            except Exception:  # noqa: BLE001
                log.warning("DBWIN listener failed to start", exc_info=True)

    # ------------------------------------------------------------------ overlay
    def _build_overlay(self) -> HudOverlay:
        """Create the HUD, forwarding the configured offset when supported.

        ``offset_x``/``offset_y`` (reference px 2560×1440) are provided by the
        v0.1.1 compatibility layer.  If this build's ``HudOverlay`` does not
        accept them yet, fall back to the default placement instead of crashing.
        """
        kwargs: dict[str, Any] = {"catalog": self.catalog, "foreground_watch": True}
        off_x = clamp_hud_offset(self.config.hud_offset_x)
        off_y = clamp_hud_offset(self.config.hud_offset_y)
        try:
            overlay = HudOverlay(offset_x=off_x, offset_y=off_y, **kwargs)
            self._overlay_offset_kwargs = True
            return overlay
        except TypeError as exc:
            text = str(exc)
            if "offset_x" not in text and "offset_y" not in text:
                raise
            log.info("HudOverlay does not accept offsets yet; using default placement")
            self._overlay_offset_kwargs = False
            return HudOverlay(**kwargs)

    def _apply_hud_offset(self) -> None:
        """Push the current HUD offset to the live overlay without a restart."""
        overlay = self._overlay
        if overlay is None:
            return
        off_x = int(self.config.hud_offset_x)
        off_y = int(self.config.hud_offset_y)
        # Preferred: a public setter from the overlay API.
        for name in ("set_offset", "set_hud_offset", "set_offsets"):
            setter = getattr(overlay, name, None)
            if callable(setter):
                try:
                    setter(off_x, off_y)
                    return
                except Exception:  # noqa: BLE001
                    log.debug("overlay.%s failed", name, exc_info=True)
        # Next best: plain public/private attributes.
        changed = False
        for attr, value in (
            ("_offset_x", off_x),
            ("_offset_y", off_y),
            ("offset_x", off_x),
            ("offset_y", off_y),
        ):
            if hasattr(overlay, attr):
                try:
                    setattr(overlay, attr, value)
                    changed = True
                except Exception:  # noqa: BLE001
                    pass
        if changed:
            try:
                overlay.update()
            except Exception:  # noqa: BLE001
                pass
            return
        if self._overlay_offset_kwargs:
            # Constructor-only support: rebuild the overlay with new offsets.
            self._recreate_overlay()

    def _recreate_overlay(self) -> None:
        old = self._overlay
        if old is None:
            return
        try:
            was_visible = bool(old.is_visible)
        except Exception:  # noqa: BLE001
            was_visible = False
        try:
            new = self._build_overlay()
        except Exception:  # noqa: BLE001
            log.warning("could not rebuild the HUD overlay for the new offset", exc_info=True)
            return
        self._overlay = new
        if self._cards:
            try:
                new.set_cards(self._cards)
                if not was_visible:
                    new.hide_overlay()
            except Exception:  # noqa: BLE001
                log.debug("could not restore HUD cards on the new overlay", exc_info=True)
        try:
            old.close()
            old.deleteLater()
        except Exception:  # noqa: BLE001
            pass

    def stop_ee_watcher(self) -> None:
        watcher = self._ee_watcher
        self._ee_watcher = None
        dbwin = self._dbwin
        self._dbwin = None
        self._dbwin_last_ts = 0.0
        if dbwin is not None:
            try:
                dbwin.stop()
            except Exception:  # noqa: BLE001
                pass
        if watcher is not None:
            try:
                watcher.stop()
            except Exception:  # noqa: BLE001
                pass

    def _start_aleca_watcher(self) -> None:
        if self._aleca_watcher is not None:
            return
        self._aleca_watcher = AlecaFrameWatcher(
            self._aleca_file,
            self._on_aleca_payload_thread,
            poll_interval=1.0,
            on_error=self._on_aleca_error_thread,
        )
        self._aleca_watcher.start()
        log.info("AlecaFrame watcher started (%s)", self._aleca_file)

    # ------------------------------------------------------------------ thread hops
    def _on_ee_event_thread(self, ev: EELogEvent) -> None:
        self._ee_event.emit(ev)

    def _on_dbg_event_thread(self, ev: EELogEvent) -> None:
        self._dbg_event.emit(ev)

    def _on_aleca_payload_thread(self, payload: dict) -> None:
        self._aleca_payload.emit(payload)

    def _on_aleca_error_thread(self, exc: Exception) -> None:
        self._aleca_error.emit(exc)

    def _get_recognizer(self) -> RewardRecognizer:
        with self._recognizer_lock:
            if self._recognizer is None:
                self._recognizer = RewardRecognizer(self.catalog, self.matcher)
                try:
                    log.info(
                        "OCR engine: %s",
                        type(getattr(self._recognizer, "ocr", None)).__name__,
                    )
                except Exception:  # noqa: BLE001
                    pass
            return self._recognizer

    # ------------------------------------------------------------------ EE.log / screen
    def _handle_ee_event(self, ev: EELogEvent, source: str = "file") -> None:
        if self._shutdown or ev is None:
            return
        # If DBWIN already delivered this line (or anything newer), the delayed
        # EE.log file copy is a duplicate - skip it to avoid ghost screens.
        ts = event_timestamp(ev.text)
        if ts is not None and ts <= self._dbwin_last_ts:
            return
        if source == "file":
            age = getattr(ev, "batch_age", None)
            if age is not None and age > self.stale_event_age and ev.kind != "relic_uid":
                log.info(
                    "skip stale EE event [file] kind=%s age=%.1fs text=%r",
                    ev.kind,
                    age,
                    str(ev.text)[:140],
                )
                return
        log.info("EE event [%s] kind=%s ts=%s text=%r", source, ev.kind, ts, str(ev.text)[:160])
        if self._demo_active and ev.kind in ("open", "open_rmi", "ready", "close", "reset"):
            self._end_demo()
        if ev.kind == "ready":
            self._watchdog_mode = False
            if self._watchdog_ready and self.state_machine.state == READY:
                # 0.3.13: the REAL `Got rewards` arrived after a watchdog-forced
                # READY (the watchdog started OCR on a possibly half-rendered
                # screen).  Restart the OCR pass with a fresh deadline so an early
                # / wrong result is corrected (documented init -> Got 15.4 s case).
                self._late_got_rewards()
                self.status_changed.emit()
                return
            self._watchdog_ready = False
        self.state_machine.handle_event(ev)
        if ev.kind == "local_reward":
            # 0.6.0 LedgerX: награда релика (EE.log) -> +1 в книгу учёта.
            try:
                self._ledger_record_reward(ev.uid)
            except Exception:  # noqa: BLE001
                log.debug("ledger reward hook failed", exc_info=True)
        if ev.kind == "open":
            # 0.3.13: only a real `open` (Relic rewards initialized / PostMigration)
            # arms the 2 s watchdog.  `open_rmi` is a pre-announcement that can lead
            # the real screen by seconds — arming the short watchdog on it made OCR
            # run too early (live 23:25: RMI 5.0 s before init).
            if self.state_machine.state == OPEN:
                self._arm_open_watchdog()
        elif ev.kind == "open_rmi":
            # RMI alone: only a LONG fallback (8 s), so a lost init+Got still gets
            # an OCR attempt (review R2).  init restarts the timer to 2 s; ready
            # stops it.
            if self.state_machine.state == OPEN and not self._open_watchdog.isActive():
                self._arm_open_watchdog(self.rmi_watchdog_delay)
        elif ev.kind in ("ready", "close", "reset"):
            self._open_watchdog.stop()
        if ev.kind in ("relic_uid", "open", "open_rmi"):
            self._prefetch_current_pool()
        self.status_changed.emit()

    def _handle_dbg_event(self, ev: EELogEvent) -> None:
        if self._shutdown or ev is None:
            return
        ts = event_timestamp(ev.text)
        if ts is not None and ts <= self._dbwin_last_ts:
            return  # duplicate / older than what DBWIN already delivered
        log.info("EE event [dbwin] kind=%s ts=%s text=%r", ev.kind, ts, str(ev.text)[:160])
        self._handle_ee_event(ev, source="dbwin")
        if ts is not None and ts > self._dbwin_last_ts:
            self._dbwin_last_ts = ts

    def _prefetch_current_pool(self) -> None:
        uids = list(self.state_machine.relic_uids)
        if not uids:
            return
        try:
            pool = self.catalog.reward_pool(uids)
        except Exception:  # noqa: BLE001
            return
        if pool:
            try:
                self.market.prefetch(pool)
            except Exception:  # noqa: BLE001
                pass

    def _on_screen_ready(self, pool: list[str], local: Optional[str]) -> None:
        """State machine callback: the reward screen is fully populated."""
        self._open_watchdog.stop()
        log.info(
            "on_ready: pool=%d local=%s session=%d state=%s",
            len(pool or []),
            bool(local),
            self._session,
            self.state_machine.state,
        )
        if self._shutdown or self._overlay is None:
            return
        if self._demo_active:
            self._end_demo()
        # Tell the player the app is working: a small "HavvFrame · идёт подсчёт…"
        # pill appears right away (before OCR finishes); set_cards()/clear()
        # replace or remove it.
        # 0.3.12: NOT in watchdog mode — the watchdog fires on `open` alone, and in
        # solo that is the End-of-Mission summary (no reward-choice screen): the
        # pill lingered there after the empty plates were hidden.  The pill is
        # shown only when the game confirmed the reward screen (`Got rewards`).
        try:
            if not self._watchdog_mode:
                self._overlay.show_loading()
        except Exception:  # noqa: BLE001 - fake/legacy overlay without the pill
            log.debug("overlay.show_loading failed", exc_info=True)
        self._session += 1
        token = self._session
        self._cards = []
        self._last_detect_method = ""
        pool_items: Optional[list[dict[str, Any]]] = None
        if pool:
            try:
                pool_items = self.catalog.reward_pool(pool)
            except Exception:  # noqa: BLE001
                pool_items = None
        if pool_items:
            try:
                self.market.prefetch(pool_items)
            except Exception:  # noqa: BLE001
                pass

        def work() -> None:
            log.info("OCR worker started (token=%d, pool=%d)", token, len(pool_items or []))
            try:
                time.sleep(self.ocr_initial_delay)
                runs: list[tuple[tuple[float, ...], list[RewardCard], Optional[ScreenLayout], Any]] = []
                attempts = max(1, int(self.ocr_max_attempts))
                for attempt in range(attempts):
                    if self._session != token:
                        log.info("OCR worker: session changed before attempt %d; abort", attempt + 1)
                        return  # screen closed / new screen / demo ended
                    recognizer = self._get_recognizer()
                    log.info("OCR worker: capture + recognize (attempt %d/%d)", attempt + 1, attempts)
                    cards = recognizer.recognize(pool=pool_items, local_item=local)
                    layout = getattr(recognizer, "last_layout", None)
                    # v0.1.1: the recognizer returns 1–4 cards (solo / 2 / 3 / 4 players).
                    total = len(cards)
                    ok = sum(1 for c in cards if c.status == "ok")
                    score = sum(float(c.score or 0.0) for c in cards)
                    det = getattr(recognizer, "last_detection", None)
                    auto = bool(getattr(layout, "auto_detected", False))
                    confidence = float(getattr(det, "confidence", 0.0) or 0.0) if det else 0.0
                    scale_src = str(getattr(layout, "ui_scale_source", "default") or "default")
                    scale_ok = scale_src in ("config", "env", "default")
                    key = ocr_attempt_rank(
                        auto_detected=auto,
                        scale_matches_config=scale_ok,
                        ok=ok,
                        total=total,
                        confidence=confidence,
                        score=score,
                        attempt=attempt,
                    )
                    log.info(
                        "OCR attempt %d/%d: %d/%d ok, score=%.1f, detect=%s, method=%s, conf=%.2f, cards=%d",
                        attempt + 1,
                        attempts,
                        ok,
                        total,
                        score,
                        "auto" if auto else "fallback",
                        str(getattr(det, "method", "") or "") or "-",
                        confidence,
                        total,
                    )
                    runs.append((key, list(cards), layout, det))
                    if total == 0 or ok >= total:
                        break
                    if attempt < attempts - 1:
                        time.sleep(self.ocr_retry_delay)
                if not runs:
                    return
                best_idx = max(range(len(runs)), key=lambda i: runs[i][0])
                _best_key, best_cards, best_layout, best_det = runs[best_idx]
                best_method = str(getattr(best_det, "method", "") or "")
                # Per-card merge across the quick attempts: the best attempt picks
                # the layout (card count), and every other attempt with the same
                # card count may fill a slot that the best one left "?".
                merged: list[RewardCard] = list(best_cards)
                for i, (_key, cards, _layout, _det) in enumerate(runs):
                    if i == best_idx or len(cards) != len(merged):
                        continue
                    merged, _changed = merge_cards(merged, cards)
                if self._session != token:
                    return
                self._last_layout = best_layout
                self._last_detect_method = best_method
                self._ocr_done.emit(token, list(merged))
                # Watch: while the screen is open and some card is still not
                # confidently recognised, re-capture once a second and merge only
                # improvements (known cards/prices are never downgraded).  Stops
                # when all cards are ok, the screen closes, or the budget is spent.
                watch = max(0, int(self.ocr_watch_attempts))
                interval = max(0.05, float(self.ocr_watch_interval))

                def _ok_count(items: list[RewardCard]) -> int:
                    return sum(1 for c in items if c.status == "ok")

                for w in range(watch):
                    ok_now = _ok_count(merged)
                    if ok_now >= len(merged):
                        break
                    time.sleep(interval)
                    if self._session != token or self._shutdown or not self.state_machine.is_ready:
                        break
                    recognizer = self._get_recognizer()
                    log.info(
                        "OCR watch: capture + recognize (%d/%d, %d/%d ok)",
                        w + 1,
                        watch,
                        ok_now,
                        len(merged),
                    )
                    cards = recognizer.recognize(pool=pool_items, local_item=local)
                    new_layout = getattr(recognizer, "last_layout", None)
                    new_det = getattr(recognizer, "last_detection", None)
                    new_method = str(getattr(new_det, "method", "") or "")
                    if len(cards) != len(merged):
                        # 0.3.13: allow the watch to FIX a wrong initial layout.
                        # The first OCR can run too early (RMI pre-announcement /
                        # card-reveal animation): live 23:25 it locked a false
                        # 1-card "underline" layout and then rejected the real
                        # 4-card recognition for the whole watch loop.  Adopt a
                        # different card count only when it is clearly better:
                        #   * more `ok` cards than now, or
                        #   * both have 0 ok and the new one is auto-detected with
                        #     more cards (e.g. 1-card underline false positive ->
                        #     real 4-card text-fit layout).
                        new_ok = _ok_count(cards)
                        new_auto = bool(getattr(new_layout, "auto_detected", False))
                        take = bool(
                            new_ok > ok_now
                            and (new_auto or new_ok >= 2)
                            and new_layout is not None
                        )
                        # 0.3.13: shrinking the card count is riskier (a card may
                        # just be hidden behind a tooltip) — demand a clear gain
                        # (at least 2 more ok cards), e.g. 4x2 -> 3x3 stays as is.
                        if take and len(cards) < len(merged) and new_ok < ok_now + 2:
                            take = False
                        if (
                            not take
                            and ok_now == 0
                            and new_ok == 0
                            and new_auto
                            and new_layout is not None
                            and len(cards) > len(merged)
                        ):
                            # 0.3.13 / review R1: never let a 0-ok *text-fit*
                            # layout wipe a valid >=2-card underline "?" HUD
                            # (Requiem 3 underline -> false text 4 @0.80 would
                            # hide the HUD for the rest of the screen and could
                            # never come back: 3 < 4 and still 0 ok).
                            # Allowed: a 1-card underline false positive -> the
                            # real text layout; or underline -> underline growth.
                            if (
                                best_method == "underline"
                                and len(merged) >= 2
                                and new_method != "underline"
                            ):
                                take = False
                            else:
                                take = True
                        if not take:
                            log.info(
                                "OCR watch: card count %d != %d (new_ok=%d, method=%s, conf=%.2f) - attempt ignored",
                                len(cards),
                                len(merged),
                                new_ok,
                                new_method or "-",
                                float(getattr(new_det, "confidence", 0.0) or 0.0),
                            )
                            continue
                        log.info(
                            "OCR watch: layout changed %d -> %d cards (%d ok, method=%s) - adopting new layout",
                            len(merged),
                            len(cards),
                            new_ok,
                            new_method or "-",
                        )
                        merged = list(cards)
                        best_layout = new_layout
                        best_det = new_det
                        best_method = new_method
                        if self._session == token:
                            self._last_layout = best_layout
                            self._last_detect_method = best_method
                            self._ocr_done.emit(token, list(merged))
                        continue
                    merged, changed = merge_cards(merged, cards)
                    ok_new = _ok_count(merged)
                    log.info("OCR watch: %d/%d ok, changed=%s", ok_new, len(merged), bool(changed))
                    if changed and self._session == token:
                        self._last_layout = best_layout
                        self._last_detect_method = best_method
                        self._ocr_done.emit(token, list(merged))
            except Exception as exc:  # noqa: BLE001
                log.exception("OCR failed: %s: %s", type(exc).__name__, exc)
                self._ocr_failed.emit(token, f"{type(exc).__name__}: {exc}")
            except BaseException as exc:  # noqa: BLE001 - e.g. asyncio.CancelledError
                # Never let a worker die silently (windowed exe has no stderr).
                log.exception("OCR worker crashed: %s: %s", type(exc).__name__, exc)
                self._ocr_failed.emit(token, f"{type(exc).__name__}: {exc}")

        threading.Thread(target=work, name="havvframe-ocr", daemon=True).start()
        log.info("reward screen ready: pool=%d local=%s", len(pool_items or []), bool(local))

    # ------------------------------------------------------------------ open watchdog
    def _arm_open_watchdog(self, delay: Optional[float] = None) -> None:
        """Start (or restart) the fallback OCR timer for an `open` event."""
        value = self.open_watchdog_delay if delay is None else float(delay)
        delay_ms = int(max(100, int(value * 1000)))
        self._open_watchdog.start(delay_ms)

    def _on_open_watchdog(self) -> None:
        """No `Got rewards` arrived after `open` - try OCR starting from the open event.

        DBWIN loses some lines on some systems and EE.log can be flushed 15 s late,
        so the single `Got rewards` line is not a reliable trigger.  `open` (Relic
        rewards initialized) precedes `Got rewards` by 0.3-0.5 s normally (1.1 s was
        seen), hence the 2.0 s delay; by then the cards are rendered.  `open_rmi`
        arms only a long 8 s fallback (0.3.13).
        A screen without rewards (a "stay/extract" prompt that gets force-closed)
        produces 0 recognised cards and is then NOT shown (see _handle_ocr_done).
        """
        if self._shutdown or self._demo_active:
            return
        if self.state_machine.state != OPEN:
            return
        waited = float(self._open_watchdog.interval()) / 1000.0 or float(self.open_watchdog_delay)
        log.info(
            "open watchdog: no 'Got rewards' within %.1fs - trying OCR from 'open'",
            waited,
        )
        self._watchdog_mode = True
        self.state_machine.handle_event(EELogEvent("ready", "watchdog: open + %.1fs" % waited))
        if self.state_machine.state != READY:
            self._watchdog_mode = False
            log.info("open watchdog: state is %s (not ready) - skipped", self.state_machine.state)
        else:
            self._watchdog_ready = True

    def _late_got_rewards(self) -> None:
        """0.3.13: real `Got rewards` after the watchdog had already forced READY.

        Restart the OCR session (new token invalidates the old worker, fresh 15.8 s
        deadline, loading pill) — the watchdog's early scan may have missed cards
        or picked a transitional layout.
        """
        log.info("late 'Got rewards' after watchdog READY - restarting OCR")
        self._watchdog_ready = False
        try:
            self.state_machine.refresh_ready()
        except Exception:  # noqa: BLE001
            pass
        try:
            if self._overlay is not None:
                self._overlay.clear()
        except Exception:  # noqa: BLE001
            pass
        self._cards = []
        self._last_layout = None
        self._last_detect_method = ""
        pool = list(self.state_machine.relic_uids)
        local = self.state_machine.local_reward
        self._on_screen_ready(pool, local)

    def _on_show(self) -> None:
        if self._overlay is not None:
            # Always forward: even with no cards yet this resets the overlay's
            # stale focus flag (alt-tab during a previous screen used to leave
            # _focus_ok=False and hide all later HUDs).
            self._overlay.show_overlay()

    def _on_hide(self) -> None:
        if self._overlay is not None:
            self._overlay.hide_overlay()

    def _on_close(self) -> None:
        self._open_watchdog.stop()
        self._watchdog_mode = False
        log.warning(
            "on_close: session %d -> %d; sm.state=%s focused=%s visible=%s cards=%d",
            self._session,
            self._session + 1,
            self.state_machine.state,
            getattr(self.state_machine, "focused", "?"),
            getattr(self.state_machine, "_visible", "?"),
            len(self._cards),
        )
        self._session += 1
        self._cards = []
        self._last_layout = None
        self._last_detect_method = ""
        self._watchdog_ready = False
        if self._overlay is not None:
            self._overlay.clear()

    def _on_tick(self) -> None:
        if self._shutdown:
            return
        try:
            self.state_machine.tick()
        except Exception:  # noqa: BLE001
            log.exception("state machine tick failed")
        try:
            self._check_inventory_health()
        except Exception:  # noqa: BLE001
            log.debug("inventory health check failed", exc_info=True)
        try:
            self._maybe_poll_orders()
        except Exception:  # noqa: BLE001
            log.debug("orders poll failed", exc_info=True)
        try:
            self._maybe_daily_report_notice()
        except Exception:  # noqa: BLE001
            log.debug("daily report notice failed", exc_info=True)

    def _maybe_poll_orders(self) -> None:
        """0.6.4: раз в ~2 мин обновлять свои ордера, чтобы замечать продажи."""
        if self._shutdown or not self._account_user:
            return
        acc = self.account
        if acc is None or not acc.is_logged_in:
            return
        now = time.monotonic()
        if now - self._last_orders_poll < 120.0:
            return
        fetched = self._orders_fetched_at
        if fetched is not None and time.time() - int(fetched) < 120:
            return
        self._last_orders_poll = now
        self.refresh_my_orders(quiet=True)

    # ------------------------------------------------------------------ 0.6.0 LedgerX
    def inventory_mode(self) -> str:
        value = str(getattr(self.config, "inventory_mode", "alecaframe") or "alecaframe").lower()
        return value if value in ("alecaframe", "ledgerx") else "alecaframe"

    def _apply_inventory_view(self) -> None:
        """0.6.0: показать инвентарь из выбранного источника (LedgerX / AlecaFrame)."""
        if self.inventory_mode() == "ledgerx":
            try:
                view = self.ledger.to_snapshot()
            except Exception:  # noqa: BLE001
                view = None
            if view is not None:
                self.inventory.replace_snapshot(view)
                self.snapshot = view
        else:
            try:
                self.snapshot = self.inventory.load_snapshot(refresh=True)
            except Exception:  # noqa: BLE001
                pass
        try:
            self._refresh_cards_marks()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.inventory_changed.emit(self.snapshot)
        except Exception:  # noqa: BLE001
            pass
        self.status_changed.emit()

    def set_inventory_mode(self, mode: str) -> None:
        value = str(mode or "").lower()
        if value not in ("alecaframe", "ledgerx") or value == self.inventory_mode():
            return
        self.config.inventory_mode = value
        self._persist_config()
        self._apply_inventory_view()
        self.notice.emit(
            "Источник инвентаря: "
            + ("LedgerX — собственный учёт" if value == "ledgerx" else "AlecaFrame")
        )

    def launch_alecaframe(self) -> bool:
        """0.8.1: запустить AlecaFrame (Overwolf) — из приветствия и подсказок.

        Сначала ярлык из меню «Пуск» (Overwolf\AlecaFrame.lnk), затем OverwolfLauncher.exe.
        Возвращает True, если запуск удалось инициировать (окно откроется не мгновенно).
        """
        if sys.platform != "win32":
            return False
        candidates: list[Path] = []
        try:
            appdata = os.environ.get("APPDATA") or ""
            if appdata:
                candidates.append(
                    Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
                    / "Overwolf" / "AlecaFrame.lnk"
                )
        except Exception:  # noqa: BLE001
            pass
        try:
            for env in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
                base = os.environ.get(env) or ""
                if base:
                    candidates.append(Path(base) / "Overwolf" / "OverwolfLauncher.exe")
        except Exception:  # noqa: BLE001
            pass
        startfile = getattr(os, "startfile", None)
        if not callable(startfile):
            return False
        for cand in candidates:
            try:
                if cand.is_file():
                    startfile(str(cand))
                    return True
            except Exception:  # noqa: BLE001
                continue
        return False

    def set_ledger_enabled(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if bool(getattr(self.config, "ledger_enabled", True)) == enabled:
            return
        self.config.ledger_enabled = enabled
        self._persist_config()
        self.notice.emit("LedgerX: сбор " + ("включён" if enabled else "выключен"))
        self.status_changed.emit()

    def ledger_status(self) -> dict[str, Any]:
        try:
            st = dict(self.ledger.stats())
        except Exception:  # noqa: BLE001
            st = {}
        st["enabled"] = bool(getattr(self.config, "ledger_enabled", True))
        st["mode"] = self.inventory_mode()
        try:
            st["recent"] = self.ledger.events(limit=5)
        except Exception:  # noqa: BLE001
            st["recent"] = []
        return st

    def platinum_report(self) -> dict[str, Any]:
        """0.6.6: сводка по платине для страницы «Отчётность» (день/неделя/месяц)."""
        try:
            return self.ledger.platinum_report()
        except Exception:  # noqa: BLE001
            return {}

    # ------------------------------------------------------------------ 0.6.7: цели / ручные операции / уведомления
    def mark_welcome_seen(self) -> None:
        """0.7.0: приветствие показано — больше не открывать при старте."""
        try:
            if not bool(getattr(self.config, "welcome_seen", False)):
                self.config.welcome_seen = True
                self._persist_config()
        except Exception:  # noqa: BLE001
            pass

    def add_manual_plat(self, delta: int, category: str = "", item: str = "", note: str = "") -> bool:
        """0.6.7: ручная платиновая операция (расход «−» или доход «+»)."""
        try:
            d = int(delta)
        except (TypeError, ValueError):
            return False
        if d == 0:
            return False
        cat = str(category or "").strip() or ("purchase" if d < 0 else "trade")
        try:
            self.ledger.add_plat(
                d, cat, str(item or ""), 1, abs(d), source="manual", note=str(note or "")
            )
        except Exception:  # noqa: BLE001
            return False
        self.notice.emit(("Расход" if d < 0 else "Доход") + f" записан: {abs(d)} пл.")
        try:
            self._check_platinum_goals()
        except Exception:  # noqa: BLE001
            pass
        self.status_changed.emit()
        return True

    def set_platinum_goals(
        self,
        day: Optional[int] = None,
        week: Optional[int] = None,
        month: Optional[int] = None,
    ) -> None:
        """0.6.7: цели по платине (0 = выкл); сохраняются в конфиг."""
        changed = False
        for key, val in (
            ("platinum_goal_day", day),
            ("platinum_goal_week", week),
            ("platinum_goal_month", month),
        ):
            if val is None:
                continue
            try:
                v = max(0, int(val))
            except (TypeError, ValueError):
                continue
            if int(getattr(self.config, key, 0) or 0) != v:
                setattr(self.config, key, v)
                changed = True
        if changed:
            self._persist_config()
            try:
                self._check_platinum_goals()
            except Exception:  # noqa: BLE001
                pass
            self.status_changed.emit()

    @staticmethod
    def _platinum_period_ids(now: Optional[float] = None) -> dict[str, str]:
        import datetime as _dt

        d = _dt.date.fromtimestamp(time.time() if now is None else float(now))
        iso = d.isocalendar()
        return {
            "day": d.strftime("%Y-%m-%d"),
            "week": f"{iso[0]}-W{iso[1]:02d}",
            "month": d.strftime("%Y-%m"),
        }

    def _check_platinum_goals(self) -> None:
        """0.6.7: уведомление «Дневная/Недельная/Месячная цель выполнена» (один раз за период)."""
        goals = {
            "day": int(getattr(self.config, "platinum_goal_day", 0) or 0),
            "week": int(getattr(self.config, "platinum_goal_week", 0) or 0),
            "month": int(getattr(self.config, "platinum_goal_month", 0) or 0),
        }
        if not any(goals.values()):
            return
        try:
            rep = self.ledger.platinum_report()
        except Exception:  # noqa: BLE001
            return
        ids = self._platinum_period_ids()
        try:
            seen = dict(self.ledger.meta_get("goal_notify", {}) or {})
        except Exception:  # noqa: BLE001
            seen = {}
        keys = {"day": "today", "week": "week", "month": "month"}
        labels = {"day": "Дневная", "week": "Недельная", "month": "Месячная"}
        changed = False
        for k, goal in goals.items():
            if goal <= 0:
                continue
            try:
                earned = int((rep.get(keys[k]) or {}).get("earned") or 0)
            except Exception:  # noqa: BLE001
                earned = 0
            if earned >= goal and seen.get(k) != ids[k]:
                seen[k] = ids[k]
                changed = True
                self.notice.emit(
                    f"{labels[k]} цель выполнена: заработано {earned} пл. (цель {goal} пл.)"
                )
        if changed:
            try:
                self.ledger.meta_set("goal_notify", seen)
            except Exception:  # noqa: BLE001
                pass

    def _maybe_daily_report_notice(self) -> None:
        """0.6.7: при смене даты — уведомление «Отчёт за вчера: заработано N пл.»."""
        now = time.monotonic()
        if now - self._last_report_notice_check < 60.0:
            return
        self._last_report_notice_check = now
        import datetime as _dt

        today = _dt.date.today()
        today_s = today.strftime("%Y-%m-%d")
        try:
            last = self.ledger.meta_get("daily_report_day")
        except Exception:  # noqa: BLE001
            last = None
        if last == today_s:
            return
        if last is None:
            try:
                self.ledger.meta_set("daily_report_day", today_s)
            except Exception:  # noqa: BLE001
                pass
            return
        try:
            rep = self.ledger.platinum_report()
        except Exception:  # noqa: BLE001
            return
        y_earned = 0
        y_count = 0
        try:
            yday = today - _dt.timedelta(days=1)
            ys = time.mktime((yday.year, yday.month, yday.day, 0, 0, 0, 0, 0, -1))
            ye = ys + 86400
            for t in self.ledger.plat_tx(limit=1000):
                ts = float(t.get("ts") or 0)
                if ys <= ts < ye:
                    y_count += 1
                    if int(t.get("delta") or 0) > 0:
                        y_earned += int(t["delta"])
        except Exception:  # noqa: BLE001
            pass
        try:
            self.ledger.meta_set("daily_report_day", today_s)
        except Exception:  # noqa: BLE001
            pass
        if y_earned > 0 or y_count > 0:
            self.notice.emit(
                f"Отчёт за вчера: заработано {y_earned} пл. ({y_count} оп.) — «Торговля → Платина»"
            )

    def _aleca_age_s(self) -> Optional[float]:
        try:
            p = self._aleca_file
            if p.is_file():
                return max(0.0, time.time() - p.stat().st_mtime)
        except Exception:  # noqa: BLE001
            pass
        return None

    def inventory_health(self) -> dict[str, Any]:
        """0.6.0: состояние источника инвентаря — для настроек и баннера."""
        mode = self.inventory_mode()
        enabled = bool(getattr(self.config, "ledger_enabled", True))
        age = self._aleca_age_s()
        now = time.time()
        err_age: Optional[float] = None
        try:
            if self._aleca_last_error_ts:
                err_age = now - float(self._aleca_last_error_ts)
        except Exception:  # noqa: BLE001
            err_age = None
        max_days = 10
        try:
            max_days = max(1, int(getattr(self.config, "alecaframe_max_age_days", 10) or 10))
        except (TypeError, ValueError):
            pass
        if age is None:
            state, message = "missing", "файл AlecaFrame не найден"
        elif err_age is not None and err_age < 600:
            state, message = "error", "ошибка чтения кэша AlecaFrame"
        elif age > max_days * 86400:
            state, message = "stale", f"данные AlecaFrame старше {int(age // 86400)} дн."
        else:
            state, message = "ok", "AlecaFrame свежая"
        try:
            lst = self.ledger.stats()
        except Exception:  # noqa: BLE001
            lst = {}
        ledger_items = int(lst.get("items") or 0)
        fallback = bool(mode == "alecaframe" and state != "ok" and ledger_items > 0)
        return {
            "mode": mode,
            "collection": enabled,
            "alecaframe": {"state": state, "message": message, "age_s": age, "exists": age is not None},
            "ledger": {
                "items": ledger_items,
                "events": int(lst.get("events") or 0),
                "last_snapshot_ts": lst.get("last_snapshot_ts"),
                "last_event_ts": lst.get("last_event_ts"),
                "has_state": bool(lst.get("has_state")),
            },
            "fallback": fallback,
        }

    def _ledger_record_reward(self, path: str) -> None:
        """0.6.0: награда релика из EE.log → +1 в книгу учёта (LedgerX)."""
        if not bool(getattr(self.config, "ledger_enabled", True)):
            return
        try:
            from .core.catalog import normalize_game_ref

            ref = normalize_game_ref(path)
        except Exception:  # noqa: BLE001
            ref = str(path or "").strip()
        if not ref:
            return
        try:
            state = self.ledger.state()
            known = ref in state.get("stack", {}) or ref in state.get("upgrade", {})
        except Exception:  # noqa: BLE001
            known = False
        if not known:
            try:
                item = self.catalog.find_item_by_game_ref(ref)
                if item and item.get("game_ref"):
                    norm = normalize_game_ref(item.get("game_ref"))
                    if norm:
                        ref = norm
            except Exception:  # noqa: BLE001
                pass
        try:
            changed = self.ledger.add_event(
                "stack", ref, 1, reason="reward", source="ee_log", detail=str(path)[:200]
            )
        except Exception:  # noqa: BLE001
            log.warning("ledger reward event failed")
            return
        # 0.7.0: открытие релика — списать сам релик (−1), если кандидат однозначен.
        relic_changed = False
        try:
            relic_changed = self._ledger_consume_relic(path)
        except Exception:  # noqa: BLE001
            log.debug("ledger relic consume failed", exc_info=True)
        if (changed or relic_changed) and self.inventory_mode() == "ledgerx":
            self._apply_inventory_view()

    def _ledger_consume_relic(self, reward_path: str) -> bool:
        """0.7.0: −1 реликвия при открытии.

        В EE.log нет id «своего» релика — только пул реликов отряда (`relic_uid`).
        Берём награду локального игрока (`local_reward`) и ищем в пуле релик(и), в
        дроп-таблице которых она есть. Если кандидат ровно один — это и есть открытый
        релик: списываем −1. Если кандидатов 0/несколько — ничего не трогаем (потом
        разберётся сверка/ручная правка), пишем в лог.
        """
        if not bool(getattr(self.config, "ledger_enabled", True)):
            return False
        try:
            uids = [str(u) for u in self.state_machine.relic_uids]
            if not uids:
                return False
            from .core.catalog import normalize_game_ref

            rref = normalize_game_ref(reward_path)
            if not rref:
                return False
            containing = set(self.catalog.relics_for_reward(rref))
            if not containing:
                return False
            cands = [u for u in uids if u in containing]
            state = self.ledger.state().get("stack", {})
            if len(cands) > 1:
                # 0.6.4: сузить по фактическому наличию — если из пула в наличии только один.
                owned = [u for u in cands if int(state.get(u, 0)) > 0]
                if len(owned) == 1:
                    cands = owned
            if len(cands) != 1:
                log.info("relic_open: %d candidate relic(s) for reward %s", len(cands), rref.rsplit("/", 1)[-1])
                return False
            uid = cands[0]
            if int(state.get(uid, 0)) <= 0:
                return False
            relic = self.catalog.relic_by_uid(uid) or {}
            name = str(relic.get("name") or uid.rsplit("/", 1)[-1])
            changed = self.ledger.add_event(
                "stack", uid, -1, "relic_open", "ee_log", detail=f"открыт релик: {name}"
            )
            if changed:
                log.info("ledger: relic_open -1 %s", name)
            return bool(changed)
        except Exception:  # noqa: BLE001
            log.debug("relic_open inference failed", exc_info=True)
            return False

    # ------------------------------------------------------------------ 0.7.0: сверка и ручные правки
    def reconcile_list(self, limit: int = 12) -> list[dict[str, Any]]:
        """0.7.0: необъяснённые расхождения (снимок − ожидание) для «Сверки»."""
        try:
            rows = self.ledger.unresolved(limit=limit)
        except Exception:  # noqa: BLE001
            return []
        out: list[dict[str, Any]] = []
        for r in rows:
            ref = str(r.get("ref") or "")
            name = ""
            try:
                item = self.catalog.find_item_by_game_ref(ref)
                if item:
                    name = str(item.get("ru_name") or item.get("en_name") or "")
            except Exception:  # noqa: BLE001
                pass
            if not name:
                try:
                    from .core.catalog import game_ref_basename

                    name = game_ref_basename(ref) or ref
                except Exception:  # noqa: BLE001
                    name = ref
            row = dict(r)
            row["name"] = name
            out.append(row)
        return out

    def resolve_reconcile(self, event_id: int, reason: str) -> bool:
        """0.7.0: пользователь объяснил расхождение — убрать из «Сверки»."""
        try:
            ok = self.ledger.resolve_event(int(event_id), reason=str(reason or "other"))
        except Exception:  # noqa: BLE001
            ok = False
        if ok:
            self.notice.emit("Сверка: расхождение отмечено")
            self.status_changed.emit()
        return ok

    def ledger_search_items(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        """0.7.0: поиск предмета для ручной правки количества."""
        q = str(query or "").strip().lower()
        if len(q) < 2:
            return []
        try:
            rows = self.db.query(
                "SELECT game_ref, ru_name, en_name FROM items "
                "WHERE game_ref IS NOT NULL AND game_ref != '' AND ("
                "lower(coalesce(ru_name,'')) LIKE ? OR lower(coalesce(en_name,'')) LIKE ?) "
                "ORDER BY ru_name LIMIT ?",
                (f"%{q}%", f"%{q}%", int(limit)),
            )
        except Exception:  # noqa: BLE001
            return []
        try:
            state = self.ledger.state().get("stack", {})
        except Exception:  # noqa: BLE001
            state = {}
        out: list[dict[str, Any]] = []
        for r in rows:
            ref = str(r.get("game_ref") or "")
            if not ref:
                continue
            out.append(
                {
                    "ref": ref,
                    "name": str(r.get("ru_name") or r.get("en_name") or ref),
                    "qty": int(state.get(ref, 0) or 0),
                }
            )
        return out

    def manual_set_qty(self, ref: str, qty: int) -> bool:
        """0.7.0: ручная правка количества (событие manual)."""
        try:
            q = max(0, int(qty))
        except (TypeError, ValueError):
            return False
        try:
            ok = self.ledger.set_qty(str(ref), q, section="stack")
        except Exception:  # noqa: BLE001
            ok = False
        if ok:
            if self.inventory_mode() == "ledgerx":
                self._apply_inventory_view()
            else:
                self.status_changed.emit()
            self.notice.emit("Ручная правка: количество обновлено")
        return ok

    # ------------------------------------------------------------------ 0.6.4: продажи WFM
    def _ledger_wf_orders_changed(self, new_orders: list[dict[str, Any]]) -> None:
        """0.6.4: сравнить новые ордера с прошлыми: исчез/уменьшился sell-ордер = продажа."""
        if not bool(getattr(self.config, "ledger_enabled", True)):
            return
        if self._orders_fetched_at is None or not self._my_orders:
            return  # первый список — не с чем сравнивать
        old = {
            str(o.get("id")): o
            for o in self._my_orders
            if isinstance(o, dict) and o.get("id")
        }
        cur = {
            str(o.get("id")): o
            for o in new_orders
            if isinstance(o, dict) and o.get("id")
        }
        for oid, order in old.items():
            if str(order.get("type") or "") != "sell":
                continue
            if oid in self._wf_order_removed:
                try:
                    self._wf_order_removed.discard(oid)
                except Exception:  # noqa: BLE001
                    pass
                continue
            if oid in self._wf_delete_pending or oid in self._wf_sold_pending:
                continue  # 0.6.10: наша операция ещё в полёте — итог учтёт order_ok
            if oid in self._wf_update_expected:
                # 0.6.10: наш PATCH количества (правка «Изменить»/частичная продажа) — не продажа.
                exp = self._wf_update_expected.pop(oid)
                now_o = cur.get(oid)
                if now_o is not None:
                    try:
                        if int(now_o.get("quantity") or 0) == int(exp):
                            continue
                    except (TypeError, ValueError):
                        pass
            try:
                old_qty = int(order.get("quantity") or 0)
            except (TypeError, ValueError):
                old_qty = 0
            now_order = cur.get(oid)
            if now_order is None:
                sold = old_qty
            else:
                try:
                    new_qty = int(now_order.get("quantity") or 0)
                except (TypeError, ValueError):
                    new_qty = old_qty
                sold = max(0, old_qty - new_qty)
            if sold > 0:
                try:
                    self._ledger_wf_sale(order, sold)
                except Exception:  # noqa: BLE001
                    log.debug("ledger wf sale failed", exc_info=True)

    @staticmethod
    def _wf_sale_category(item: Any) -> str:
        try:
            if isinstance(item, dict):
                cat = str(item.get("category") or "")
                if cat.startswith("prime") or int(item.get("is_prime") or 0):
                    return "prime_junk"
        except Exception:  # noqa: BLE001
            pass
        return "trade"

    def _ledger_wf_sale(self, order: dict[str, Any], sold: int, *, explicit: bool = False) -> None:
        """0.6.4: продажа через WFM — −sold предмета, +платина (ledger_plat), журнал sale."""
        try:
            trade_price = int(order.get("platinum") or 0)
        except (TypeError, ValueError):
            trade_price = 0
        try:
            per_trade = max(1, int(order.get("perTrade") or order.get("per_trade") or 1))
        except (TypeError, ValueError):
            per_trade = 1
        # 0.6.10: WFM «platinum» — цена за трейд (пачку из perTrade шт.), а sold — штуки:
        # всего = platinum × sold / perTrade (для perTrade=1 — как раньше).
        total = int(trade_price) * int(sold) // per_trade
        unit_price = int(round(total / int(sold))) if int(sold) > 0 else 0
        iid = str(order.get("itemId") or order.get("item_id") or "")
        item: Any = None
        try:
            item = self.catalog.get_item(iid) if iid else None
        except Exception:  # noqa: BLE001
            item = None
        name = ""
        ref = ""
        if isinstance(item, dict):
            name = str(item.get("ru_name") or item.get("en_name") or "")
            try:
                from .core.catalog import normalize_game_ref

                ref = normalize_game_ref(item.get("game_ref") or "")
            except Exception:  # noqa: BLE001
                ref = ""
        if not name:
            name = iid or "?"
        detail = f"продажа WFM: {name} ×{int(sold)} за {total} пл."
        # 0.6.11: цели списания. Для сета WFM продаётся «Комплект» — списываем его ЧАСТИ
        # (blueprint'ы, qty_required×sold), а не built-root ref (в инвентаре его нет / он — собранный).
        is_set = isinstance(item, dict) and (
            bool(item.get("is_set")) or str(item.get("category") or "") == "set"
        )
        targets: list[tuple[str, int]] = []
        if is_set and iid:
            try:
                from .core.catalog import normalize_game_ref as _ngr

                parts = [
                    p
                    for p in (self.catalog.set_parts(iid, include_root=False) or [])
                    if isinstance(p, dict)
                ]
                for pt in parts:
                    pref = _ngr(pt.get("game_ref") or "")
                    if pref:
                        targets.append((pref, int(pt.get("qty_required") or 1) * int(sold)))
            except Exception:  # noqa: BLE001
                targets = []
            if not targets and ref:
                targets = [(ref, int(sold))]  # нет данных о составе — как раньше
        elif ref:
            targets = [(ref, int(sold))]
        applied = False
        for tref, tqty in targets:
            if tqty <= 0:
                continue
            try:
                section = ""
                try:
                    st = self.ledger.state()
                    for sec in ("stack", "upgrade", "equip"):
                        if tref in st.get(sec, {}):
                            section = sec
                            break
                except Exception:  # noqa: BLE001
                    section = ""
                if not section:
                    section = "stack"
                # 0.6.11: сначала объясняем существующие недостачи этого ref (FIFO, по штукам),
                # остаток списываем новым событием sale. Снимок, пришедший раньше продажи, больше
                # не даёт двойного списания (агрегированная/частичная недостача — тоже).
                explained = 0
                try:
                    explained = int(
                        self.ledger.consume_deficits(tref, tqty, reason="sale", detail=detail) or 0
                    )
                except Exception:  # noqa: BLE001
                    explained = 0
                remaining = int(tqty) - explained
                if remaining > 0 and self.ledger.add_event(
                    section, tref, -remaining, "sale", "wfmarket", detail=detail
                ):
                    applied = True
                elif explained > 0:
                    applied = True
            except Exception:  # noqa: BLE001
                log.debug("wf sale ledger update failed", exc_info=True)
        try:
            self.ledger.add_plat(
                delta=total,
                category=self._wf_sale_category(item),
                item=name,
                qty=int(sold),
                unit_price=unit_price,
                source="wfmarket",
                note=detail,
                ts=time.time(),
            )
        except Exception:  # noqa: BLE001
            log.debug("wf sale plat record failed", exc_info=True)
        if applied and self.inventory_mode() == "ledgerx":
            self._apply_inventory_view()
        if explicit:
            self.notice.emit(
                f"Warframe.Market: продано — {name} ×{int(sold)} за {total} пл. (записано в LedgerX)"
            )
        else:
            self.notice.emit(
                f"Warframe.Market: похоже, продано — {name} ×{int(sold)} за {total} пл."
                + ("" if applied else " (инвентарь не изменён)")
            )
        try:
            # 0.6.10: после notice о продаже — «цель выполнена» остаётся видимой последней.
            self._check_platinum_goals()
        except Exception:  # noqa: BLE001
            pass
        self.status_changed.emit()

    def _check_inventory_health(self) -> None:
        """0.6.0: следим за «живостью» AlecaFrame; при отказе — оповещение + баннер."""
        now = time.monotonic()
        if now - self._last_health_check < 5.0:
            return
        self._last_health_check = now
        try:
            h = self.inventory_health()
        except Exception:  # noqa: BLE001
            return
        key = (
            h.get("mode"),
            (h.get("alecaframe") or {}).get("state"),
            bool(h.get("fallback")),
            bool(h.get("collection")),
        )
        if key == self._health_key:
            return
        self._health_key = key
        st = (h.get("alecaframe") or {}).get("state")
        if h.get("fallback") and st in ("stale", "error", "missing"):
            self.notice.emit(
                "AlecaFrame не отвечает — открой «Настройки → Инвентарь и учёт», чтобы перейти на LedgerX"
            )
        self.status_changed.emit()

    def _enrich_card(self, card: RewardCard) -> None:
        if card.item_id:
            try:
                card.marks = self.inventory.marks_for_item(card.item_id)
            except Exception:  # noqa: BLE001
                log.debug("marks failed for card %s", card.index)
            if card.quote is None:
                try:
                    quote = self.market.cached_quote(card.item_id)
                except Exception:  # noqa: BLE001
                    quote = None
                if quote is not None:
                    card.quote = quote
                elif not getattr(card, "slug", None):
                    # Special reward without a market listing (Форма, Кува, Осколок
                    # разлома, Адаптер Эксилус): get_quote() returns a local
                    # "no market slug" quote -> HUD shows "не продаётся" instead of
                    # "уточняется…" forever (live 15:30: Чертёж: Форма).
                    try:
                        card.quote = self.market.get_quote(card.item_id)
                    except Exception:  # noqa: BLE001
                        log.debug("special quote failed for card %s", card.index)

    def _sync_overlay(self) -> None:
        """Push ``self._cards`` to the overlay while respecting focus/visibility."""
        if self._overlay is None or not self._cards:
            return
        self._push_overlay_cards()
        if not self._demo_active and not self.state_machine.visible:
            self._overlay.hide_overlay()

    def _push_overlay_cards(self) -> None:
        """Give cards + their matched layout to the overlay (fallback: cards only)."""
        overlay = self._overlay
        if overlay is None or not self._cards:
            return
        layout = self._last_layout
        if layout is not None:
            try:
                overlay.set_cards(self._cards, layout=layout)
                return
            except TypeError as exc:  # older/simple overlay without ``layout=``
                if "layout" not in str(exc):
                    raise
        overlay.set_cards(self._cards)

    def _handle_ocr_done(self, token: int, cards: object) -> None:
        if self._shutdown or token != self._session:
            return
        if not self._demo_active and not self.state_machine.is_ready:
            return
        out = list(cards)  # type: ignore[arg-type]
        method = str(getattr(self, "_last_detect_method", "") or "")
        auto_layout = bool(getattr(self._last_layout, "auto_detected", False))
        ok_count = sum(1 for c in out if c.status == "ok")
        underline_layout = auto_layout and method == "underline"
        # 0.3.13: a 0-ok "?" plate is trusted only from the reward-underline geometry
        # AND only for 2+ cards.  A single centred underline is exactly what a
        # half-rendered 4-card screen looks like (live 23:25: false 1-card underline
        # fit -> one "?" plate).  Real unlabeled cards (Requiem mods) are 3-card
        # screens; a genuine 1-card reward is matched by text, not by this path.
        underline_plates_ok = underline_layout and len(out) >= 2
        if self._watchdog_mode:
            self._watchdog_mode = False
            # 0.3.9: only the reward *underline* geometry proves this is a reward
            # screen when nothing is readable (Requiem mods have no labels).  A
            # text-fit "layout" with 0 ok cards is usually another screen (live
            # solo: the End-of-Mission summary looked like 3 cards -> empty plates).
            if ok_count == 0 and not underline_plates_ok:
                log.info(
                    "open watchdog OCR: 0/%d cards recognised%s - HUD stays hidden",
                    len(out),
                    " (single-card underline - not confirmed)"
                    if underline_layout
                    else " and no reward underline",
                )
                self._cards = []
                self._last_layout = None
                self._last_detect_method = ""
                if self._overlay is not None:
                    self._overlay.clear()
                return
            if ok_count == 0:
                log.info(
                    "open watchdog OCR: reward underline (%d cards) but 0 ok "
                    "(mods without labels?) - showing ? plates",
                    len(out),
                )
            else:
                log.info("open watchdog OCR: %d/%d cards ok - showing HUD", ok_count, len(out))
        elif ok_count == 0 and auto_layout and not underline_plates_ok:
            # 0.3.9: same guard for the normal (`Got rewards`) path: a text-fit
            # layout with nothing recognised is not a reward screen.
            log.info(
                "auto layout with 0 ok cards%s - not a reward screen; HUD stays hidden",
                " (single-card underline)" if underline_layout else " (text fit)",
            )
            self._cards = []
            self._last_layout = None
            self._last_detect_method = ""
            if self._overlay is not None:
                self._overlay.clear()
            return
        ok_now = ok_count
        if (
            self._last_layout is not None
            and not auto_layout
            and ok_now < 2
        ):
            # Fallback 4-column layout with no detected fit and (almost) nothing
            # recognised: do NOT show a guessed 4-plate overlay.  Live 2026-12-20
            # 14:57: 3 mod cards without labels -> fallback 4 -> "4 plates on 3 cards".
            log.info(
                "fallback layout (not auto-detected) with %d/%d ok - HUD stays hidden",
                ok_now,
                len(out),
            )
            self._cards = []
            self._last_layout = None
            self._last_detect_method = ""
            if self._overlay is not None:
                self._overlay.clear()
            return
        log.info(
            "OCR result: " + ", ".join(f"{c.index}={c.status}:{c.ru_name or '?'}" for c in out)
        )
        layout = self._last_layout
        if layout is not None:
            try:
                log.info(
                    "layout: %dx%d ui_scale=%.2f cards=%d auto=%s supported=%s",
                    layout.width,
                    layout.height,
                    float(layout.ui_scale),
                    len(layout.columns),
                    bool(layout.auto_detected),
                    bool(layout.supported),
                )
            except Exception:  # noqa: BLE001
                pass
        for card in out:
            self._enrich_card(card)
        for card in out:
            q = getattr(card, "quote", None)
            if q is None:
                qs = "none"
            else:
                qs = (
                    f"platinum={getattr(q, 'platinum', None)} "
                    f"available={getattr(q, 'available', None)} "
                    f"error={getattr(q, 'error', None)!r} "
                    f"stale={getattr(q, 'stale', None)}"
                )
            log.info(
                "card %d %s: item=%s quote[%s]",
                int(card.index),
                card.ru_name or "?",
                card.slug or card.item_id or "-",
                qs,
            )
        self._cards = out
        self._sync_overlay()
        for card in out:
            if not (card.item_id and card.slug):
                continue
            cached = self.market.cached_quote(card.item_id)
            if cached is not None and not cached.stale:
                continue
            threading.Thread(
                target=self._fetch_quote,
                args=(token, int(card.index), str(card.item_id)),
                name=f"havvframe-quote-{card.index}",
                daemon=True,
            ).start()
        self.status_changed.emit()

    def _handle_ocr_failed(self, token: int, message: str) -> None:
        if self._shutdown or token != self._session:
            return
        if not self._demo_active and not self.state_machine.is_ready:
            return
        if self._watchdog_mode:
            self._watchdog_mode = False
            log.info("open watchdog OCR failed (%s) - HUD stays hidden", message)
            self._cards = []
            self._last_layout = None
            if self._overlay is not None:
                self._overlay.clear()
            return
        self._last_layout = None
        self._last_detect_method = ""
        self._cards = [RewardCard(index=i, status="unknown") for i in range(4)]
        self._sync_overlay()
        self.error.emit(f"Не удалось распознать награды: {message}")

    def _fetch_quote(self, token: int, index: int, item_id: str) -> None:
        try:
            quote = self.market.get_quote({"id": item_id})
            self._quote_ready.emit(token, int(index), quote)
        except Exception as exc:  # noqa: BLE001
            self._quote_failed.emit(token, int(index), f"{type(exc).__name__}: {exc}")

    def _handle_quote_ready(self, token: int, index: int, quote: object) -> None:
        if self._shutdown or token != self._session:
            return
        if not self._demo_active and not self.state_machine.is_ready:
            return
        log.info(
            "quote ready for card %s: platinum=%s available=%s error=%r stale=%s",
            index,
            getattr(quote, "platinum", None),
            getattr(quote, "available", None),
            getattr(quote, "error", None),
            getattr(quote, "stale", None),
        )
        for card in self._cards:
            if int(card.index) == int(index):
                card.quote = quote  # type: ignore[assignment]
                break
        self._sync_overlay()

    def _handle_quote_failed(self, token: int, index: int, message: str) -> None:
        if self._shutdown or token != self._session:
            return
        log.info("quote failed for card %s: %s", index, message)

    # ------------------------------------------------------------------ inventory
    def _handle_aleca_payload(self, payload: object) -> None:
        self._apply_inventory(payload, "alecaframe")

    def _handle_import_payload(self, payload: object) -> None:
        self._apply_inventory(payload, "import")

    def _handle_aleca_error(self, exc: object) -> None:
        if self._shutdown:
            return
        self._aleca_last_error_ts = time.time()
        log.info("AlecaFrame cache not updated (%s)", type(exc).__name__)
        self.status_changed.emit()

    def _apply_inventory(self, payload: Any, source: str) -> None:
        if self._shutdown:
            return
        try:
            snapshot = self.inventory.apply_raw_payload(payload, source)
        except Exception as exc:  # noqa: BLE001
            log.warning("inventory payload rejected (%s): %s", type(exc).__name__, exc)
            self.error.emit(f"Инвентарь не обновлён: {exc}")
            return
        # 0.6.0: LedgerX собирает данные всегда (пока сбор не отключён) — даже если
        # активна AlecaFrame; так переключение источника ничего не «устаревает».
        try:
            if bool(getattr(self.config, "ledger_enabled", True)):
                self.ledger.apply_snapshot(snapshot, source=source, recipes=self.recipes)
        except Exception as exc:  # noqa: BLE001
            log.warning("ledger snapshot skipped (%s)", type(exc).__name__)
        if source == "alecaframe":
            self._aleca_last_error_ts = 0.0
        self.snapshot = snapshot
        self._refresh_cards_marks()
        self.inventory_changed.emit(snapshot)
        self.status_changed.emit()
        self.notice.emit("Инвентарь обновлён")

    def _refresh_cards_marks(self) -> None:
        if not self._cards:
            return
        for card in self._cards:
            if card.item_id:
                try:
                    card.marks = self.inventory.marks_for_item(card.item_id)
                except Exception:  # noqa: BLE001
                    pass
        if self._demo_active or self.state_machine.is_ready:
            self._sync_overlay()

    # ------------------------------------------------------------------ Warframe.Market account (0.4.0)
    def market_account_status(self) -> dict[str, Any]:
        """What the Settings page shows: logged-in flag, name, own-orders count."""
        acc = self.account
        logged = bool(acc is not None and acc.is_logged_in)
        user = self._account_user or {}
        return {
            "available": acc is not None,
            "logged_in": logged,
            "name": str(user.get("ingame_name") or (acc.display_name if logged else "") or ""),
            "verified": bool(user.get("verified")),
            "orders": sum(
                1
                for o in self._my_orders
                if isinstance(o, dict) and str(o.get("type") or "") == "sell"
            ),
            "orders_fetched_at": self._orders_fetched_at,
        }

    def _market_account_work(self, kind_ok: str, kind_err: str, fn: Any) -> None:
        acc = self.account
        if acc is None:
            self.error.emit("Warframe.Market: аккаунт недоступен")
            return

        def work() -> None:
            try:
                result = fn(acc)
                self._account_result.emit(kind_ok, result)
            except Exception as exc:  # noqa: BLE001 - message is user-facing
                self._account_result.emit(kind_err, str(exc) or type(exc).__name__)

        threading.Thread(target=work, name="havvframe-market-account", daemon=True).start()

    def market_signin(self, email: str, password: str) -> None:
        """0.4.0: sign in to Warframe.Market (e-mail + password) in a worker thread."""
        self._market_account_work("login_ok", "login_err", lambda acc: acc.signin(email, password))

    def market_login_with_token(self, token: str) -> None:
        """0.4.0: paste-a-JWT fallback (browser cookie), validated via GET /v2/me."""
        self._market_account_work("login_ok", "login_err", lambda acc: acc.login_with_token(token))

    def market_logout(self) -> None:
        """0.4.0: sign out (POST /v1/auth/signout + drop the stored token)."""

        def _logout(acc: MarketAccount) -> None:
            acc.signout()
            return None

        self._market_account_work("logout", "logout", _logout)

    def refresh_my_orders(self, quiet: bool = False) -> None:
        """0.4.0: GET /v2/orders/my in a worker thread (read-only)."""
        self._orders_quiet = bool(quiet)
        self._market_account_work("orders", "orders_err", lambda acc: acc.my_orders())

    def my_sell_orders(self) -> list[dict[str, Any]]:
        """My sell orders (newest first as returned by WFM), read-only copy."""
        return [dict(o) for o in self._my_orders if isinstance(o, dict) and str(o.get("type") or "") == "sell"]

    def my_sell_orders_for(self, item_id: str) -> list[dict[str, Any]]:
        """0.4.3: ALL my sell orders for one item (visible + hidden)."""
        iid = str(item_id)
        return [
            dict(o)
            for o in self._my_orders
            if isinstance(o, dict)
            and str(o.get("type") or "") == "sell"
            and str(o.get("itemId") or o.get("item_id") or "") == iid
        ]

    def my_sell_orders_by_item(self) -> dict[str, dict[str, Any]]:
        """item_id -> my sell order (visible preferred) for the inventory badge (0.4.0)."""
        out: dict[str, dict[str, Any]] = {}
        for o in self._my_orders:
            if not isinstance(o, dict) or str(o.get("type") or "") != "sell":
                continue
            item_id = str(o.get("itemId") or o.get("item_id") or "")
            if not item_id:
                continue
            prev = out.get(item_id)
            if prev is None or (not bool(prev.get("visible", True)) and bool(o.get("visible", True))):
                out[item_id] = o
        return out

    # ---- 0.4.3: sell-order write actions (POST/PATCH/DELETE /v2/order...) ----------
    def _market_order_work(self, action: str, fn: Any, *, order_id: str = "") -> None:
        acc = self.account
        if acc is None:
            self.error.emit("Warframe.Market: аккаунт недоступен")
            self._emit_order_action(action, False, "аккаунт недоступен")
            return

        oid = str(order_id or "")

        def work() -> None:
            try:
                result = fn(acc)
                self._account_result.emit(
                    "order_ok", {"action": action, "order": result, "id": oid}
                )
            except Exception as exc:  # noqa: BLE001 - message is user-facing
                self._account_result.emit(
                    "order_err",
                    {"action": action, "message": str(exc) or type(exc).__name__, "id": oid},
                )

        threading.Thread(target=work, name="havvframe-market-order", daemon=True).start()

    def _emit_order_action(self, action: str, ok: bool, message: str) -> None:
        try:
            self.order_action_done.emit(str(action), bool(ok), str(message or ""))
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _order_action_text(action: str) -> str:
        return {
            "create": "Warframe.Market: ордер выставлен.",
            "update": "Warframe.Market: ордер обновлён.",
            "delete": "Warframe.Market: ордер снят.",
            "sold": "Warframe.Market: продано — ордер снят.",
        }.get(action, "Warframe.Market: готово.")

    def market_create_sell_order(
        self,
        item_id: str,
        platinum: int,
        quantity: int,
        *,
        visible: bool = True,
        rank: Optional[int] = None,
        per_trade: Optional[int] = None,
    ) -> None:
        """0.4.3: list one item for sale — ``POST /v2/order`` (worker thread)."""
        self._market_order_work(
            "create",
            lambda acc: acc.create_sell_order(
                item_id,
                int(platinum),
                int(quantity),
                visible=bool(visible),
                rank=rank,
                per_trade=per_trade,
            ),
        )

    def market_update_order(
        self,
        order_id: str,
        *,
        platinum: Optional[int] = None,
        quantity: Optional[int] = None,
        visible: Optional[bool] = None,
    ) -> None:
        """0.4.3: change price/quantity or hide/show one order — ``PATCH /v2/order/{id}``."""
        if quantity is not None:
            # 0.6.10: правка количества нами — НЕ продажа (частичная продажа — через «Продано»).
            try:
                self._wf_update_expected[str(order_id)] = int(quantity)
            except (TypeError, ValueError):
                pass
        self._market_order_work(
            "update",
            lambda acc: acc.update_order(
                order_id, platinum=platinum, quantity=quantity, visible=visible
            ),
            order_id=str(order_id),
        )

    def market_delete_order(self, order_id: str) -> None:
        """0.4.3: remove one order — ``DELETE /v2/order/{id}``."""
        # 0.6.4: запомнить — этот ордер сняли мы сами, а не продали (не считать продажей).
        self._wf_delete_pending.add(str(order_id))
        self._market_order_work(
            "delete", lambda acc: acc.delete_order(order_id), order_id=str(order_id)
        )

    def market_mark_sold(self, order_id: str, qty: Optional[int] = None) -> None:
        """0.6.5/0.6.10: «Продано» — сколько штук продано → списать в LedgerX и поправить/снять ордер.

        ``qty`` — сколько штук продано (по умолчанию — весь ордер). В воркере сначала читаем
        свежий список ордеров (кэш мог отстать, напр. ордер изменили на сайте): продано всё —
        DELETE /v2/order/{id}; иначе PATCH quantity = остаток, и лот остаётся на WFM.
        Продажа пишется только при успехе запроса.
        """
        oid = str(order_id or "")
        if not oid:
            return
        order = None
        for o in self._my_orders:
            if isinstance(o, dict) and str(o.get("id") or "") == oid:
                order = dict(o)
                break
        if order is None:
            self.error.emit("Warframe.Market: ордер не найден — обнови список ордеров")
            return
        try:
            sold = int(qty) if qty is not None else int(order.get("quantity") or 0)
        except (TypeError, ValueError):
            sold = int(order.get("quantity") or 0)
        sold = max(1, sold)
        self._wf_sold_pending[oid] = {"order": order, "sold": sold}

        def work(acc: Any) -> dict[str, Any]:
            actual = sold
            try:
                fresh = next(
                    (
                        o
                        for o in acc.my_orders()
                        if isinstance(o, dict) and str(o.get("id") or "") == oid
                    ),
                    None,
                )
                fresh_qty = int((fresh or {}).get("quantity") or 0)
                if fresh_qty > 0:
                    actual = fresh_qty
            except Exception:  # noqa: BLE001 - не смогли обновить — работаем по кэшу
                pass
            if sold >= actual:
                acc.delete_order(oid)
                return {"id": oid, "mode": "full", "remaining": 0}
            remaining = actual - sold
            acc.update_order(oid, quantity=remaining)
            return {"id": oid, "mode": "partial", "remaining": remaining}

        self._market_order_work("sold", work, order_id=oid)

    def market_batch_sell(self, items: list[dict[str, Any]]) -> None:
        """0.4.6: create one visible sell order per selected item (worker thread).

        ``items``: ``[{"item_id", "name", "platinum", "quantity", "visible"}]``; 0.8.3
        additionally accepts ``key`` (cell identity ``"id:rank"`` — only for matching the
        result back to the UI row, never sent to WFM), ``rank`` and ``per_trade``
        (arcanes: ``per_trade=1`` → ``perTrade: 1`` in the POST body).
        Orders are created one by one with a small pause (WFM allows ~3 writes/s);
        every result is collected — a failure on one item does not stop the rest.
        Each result carries ``key``/``rank`` (same as the input item) so the UI can
        match rows of the same item with different ranks.
        """
        clean: list[dict[str, Any]] = []
        for it in items or []:
            if not isinstance(it, dict):
                continue
            iid = str(it.get("item_id") or "")
            if not iid:
                continue
            try:
                raw_rank = it.get("rank")
                rank = int(raw_rank) if raw_rank is not None else None
                raw_pt = it.get("per_trade")
                per_trade = int(raw_pt) if raw_pt is not None else None
                clean.append(
                    {
                        "item_id": iid,
                        # 0.8.3: key only goes to results (UI row identity), not to the API
                        "key": str(it.get("key") or iid),
                        "name": str(it.get("name") or iid),
                        "platinum": int(it.get("platinum") or 0),
                        "quantity": int(it.get("quantity") or 1),
                        "visible": bool(it.get("visible", True)),
                        "rank": rank,
                        "per_trade": per_trade,
                    }
                )
            except (TypeError, ValueError):
                continue
        if not clean:
            return
        acc = self.account
        if acc is None:
            self.error.emit("Warframe.Market: аккаунт недоступен")
            self.batch_sell_done.emit([])
            return

        def work() -> None:
            results: list[dict[str, Any]] = []
            total = len(clean)
            for i, it in enumerate(clean):
                try:
                    self.batch_progress.emit(i, total, str(it["name"]))
                except Exception:  # noqa: BLE001
                    pass
                if i:
                    time.sleep(0.35)  # stay below the WFM write rate limit (~3 req/s)
                try:
                    order = acc.create_sell_order(
                        it["item_id"],
                        it["platinum"],
                        it["quantity"],
                        visible=it["visible"],
                        rank=it["rank"],
                        per_trade=it["per_trade"],
                    )
                    results.append(
                        {
                            "item_id": it["item_id"],
                            "key": it["key"],
                            "rank": it["rank"],
                            "name": it["name"],
                            "ok": True,
                            "message": "",
                            "order": order,
                        }
                    )
                except Exception as exc:  # noqa: BLE001 - user-facing message
                    results.append(
                        {
                            "item_id": it["item_id"],
                            "key": it["key"],
                            "rank": it["rank"],
                            "name": it["name"],
                            "ok": False,
                            "message": str(exc) or type(exc).__name__,
                            "order": None,
                        }
                    )
            self._account_result.emit("batch_sell", {"results": results})

        threading.Thread(target=work, name="havvframe-batch-sell", daemon=True).start()

    # ---- 0.8.2: bulk hide / cancel of own sell orders --------------------------------
    def _market_bulk_orders(self, action: str, order_ids: Any) -> None:
        """0.8.2: one worker for «Скрыть всё» / «Отменить всё» (WFM allows ~3 writes/s).

        Orders are processed one by one with a ~0.35 s pause; a failure on one order
        does not stop the rest.  Progress — ``batch_progress(i, total, order_id)``;
        final result — ``orders_bulk_done({...})`` + notice/error; own orders are
        re-read afterwards.

        For ``cancel_all`` every id is put into ``_wf_delete_pending`` first and the
        successfully deleted ones move to ``_wf_order_removed`` (except 404
        ``already_gone``, which is not «our» removal) — exactly like
        ``market_delete_order``, so the LedgerX sale detector never counts our own
        bulk cancel as a sale.
        """
        ids: list[str] = []
        for raw in order_ids or []:
            oid = str(raw or "")
            if oid and oid not in ids:
                ids.append(oid)
        total = len(ids)
        if not total:
            try:
                self.orders_bulk_done.emit(
                    {"action": action, "ok": 0, "total": 0, "failed": [], "ok_ids": []}
                )
            except Exception:  # noqa: BLE001
                pass
            return
        acc = self.account
        if acc is None:
            message = "аккаунт недоступен"
            self.error.emit(f"Warframe.Market: {message}")
            try:
                self.orders_bulk_done.emit(
                    {
                        "action": action,
                        "ok": 0,
                        "total": total,
                        "failed": [{"id": i, "message": message} for i in ids],
                        "ok_ids": [],
                    }
                )
            except Exception:  # noqa: BLE001
                pass
            return
        if action == "cancel_all":
            # 0.6.4: наше снятие — не продажа (см. _ledger_wf_orders_changed).
            self._wf_delete_pending.update(ids)

        def work() -> None:
            ok_ids: list[str] = []
            gone_ids: list[str] = []
            failed: list[dict[str, str]] = []
            for i, oid in enumerate(ids):
                try:
                    self.batch_progress.emit(i, total, oid)
                except Exception:  # noqa: BLE001
                    pass
                if i:
                    time.sleep(0.35)  # stay below the WFM write rate limit (~3 req/s)
                try:
                    if action == "hide_all":
                        acc.update_order(oid, visible=False)
                    else:
                        result = acc.delete_order(oid)
                        if isinstance(result, dict) and result.get("already_gone"):
                            # 404: ордер уже исчез (продан/снят не нами) — не выдаём за наше снятие.
                            gone_ids.append(oid)
                    ok_ids.append(oid)
                except Exception as exc:  # noqa: BLE001 - message is user-facing
                    failed.append({"id": oid, "message": str(exc) or type(exc).__name__})
            self._account_result.emit(
                "orders_bulk",
                {
                    "action": action,
                    "ok_ids": ok_ids,
                    "gone_ids": gone_ids,
                    "failed": failed,
                    "total": total,
                },
            )

        threading.Thread(target=work, name="havvframe-market-bulk", daemon=True).start()

    def market_hide_all_orders(self, order_ids: list[str]) -> None:
        """0.8.2: hide many own orders (``PATCH {visible: false}`` each) in a worker thread."""
        self._market_bulk_orders("hide_all", order_ids)

    def market_cancel_all_orders(self, order_ids: list[str]) -> None:
        """0.8.2: cancel many own orders (``DELETE`` each) in a worker thread."""
        self._market_bulk_orders("cancel_all", order_ids)

    def market_refresh_prices(self, item_ids: list[str]) -> None:
        """0.4.8: force-refresh quotes for several items (the «Проверить цены» button).

        Only the given item ids are refreshed, one after another in a worker thread;
        each result comes back as ``item_price_updated(item_id, quote)``.
        """
        ids: list[str] = []
        for raw in item_ids or []:
            iid = str(raw or "")
            if iid and iid not in ids:
                ids.append(iid)
        if not ids:
            return
        market = getattr(self, "market", None)

        def work() -> None:
            for iid in ids:
                quote = None
                if market is not None:
                    try:
                        quote = market.get_quote({"id": iid}, force=True)
                    except Exception:  # noqa: BLE001 - reported as «no price» in the dialog
                        log.info("market price refresh failed: %s", type(quote).__name__)
                self._account_result.emit("price", {"item_id": iid, "quote": quote})

        threading.Thread(
            target=work, name="havvframe-price-refresh-many", daemon=True
        ).start()

    def market_refresh_item_price(self, item_id: str) -> None:
        """0.4.4: force-refresh one item's quote — «Обновить цену» in the sell dialog.

        Uses ``MarketClient.get_quote(force=True)`` (worker thread); the result comes
        back as ``item_price_updated(item_id, quote)``.  ``get_quote`` never raises
        on network errors — it returns a quote with ``available=False``.
        """
        item_id = str(item_id or "")
        if not item_id:
            return
        market = getattr(self, "market", None)
        if market is None:
            self.item_price_updated.emit(item_id, None)
            return

        def work() -> None:
            quote = None
            try:
                quote = market.get_quote({"id": item_id}, force=True)
            except Exception:  # noqa: BLE001 - report as «нет цены» in the dialog
                log.info("market price refresh failed: %s", type(exc).__name__)
            self._account_result.emit("price", {"item_id": item_id, "quote": quote})

        threading.Thread(target=work, name="havvframe-price-refresh", daemon=True).start()

    def _handle_account_result(self, kind: str, data: object) -> None:
        if self._shutdown:
            return
        quiet = self._orders_quiet
        self._orders_quiet = False
        if kind == "login_ok":
            self._account_user = dict(data) if isinstance(data, dict) else {}
            user = self._account_user
            log.info("market account: signed in as %s", user.get("ingame_name") or "?")
            self.notice.emit("Warframe.Market: вход выполнен")
            self.refresh_my_orders()
        elif kind == "login_err":
            log.info("market account: sign-in failed")
            self.error.emit(f"Warframe.Market: {data}")
        elif kind == "order_ok":
            payload = data if isinstance(data, dict) else {}
            action = str(payload.get("action") or "")
            result = payload.get("order")
            info = result if isinstance(result, dict) else {}
            oid = str(payload.get("id") or info.get("id") or "")
            log.info("market account: order action ok (%s)", action)
            if action == "delete":
                if not oid and self._wf_delete_pending:
                    oid = next(iter(self._wf_delete_pending))
                if oid:
                    self._wf_delete_pending.discard(oid)
                    if info.get("already_gone"):
                        # 0.6.10: DELETE 404 — ордер уже исчез (продан/снят не нами): не помечаем
                        # «своим снятием», чтобы детект продаж записал продажу.
                        pass
                    else:
                        self._wf_order_removed.add(oid)
            if action == "sold":
                # 0.6.10: pending/итог — по id конкретного ордера (параллельные «Продано» не путаются).
                if not oid and self._wf_sold_pending:
                    oid = next(iter(self._wf_sold_pending))
                pend = self._wf_sold_pending.pop(oid, None) if oid else None
                if pend is not None:
                    try:
                        order = pend.get("order") or {}
                        sold = int(pend.get("sold") or 0)
                        if str(info.get("mode") or "full") == "partial":
                            try:
                                self._wf_update_expected[oid] = int(info.get("remaining") or 0)
                            except (TypeError, ValueError):
                                pass
                        else:
                            self._wf_order_removed.add(oid)
                        if sold > 0:
                            self._ledger_wf_sale(order, sold, explicit=True)
                    except Exception:  # noqa: BLE001
                        log.debug("wf explicit sale handling failed", exc_info=True)
            self._emit_order_action(action, True, "")
            if action != "sold":
                # 0.6.10: у «Продано» уже есть подробный notice (и «цель выполнена») —
                # общий «ордер снят» его не перезаписывает.
                self.notice.emit(self._order_action_text(action))
            self.refresh_my_orders()
        elif kind == "order_err":
            payload = data if isinstance(data, dict) else {}
            action = str(payload.get("action") or "")
            message = str(payload.get("message") or "не удалось выполнить действие")
            oid = str(payload.get("id") or "")
            log.info("market account: order action failed (%s)", action)
            if action == "delete":
                if oid:
                    self._wf_delete_pending.discard(oid)
                else:
                    self._wf_delete_pending.clear()
            if action == "sold":
                if oid:
                    self._wf_sold_pending.pop(oid, None)
                    self._wf_update_expected.pop(oid, None)
                else:
                    self._wf_sold_pending.clear()
            if action == "update":
                if oid:
                    self._wf_update_expected.pop(oid, None)
                else:
                    self._wf_update_expected.clear()
            self.error.emit(f"Warframe.Market: {message}")
            self._emit_order_action(action, False, message)
        elif kind == "batch_sell":
            payload = data if isinstance(data, dict) else {}
            results = payload.get("results") if isinstance(payload.get("results"), list) else []
            ok_n = sum(1 for r in results if isinstance(r, dict) and r.get("ok"))
            bad = [r for r in results if isinstance(r, dict) and not r.get("ok")]
            log.info("market account: batch sell — %d of %d ok", ok_n, len(results))
            if bad:
                names = ", ".join(str(r.get("name") or r.get("item_id") or "?") for r in bad[:3])
                self.error.emit(
                    f"Warframe.Market: выставлено {ok_n} из {len(results)}; не получилось: {names}"
                )
            else:
                self.notice.emit(f"Warframe.Market: выставлено ордеров: {ok_n}")
            try:
                self.batch_sell_done.emit(results)
            except Exception:  # noqa: BLE001
                pass
            if ok_n:
                self.refresh_my_orders()
            return
        elif kind == "orders_bulk":
            payload = data if isinstance(data, dict) else {}
            action = str(payload.get("action") or "")
            ok_ids = [str(x) for x in (payload.get("ok_ids") or []) if x]
            gone_ids = {str(x) for x in (payload.get("gone_ids") or []) if x}
            failed = [f for f in (payload.get("failed") or []) if isinstance(f, dict)]
            try:
                total = int(payload.get("total") or (len(ok_ids) + len(failed)))
            except (TypeError, ValueError):
                total = len(ok_ids) + len(failed)
            ok_n = len(ok_ids)
            if action == "cancel_all":
                # Как market_delete_order/order_ok: снятые нами ордера не считаются продажей.
                for oid in ok_ids:
                    self._wf_delete_pending.discard(oid)
                    if oid not in gone_ids:
                        self._wf_order_removed.add(oid)
                for f in failed:
                    self._wf_delete_pending.discard(str(f.get("id") or ""))
            verb = "скрыто" if action == "hide_all" else "отменено"
            log.info("market account: bulk %s — %d of %d ok", action, ok_n, total)
            if failed:
                first = str(failed[0].get("message") or "не удалось выполнить действие")
                extra = f" (и ещё {len(failed) - 1})" if len(failed) > 1 else ""
                self.error.emit(
                    f"Warframe.Market: {verb} {ok_n} из {total}; ошибка: {first}{extra}"
                )
            else:
                self.notice.emit(f"Warframe.Market: {verb} ордеров: {ok_n}")
            try:
                self.orders_bulk_done.emit(
                    {
                        "action": action,
                        "ok": ok_n,
                        "total": total,
                        "failed": failed,
                        "ok_ids": ok_ids,
                    }
                )
            except Exception:  # noqa: BLE001
                pass
            if ok_n:
                self.refresh_my_orders()
            self.account_changed.emit()
            self.status_changed.emit()
            return
        elif kind == "price":
            payload = data if isinstance(data, dict) else {}
            self.item_price_updated.emit(str(payload.get("item_id") or ""), payload.get("quote"))
            return
        elif kind == "logout":
            self._account_user = None
            self._my_orders = []
            self._orders_fetched_at = None
            self.notice.emit("Warframe.Market: выход выполнен")
        elif kind == "orders":
            new_orders = [o for o in data if isinstance(o, dict)] if isinstance(data, list) else []
            # 0.6.4: сравнить с прошлым списком — исчез/уменьшился sell-ордер = продажа.
            try:
                self._ledger_wf_orders_changed(new_orders)
            except Exception:  # noqa: BLE001
                log.debug("wf orders change handling failed", exc_info=True)
            self._my_orders = new_orders
            self._orders_fetched_at = int(time.time())
            log.info("market account: %d own orders", len(self._my_orders))
        elif kind == "orders_err":
            log.info("market account: own orders failed")
            if not quiet:
                self.error.emit(f"Warframe.Market: {data}")
        self.account_changed.emit()
        self.status_changed.emit()

    def refresh_inventory(self) -> None:
        """Force a re-read of the AlecaFrame cache (user button)."""

        def work() -> None:
            try:
                payload = read_alecaframe(self._aleca_file)
                self._aleca_payload.emit(payload)
            except Exception as exc:  # noqa: BLE001
                self._aleca_error.emit(exc)
                self.error.emit(
                    "Не удалось прочитать кэш AlecaFrame — проверь, что AlecaFrame установлен и запущен"
                )

        threading.Thread(target=work, name="havvframe-inventory-refresh", daemon=True).start()

    def import_inventory_file(self, path: str | Path) -> None:
        """Manual JSON import (raw inventory JSON or AlecaFrame envelope)."""
        try:
            raw = Path(path).read_bytes()
        except OSError as exc:
            self.error.emit(f"Не удалось прочитать файл: {exc}")
            return
        self._import_payload.emit(raw)

    # ------------------------------------------------------------------ demo
    def run_demo(self, seconds: float = 15.0, image: Optional[str | Path] = None) -> None:
        """Show the HUD for a fixture screenshot (no game, no EE.log)."""
        log.info("run_demo called (seconds=%.1f, image=%s, session=%d)", seconds, image, self._session)
        self._open_watchdog.stop()
        self._watchdog_mode = False
        if self._overlay is None:
            self.error.emit("Оверлей недоступен")
            return
        img = Path(image) if image is not None else paths.fixtures_dir() / DEMO_IMAGE_NAME
        if not img.is_file():
            self.error.emit(f"Демо-картинка не найдена: {img}")
            return
        self._end_demo()
        self._session += 1
        token = self._session
        self._demo_active = True
        self._cards = []

        def work() -> None:
            try:
                recognizer = self._get_recognizer()
                cards = recognizer.recognize(image=img)
                self._last_layout = getattr(recognizer, "last_layout", None)
                self._ocr_done.emit(token, cards)
            except Exception as exc:  # noqa: BLE001
                self._ocr_failed.emit(token, f"{type(exc).__name__}: {exc}")

        threading.Thread(target=work, name="havvframe-demo-ocr", daemon=True).start()
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(self._end_demo)
        timer.start(int(max(1.0, float(seconds)) * 1000))
        self._demo_timer = timer
        self.notice.emit("Демо HUD: распознаю скриншот и запрашиваю цены…")
        self.status_changed.emit()

    def _end_demo(self) -> None:
        log.info("_end_demo: demo_active=%s session=%d", self._demo_active, self._session)
        self._open_watchdog.stop()
        self._watchdog_mode = False
        if self._demo_timer is not None:
            self._demo_timer.stop()
            self._demo_timer = None
        if not self._demo_active:
            return
        self._demo_active = False
        self._session += 1
        self._cards = []
        self._last_layout = None
        if self._overlay is not None:
            self._overlay.clear()
        self.status_changed.emit()

    # ------------------------------------------------------------------ settings / actions
    def set_item_view_size(self, size: str) -> None:
        """Persist the user-UI item block size: small (list) | medium | large."""
        value = str(size or "").strip().lower()
        if value not in ("small", "medium", "large"):
            value = "small"
        if getattr(self.config, "item_view_size", "small") == value:
            return
        self.config.item_view_size = value
        self._persist_config()

    def set_ducat_min_ratio(self, value: int) -> None:
        """Persist the «Прайм хлам» ducats-per-platinum threshold (1..100; 10 = community default)."""
        try:
            n = int(value)
        except (TypeError, ValueError):
            n = 10
        n = max(1, min(100, n))
        if getattr(self.config, "ducat_min_ratio", 10) == n:
            return
        self.config.ducat_min_ratio = n
        self._persist_config()

    def set_crossplay(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if self.config.crossplay == enabled:
            return
        self.config.crossplay = enabled
        self.market.set_crossplay(enabled)
        self._persist_config()
        self.notice.emit("Crossplay: " + ("вкл" if enabled else "выкл"))
        self.status_changed.emit()

    def set_overlay_enabled(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if self.config.overlay_enabled == enabled:
            return
        self.config.overlay_enabled = enabled
        self._persist_config()
        if enabled:
            self._start_ee_watcher()
        else:
            self.stop_ee_watcher()
            self.state_machine.reset()
            if self._overlay is not None:
                self._overlay.clear()
        self.notice.emit("Оверлей реликвий: " + ("вкл" if enabled else "выкл"))
        self.status_changed.emit()

    # ---- 0.5.0: settings tabs — autostart, notifications, Tesseract ------------
    def autostart_enabled(self) -> bool:
        """Real state of the HKCU Run value (falls back to the config flag)."""
        try:
            from .core import autostart

            return bool(autostart.is_enabled())
        except Exception:  # noqa: BLE001
            return bool(getattr(self.config, "autostart", False))

    def set_autostart(self, enabled: bool) -> None:
        enabled = bool(enabled)
        try:
            from .core import autostart

            ok, message = autostart.set_enabled(enabled)
        except Exception as exc:  # noqa: BLE001
            ok, message = False, f"Автозапуск недоступен: {type(exc).__name__}"
        if ok:
            self.config.autostart = enabled
            self._persist_config()
            self.notice.emit(message)
        else:
            self.error.emit(message)
        self.status_changed.emit()

    def set_notifications_enabled(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if bool(getattr(self.config, "notifications_enabled", True)) == enabled:
            return
        self.config.notifications_enabled = enabled
        self._persist_config()
        self.notice.emit("Оповещения: " + ("вкл" if enabled else "выкл"))
        self.status_changed.emit()

    def tesseract_status(self) -> dict[str, Any]:
        """0.5.0: what «Настройки → Система» needs for the OCR block."""
        try:
            from .vision.ocr import WindowsOcr

            win_ocr = bool(WindowsOcr.is_available())
        except Exception:  # noqa: BLE001
            win_ocr = False
        try:
            from .core import tesseract_setup

            installed = bool(tesseract_setup.is_installed())
            size_mb = tesseract_setup.installed_size_mb() if installed else 0.0
        except Exception:  # noqa: BLE001
            installed, size_mb = False, 0.0
        enabled = bool(getattr(self.config, "tesseract_enabled", True))
        return {
            "installed": installed,
            "enabled": enabled,
            "size_mb": size_mb,
            "windows_ocr": win_ocr,
            "usable": enabled and installed,
            "any_ocr": win_ocr or (enabled and installed),
        }

    def _apply_tesseract_env(self) -> None:
        try:
            if bool(getattr(self.config, "tesseract_enabled", True)):
                os.environ.pop("HAVVFRAME_DISABLE_TESSERACT", None)
            else:
                os.environ["HAVVFRAME_DISABLE_TESSERACT"] = "1"
        except Exception:  # noqa: BLE001
            pass

    def set_tesseract_enabled(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if bool(getattr(self.config, "tesseract_enabled", True)) == enabled:
            return
        self.config.tesseract_enabled = enabled
        self._apply_tesseract_env()
        self._persist_config()
        self.notice.emit("Tesseract (запасной OCR): " + ("вкл" if enabled else "выкл"))
        self.status_changed.emit()

    def remove_tesseract(self) -> bool:
        """0.5.0: delete the bundled/downloaded Tesseract folder (~120 MB)."""
        try:
            from .core import tesseract_setup

            ok, message = tesseract_setup.remove()
        except Exception as exc:  # noqa: BLE001
            ok, message = False, f"Не удалось удалить Tesseract: {type(exc).__name__}"
        if ok:
            self.notice.emit(message)
        else:
            self.error.emit(message)
        self.status_changed.emit()
        return ok

    def download_tesseract(self) -> None:
        """0.5.0: download Tesseract back (UB-Mannheim installer + rus model), async."""
        def work() -> None:
            ok = False
            message = ""
            try:
                from .core import tesseract_setup

                ok, message = tesseract_setup.download_and_install()
            except Exception as exc:  # noqa: BLE001
                ok, message = False, f"Не удалось скачать Tesseract: {type(exc).__name__}"
            if ok:
                self.notice.emit(message)
            else:
                self.error.emit(message)
            try:
                self.tesseract_done.emit(bool(ok))
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(
            target=work, name="havvframe-tesseract-download", daemon=True
        ).start()

    def _persist_config(self) -> None:
        try:
            save_config(self.config)
        except Exception:  # noqa: BLE001
            log.warning("could not save config")

    # ------------------------------------------------------------------ v0.1.1 settings
    def set_game_dir(self, path: str) -> None:
        """Persist the Warframe install folder (``""`` = auto-detect)."""
        clean = str(path or "").strip()
        if clean == self.config.game_dir:
            return
        self.config.game_dir = clean
        self._persist_config()
        if clean:
            self.notice.emit("Папка Warframe сохранена")
        else:
            self.notice.emit("Папка Warframe: автоопределение")
        self.status_changed.emit()

    def autodetect_game_dir(self) -> Optional[str]:
        """Auto-detect Warframe and store it as the configured folder.

        Returns the detected folder, or ``None`` when the game was not found.
        """
        try:
            info = launcher.find_warframe(self.config.game_dir or None)
        except Exception as exc:  # noqa: BLE001
            log.warning("game auto-detect failed: %s", type(exc).__name__)
            info = {}
        if info.get("found") and info.get("game_dir"):
            found = str(info["game_dir"])
            self.set_game_dir(found)
            self.notice.emit("Warframe найдена автоматически")
            return found
        self.error.emit(
            "Warframe не найдена автоматически — укажи папку с Warframe.x64.exe вручную"
        )
        return None

    def set_hud_offset(self, x: Optional[int] = None, y: Optional[int] = None) -> None:
        """Change the HUD plate offset (reference px 2560×1440) and persist it."""
        new_x = clamp_hud_offset(
            self.config.hud_offset_x if x is None else x, self.config.hud_offset_x
        )
        new_y = clamp_hud_offset(
            self.config.hud_offset_y if y is None else y, self.config.hud_offset_y
        )
        if new_x == self.config.hud_offset_x and new_y == self.config.hud_offset_y:
            return
        self.config.hud_offset_x = new_x
        self.config.hud_offset_y = new_y
        self._persist_config()
        self._apply_hud_offset()
        self.notice.emit(f"HUD-сдвиг: X={new_x}, Y={new_y} (эталонные px 2560×1440)")
        self.status_changed.emit()

    def open_logs_dir(self) -> bool:
        """Open ``%LOCALAPPDATA%\\HavvFrame\\logs`` in the file manager."""
        try:
            directory = paths.logs_dir()
        except Exception as exc:  # noqa: BLE001
            log.warning("logs dir unavailable (%s)", type(exc).__name__)
            self.error.emit("Не удалось открыть папку логов: она недоступна")
            return False
        try:
            if sys.platform == "win32" and hasattr(os, "startfile"):
                os.startfile(str(directory))  # type: ignore[attr-defined]
            else:
                from PySide6.QtCore import QUrl
                from PySide6.QtGui import QDesktopServices

                if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory))):
                    raise OSError("openUrl failed")
        except Exception as exc:  # noqa: BLE001
            log.warning("could not open logs dir (%s)", type(exc).__name__)
            self.error.emit(
                "Не удалось открыть папку логов — открой её вручную: "
                "%LOCALAPPDATA%\\HavvFrame\\logs"
            )
            return False
        self.notice.emit("Открыта папка логов")
        return True

    # ------------------------------------------------------------------ selfcheck
    def _primary_screen_size(self) -> Optional[tuple[int, int]]:
        """Primary screen size in physical pixels (Qt main thread only).

        ``QScreen.geometry()`` is in device-independent pixels when Windows
        display scaling is not 100%; the reward geometry (and ``mss`` captures)
        is in physical pixels, so multiply by the device pixel ratio.
        """
        try:
            from PySide6.QtGui import QGuiApplication

            screen = QGuiApplication.primaryScreen()
            if screen is not None:
                geo = screen.geometry()
                try:
                    dpr = float(screen.devicePixelRatio() or 1.0)
                except Exception:  # noqa: BLE001
                    dpr = 1.0
                width = int(round(geo.width() * dpr))
                height = int(round(geo.height() * dpr))
                if width > 0 and height > 0:
                    return (width, height)
        except Exception:  # noqa: BLE001
            pass
        return None

    def run_selfcheck(self) -> None:
        """Start the readiness self-check in a worker thread (non-blocking)."""
        if self._shutdown:
            return
        self._selfcheck_token += 1
        token = self._selfcheck_token
        screen_size = self._primary_screen_size()

        def work() -> None:
            try:
                checks = selfcheck.run_selfcheck(self, screen_size=screen_size)
            except Exception as exc:  # noqa: BLE001
                log.warning("selfcheck failed: %s", type(exc).__name__)
                checks = [selfcheck.error_result(exc)]
            if not self._shutdown:
                self._selfcheck_done.emit(token, checks)

        threading.Thread(target=work, name="havvframe-selfcheck", daemon=True).start()

    def _handle_selfcheck_done(self, token: int, checks: object) -> None:
        if self._shutdown or token != self._selfcheck_token:
            return
        self.selfcheck_done.emit(list(checks or []))  # type: ignore[arg-type]

    # ------------------------------------------------------------------ launch
    def launch_game(self) -> None:
        """Start Warframe as a plain process (no proxy env, no CA override)."""
        def work() -> None:
            try:
                launcher.launch_warframe(
                    mode=self.config.launch_mode or "direct",
                    game_dir=self.config.game_dir or None,
                    allow_running=False,
                )
                self.notice.emit("Warframe запускается…")
            except launcher.WarframeAlreadyRunningError:
                self.notice.emit("Warframe уже запущена")
            except launcher.SteamNotRunningError:
                self.error.emit(
                    "Steam не запущен — запусти Steam и повтори, либо запусти Warframe "
                    "вручную через Steam"
                )
            except launcher.WarframeNotFoundError:
                self.error.emit(
                    "Warframe не найдена. Укажи папку с Warframe.x64.exe в настройках "
                    "(кнопка «Обзор…») или запусти игру через Steam"
                )
            except launcher.LauncherError as exc:
                log.warning("launch failed: %s", type(exc).__name__)
                self.error.emit(
                    "Не удалось запустить Warframe. Подробности — в папке логов."
                )
            except Exception as exc:  # noqa: BLE001
                log.warning("launch failed: %s", type(exc).__name__)
                self.error.emit(f"Не удалось запустить Warframe: {type(exc).__name__}")

        threading.Thread(target=work, name="havvframe-launch", daemon=True).start()

    # ------------------------------------------------------------------ status
    def status(self) -> dict[str, Any]:
        """JSON-friendly snapshot for the UI (no PII, no paths with user name)."""
        try:
            inv = self.inventory.summary()
        except Exception:  # noqa: BLE001
            inv = {"loaded": False}
        aleca = (
            self._aleca_watcher.status()
            if self._aleca_watcher is not None
            else {"running": False, "exists": self._aleca_file.exists()}
        )
        ee_exists = False
        try:
            ee_exists = self._ee_log_file.is_file()
        except OSError:
            pass
        ee = {
            "running": bool(self._ee_watcher is not None and self._ee_watcher.is_running),
            "exists": ee_exists,
            "last_error": getattr(self._ee_watcher, "last_error", None) if self._ee_watcher else None,
            "dbwin": bool(self._dbwin is not None and self._dbwin.is_running),
        }
        return {
            "inventory": inv,
            "aleca": aleca,
            "ee_log": ee,
            "overlay": {
                "enabled": bool(self.config.overlay_enabled),
                "available": self._overlay is not None,
                "visible": bool(self._overlay is not None and self._overlay.is_visible),
                "state": self.state_machine.state,
                "focused": self.state_machine.focused,
                "relic_pool": len(self.state_machine.relic_uids),
            },
            "market": {
                "crossplay": bool(self.config.crossplay),
                "ttl": int(self.config.market_ttl_seconds or 45),
            },
            "hud_offset": {
                "x": int(self.config.hud_offset_x),
                "y": int(self.config.hud_offset_y),
            },
            "game_dir_configured": bool(self.config.game_dir),
            "demo_active": bool(self._demo_active),
            "version": __version__,
        }
