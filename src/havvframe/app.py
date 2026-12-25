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
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping, Optional

from PySide6.QtCore import QObject, QTimer, Signal

from . import __version__, launcher
from .core import paths, selfcheck
from .core.catalog import Catalog, normalize_game_ref
from .core.config import AppConfig, clamp_hud_offset, load_config, save_config
from .core.db import Database
from .core.game_items import GameItem, get_game_items
from .core.matching import RewardMatcher, build_aliases
from .core.models import InventorySnapshot, RewardCard
from .game.ee_log import EELogEvent, EELogWatcher, read_recent_screen_state
from .game.debug_output import DebugOutputWatcher, event_timestamp
from .game.state_machine import OPEN, READY, RewardStateMachine
from .inventory.alecaframe import AlecaFrameWatcher, read_alecaframe
from .inventory.ocr_monitor import FRAME_DIFF_THRESHOLD, InventoryMonitorWorker
from .inventory.ocr_observations import (
    ICON_PRESENCE_SOURCE,
    ICON_SOURCE,
    PRESENCE_SOURCE,
    OcrObservationStore,
)
from .inventory.ledger import (
    EQUIP_RECONCILE_MAX_QTY,
    FOUNDRY_RECONCILE_MAX_COMPLETION_MS,
    FOUNDRY_RECONCILE_MAX_COUNT,
    UPGRADE_RECONCILE_MAX_QTY,
    EquipReconcileConflict,
    EquipReconcileError,
    FoundryReconcileConflict,
    FoundryReconcileError,
    InventoryLedger,
    retention_cutoff,
    ProfileReconcileConflict,
    ProfileReconcileError,
    StackReconcileConflict,
    StackReconcileError,
    UpgradeReconcileConflict,
    UpgradeReconcileError,
)
from .inventory.rankable import is_rankable_item, item_max_rank
from .inventory.normalizer import is_registry_stack_item
from .inventory.service import InventoryService
from .market.account import MarketAccount, MarketAccountError, validate_orders_list
from .market.client import MarketClient
from .market.wf_order_store import WfOrderStore, sale_total
from .overlay.hud import HudOverlay, foreground_info, window_rect
from .vision.inventory_scan import (
    MAX_SCAN_CANDIDATES,
    InventoryScanResult,
    StackCandidate,
    coerce_scan_candidates,
    default_stack_grid,
    grid_from_env,
    scan_inventory_stacks,
)
from .vision.inventory_relic_scan import (
    RelicCandidate,
    coerce_relic_candidates,
    default_relic_grid,
    relic_grid_from_env,
    scan_inventory_relics,
)
from .vision.ocr import TesseractOcr, create_ocr
from .vision.reward_parser import RewardRecognizer
from .vision.screen import (
    ScreenLayout,
    capture_screen,
    monitor_index_for_rect,
    screen_monitors,
)

log = logging.getLogger("havvframe.app")

#: Worker-thread pause after the dialog hides its windows and before the screen
#: grab, so the compositor has time to remove the app from the monitor image.
SCAN_CAPTURE_DELAY_S = 0.5
#: Automatic OCR monitor: pause between captures while the inventory is open.
OCR_MONITOR_POLL_INTERVAL_S = 0.35
_RELIC_TIER_RU = {
    "Intact": "Неповреждённая",
    "Exceptional": "Исключительная",
    "Flawless": "Безупречная",
    "Radiant": "Сияющая",
}


@lru_cache(maxsize=2)
def _registry_stack_rows_for(registry: Any) -> tuple[dict[str, Any], ...]:
    """Canonical stack rows derived from one loaded registry instance (cached).

    The immutable registry keeps ``StoreItems`` duplicates as separate records
    that normalize to one game ref (Forma, Kuva, OroFusexF, UtilityUnlocker).
    They are collapsed here to the normalized (non-``StoreItems``) ref; its
    names win and the aliases of every duplicate are merged so OCR/EN lookup
    keeps working for both spellings.  Only records admitted by the
    conservative :func:`is_registry_stack_item` selector are returned.
    """
    groups: dict[str, list[GameItem]] = {}
    for record in registry:
        if not is_registry_stack_item(record):
            continue
        groups.setdefault(record.normalized_ref, []).append(record)
    rows: list[dict[str, Any]] = []
    for norm_ref in sorted(groups):
        group = groups[norm_ref]
        canonical = next((r for r in group if r.game_ref == norm_ref), None)
        if canonical is None:
            canonical = min(group, key=lambda r: ("/StoreItems/" in r.game_ref, r.game_ref))
        aliases: list[str] = []
        seen_aliases: set[str] = set()
        for record in (canonical, *(r for r in group if r is not canonical)):
            for alias in record.aliases:
                if alias and alias not in seen_aliases:
                    seen_aliases.add(alias)
                    aliases.append(alias)
        rows.append({
            "game_ref": norm_ref,
            "ru_name": canonical.ru_name,
            "en_name": canonical.en_name,
            "kind": canonical.kind,
            "type": canonical.type,
            "category": canonical.type or canonical.kind,
            "is_blueprint": any(r.is_blueprint for r in group),
            "name": canonical.display_name or canonical.en_name or norm_ref,
            "aliases": tuple(aliases),
        })
    return tuple(rows)


def _registry_stack_catalog_rows() -> tuple[dict[str, Any], ...]:
    """Canonical stack rows of the offline full game-item registry.

    The registry is optional: any load failure yields ``()`` so callers can
    fall back to the trade-catalog Prime universe.  The derivation is cached
    per registry instance (the default one is a lazy singleton).
    """
    try:
        registry = get_game_items()
    except Exception as exc:  # noqa: BLE001 - optional discovery pool
        log.debug("OCR monitor game-item registry read failed: %s", type(exc).__name__)
        return ()
    return _registry_stack_rows_for(registry)


def _create_badge_ocr() -> Optional[Any]:
    """Best-effort Tesseract engine (PSM 10) for top-left quantity badges.

    Badge OCR is optional auxiliary evidence: ``None`` is returned when
    Tesseract / the rus model is unavailable or the engine cannot be created.
    A failure here must never fail the name-OCR stack scan.
    """
    try:
        if not TesseractOcr.is_available():
            return None
        return TesseractOcr(psm="10")
    except Exception:  # noqa: BLE001 - optional engine, never fatal
        log.debug("inventory badge OCR unavailable", exc_info=True)
        return None


def _create_relic_text_ocr() -> Optional[Any]:
    """Best-effort Tesseract engine (PSM 6) for relic name/code OCR.

    Relic screens need full-cell text/code OCR; the monitor worker supplies this
    engine as the "badge" slot (kept alive for the session, closed in finally).
    """
    try:
        if not TesseractOcr.is_available():
            return None
        return TesseractOcr(psm="6")
    except Exception:  # noqa: BLE001 - optional engine, never fatal
        log.debug("relic text OCR unavailable", exc_info=True)
        return None


def _is_warframe_info(info: Any) -> bool:
    """True when a ``foreground_info()`` payload names the game process."""
    try:
        name = str(dict(info or {}).get("name") or "").strip().casefold()
    except Exception:  # noqa: BLE001 - malformed foreground info is not the game
        return False
    return bool(name) and name == launcher.WARFRAME_EXE.strip().casefold()


def _capture_ocr_monitor_frame() -> Any:
    """Grab the monitor holding the foreground (game) window for the OCR monitor.

    Any unknown geometry (no foreground window, no rect, no monitors, an mss
    error) or a non-game foreground window falls back to the primary monitor.
    Reward/scan captures keep using ``capture_screen()`` with its default
    monitor and are not routed here.
    """
    monitor_index = 1
    try:
        info = foreground_info() or {}
        if _is_warframe_info(info):
            hwnd = int(dict(info).get("hwnd") or 0)
            rect = window_rect(hwnd) if hwnd else None
            if rect is not None:
                monitor_index = monitor_index_for_rect(
                    rect, screen_monitors(), fallback=1
                )
    except Exception:  # noqa: BLE001 - selection is best-effort; capture still needs to run
        monitor_index = 1
    return capture_screen(monitor_index=monitor_index)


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
    #: Stage 7: emitted on the main thread when a background DB backup/integrity
    #: check finishes: (action "backup"|"check", ok, message for the UI).
    db_maintenance_done = Signal(str, bool, str)
    #: Stage 7: emitted on the main thread when a fresh platinum report result
    #: (or a report error) was applied; the UI reads ``cached_platinum_report()``
    #: / ``platinum_report_error()`` — never the ledger on the UI thread.
    report_changed = Signal()
    #: Stage 13: manual LedgerX history cleanup finished (worker → main thread).
    #: ``ok=True`` carries the prune result (counts + backup path); ``ok=False``
    #: carries ``{"ok": False, "error": "..."}``.
    ledger_retention_done = Signal(bool, object)
    #: Stage 13: latest background retention preview result (token, payload) for
    #: the dialog; older/closed-dialog previews are dropped (latest-wins).
    ledger_retention_preview_done = Signal(int, object)
    #: Assisted OCR/icon stack scan finished on the main thread: (token, result).
    inventory_scan_done = Signal(int, object)
    #: Assisted OCR/icon stack scan failed on the main thread: (token, message).
    inventory_scan_failed = Signal(int, str)
    #: Stage 19B: automatic OCR monitor status/state changed (worker thread hop
    #: happens through the private signals below; this one is main-thread only).
    ocr_monitor_changed = Signal()
    #: Stage 19B: final summary of an inventory-open session (dict; main thread).
    ocr_monitor_summary = Signal(object)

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
    _report_done = Signal(int, object)
    _db_maintenance_done = Signal(str, bool, str)
    _retention_done = Signal(bool, object)
    _retention_preview_done = Signal(int, object)
    _inventory_scan_done = Signal(int, object)
    _inventory_scan_failed = Signal(int, str)
    _ocr_monitor_ee_event = Signal(object)
    _ocr_monitor_frame = Signal(int, object)
    _ocr_monitor_error = Signal(int, str)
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
        self._started = False

        self.db = Database()
        # Stage 6: persistent WFM last-seen orders + pending sale observations
        # (separate tables: InventoryLedger.clear() must never wipe them).
        self._wf_store = WfOrderStore(self.db)
        self.catalog = Catalog(self.db)
        self.matcher = RewardMatcher(self.catalog)
        self.inventory = InventoryService(self.db, self.catalog)
        self.snapshot: InventorySnapshot = self.inventory.load_snapshot()
        # 0.6.0 LedgerX: собственный учёт инвентаря (shadow ledger) + переключение источника.
        self.ledger = InventoryLedger(self.db)
        # Stage 19B: persistent accumulating OCR observations (non-ledger table).
        self.ocr_store = OcrObservationStore(self.db)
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
            # В режиме ledgerx архив AlecaFrame не является источником правды: пустая
            # книга остаётся пустой (не подменяем её молча строками архива).
            if (
                self.inventory_mode() != "ledgerx"
                and not self.ledger.stats().get("has_state")
                and not self.snapshot.is_empty()
            ):
                self.ledger.apply_snapshot(self.snapshot, source="seed")
                log.info("LedgerX seeded from stored inventory snapshot")
        except Exception:  # noqa: BLE001
            log.debug("ledger seed failed", exc_info=True)
        try:
            if self.inventory_mode() == "ledgerx":
                # LedgerX is a live read model (ledger_state), not a copy in inventory_*.
                self.inventory.set_live_view(self._ledger_view_snapshot)
                self.snapshot = self.inventory.load_snapshot(refresh=True)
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
        # New-sell reservations not (yet) visible in _my_orders: POSTs in flight
        # (item_id -> copies) and successfully created orders waiting for the next
        # own-orders refresh.  A failed/timed-out POST may still have created an
        # order (server side), so it is held in _wf_sell_uncertain until an
        # /orders/my request started AFTER that failure answers.  Each entry carries
        # the own-orders request generation it was settled under ("gen"); older
        # in-flight responses (seq <= gen) never release newer reservations.
        # _sellable_quantity subtracts all three so the same copies can never be
        # listed twice without a fresh /orders/my call.
        # Keys: item_id for stack items (legacy), (item_id, rank|None) for
        # rankable upgrade items (mods/arcanes) — see _sell_reserve_key.
        self._wf_sell_inflight: dict[Any, int] = {}
        self._wf_sell_unreflected: list[dict[str, Any]] = []
        self._wf_sell_uncertain: list[dict[str, Any]] = []
        self._wf_sell_seq = 0
        # Highest /orders/my request generation already applied to _my_orders.
        # A slower, older response (seq <= applied) is ignored entirely.
        self._wf_orders_applied_seq = 0
        # Pending observation ids already announced in this session (no poll spam).
        self._wf_pending_notified: set[int] = set()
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
        # Stage 7: latest-wins background platinum report (never computed on the
        # UI thread) + background DB backup/integrity actions.
        self._report_token = 0
        self._report_last_good: Optional[dict[str, Any]] = None
        self._report_error = ""
        self._db_ops_busy = False
        self._retention_preview_token = 0
        #: Assisted OCR/icon stack scan: latest-wins request token.
        self._inventory_scan_token = 0
        #: Stage 19B: automatic background OCR monitor (own EE.log watcher).
        self._ocr_monitor_watcher: Optional[EELogWatcher] = None
        self._ocr_monitor_thread: Optional[threading.Thread] = None
        self._ocr_monitor_stop: Optional[threading.Event] = None
        self._ocr_monitor_active = False
        self._ocr_monitor_token = 0
        self._ocr_monitor_session_id = ""
        self._ocr_monitor_seq = 0
        self._ocr_monitor_kind = ""
        #: Unseen refs actually included in the capped candidate pool of the
        #: current stack session (``None`` outside a started stack session).
        self._ocr_monitor_unseen_refs: Optional[frozenset[str]] = None
        self._ocr_monitor_status: dict[str, Any] = {
            "active": False, "enabled": False, "session_id": "", "token": 0,
            "kind": "", "skipped_count": 0,
            "total": 0, "changed_count": 0, "conflict_count": 0, "new_count": 0,
            "unknown_count": 0,
            "last_seen": None, "last_summary": "",
            "last_auto_applied": 0, "last_auto_added": 0, "last_auto_targets": {},
            "last_auto_revision": None,
        }
        #: Stage 8: the one currently open manual stack-reconcile session (single-use).
        self._stack_reconcile_session: Optional[str] = None
        #: Stage 9: the one currently open manual upgrade/ranks-reconcile session.
        self._upgrade_reconcile_session: Optional[str] = None
        #: Stage 10: the one currently open manual equipment-reconcile session.
        self._equip_reconcile_session: Optional[str] = None
        #: Stage 11: the one currently open manual profile/currency-reconcile session.
        self._profile_reconcile_session: Optional[str] = None
        #: Stage 12: the one currently open manual foundry/pending-reconcile session.
        self._foundry_reconcile_session: Optional[str] = None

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
        self._report_done.connect(self._handle_report_done)
        self._db_maintenance_done.connect(self._handle_db_maintenance_done)
        self._retention_done.connect(self._handle_ledger_retention_done)
        self._retention_preview_done.connect(self._handle_ledger_retention_preview_done)
        self._inventory_scan_done.connect(self._handle_inventory_stack_scan_done)
        self._inventory_scan_failed.connect(self._handle_inventory_stack_scan_failed)
        self._ocr_monitor_ee_event.connect(self._handle_ocr_monitor_ee_event)
        self._ocr_monitor_frame.connect(self._handle_ocr_monitor_frame)
        self._ocr_monitor_error.connect(self._handle_ocr_monitor_error)

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        """Start watchers and timers (call after the QApplication exists)."""
        self._started = True
        self._tick_timer.start()
        self._apply_tesseract_env()
        if self.config.overlay_enabled:
            self._start_ee_watcher()
        self._sync_ocr_monitor_watcher()
        if self.config.inventory_source in ("auto", "alecaframe"):
            self._start_aleca_watcher()
        if self.account is not None and self.account.is_logged_in:
            self.refresh_my_orders(quiet=True)  # 0.4.0: own orders for the badges
        self.status_changed.emit()

    def shutdown(self) -> None:
        if self._shutdown:
            return
        self._shutdown = True
        self._started = False
        self._selfcheck_token += 1
        self._report_token += 1  # invalidate in-flight report workers
        self._inventory_scan_token += 1  # invalidate in-flight stack scans
        self._stop_ocr_monitor_session(announce=False)
        self._stop_ocr_monitor_watcher()
        self._tick_timer.stop()
        self._open_watchdog.stop()
        if self._demo_timer is not None:
            self._demo_timer.stop()
            self._demo_timer = None
        self.stop_ee_watcher()
        self._stop_aleca_watcher()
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
        # LedgerX is the source of truth in ``ledgerx`` mode: the AlecaFrame watcher
        # must neither run nor deliver payloads (they are ignored in _apply_inventory).
        if self.inventory_mode() == "ledgerx":
            return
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

    def _stop_aleca_watcher(self) -> None:
        """Stop the AlecaFrame watcher (idempotent; no watcher → no-op)."""
        watcher = self._aleca_watcher
        self._aleca_watcher = None
        if watcher is None:
            return
        try:
            watcher.stop()
        except Exception:  # noqa: BLE001
            pass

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
        if ev.kind in ("inventory_open", "inventory_close", "relic_open", "relic_close"):
            # Stage 19B: the dedicated OCR-monitor watcher owns these events; the
            # relic overlay path/state machine must not react to them.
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

    def _ledger_view_snapshot(self) -> InventorySnapshot:
        """Live LedgerX read model → snapshot (never falls back to the Aleca archive)."""
        try:
            return self.ledger.to_snapshot()
        except Exception:  # noqa: BLE001
            log.debug("ledger view snapshot failed", exc_info=True)
            return InventorySnapshot(source="ledgerx")

    def _apply_inventory_view(self) -> None:
        """0.6.0: показать инвентарь из выбранного источника (LedgerX / AlecaFrame)."""
        if self.inventory_mode() == "ledgerx":
            # Read-model over ledger_state: InventoryService (marks, summary, sell
            # limits) and the UI rows both look at the same live book.  inventory_*
            # stays the untouched AlecaFrame/import archive.
            self.inventory.set_live_view(self._ledger_view_snapshot)
            try:
                self.snapshot = self.inventory.load_snapshot(refresh=True)
            except Exception:  # noqa: BLE001
                self.snapshot = InventorySnapshot(source="ledgerx")
        else:
            self.inventory.set_live_view(None)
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
        # A mode switch invalidates any open reconcile token (stack and upgrades).
        self._stack_reconcile_session = None
        self._upgrade_reconcile_session = None
        self._equip_reconcile_session = None
        self._profile_reconcile_session = None
        self._foundry_reconcile_session = None
        # An assisted OCR scan belongs to the LedgerX call that started it: any
        # late worker result (done or failed) must be dropped after a mode switch.
        self.cancel_inventory_stack_scan()
        # Stage 19B: the automatic OCR monitor (own EE.log watcher + session)
        # only runs while LedgerX is the active source and the option is on.
        self._sync_ocr_monitor_watcher()
        self._emit_ocr_monitor_changed()
        # LedgerX does not read AlecaFrame: stop the watcher while ledgerx is active
        # and start it again on return (only when the app is running and the source
        # allows AlecaFrame).  A repeated same-mode call is a no-op above.
        if value == "ledgerx":
            self._stop_aleca_watcher()
        elif self._started and self.config.inventory_source in ("auto", "alecaframe"):
            self._start_aleca_watcher()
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
        try:
            st["stack_reconcile"] = self.ledger.stack_reconcile_status()
        except Exception:  # noqa: BLE001
            st["stack_reconcile"] = None
        try:
            st["upgrade_reconcile"] = self.ledger.upgrade_reconcile_status()
        except Exception:  # noqa: BLE001
            st["upgrade_reconcile"] = None
        try:
            st["equip_reconcile"] = self.ledger.equip_reconcile_status()
        except Exception:  # noqa: BLE001
            st["equip_reconcile"] = None
        try:
            st["profile_reconcile"] = self.ledger.profile_reconcile_status()
        except Exception:  # noqa: BLE001
            st["profile_reconcile"] = None
        try:
            st["foundry_reconcile"] = self.ledger.foundry_reconcile_status()
        except Exception:  # noqa: BLE001
            st["foundry_reconcile"] = None
        try:
            st["last_retention"] = self.ledger.last_retention_status()
        except Exception:  # noqa: BLE001
            st["last_retention"] = None
        return st

    def ledger_details(self, limit: int = 200) -> dict[str, Any]:
        """Read-only LedgerX data with no other UI: operations, foundry jobs, instances.

        Same safe defaults as ``ledger_status``: one failed read becomes an empty
        list instead of breaking the dialog.  Nothing here writes to the ledger.
        """
        data: dict[str, Any] = {"operations": [], "jobs": [], "instances": []}
        try:
            data["operations"] = list(self.ledger.operations(limit=limit) or [])
        except Exception:  # noqa: BLE001
            log.debug("ledger operations read failed", exc_info=True)
        try:
            data["jobs"] = list(self.ledger.foundry_jobs() or [])
        except Exception:  # noqa: BLE001
            log.debug("ledger foundry jobs read failed", exc_info=True)
        try:
            data["instances"] = list(self.ledger.equipment_instances() or [])
        except Exception:  # noqa: BLE001
            log.debug("ledger equipment instances read failed", exc_info=True)
        return data

    def platinum_report(self) -> dict[str, Any]:
        """0.6.6: сводка по платине для страницы «Отчётность» (день/неделя/месяц)."""
        try:
            return self.ledger.platinum_report()
        except Exception:  # noqa: BLE001
            return {}

    # ------------------------------------------------------------------ Stage 7: background report
    def request_platinum_report(self) -> int:
        """Start a background platinum report; returns the request token (latest-wins).

        The full Python scan over ``ledger_plat``/``ledger_balance`` runs in a
        worker thread; the result is applied on the main thread only when its
        token is still the newest (a slower older request never overwrites a
        newer one).  A failure keeps the last good report and stores the error.
        """
        self._report_token += 1
        token = self._report_token

        def work() -> None:
            try:
                rep = self.ledger.platinum_report()
                payload: dict[str, Any] = {"ok": True, "report": rep}
            except Exception as exc:  # noqa: BLE001
                log.warning("platinum report failed: %s", type(exc).__name__)
                payload = {"ok": False, "error": str(exc) or type(exc).__name__}
            if not self._shutdown:
                self._report_done.emit(token, payload)

        threading.Thread(target=work, name="havvframe-platinum-report", daemon=True).start()
        return token

    def _handle_report_done(self, token: int, payload: object) -> None:
        # Main thread.  Stale results (an older request finished later) are dropped.
        if self._shutdown or token != self._report_token:
            return
        data = payload if isinstance(payload, dict) else {}
        if data.get("ok") and isinstance(data.get("report"), dict):
            self._report_last_good = data["report"]
            self._report_error = ""
        else:
            # Never replace the last good report with an empty success.
            self._report_error = str(data.get("error") or "неизвестная ошибка")
        self.report_changed.emit()

    def cached_platinum_report(self) -> dict[str, Any]:
        """Last successfully computed report (JSON dict; ``{}`` before the first one)."""
        rep = self._report_last_good
        return dict(rep) if isinstance(rep, dict) else {}

    def platinum_report_error(self) -> str:
        """Error of the latest report request (``""`` when the last one succeeded)."""
        return str(self._report_error or "")

    # ------------------------------------------------------------------ Stage 7: ledger maintenance
    def acknowledge_wallet_conflict(self) -> bool:
        """Clear the platinum wallet conflict (accept the current balance as anchor).

        The anchor/pending/history stay as they are; the next status/report
        refresh sees the conflict as resolved.  Refused when the wallet has no
        valid anchor (e.g. ``invalid_wallet``) or there is no conflict.
        """
        try:
            ok = bool(self.ledger.acknowledge_wallet_conflict())
        except Exception as exc:  # noqa: BLE001
            log.warning("wallet conflict acknowledge failed: %s", type(exc).__name__)
            self.error.emit(f"Не удалось подтвердить баланс платины: {type(exc).__name__}")
            return False
        if not ok:
            return False
        try:
            self._apply_inventory_view()  # emits inventory_changed + status_changed
        except Exception:  # noqa: BLE001
            self.status_changed.emit()
        self.notice.emit("Баланс платины подтверждён — конфликт снят")
        return True

    def clear_ledger(self) -> bool:
        """Full LedgerX reset (all ledger_* tables incl. wallet/journal/balance).

        ``inventory_*``, ``wf_*``, config/catalog and ``PRAGMA user_version`` are
        untouched.  In AlecaFrame mode the book may be reseeded from the stored
        archive on the next start (expected); in ledgerx it stays empty until a
        new full snapshot arrives.
        """
        if self._shutdown:
            return False
        try:
            self.ledger.clear()
        except Exception as exc:  # noqa: BLE001
            log.error("ledger clear failed: %s", type(exc).__name__)
            self.error.emit(f"Не удалось сбросить учёт LedgerX: {type(exc).__name__}")
            return False
        # The old book is gone: every open reconcile session (stack and upgrade)
        # must be invalidated even if its token was taken on an empty book.
        self._stack_reconcile_session = None
        self._upgrade_reconcile_session = None
        self._equip_reconcile_session = None
        self._profile_reconcile_session = None
        self._foundry_reconcile_session = None
        # Cached report/error belong to the old book: they must not be shown again.
        self._report_token += 1
        self._report_last_good = None
        self._report_error = ""
        try:
            self._apply_inventory_view()
        except Exception:  # noqa: BLE001
            self.status_changed.emit()
        self.report_changed.emit()
        self.notice.emit("Учёт LedgerX сброшен полностью")
        return True

    # ------------------------------------------------------------------ Stage 7: DB backup / integrity
    def start_database_backup(self, dest: Optional[str | Path] = None) -> bool:
        """Save an online SQLite backup in a worker thread (see ``Database.backup``).

        ``dest=None`` uses ``app_data_dir()/backups/havvframe-backup-<timestamp>.sqlite``.
        Completion is announced on the main thread via ``db_maintenance_done``.
        """
        if self._shutdown or self._db_ops_busy:
            return False
        try:
            if dest is None:
                default_dir = paths.app_data_dir() / "backups"
                default_dir.mkdir(parents=True, exist_ok=True)
                dest = default_dir / f"havvframe-backup-{time.strftime('%Y%m%d-%H%M%S')}.sqlite"
            target = Path(dest)
        except Exception as exc:  # noqa: BLE001
            self.db_maintenance_done.emit(
                "backup", False, f"Не удалось сохранить резервную копию: {exc}"
            )
            return False
        self._db_ops_busy = True

        def work() -> None:
            try:
                saved = self.db.backup(target)
                payload = ("backup", True, f"Резервная копия сохранена: {saved}")
            except Exception as exc:  # noqa: BLE001
                payload = ("backup", False, f"Не удалось сохранить резервную копию: {exc}")
            if not self._shutdown:
                self._db_maintenance_done.emit(*payload)

        threading.Thread(target=work, name="havvframe-db-backup", daemon=True).start()
        return True

    def start_database_check(self) -> bool:
        """Run a full integrity check on a temp online copy in a worker thread."""
        if self._shutdown or self._db_ops_busy:
            return False
        self._db_ops_busy = True

        def work() -> None:
            try:
                result = self.db.check_integrity()
            except Exception as exc:  # noqa: BLE001
                payload = ("check", False, f"Не удалось проверить базу: {exc}")
            else:
                messages = [str(m) for m in (result.get("messages") or [])]
                if result.get("ok"):
                    payload = ("check", True, "Проверка целостности: OK")
                else:
                    payload = (
                        "check",
                        False,
                        "Проверка целостности: " + "; ".join(messages)[:500],
                    )
            if not self._shutdown:
                self._db_maintenance_done.emit(*payload)

        threading.Thread(target=work, name="havvframe-db-integrity", daemon=True).start()
        return True

    def _handle_db_maintenance_done(self, action: str, ok: bool, message: str) -> None:
        if self._shutdown:
            return
        self._db_ops_busy = False
        self.db_maintenance_done.emit(str(action), bool(ok), str(message))

    # ------------------------------------------------------------------ Stage 13: manual history retention
    def ledger_history_retention_preview(self, days: int) -> dict[str, Any]:
        """Dry-run retention counts for the dialog (no backup, no writes)."""
        try:
            before_ts = retention_cutoff(days, now=time.time())
            stats = dict(self.ledger.history_retention_stats(before_ts))
        except Exception as exc:  # noqa: BLE001
            out: dict[str, Any] = {"ok": False, "error": str(exc) or type(exc).__name__}
            if isinstance(days, int) and not isinstance(days, bool):
                out["days"] = int(days)
            return out
        stats["ok"] = True
        stats["days"] = int(days)
        return stats

    def request_ledger_history_retention_preview(self, days: int) -> int:
        """Start a background dry-run retention preview (latest-wins token).

        The read-only scan runs in a worker thread on a private read-only SQLite
        connection (no write lock, no shared Database lock held during the scan).
        Each call gets a new token; only the newest result is forwarded on the
        main thread via ``ledger_retention_preview_done(token, payload)``.
        Closing the dialog calls :meth:`cancel_ledger_history_retention_preview`.
        """
        self._retention_preview_token += 1
        token = self._retention_preview_token

        def work() -> None:
            try:
                payload = self.ledger_history_retention_preview(days)
            except Exception as exc:  # noqa: BLE001
                payload = {"ok": False, "error": str(exc) or type(exc).__name__}
            if not self._shutdown:
                self._retention_preview_done.emit(token, payload)

        threading.Thread(
            target=work, name="havvframe-ledger-retention-preview", daemon=True
        ).start()
        return token

    def cancel_ledger_history_retention_preview(self) -> None:
        """Drop every in-flight preview result (dialog closed or reopened)."""
        self._retention_preview_token += 1

    def _handle_ledger_retention_preview_done(self, token: int, payload: object) -> None:
        # Main thread.  Stale results (an older request finished later) are dropped.
        if self._shutdown or token != self._retention_preview_token:
            return
        data = payload if isinstance(payload, dict) else {}
        self.ledger_retention_preview_done.emit(int(token), data)

    def prune_ledger_history(self, days: int) -> dict[str, Any]:
        """Synchronous orchestration: backup FIRST, then prune (run in a worker).

        Validates ``days`` (plain int >= 1), computes the absolute cutoff from
        the current wall clock and creates the automatic backup in
        ``app_data_dir()/backups/havvframe-pre-retention-<timestamp>.sqlite``.
        A backup failure raises before any DELETE code runs.  Returns the prune
        result (counts, cutoff, backup path, new epoch) with ``days`` added.
        """
        before_ts = retention_cutoff(days, now=time.time())
        backup_dir = paths.app_data_dir() / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        micros = int((time.time() % 1.0) * 1_000_000)
        backup_path = backup_dir / (
            f"havvframe-pre-retention-{stamp}-{micros:06d}.sqlite"
        )
        result = self.ledger.prune_history(before_ts, backup=backup_path)
        result["days"] = int(days)
        return result

    def start_ledger_history_prune(self, days: int) -> bool:
        """Run :meth:`prune_ledger_history` in a worker thread.

        Returns ``False`` while another DB maintenance/retention worker is busy
        or the app is shutting down (a repeated click never starts a second
        run).  An invalid ``days`` raises :class:`LedgerRetentionError`
        immediately, before any thread/backup.  Completion is announced on the
        main thread via ``ledger_retention_done``; the result is always routed
        through the internal queued signal (no widget access in the worker).
        """
        retention_cutoff(days, now=time.time())
        if self._shutdown or self._db_ops_busy:
            return False
        self._db_ops_busy = True

        def work() -> None:
            try:
                result = self.prune_ledger_history(days)
                payload: dict[str, Any] = dict(result)
                payload["ok"] = True
                ok = True
            except Exception as exc:  # noqa: BLE001
                log.warning("ledger history retention failed: %s", type(exc).__name__)
                payload = {"ok": False, "error": str(exc) or type(exc).__name__}
                ok = False
            if not self._shutdown:
                self._retention_done.emit(ok, payload)

        threading.Thread(
            target=work, name="havvframe-ledger-retention", daemon=True
        ).start()
        return True

    def _handle_ledger_retention_done(self, ok: bool, payload: object) -> None:
        # Main thread (queued from the worker).
        if self._shutdown:
            return
        self._db_ops_busy = False
        data = payload if isinstance(payload, dict) else {}
        if not ok:
            error = str(data.get("error") or "неизвестная ошибка")
            self.error.emit(f"Не удалось очистить старую историю LedgerX: {error}")
            self.ledger_retention_done.emit(False, {"ok": False, "error": error})
            return
        # Any open reconcile token belongs to the previous epoch (when rows were
        # deleted); drop the sessions so no dialog can try to use it after prune.
        self._stack_reconcile_session = None
        self._upgrade_reconcile_session = None
        self._equip_reconcile_session = None
        self._profile_reconcile_session = None
        self._foundry_reconcile_session = None
        # A report cached/in-flight before prune may contain deleted history.
        self._report_token += 1
        self._retention_preview_token += 1
        try:
            self._apply_inventory_view()
        except Exception:  # noqa: BLE001
            self.status_changed.emit()
        try:
            self.request_platinum_report()
        except Exception:  # noqa: BLE001
            pass
        backup = str(data.get("backup") or "")
        if data.get("changed"):
            self.notice.emit(
                "Старая история LedgerX очищена; резервная копия: " + (backup or "—")
            )
        else:
            self.notice.emit("Старая история LedgerX: удалять было нечего")
        self.ledger_retention_done.emit(True, data)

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
        if self.inventory_mode() == "ledgerx":
            # 0.9.x: the ledger read-model carries the live wallet platinum — refresh
            # it so the open inventory/profile view sees the new balance too.
            try:
                self._apply_inventory_view()
            except Exception:  # noqa: BLE001
                pass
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
            # Stage 7: cheap SQL aggregate — the full report scan stays off the UI thread.
            earned_by = self.ledger.earned_in_periods()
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
                earned = int(earned_by.get(keys[k]) or 0)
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
        y_earned = 0
        y_count = 0
        try:
            yday = today - _dt.timedelta(days=1)
            ys = time.mktime((yday.year, yday.month, yday.day, 0, 0, 0, 0, 0, -1))
            ye = ys + 86400
            # Stage 7: SQL aggregate over ledger_plat instead of a full report scan
            # (and no 1000-row limit that could hide yesterday's operations).
            summary = self.ledger.plat_range_summary(ys, ye)
            y_earned = int(summary.get("earned") or 0)
            y_count = int(summary.get("count") or 0)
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
        item: Any = None
        try:
            item = self.catalog.find_item_by_game_ref(ref)
            if not known and item and item.get("game_ref"):
                norm = normalize_game_ref(item.get("game_ref"))
                if norm:
                    ref = norm
        except Exception:  # noqa: BLE001
            item = None
        # The reward must land in the same LedgerX section as the normalized
        # inventory: Upgrades/RawUpgrades refs (mods/arcanes/lenses under
        # /Lotus/Upgrades/) -> "upgrade"; resources/blueprints/parts -> "stack".
        # Otherwise the next snapshot reports a false stack deficit plus an
        # upgrade drop for the same reward.
        try:
            from .inventory.normalizer import is_upgrade_ref

            section = "upgrade" if is_upgrade_ref(ref, item) else "stack"
        except Exception:  # noqa: BLE001
            section = "stack"
        try:
            changed = self.ledger.add_event(
                section, ref, 1, reason="reward", source="ee_log", detail=str(path)[:200],
                # Relic rewards that are mods are unranked copies.  Passing the exact
                # rank keeps a known LedgerX breakdown instead of invalidating it.
                rank=0 if section == "upgrade" else None,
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
            # SQLite's lower()/LIKE are ASCII-only: Russian names would not match a
            # lowercase query, so filter case-insensitively in Python instead.
            all_rows = self.db.query(
                "SELECT game_ref, ru_name, en_name, category FROM items "
                "WHERE game_ref IS NOT NULL AND game_ref != ''"
            )
        except Exception:  # noqa: BLE001
            return []
        matched = [
            r
            for r in all_rows
            if q in str(r.get("ru_name") or "").casefold()
            or q in str(r.get("en_name") or "").casefold()
        ]
        matched.sort(
            key=lambda r: (
                str(r.get("ru_name") or r.get("en_name") or "").casefold(),
                str(r.get("game_ref") or ""),
            )
        )
        try:
            limit_n = max(1, int(limit))
        except (TypeError, ValueError):
            limit_n = 10
        try:
            state = self.ledger.state().get("stack", {})
        except Exception:  # noqa: BLE001
            state = {}
        out: list[dict[str, Any]] = []
        for r in matched[:limit_n]:
            ref = str(r.get("game_ref") or "")
            if not ref:
                continue
            out.append(
                {
                    "ref": ref,
                    "name": str(r.get("ru_name") or r.get("en_name") or ref),
                    "en_name": str(r.get("en_name") or ""),
                    "category": str(r.get("category") or ""),
                    "qty": int(state.get(ref, 0) or 0),
                }
            )
        return out

    def ledger_search_rankable_items(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        """Catalog RU/EN search limited to rankable items with a known max_rank.

        Used to add a missing mod/arcane to the manual upgrade-ranks reconcile.
        Lenses/helmets/skins (``category=other``), prime parts (even with a
        meaningless stored max_rank), rivens and every item with NULL/zero
        ``max_rank`` are excluded — never guess a rank cap.  Returns ``ref``,
        ``name``, ``en_name``, ``category``, ``max_rank`` (and the current total).
        """
        q = str(query or "").strip().casefold()
        if len(q) < 2:
            return []
        try:
            all_rows = self.db.query(
                "SELECT game_ref, ru_name, en_name, category, max_rank, tags_json FROM items "
                "WHERE game_ref IS NOT NULL AND game_ref != ''"
            )
        except Exception:  # noqa: BLE001
            return []
        matched = [
            r
            for r in all_rows
            if q in str(r.get("ru_name") or "").casefold()
            or q in str(r.get("en_name") or "").casefold()
        ]
        matched = [r for r in matched if item_max_rank(r) is not None]
        matched.sort(
            key=lambda r: (
                str(r.get("ru_name") or r.get("en_name") or "").casefold(),
                str(r.get("game_ref") or ""),
            )
        )
        try:
            limit_n = max(1, int(limit))
        except (TypeError, ValueError):
            limit_n = 10
        try:
            upgrades = self.ledger.state().get("upgrade", {})
        except Exception:  # noqa: BLE001
            upgrades = {}
        out: list[dict[str, Any]] = []
        for r in matched[:limit_n]:
            ref = str(r.get("game_ref") or "")
            if not ref:
                continue
            out.append(
                {
                    "ref": ref,
                    "name": str(r.get("ru_name") or r.get("en_name") or ref),
                    "en_name": str(r.get("en_name") or ""),
                    "category": str(r.get("category") or ""),
                    "max_rank": int(item_max_rank(r) or 0),
                    "qty": int(upgrades.get(ref, 0) or 0),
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

    # ------------------------------------------------------------------ Stage 8: manual stack reconcile
    @staticmethod
    def _stack_row_display_name(ref: str, ru: Any, en: Any) -> str:
        name = str(ru or en or "").strip()
        if name:
            return name
        base = str(ref or "").rsplit("/", 1)[-1].strip()
        return base or "Неизвестный предмет"

    def _stack_rows_meta(self, rows: Mapping[str, int]) -> list[dict[str, Any]]:
        """Enrich the stack map with catalog names/categories (unknown refs never fail)."""
        refs = list(rows)
        catalog: dict[str, dict[str, Any]] = {}
        relic_catalog: dict[str, dict[str, Any]] = {}
        try:
            for start in range(0, len(refs), 400):
                chunk = refs[start:start + 400]
                if not chunk:
                    continue
                marks = ",".join("?" * len(chunk))
                for r in self.db.query(
                    "SELECT game_ref, ru_name, en_name, category FROM items "
                    f"WHERE game_ref IN ({marks})",
                    tuple(chunk),
                ):
                    catalog.setdefault(str(r.get("game_ref") or ""), r)
                for r in self.db.query(
                    "SELECT r.uid AS uid, r.base_name AS base_name, r.tier AS tier, "
                    "i.ru_name AS ru_name, i.en_name AS en_name "
                    "FROM relics r LEFT JOIN items i ON i.game_ref = substr(r.uid, 1, "
                    "length(r.uid) - length(CASE r.tier WHEN 'Intact' THEN 'Bronze' "
                    "WHEN 'Exceptional' THEN 'Silver' WHEN 'Flawless' THEN 'Gold' "
                    "WHEN 'Radiant' THEN 'Platinum' ELSE '' END)) "
                    f"WHERE r.uid IN ({marks})",
                    tuple(chunk),
                ):
                    relic_catalog[str(r.get("uid") or "")] = r
        except Exception:  # noqa: BLE001
            log.debug("stack reconcile catalog lookup failed", exc_info=True)
        out: list[dict[str, Any]] = []
        for ref, qty in rows.items():
            ref_s = str(ref)
            relic = relic_catalog.get(ref_s)
            if relic:
                tier = str(relic.get("tier") or "").strip()
                tier_ru = _RELIC_TIER_RU.get(tier, tier)
                base_name = str(relic.get("base_name") or "").strip()
                base_ru = str(relic.get("ru_name") or "").strip()
                base_en = str(relic.get("en_name") or "").strip()
                base_display = base_ru or base_en or base_name or ref_s
                display_name = (
                    f"{base_display} · {tier_ru}" if tier_ru else base_display
                )
                out.append({
                    "ref": ref_s,
                    "name": display_name,
                    "en_name": base_en,
                    "category": "relic",
                    "qty": int(qty),
                    "known": bool(base_ru or base_en or base_name),
                })
                continue
            info = catalog.get(ref_s) or {}
            ru = info.get("ru_name")
            en = info.get("en_name")
            out.append(
                {
                    "ref": ref_s,
                    "name": self._stack_row_display_name(ref_s, ru, en),
                    "en_name": str(en or ""),
                    "category": str(info.get("category") or ""),
                    "qty": int(qty),
                    "known": bool(str(ru or en or "").strip()),
                }
            )
        out.sort(key=lambda r: (str(r.get("name") or "").casefold(), str(r.get("ref") or "")))
        return out

    def _stack_new_ocr_items(self, full: Mapping[str, Any]) -> list[dict[str, Any]]:
        """Dialog prefill rows for provisional OCR new items (absent from book).

        ``full`` is an :meth:`OcrObservationStore.summary` result.  Only rows the
        store marked provisional are considered; an ordinary absent observation
        is never offered here.  The suggested target is the placeholder 1 for a
        presence-only row (or a conflicting measured reading); a clean measured
        reading keeps its observed qty.  Nothing is written: the returned dicts
        are only a draft for the dialog and still go through its token/commit.
        """
        raw_items = full.get("new_items") or []
        if isinstance(raw_items, (str, bytes, Mapping)):
            raw_items = []
        try:
            entries = list(raw_items)
        except TypeError:
            entries = []
        pairs: list[tuple[Mapping[str, Any], str]] = []
        for entry in entries:
            if not isinstance(entry, Mapping):
                continue
            ref = str(entry.get("ref") or "").strip()
            if ref:
                pairs.append((entry, ref))
        refs = [ref for _entry, ref in pairs]
        meta_by_ref: dict[str, dict[str, Any]] = {}
        if refs:
            try:
                for item in self._stack_rows_meta({ref: 1 for ref in refs}):
                    if isinstance(item, Mapping) and item.get("ref"):
                        meta_by_ref[str(item["ref"])] = dict(item)
            except Exception:  # noqa: BLE001 - names are optional; refs still shown
                meta_by_ref = {}
        out: list[dict[str, Any]] = []
        for entry, ref in pairs:
            try:
                observed = int(entry.get("qty") or 0)
            except (TypeError, ValueError):
                observed = 0
            if observed <= 0:
                observed = 1
            source = str(entry.get("source") or "")
            placeholder = source in (PRESENCE_SOURCE, ICON_PRESENCE_SOURCE)
            conflict_raw = entry.get("conflict")
            conflict = (
                isinstance(conflict_raw, int)
                and not isinstance(conflict_raw, bool)
                and conflict_raw == 1
            )
            suggested = 1 if (placeholder or conflict) else observed
            info = meta_by_ref.get(ref) or {}
            out.append({
                "ref": ref,
                "name": str(info.get("name") or entry.get("raw_name") or ref),
                "en_name": str(info.get("en_name") or ""),
                "category": str(info.get("category") or ""),
                "qty": max(1, int(suggested)),
                "observed_qty": observed,
                "placeholder": placeholder,
                "conflict": conflict,
                "source": source,
            })
        return out

    def stack_reconcile_open(self) -> Optional[dict[str, Any]]:
        """Start a manual stack reconciliation session; None outside LedgerX mode."""
        if self.inventory_mode() != "ledgerx":
            return None
        try:
            token = self.ledger.stack_reconcile_token()
        except Exception as exc:  # noqa: BLE001
            log.warning("stack reconcile token failed: %s", type(exc).__name__)
            return {"ok": False, "conflict": False, "error": "Не удалось открыть сверку стеков"}
        try:
            rows = self._stack_rows_meta(token.get("rows") or {})
        except Exception:  # noqa: BLE001
            rows = []
        sid = str(token.get("session_id") or "")
        self._stack_reconcile_session = sid
        # Stage 19B: persistent OCR observations prefill only safe changed rows
        # (non-conflict, positive, existing in the book); nothing is committed.
        try:
            token_rows = token.get("rows") if isinstance(token.get("rows"), Mapping) else {}
            full = self.ocr_store.summary(token_rows, section="stack")
            ocr_prefill = {
                row["ref"]: row["qty"]
                for row in (full.get("changed") or [])
                if isinstance(row, Mapping) and row.get("ref")
            }
            ocr_summary = {
                "total": int(full.get("total") or 0),
                "changed_count": int(full.get("changed_count") or 0),
                "conflict_count": int(full.get("conflict_count") or 0),
                "unchanged_count": int(full.get("unchanged_count") or 0),
                "absent_count": int(full.get("absent_count") or 0),
                "new_count": int(full.get("new_count") or 0),
                "last_seen": full.get("last_seen"),
            }
            ocr_conflicts = [
                str(row.get("ref"))
                for row in (full.get("conflicts") or [])
                if isinstance(row, Mapping) and row.get("ref")
            ]
            ocr_new_items = self._stack_new_ocr_items(full)
            try:
                ocr_unknowns = self.ocr_store.unknowns("stack")
            except Exception:  # noqa: BLE001 - unknown hints are optional
                log.debug("stack reconcile OCR unknown hints failed", exc_info=True)
                ocr_unknowns = []
        except Exception:  # noqa: BLE001 - prefill is optional, never break open
            log.debug("stack reconcile OCR prefill failed", exc_info=True)
            ocr_prefill = {}
            ocr_summary = None
            ocr_conflicts = []
            ocr_new_items = []
            ocr_unknowns = []
        return {
            "ok": True,
            "token": token,
            "session_id": sid,
            "rows": rows,
            "ocr_prefill": ocr_prefill,
            "ocr_summary": ocr_summary,
            "ocr_conflicts": ocr_conflicts,
            "ocr_new_items": ocr_new_items,
            "ocr_unknowns": ocr_unknowns,
            "event_hi": int(token.get("event_hi") or 0),
            "revision": int(token.get("revision") or 0),
        }

    def stack_reconcile_search(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        """Catalog RU/EN search for adding an explicit new stack row (LedgerX only).

        Unions the existing WFM-catalog search (``ledger_search_items``) with
        the offline game-item registry, limited to conservative stack items
        (:func:`is_registry_stack_item`) before the output limit is applied.
        WFM rows come first and win for a known item; registry-only rows are
        mapped to the same result shape and deduped by normalized ref.  The
        registry is optional: a load failure simply leaves the previous
        WFM-only results.
        """
        if self.inventory_mode() != "ledgerx":
            return []
        q = str(query or "").strip()
        if len(q) < 2:
            return []
        try:
            limit_n = max(1, int(limit))
        except (TypeError, ValueError):
            limit_n = 10
        known: list[dict[str, Any]] = []
        try:
            known = [dict(r) for r in self.ledger_search_items(q, limit=limit_n)]
        except Exception:  # noqa: BLE001
            known = []
        try:
            state = self.ledger.state().get("stack", {})
        except Exception:  # noqa: BLE001
            state = {}
        known_rows: list[dict[str, Any]] = []
        known_refs: set[str] = set()
        for row in known:
            ref = str(row.get("ref") or "").strip()
            if not ref:
                continue
            key = normalize_game_ref(ref) or ref
            if key in known_refs:
                continue
            known_refs.add(key)
            known_rows.append(row)
        try:
            registry = get_game_items()
            # ``search`` applies its own limit after ranking, so ask for every
            # match and filter to stack items BEFORE the caller's output limit;
            # otherwise Mods/Arcanes/Relics/equipment (or junk) fill the page.
            records = registry.search(q, limit=len(registry))
        except Exception:  # noqa: BLE001 - optional full registry
            records = []
        registry_rows: list[dict[str, Any]] = []
        seen = set(known_refs)
        for record in records:
            if len(registry_rows) >= limit_n:
                break
            if not is_registry_stack_item(record):
                continue
            ref = record.normalized_ref
            if not ref:
                continue
            key = normalize_game_ref(ref) or ref
            if key in seen:
                continue
            seen.add(key)
            try:
                qty = int(state.get(ref, 0) or 0)
            except (TypeError, ValueError):
                qty = 0
            registry_rows.append({
                "ref": ref,
                "name": record.display_name or record.en_name or ref,
                "en_name": record.en_name,
                "category": record.type or record.kind,
                "qty": qty,
            })
        # Interleave the two already-deduped lists so a broad WFM substring
        # query cannot crowd every registry-only item out of the limit.  WFM
        # rows still come first at each rank and own every shared ref.
        out: list[dict[str, Any]] = []
        for index in range(max(len(known_rows), len(registry_rows))):
            if index < len(known_rows):
                out.append(known_rows[index])
                if len(out) >= limit_n:
                    break
            if index < len(registry_rows):
                out.append(registry_rows[index])
                if len(out) >= limit_n:
                    break
        return out

    def stack_reconcile_close(self, session_id: str) -> bool:
        """Forget the open session (closing the dialog invalidates its token)."""
        sid = str(session_id or "")
        if not sid or sid != self._stack_reconcile_session:
            return False
        self._stack_reconcile_session = None
        return True

    @staticmethod
    def _stack_changed_targets(
        expected_rows: Mapping[str, Any], targets: Mapping[str, Any]
    ) -> dict[str, int]:
        """Only positive targets that actually differ from the token snapshot."""
        confirmed: dict[str, int] = {}
        for raw_ref, raw_qty in targets.items():
            if isinstance(raw_qty, bool):
                continue
            try:
                target_qty = int(raw_qty)
            except (TypeError, ValueError):
                continue
            if target_qty <= 0:
                continue
            ref = str(raw_ref)
            old = expected_rows.get(raw_ref)
            if old is None:
                old = expected_rows.get(ref)
            if isinstance(old, bool):
                old = None
            try:
                old_qty = int(old) if old is not None else None
            except (TypeError, ValueError):
                old_qty = None
            if old_qty is not None and old_qty == target_qty:
                continue
            confirmed[ref] = target_qty
        return confirmed

    @staticmethod
    def _stack_declined_new_refs(
        expected_rows: Mapping[str, Any], targets: Mapping[str, Any]
    ) -> list[str]:
        """New draft refs (absent from the token) the user left at 0/removed."""
        if not isinstance(expected_rows, Mapping) or not isinstance(targets, Mapping):
            return []
        out: list[str] = []
        for raw_ref, raw_qty in targets.items():
            if not isinstance(raw_ref, str) or not raw_ref or raw_ref in expected_rows:
                continue
            if isinstance(raw_qty, bool):
                continue
            try:
                qty = int(raw_qty)
            except (TypeError, ValueError):
                continue
            if qty <= 0:
                out.append(raw_ref)
        return out

    def _reconcile_stack_apply(
        self, token: Any, targets: Any, *, detail: str
    ) -> dict[str, Any]:
        """Shared optimistic-concurrency apply for manual and automatic paths.

        The ledger transaction and its expected-rows/event_hi/revision/epoch
        checks are the same for both callers.  This helper never touches
        ``_stack_reconcile_session``, UI signals or the observation store;
        callers own those side effects.  On success returns
        ``{"ok": True, "result": ...}``; otherwise the manual-commit shape with
        ``ok=False``, ``conflict`` and a safe ``error`` text.
        """
        stale = {
            "ok": False,
            "conflict": True,
            "error": "Сессия сверки устарела — обновите и проверьте снова",
        }
        if not isinstance(token, Mapping):
            return stale
        if not isinstance(targets, Mapping):
            return {"ok": False, "conflict": False, "error": "Неверный список количеств"}
        expected_rows = token.get("rows")
        if not isinstance(expected_rows, Mapping):
            return {"ok": False, "conflict": False, "error": "Повреждённый токен сверки"}
        try:
            result = self.ledger.reconcile_stack(
                expected_rows,
                targets,
                token.get("event_hi"),
                detail=detail,
                session_id=str(token.get("session_id") or ""),
                revision=token.get("revision", 0),
                epoch=token.get("epoch"),
            )
        except StackReconcileConflict as exc:
            return {"ok": False, "conflict": True, "error": str(exc) or stale["error"]}
        except StackReconcileError as exc:
            return {"ok": False, "conflict": False, "error": str(exc) or "Сверка отклонена"}
        except Exception as exc:  # noqa: BLE001
            log.warning("stack reconcile commit failed: %s", type(exc).__name__)
            return {
                "ok": False,
                "conflict": False,
                "error": f"Не удалось применить сверку: {type(exc).__name__}",
            }
        return {"ok": True, "conflict": False, "result": dict(result)}

    def _refresh_after_stack_reconcile(self) -> None:
        try:
            self._apply_inventory_view()  # emits inventory_changed + status_changed
        except Exception:  # noqa: BLE001
            try:
                self.status_changed.emit()
            except Exception:  # noqa: BLE001
                pass

    def stack_reconcile_commit(self, token: Any, targets: Any) -> dict[str, Any]:
        """Apply a reviewed draft to the stack section (single-use token).

        The core method owns the SQLite transaction and the optimistic-concurrency
        checks.  This wrapper only validates the session, turns domain errors into a
        safe result dict and refreshes the live inventory view after success.  A
        commit attempt always consumes the session (no automatic retry); the caller
        must reopen/refresh to get a new token, keeping the draft in the UI.
        """
        stale = {
            "ok": False,
            "conflict": True,
            "error": "Сессия сверки устарела — обновите и проверьте снова",
        }
        if not isinstance(token, Mapping):
            return stale
        sid = str(token.get("session_id") or "")
        if self.inventory_mode() != "ledgerx":
            return {
                "ok": False,
                "conflict": True,
                "error": "Сверка стеков доступна только в режиме LedgerX",
            }
        if not sid or sid != self._stack_reconcile_session:
            return stale
        # Single-use: even a failed commit invalidates this token.
        self._stack_reconcile_session = None
        if not isinstance(targets, Mapping):
            return {"ok": False, "conflict": False, "error": "Неверный список количеств"}
        expected_rows = token.get("rows")
        if not isinstance(expected_rows, Mapping):
            return {"ok": False, "conflict": False, "error": "Повреждённый токен сверки"}
        outcome = self._reconcile_stack_apply(
            token, targets, detail="ручная сверка стеков"
        )
        if not outcome.get("ok"):
            return {
                "ok": False,
                "conflict": bool(outcome.get("conflict")),
                "error": str(outcome.get("error") or stale["error"]),
            }
        result = outcome["result"]
        self._refresh_after_stack_reconcile()
        checked = int(result.get("checked_count") or 0)
        changed = int(result.get("changed_count") or 0)
        self.notice.emit(
            f"Стеки сверены вручную: проверено {checked}, изменено {changed}. Только стеки."
        )
        # Stage 19B: confirm OCR observations only for refs whose accepted target
        # actually differs from the token rows (positive targets only; a conflict
        # ref left at the current value is never marked as applied).
        confirmed_targets = self._stack_changed_targets(expected_rows, targets)
        self._confirm_ocr_monitor_observations(confirmed_targets)
        # A provisional new-item draft row left at 0 means "not mine": drop that
        # provisional sighting (only provisional rows) so it does not come back
        # on every dialog open.  Refs the user applied above were confirmed first.
        self._dismiss_ocr_new_observations(
            self._stack_declined_new_refs(expected_rows, targets)
        )
        return {
            "ok": True,
            "conflict": False,
            "result": dict(result),
            "checked_count": checked,
            "changed_count": changed,
            "confirmed_at": result.get("confirmed_at"),
        }

    # ------------------------------------------------------------------ Stage 16: assisted OCR stack scan
    def start_inventory_stack_scan(self, candidates: Any) -> int:
        """Start the assisted OCR/icon stack scan in a worker (latest-wins token).

        Returns a positive request token, or 0 when the scan is refused: not in
        LedgerX mode, shutting down, or an empty/invalid/oversized candidate
        list.  The worker only captures the primary screen, creates the OCR
        engine and runs the pure scanner; it never touches the database or
        widgets, and nothing is committed.  The newest result is delivered on
        the Qt main thread via ``inventory_scan_done(token, result)``; failures
        via ``inventory_scan_failed(token, message)``.  A newer request or
        :meth:`cancel_inventory_stack_scan` invalidates older results.
        """
        if self._shutdown or self.inventory_mode() != "ledgerx":
            return 0
        try:
            normalized = coerce_scan_candidates(candidates)
        except ValueError:
            return 0
        if not normalized:
            return 0
        self._inventory_scan_token += 1
        token = self._inventory_scan_token

        def emit_failed(message: str) -> None:
            if self._shutdown:
                return
            try:
                self._inventory_scan_failed.emit(
                    token, str(message or "ошибка сканирования")
                )
            except RuntimeError:
                pass

        def work() -> None:
            try:
                result = self._inventory_stack_scan_job(normalized)
            except Exception as exc:  # noqa: BLE001
                log.warning("inventory stack scan failed: %s", type(exc).__name__)
                detail = str(exc)
                emit_failed(f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__)
                return
            problem = self._inventory_scan_problem(result)
            if problem:
                emit_failed(problem)
                return
            if self._shutdown:
                return
            try:
                self._inventory_scan_done.emit(token, result)
            except RuntimeError:
                pass

        threading.Thread(
            target=work, name="havvframe-inventory-scan", daemon=True
        ).start()
        return token

    def _inventory_stack_scan_job(
        self, candidates: tuple[StackCandidate, ...]
    ) -> InventoryScanResult:
        """Worker-thread body: capture -> OCR engines -> pure scan (no DB/widgets).

        The main OCR reads names; an optional Tesseract ``psm="10"`` engine
        reads the tiny top-left quantity badges.  Both engines are created and
        closed in this worker; a badge-engine failure only drops the badge
        evidence (``badge_ocr=None``), never the scan.  The worker sleeps
        :data:`SCAN_CAPTURE_DELAY_S` before grabbing the screen so the
        compositor can remove the hidden dialog/main window from the capture.
        """
        try:
            delay = float(SCAN_CAPTURE_DELAY_S)
        except (TypeError, ValueError):
            delay = 0.5
        if delay > 0.0:
            time.sleep(delay)
        image = capture_screen()
        ocr = create_ocr()
        try:
            badge_ocr = _create_badge_ocr()
        except Exception:  # noqa: BLE001 - optional engine, never fatal
            log.debug("inventory badge OCR creation failed", exc_info=True)
            badge_ocr = None
        try:
            grid = grid_from_env()
            if grid is None:
                grid = default_stack_grid(image.width, image.height)
            return scan_inventory_stacks(
                image,
                ocr=ocr,
                candidates=candidates,
                grid=grid,
                badge_ocr=badge_ocr,
            )
        finally:
            for engine in (badge_ocr, ocr):
                close = getattr(engine, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception:  # noqa: BLE001
                        pass

    @staticmethod
    def _inventory_scan_problem(result: Any) -> str:
        """Human-readable reason when a scan result is unusable, else ``''``."""
        if not isinstance(result, InventoryScanResult):
            return "Некорректный результат сканирования"
        summary = result.summary if isinstance(result.summary, Mapping) else {}
        try:
            scanned = int(summary.get("scanned") or 0)
            errors = int(summary.get("error") or 0)
        except (TypeError, ValueError):
            scanned, errors = 0, 0
        if scanned <= 0:
            return "Сетка сканирования не попадает в изображение (проверьте HAVVFRAME_SCAN_GRID)"
        if errors >= scanned:
            detail = next((cell.error for cell in result.cells if cell.error), "")
            return "OCR не смог обработать ни одной ячейки" + (
                f": {detail}" if detail else ""
            )
        return ""

    def cancel_inventory_stack_scan(self, token: Optional[int] = None) -> None:
        """Drop the in-flight scan result; optionally only for ``token``.

        Capture/OCR cannot be interrupted; a late worker result is simply
        ignored.  With ``token`` only the current request (if it matches) is
        invalidated, so a stale caller cannot cancel a newer scan.
        """
        if token is not None and token != self._inventory_scan_token:
            return
        self._inventory_scan_token += 1

    def _handle_inventory_stack_scan_done(self, token: int, result: object) -> None:
        # Main thread (queued from the worker).  Stale results are dropped.
        if self._shutdown or token != self._inventory_scan_token:
            return
        if not isinstance(result, InventoryScanResult):
            self.inventory_scan_failed.emit(int(token), "Некорректный результат сканирования")
            return
        self._record_manual_scan_unknowns(result)
        self.inventory_scan_done.emit(int(token), result)

    def _record_manual_scan_unknowns(self, result: InventoryScanResult) -> None:
        """Persist unknown/ambiguous texts of a manual OCR stack scan."""
        try:
            recorded = self.ocr_store.record_unknown_cells(
                result.cells, section="stack"
            )
        except Exception as exc:  # noqa: BLE001 - queue is advisory only
            log.warning(
                "Manual scan unknown-text write failed: %s", type(exc).__name__
            )
            return
        if recorded:
            self._refresh_ocr_unknown_status()
            self._emit_ocr_monitor_changed()

    def _handle_inventory_stack_scan_failed(self, token: int, message: str) -> None:
        if self._shutdown or token != self._inventory_scan_token:
            return
        self.inventory_scan_failed.emit(
            int(token), str(message or "Не удалось просканировать экран")
        )

    # ------------------------------------------------------------------ Stage 19B: automatic OCR monitor
    def ocr_auto_monitor_enabled(self) -> bool:
        """Whether the opt-in automatic OCR inventory monitor is enabled."""
        return bool(getattr(self.config, "ocr_auto_monitor", False))

    def ocr_auto_apply_enabled(self) -> bool:
        """Whether reliable OCR observations are applied automatically (stage 21)."""
        return bool(getattr(self.config, "ocr_auto_apply", True))

    def set_ocr_auto_apply_enabled(self, enabled: bool) -> None:
        """Persist the automatic-application flag (only used by monitor sessions)."""
        enabled = bool(enabled)
        if self.ocr_auto_apply_enabled() == enabled:
            return
        self.config.ocr_auto_apply = enabled
        self._persist_config()
        self._emit_ocr_monitor_changed()
        self.notice.emit(
            "Автоматическое применение OCR-наблюдений: "
            + ("включено" if enabled else "выключено")
        )
        self.status_changed.emit()

    def ocr_monitor_status(self) -> dict[str, Any]:
        """Copy of the latest monitor state/summary (persists across page reloads)."""
        status = dict(self._ocr_monitor_status)
        status["last_auto_targets"] = dict(status.get("last_auto_targets") or {})
        status["enabled"] = self.ocr_auto_monitor_enabled()
        status["auto_apply"] = self.ocr_auto_apply_enabled()
        try:
            status["unknown_count"] = int(self.ocr_store.unknown_count("stack"))
        except Exception:  # noqa: BLE001 - count is informational
            pass
        return status

    def set_ocr_auto_monitor_enabled(self, enabled: bool) -> None:
        """Persist the opt-in flag and start/stop the monitor watcher accordingly."""
        enabled = bool(enabled)
        if self.ocr_auto_monitor_enabled() == enabled:
            return
        self.config.ocr_auto_monitor = enabled
        self._persist_config()
        self._sync_ocr_monitor_watcher()
        self.ocr_monitor_changed.emit()
        self.notice.emit(
            "Автоматический OCR-монитор инвентаря: "
            + ("включён (только LedgerX)" if enabled else "выключен")
        )
        self.status_changed.emit()

    def _ocr_monitor_should_watch(self) -> bool:
        return bool(
            not self._shutdown
            and self.ocr_auto_monitor_enabled()
            and self.inventory_mode() == "ledgerx"
        )

    def _sync_ocr_monitor_watcher(self) -> None:
        """Start the monitor watcher only for enabled + ledgerx; else stop it."""
        if self._ocr_monitor_should_watch():
            self._start_ocr_monitor_watcher()
        else:
            self._stop_ocr_monitor_session(announce=False)
            self._stop_ocr_monitor_watcher()

    def _start_ocr_monitor_watcher(self) -> None:
        if not self._ocr_monitor_should_watch() or self._ocr_monitor_watcher is not None:
            return
        try:
            watcher = EELogWatcher(
                self._ee_log_file,
                self._on_ocr_monitor_ee_thread,
                start_at_end=True,
            )
            watcher.start()
        except Exception as exc:  # noqa: BLE001
            log.warning("OCR monitor watcher start failed: %s", type(exc).__name__)
            self._ocr_monitor_watcher = None
            return
        self._ocr_monitor_watcher = watcher
        # start() positioned the tail at EOF.  If a monitored screen was ALREADY
        # open before the watcher came up (enable, app start, mode switch), its
        # opening marker is behind us: replay a bounded recent tail once and
        # start the session for the screen still open there.  Stop the replay
        # at the watcher's initial EOF boundary: lines appended after start()
        # belong exclusively to the watcher, never to this snapshot.
        try:
            recent_kind = read_recent_screen_state(
                self._ee_log_file, end_offset=watcher.start_offset
            )
            if (
                recent_kind is not None
                and self._ocr_monitor_watcher is watcher
                and self._ocr_monitor_should_watch()
                and not self._ocr_monitor_active
            ):
                self._start_ocr_monitor_session(recent_kind)
        except Exception as exc:  # noqa: BLE001 - resume must never break the watcher
            log.warning("OCR monitor resume failed: %s", type(exc).__name__)

    def _stop_ocr_monitor_watcher(self) -> None:
        watcher = self._ocr_monitor_watcher
        self._ocr_monitor_watcher = None
        if watcher is None:
            return
        try:
            watcher.stop()
        except Exception:  # noqa: BLE001
            pass

    def _on_ocr_monitor_ee_thread(self, ev: EELogEvent) -> None:
        # Dedicated watcher thread: hop to the main thread via a private queued
        # signal.  The monitor intentionally does no stale/dedupe filtering.
        if self._shutdown:
            return
        try:
            self._ocr_monitor_ee_event.emit(ev)
        except RuntimeError:
            pass

    def _handle_ocr_monitor_ee_event(self, ev: Any) -> None:
        if self._shutdown or not isinstance(ev, EELogEvent):
            return
        if ev.kind == "inventory_open":
            # Switching screens: a relic session belongs to the relic screen,
            # never to the stack inventory.  Ending that relic screen normally
            # announces its summary (and may auto-apply reliable observations)
            # before the stack session starts.  Existing stack-on-stack
            # behaviour (repeated open is a no-op) remains unchanged.
            if self._ocr_monitor_active and self._ocr_monitor_kind == "relic":
                self._stop_ocr_monitor_session(announce=True)
            self._start_ocr_monitor_session()
        elif ev.kind == "inventory_close":
            self._stop_ocr_monitor_session(announce=True)
        elif ev.kind == "relic_open":
            if self._ocr_monitor_should_watch():
                if self._ocr_monitor_active:
                    self._stop_ocr_monitor_session(announce=False)
                self._start_ocr_monitor_session(kind="relic")
        elif ev.kind == "relic_close":
            if self._ocr_monitor_active and self._ocr_monitor_kind == "relic":
                self._stop_ocr_monitor_session(announce=True)
        elif ev.kind == "reset":
            self._stop_ocr_monitor_session(announce=False)

    @staticmethod
    def _warframe_is_foreground() -> bool:
        try:
            return _is_warframe_info(foreground_info())
        except Exception:  # noqa: BLE001 - unknown foreground is not the game
            return False

    def _ocr_current_stack_rows(self) -> dict[str, int]:
        """Read-only positive stack map for summaries (never opens a dialog session)."""
        try:
            token = self.ledger.stack_reconcile_token()
        except Exception as exc:  # noqa: BLE001
            log.debug("OCR monitor current rows failed: %s", type(exc).__name__)
            return {}
        rows = token.get("rows") if isinstance(token, Mapping) else None
        if not isinstance(rows, Mapping):
            return {}
        out: dict[str, int] = {}
        for ref, raw in rows.items():
            if isinstance(raw, bool):
                continue
            try:
                qty = int(raw)
            except (TypeError, ValueError):
                continue
            if isinstance(ref, str) and ref and qty > 0:
                out[ref] = qty
        return out

    def _prime_stack_catalog_rows(self) -> list[dict[str, Any]]:
        """Read-only WFM Prime rows eligible for new-stack discovery.

        Only ``prime_blueprint`` / ``prime_part`` (the Prime Parts workflow):
        mods, arcanes, sets, equipment and relics are deliberately excluded.
        These trade-catalog rows are the fallback when the full offline
        game-item registry is unavailable; when it loads, the registry is the
        discovery universe and these rows only keep the established Prime
        display names/aliases.  This is a plain read of the local catalog copy
        in ``self.db`` (the same path ``_stack_rows_meta`` uses).
        """
        try:
            rows = self.db.query(
                "SELECT game_ref, ru_name, en_name, category, is_blueprint "
                "FROM items WHERE category IN ('prime_blueprint', 'prime_part') "
                "AND game_ref IS NOT NULL AND game_ref != '' ORDER BY game_ref"
            )
        except Exception as exc:  # noqa: BLE001 - optional discovery pool
            log.debug("OCR monitor prime catalog read failed: %s", type(exc).__name__)
            return []
        return [dict(row) for row in rows or [] if isinstance(row, Mapping)]

    def _ocr_stack_catalog_rows(self) -> list[dict[str, Any]]:
        """Canonical rows for OCR new-stack discovery (read-only, no writes).

        The full offline game-item registry is the universe: every conservative
        registry stack item (``Components``/``Resources``/``Fish``/``Gear`` and
        the selected ``Melee``/``Pets``/``Misc`` types), deduped by normalized
        ref with the ``StoreItems`` aliases merged.  WFM Prime rows are used
        only if the registry is unavailable; when it is available they merely
        preserve the familiar Prime display names and established aliases.
        Each returned row has ``game_ref``, ``name``, ``en_name``, ``category``,
        ``is_blueprint`` and a pre-normalized ``aliases`` tuple.
        """
        registry_rows = _registry_stack_catalog_rows()
        try:
            prime_rows: dict[str, dict[str, Any]] = {}
            for raw in self._prime_stack_catalog_rows():
                ref = str(raw.get("game_ref") or "").strip()
                key = normalize_game_ref(ref) or ref
                if key:
                    prime_rows.setdefault(key, raw)
        except Exception:  # noqa: BLE001 - optional name enrichment
            prime_rows = {}
        if not registry_rows:
            # Registry unavailable: exactly the old Prime-only discovery pool.
            out: list[dict[str, Any]] = []
            seen_fallback: set[str] = set()
            for raw in prime_rows.values():
                ref = str(raw.get("game_ref") or "").strip()
                key = normalize_game_ref(ref) or ref
                if not ref or key in seen_fallback:
                    continue
                ru_name = str(raw.get("ru_name") or "").strip()
                en_name = str(raw.get("en_name") or "").strip()
                name = ru_name or en_name
                if not name:
                    continue
                aliases: list[str] = []
                if en_name and en_name != name:
                    aliases.append(en_name)
                try:
                    built_aliases = build_aliases({
                        "ru_name": ru_name,
                        "game_ref": ref,
                        "is_blueprint": raw.get("is_blueprint"),
                    })
                except Exception:  # noqa: BLE001 - optional alias enrichment
                    built_aliases = []
                for alias in built_aliases:
                    if alias and alias not in aliases:
                        aliases.append(alias)
                seen_fallback.add(key)
                out.append({
                    "game_ref": ref,
                    "name": name,
                    "en_name": en_name,
                    "category": str(raw.get("category") or ""),
                    "is_blueprint": raw.get("is_blueprint"),
                    "aliases": tuple(aliases),
                })
            return out
        out = []
        for raw in registry_rows:
            ref = str(raw.get("game_ref") or "").strip()
            if not ref:
                continue
            name = str(raw.get("ru_name") or "").strip() or str(
                raw.get("en_name") or ""
            ).strip() or str(raw.get("name") or "").strip()
            en_name = str(raw.get("en_name") or "").strip()
            aliases = list(raw.get("aliases") or ())
            prime = prime_rows.get(ref)
            if prime is not None:
                ru_name = str(prime.get("ru_name") or "").strip()
                prime_en = str(prime.get("en_name") or "").strip()
                prime_name = ru_name or prime_en
                if prime_name:
                    name = prime_name
                if prime_en:
                    en_name = prime_en
                if prime_en and prime_en != name and prime_en not in aliases:
                    aliases.append(prime_en)
                try:
                    built_aliases = build_aliases({
                        "ru_name": ru_name,
                        "game_ref": ref,
                        "is_blueprint": prime.get("is_blueprint"),
                    })
                except Exception:  # noqa: BLE001 - optional alias enrichment
                    built_aliases = []
                for alias in built_aliases:
                    if alias and alias not in aliases:
                        aliases.append(alias)
            if not name:
                name = ref.rsplit("/", 1)[-1] or "Неизвестный предмет"
            out.append({
                "game_ref": ref,
                "name": name,
                "en_name": en_name,
                "category": raw.get("category"),
                "is_blueprint": raw.get("is_blueprint"),
                "aliases": tuple(aliases),
            })
        return out

    def _ocr_auto_add_allowed_refs(
        self,
        token_rows: Mapping[str, Any] | None = None,
        *,
        universe: frozenset[str] | None = None,
    ) -> set[str]:
        """Catalog refs the monitor may add as known new stack items.

        Uses exactly the same catalog universe as
        :meth:`_build_ocr_monitor_candidates` (named rows only): the full
        conservative registry stack set, or the WFM Prime fallback.  Read-only;
        the observation store still refuses owned, single-session, conflicting,
        icon-only and non-provisional rows.

        ``universe`` is the exact unseen set the started monitor session scanned
        (captured when its capped candidate pool was built) and is returned
        as-is.  With only ``token_rows`` the capped candidate builder is re-run
        and its unseen refs returned, so a full owned inventory can never
        auto-add a registry ref the candidate cap dropped.  Without arguments
        the whole registry/Prime universe is returned.
        """
        if universe is not None:
            return set(universe)
        if token_rows is not None:
            try:
                candidates = self._build_ocr_monitor_candidates(token_rows)
            except Exception:  # noqa: BLE001 - optional auto-add safety
                return set()
            return {cand.ref for cand in candidates if cand.unseen}
        allowed: set[str] = set()
        for raw in self._ocr_stack_catalog_rows():
            ref = str(raw.get("game_ref") or "").strip()
            if not ref:
                continue
            name = str(raw.get("name") or "").strip() or (
                str(raw.get("ru_name") or "").strip()
                or str(raw.get("en_name") or "").strip()
            )
            if name:
                allowed.add(ref)
        return allowed

    def _build_ocr_monitor_candidates(self, token_rows: Mapping[str, Any]) -> tuple[StackCandidate, ...]:
        rows: dict[str, int] = {}
        for ref, raw in token_rows.items():
            if isinstance(raw, bool):
                continue
            try:
                qty = int(raw)
            except (TypeError, ValueError):
                continue
            if isinstance(ref, str) and ref and qty > 0:
                rows[ref] = qty
        meta: Any = []
        if rows:
            try:
                meta = self._stack_rows_meta(rows)
            except Exception:  # noqa: BLE001
                meta = []
        by_ref = {
            str(item.get("ref") or ""): item
            for item in meta
            if isinstance(item, Mapping)
        }
        catalog_rows = self._ocr_stack_catalog_rows()
        out: list[StackCandidate] = []
        # Existing positive stack rows keep exactly the old name/EN-alias shape
        # and stay first/authoritative.  Registry names/aliases are only for
        # UNSEEN candidates: enriching owned rows would change their matching
        # (e.g. generic "Каркас"/"Чертёж"/"Blueprint" aliases).
        for ref in rows:
            info = by_ref.get(ref) or {}
            name = str(info.get("name") or "").strip() or (
                ref.rsplit("/", 1)[-1] or "Неизвестный предмет"
            )
            en_name = str(info.get("en_name") or "").strip()
            aliases = (en_name,) if en_name and en_name != name else ()
            try:
                out.append(
                    StackCandidate(ref=ref, name=name, aliases=aliases, section="stack")
                )
            except ValueError:
                continue
        # Catalog-backed UNSEEN stack candidates: the whole conservative game
        # registry (or WFM Prime fallback).  Registry aliases make e.g.
        # "Чертёж: Вирм Прайм" / "Ash Chassis" / "Кува" resolve; owned rows
        # always come first and the hard candidate cap is never exceeded
        # (unseen extras are dropped first).  Dedupe is by normalized ref so a
        # StoreItems spelling of an owned row never gets a second candidate.
        if len(out) < MAX_SCAN_CANDIDATES:
            seen_refs = {normalize_game_ref(cand.ref) or cand.ref for cand in out}
            for raw in catalog_rows:
                if len(out) >= MAX_SCAN_CANDIDATES:
                    break
                ref = str(raw.get("game_ref") or "").strip()
                norm_ref = normalize_game_ref(ref) or ref
                if not ref or norm_ref in seen_refs:
                    continue
                name = str(raw.get("name") or "").strip() or (
                    str(raw.get("ru_name") or "").strip()
                    or str(raw.get("en_name") or "").strip()
                )
                if not name:
                    continue
                aliases = []
                for alias in raw.get("aliases") or ():
                    if alias and alias not in aliases:
                        aliases.append(str(alias))
                try:
                    candidate = StackCandidate(
                        ref=ref,
                        name=name,
                        aliases=tuple(aliases),
                        section="stack",
                        unseen=True,
                    )
                except ValueError:
                    continue
                out.append(candidate)
                seen_refs.add(norm_ref)
        try:
            return coerce_scan_candidates(out)
        except ValueError:
            return ()

    def _start_ocr_monitor_session(self, kind: str = "stack") -> None:
        """Begin a monitor session while an OCR-screened UI is open (main thread)."""
        if kind == "relic":
            self._start_ocr_relic_monitor_session()
            return
        if not self._ocr_monitor_should_watch() or self._ocr_monitor_active:
            return
        self._ocr_monitor_kind = "stack"
        self._ocr_monitor_status["kind"] = "stack"
        try:
            token = self.ledger.stack_reconcile_token()
        except Exception as exc:  # noqa: BLE001
            log.warning("OCR monitor: ledger token failed: %s", type(exc).__name__)
            return
        token_rows = token.get("rows") if isinstance(token, Mapping) else None
        if not isinstance(token_rows, Mapping):
            token_rows = {}
        candidates = self._build_ocr_monitor_candidates(token_rows)
        # Remember exactly which unseen refs survived the candidate cap; the
        # auto-add allow-list must not reach beyond this session's pool.
        self._ocr_monitor_unseen_refs = frozenset(
            cand.ref for cand in candidates if cand.unseen
        )
        if not candidates:
            self._ocr_monitor_status["last_summary"] = (
                "OCR-инвентарь: нет кандидатов для наблюдения."
            )
            self._ocr_monitor_status["kind"] = "stack"
            self._emit_ocr_monitor_changed()
            return
        self._ocr_monitor_token += 1
        scan_token = self._ocr_monitor_token
        self._ocr_monitor_seq += 1
        session_id = f"ocr-monitor-{int(time.time() * 1000)}-{self._ocr_monitor_seq}"
        stop_event = threading.Event()
        self._ocr_monitor_stop = stop_event
        self._ocr_monitor_active = True
        self._ocr_monitor_session_id = session_id
        self._ocr_monitor_status.update({
            "active": True,
            "enabled": True,
            "session_id": session_id,
            "token": scan_token,
            "kind": "stack",
            "skipped_count": 0,
        })
        self._emit_ocr_monitor_changed()

        def emit_frame(result: Any) -> None:
            if self._shutdown or stop_event.is_set():
                return
            try:
                self._ocr_monitor_frame.emit(scan_token, result)
            except RuntimeError:
                pass

        def emit_error(message: str) -> None:
            if self._shutdown:
                return
            try:
                self._ocr_monitor_error.emit(scan_token, str(message))
            except RuntimeError:
                pass

        def grid_for(image: Any) -> Any:
            grid = grid_from_env()
            if grid is None:
                grid = default_stack_grid(image.width, image.height)
            return grid

        def work() -> None:
            worker = InventoryMonitorWorker(
                stop_event=stop_event,
                candidates=candidates,
                capture=_capture_ocr_monitor_frame,
                create_ocr=create_ocr,
                create_badge_ocr=_create_badge_ocr,
                scan=scan_inventory_stacks,
                foreground_active=self._warframe_is_foreground,
                grid_provider=grid_for,
                on_frame=emit_frame,
                on_error=emit_error,
                poll_interval=OCR_MONITOR_POLL_INTERVAL_S,
                diff_threshold=FRAME_DIFF_THRESHOLD,
            )
            worker.run()

        thread = threading.Thread(
            target=work, name="havvframe-ocr-monitor", daemon=True
        )
        self._ocr_monitor_thread = thread
        thread.start()

    def _build_ocr_relic_candidates(self) -> tuple[RelicCandidate, ...]:
        """Read-only relic base_name candidates with localized RU/EN aliases."""
        try:
            rows = self.db.query(
                "SELECT r.base_name AS base_name, i.ru_name AS ru_name, i.en_name AS en_name "
                "FROM relics r LEFT JOIN items i ON i.game_ref = substr(r.uid, 1, "
                "length(r.uid) - length(CASE r.tier WHEN 'Intact' THEN 'Bronze' "
                "WHEN 'Exceptional' THEN 'Silver' WHEN 'Flawless' THEN 'Gold' "
                "WHEN 'Radiant' THEN 'Platinum' ELSE '' END))"
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("OCR relic candidates query failed: %s", type(exc).__name__)
            return ()
        names: dict[str, list[str]] = {}
        for row in rows or []:
            if not isinstance(row, Mapping):
                continue
            base = str(row.get("base_name") or "").strip()
            if not base:
                continue
            entry = names.setdefault(base, ["", ""])
            ru = str(row.get("ru_name") or "").strip()
            en = str(row.get("en_name") or "").strip()
            if not entry[0] and ru:
                entry[0] = ru
            if not entry[1] and en:
                entry[1] = en
        out: list[RelicCandidate] = []
        for base, (ru, en) in names.items():
            name = ru or en or base
            aliases: list[str] = []
            for alias in (en, base):
                if alias and alias != name and alias not in aliases:
                    aliases.append(alias)
            try:
                out.append(RelicCandidate(ref=base, name=name, aliases=tuple(aliases)))
            except ValueError:
                continue
        try:
            return coerce_relic_candidates(out)
        except ValueError:
            return ()

    def _start_ocr_relic_monitor_session(self) -> None:
        """Begin a relic-screen monitor session (main thread, LedgerX only)."""
        if not self._ocr_monitor_should_watch() or self._ocr_monitor_active:
            return
        self._ocr_monitor_kind = "relic"
        self._ocr_monitor_unseen_refs = None
        candidates = self._build_ocr_relic_candidates()
        if not candidates:
            self._ocr_monitor_status["last_summary"] = (
                "OCR-реликвии: каталог реликвий недоступен или пуст."
            )
            self._ocr_monitor_status["kind"] = "relic"
            self._emit_ocr_monitor_changed()
            return
        self._ocr_monitor_token += 1
        scan_token = self._ocr_monitor_token
        self._ocr_monitor_seq += 1
        session_id = (
            f"ocr-relic-monitor-{int(time.time() * 1000)}-{self._ocr_monitor_seq}"
        )
        stop_event = threading.Event()
        self._ocr_monitor_stop = stop_event
        self._ocr_monitor_active = True
        self._ocr_monitor_session_id = session_id
        self._ocr_monitor_status.update({
            "active": True,
            "enabled": True,
            "session_id": session_id,
            "token": scan_token,
            "kind": "relic",
            "skipped_count": 0,
        })
        self._emit_ocr_monitor_changed()

        def emit_frame(result: Any) -> None:
            if self._shutdown or stop_event.is_set():
                return
            try:
                self._ocr_monitor_frame.emit(scan_token, result)
            except RuntimeError:
                pass

        def emit_error(message: str) -> None:
            if self._shutdown:
                return
            try:
                self._ocr_monitor_error.emit(scan_token, str(message))
            except RuntimeError:
                pass

        def grid_for(image: Any) -> Any:
            grid = relic_grid_from_env()
            if grid is None:
                grid = default_relic_grid(image.width, image.height)
            return grid

        def relic_scan(image: Any, *, ocr: Any, candidates: Any, grid: Any,
                       badge_ocr: Any) -> Any:
            # Worker slots: create_ocr -> Windows-like fast_ocr;
            # create_badge_ocr -> Tesseract PSM 6 full-cell text_ocr.
            return scan_inventory_relics(
                image,
                text_ocr=badge_ocr,
                fast_ocr=ocr,
                candidates=candidates,
                grid=grid,
            )

        def work() -> None:
            worker = InventoryMonitorWorker(
                stop_event=stop_event,
                candidates=candidates,
                capture=_capture_ocr_monitor_frame,
                create_ocr=create_ocr,
                create_badge_ocr=_create_relic_text_ocr,
                scan=relic_scan,
                foreground_active=self._warframe_is_foreground,
                grid_provider=grid_for,
                on_frame=emit_frame,
                on_error=emit_error,
                poll_interval=OCR_MONITOR_POLL_INTERVAL_S,
                diff_threshold=FRAME_DIFF_THRESHOLD,
            )
            worker.run()

        thread = threading.Thread(
            target=work, name="havvframe-ocr-relic-monitor", daemon=True
        )
        self._ocr_monitor_thread = thread
        thread.start()

    def _stop_ocr_monitor_session(self, *, announce: bool = False) -> None:
        """End the active monitor session and drop every late frame/error.

        ``announce=True`` is used only for a real inventory-close event: it
        computes the persistent summary, emits ``ocr_monitor_summary`` and the
        ``notice`` text.  Disable/mode switch/shutdown/reset end silently.
        """
        was_active = self._ocr_monitor_active
        stop_event = self._ocr_monitor_stop
        ending_session_id = self._ocr_monitor_session_id
        ending_unseen_refs = self._ocr_monitor_unseen_refs
        self._ocr_monitor_unseen_refs = None
        self._ocr_monitor_active = False
        self._ocr_monitor_stop = None
        self._ocr_monitor_token += 1
        self._ocr_monitor_session_id = ""
        if stop_event is not None:
            stop_event.set()
        self._ocr_monitor_status.update({
            "active": False,
            "session_id": "",
            "token": self._ocr_monitor_token,
            "enabled": self.ocr_auto_monitor_enabled(),
        })
        if not was_active:
            return
        if not announce:
            self._emit_ocr_monitor_changed()
            return
        summary = self._compute_ocr_monitor_summary()
        if summary is None:
            text = (
                "OCR-реликвии: не удалось вычислить сводку наблюдений."
                if self._ocr_monitor_kind == "relic"
                else "OCR-инвентарь: не удалось вычислить сводку наблюдений."
            )
            self._ocr_monitor_status.update({
                "last_summary": text,
                "last_auto_applied": 0,
                "last_auto_added": 0,
                "last_auto_targets": {},
                "last_auto_revision": None,
            })
            self._emit_ocr_monitor_changed()
            if not self._shutdown:
                self.error.emit(text)
            return
        # Stage 21: an announced normal end (inventory_close / relic_close /
        # relic->stack switch) is the only place where reliable accumulated
        # observations may be applied to LedgerX automatically.  Silent stops
        # (reset/disable/mode switch/shutdown) never call this path.
        auto_applied = 0
        auto_added = 0
        if (
            not self._shutdown
            and self.ocr_auto_apply_enabled()
            and self.inventory_mode() == "ledgerx"
            and not self._stack_reconcile_session
            and not self._ocr_monitor_active
        ):
            auto_applied = self._auto_apply_ocr_observations(
                ending_session_id, allowed_unseen=ending_unseen_refs
            )
            if auto_applied:
                raw_added = self._ocr_monitor_status.get("last_auto_added")
                auto_added = (
                    int(raw_added)
                    if isinstance(raw_added, int)
                    and not isinstance(raw_added, bool)
                    and 0 < raw_added <= auto_applied
                    else 0
                )
                refreshed = self._compute_ocr_monitor_summary()
                if refreshed is not None:
                    summary = refreshed
        text = self._set_ocr_monitor_summary_status(
            summary, auto_applied=auto_applied, auto_added=auto_added
        )
        payload = dict(summary)
        payload["text"] = text
        payload["auto_applied"] = auto_applied
        payload["auto_added"] = auto_added
        self._emit_ocr_monitor_changed()
        if not self._shutdown:
            self.ocr_monitor_summary.emit(payload)
            self.notice.emit(text)

    def _compute_ocr_monitor_summary(self) -> Optional[dict[str, Any]]:
        try:
            summary = self.ocr_store.summary(
                self._ocr_current_stack_rows(), section="stack"
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("OCR monitor summary failed: %s", type(exc).__name__)
            return None
        if not isinstance(summary, Mapping):
            return None
        result = dict(summary)
        try:
            result["unknown_count"] = int(self.ocr_store.unknown_count("stack"))
        except Exception as exc:  # noqa: BLE001 - count is informational
            log.debug("OCR unknown count failed: %s", type(exc).__name__)
            result["unknown_count"] = 0
        return result

    def _apply_ocr_monitor_summary_status(self, summary: Mapping[str, Any]) -> None:
        def count(key: str) -> int:
            try:
                return int(summary.get(key) or 0)
            except (TypeError, ValueError):
                return 0

        self._ocr_monitor_status.update({
            "total": count("total"),
            "changed_count": count("changed_count"),
            "conflict_count": count("conflict_count"),
            "new_count": count("new_count"),
            "unknown_count": count("unknown_count"),
            "last_seen": summary.get("last_seen"),
        })

    def _set_ocr_monitor_summary_status(
        self,
        summary: Mapping[str, Any],
        *,
        auto_applied: int = 0,
        auto_added: int = 0,
    ) -> str:
        """Store summary counters/auto bookkeeping and the matching text."""
        self._apply_ocr_monitor_summary_status(summary)
        if auto_applied > 0:
            self._ocr_monitor_status["last_auto_applied"] = int(auto_applied)
            self._ocr_monitor_status["last_auto_added"] = max(
                0, min(int(auto_added), int(auto_applied))
            )
        else:
            self._ocr_monitor_status.update({
                "last_auto_applied": 0,
                "last_auto_added": 0,
                "last_auto_targets": {},
                "last_auto_revision": None,
            })
        text = self._ocr_monitor_summary_text(
            summary,
            self._ocr_monitor_kind,
            auto_applied=auto_applied,
            auto_added=auto_added,
        )
        self._ocr_monitor_status["last_summary"] = text
        return text

    @staticmethod
    def _ocr_monitor_summary_text(
        summary: Mapping[str, Any],
        kind: str = "stack",
        *,
        auto_applied: int = 0,
        auto_added: int = 0,
    ) -> str:
        def count(key: str) -> int:
            try:
                return int(summary.get(key) or 0)
            except (TypeError, ValueError):
                return 0

        changed = count("changed_count")
        conflicts = count("conflict_count")
        new_count = count("new_count")
        unknown_count = count("unknown_count")
        if kind == "relic":
            unknown_count = 0  # the queued unknown texts are stack-only
        prefix = "OCR-реликвии" if kind == "relic" else "OCR-инвентарь"
        if auto_applied > 0:
            try:
                added = max(0, int(auto_added or 0))
            except (TypeError, ValueError):
                added = 0
            added = min(added, auto_applied)
            if added > 0:
                head = (
                    f"{prefix}: авто-добавлено {added}, "
                    f"обновлено {auto_applied - added} строк"
                )
            else:
                head = f"{prefix}: авто-обновлено {auto_applied} строк"
            if (
                changed <= 0
                and conflicts <= 0
                and new_count <= 0
                and unknown_count <= 0
            ):
                return head + "."
            tail: list[str] = []
            if changed > 0 or conflicts > 0 or new_count <= 0:
                tail.append(f"осталось изменений {changed}, спорных {conflicts}")
            if new_count > 0:
                tail.append(f"новых позиций: {new_count}")
            if unknown_count > 0:
                tail.append(f"нераспознанных OCR-текстов: {unknown_count}")
            return head + "; " + ", ".join(tail) + " — «Сверить стеки»."
        if (
            changed <= 0
            and conflicts <= 0
            and new_count <= 0
            and unknown_count <= 0
        ):
            return f"{prefix}: новых изменений нет."
        if changed <= 0 and conflicts <= 0 and new_count <= 0:
            return (
                f"{prefix}: нераспознанных OCR-текстов: {unknown_count}. "
                "Откройте «Сверить стеки»."
            )
        parts = [f"изменений {changed}, спорных {conflicts}"]
        if new_count > 0:
            parts.append(f"новых позиций: {new_count}")
        if unknown_count > 0:
            parts.append(f"нераспознанных OCR-текстов: {unknown_count}")
        return f"{prefix}: " + ", ".join(parts) + ". Откройте «Сверить стеки»."

    def _emit_ocr_monitor_changed(self) -> None:
        try:
            self.ocr_monitor_changed.emit()
        except Exception:  # noqa: BLE001
            pass

    def _handle_ocr_monitor_frame(self, token: int, result: object) -> None:
        # Main thread: validate the session, persist only unique suggestions,
        # then refresh counts.  Never commits LedgerX changes.
        if (
            self._shutdown
            or not self._ocr_monitor_active
            or token != self._ocr_monitor_token
            or self.inventory_mode() != "ledgerx"
            or not self.ocr_auto_monitor_enabled()
        ):
            return
        if not isinstance(result, InventoryScanResult):
            self._handle_ocr_monitor_error(token, "Некорректный результат OCR-сканирования")
            return
        if self._ocr_monitor_kind == "relic":
            self._handle_ocr_monitor_relic_frame(token, result)
            return
        observations: list[dict[str, Any]] = []
        current_rows = self._ocr_current_stack_rows()
        suggestion_refs: set[str] = set()
        for suggestion in result.suggestions:
            ref = getattr(suggestion, "ref", None)
            qty = getattr(suggestion, "qty", None)
            name = (
                getattr(suggestion, "ocr_name", "")
                or getattr(suggestion, "name", "")
                or ""
            )
            if not isinstance(ref, str) or not ref:
                continue
            if isinstance(qty, bool) or not isinstance(qty, int) or qty <= 0:
                continue
            observation: dict[str, Any] = {
                "section": "stack",
                "ref": ref,
                "qty": qty,
                "raw_name": str(name),
            }
            # Suggestions for an unseen catalog candidate are provisional new-item
            # sightings; a ref that the ledger already owns again (changed
            # mid-session) is a normal observation.
            if bool(getattr(suggestion, "provisional", False)) and ref not in current_rows:
                observation["provisional"] = True
                # Only OCR evidence may auto-add a new ref: an icon-only
                # sighting is kept for manual reconcile but tagged separately.
                if str(getattr(suggestion, "match_via", "") or "") != "ocr":
                    observation["source"] = ICON_SOURCE
            observations.append(observation)
            suggestion_refs.add(ref)
        # Presence-only evidence (unseen candidate matched without any readable
        # qty): never for an owned row, never summing duplicate tiles, never for
        # a ref that already has a quantity suggestion/conflict in this frame.
        presence_entries: Any = getattr(result, "presence", ()) or ()
        try:
            presence_list = list(presence_entries)
        except TypeError:
            presence_list = []
        try:
            conflict_refs = {str(ref) for ref in (result.conflicts or ())}
        except (AttributeError, TypeError):
            conflict_refs = set()
        seen_presence: set[str] = set()
        for entry in presence_list:
            ref = getattr(entry, "ref", None)
            if not isinstance(ref, str) or not ref:
                continue
            if ref in seen_presence or ref in suggestion_refs or ref in conflict_refs:
                continue
            if ref in current_rows:
                continue  # qty=1 is never inferred for an existing/owned row
            seen_presence.add(ref)
            name = (
                getattr(entry, "ocr_name", "")
                or getattr(entry, "name", "")
                or ""
            )
            observations.append({
                "section": "stack",
                "ref": ref,
                "qty": 1,  # placeholder only; a presence source marks it
                "raw_name": str(name),
                "source": (
                    PRESENCE_SOURCE
                    if str(getattr(entry, "match_via", "") or "") == "ocr"
                    else ICON_PRESENCE_SOURCE
                ),
                "provisional": True,
            })
        self._record_ocr_monitor_observations(token, observations)
        self._record_ocr_monitor_unknowns(result)

    def _record_ocr_monitor_unknowns(self, result: Any) -> None:
        """Queue unknown/ambiguous OCR texts for manual mapping in «Сверить стеки».

        Only the separate bounded ``ocr_unknowns`` table is written; these
        texts never become observations or quantity/auto-add evidence.
        """
        if not self._ocr_monitor_active:
            return  # the session stopped while this frame was being handled
        try:
            recorded = self.ocr_store.record_unknown_cells(
                getattr(result, "cells", ()) or (),
                section="stack",
                session_id=self._ocr_monitor_session_id,
            )
        except Exception as exc:  # noqa: BLE001 - queue is advisory only
            log.warning(
                "OCR monitor unknown-text write failed: %s", type(exc).__name__
            )
            return
        self._refresh_ocr_unknown_status()
        if recorded:
            self._emit_ocr_monitor_changed()

    def _refresh_ocr_unknown_status(self) -> None:
        try:
            self._ocr_monitor_status["unknown_count"] = int(
                self.ocr_store.unknown_count("stack")
            )
        except Exception as exc:  # noqa: BLE001 - count is informational
            log.debug("OCR unknown count failed: %s", type(exc).__name__)

    def dismiss_stack_ocr_unknowns(self, texts: Any) -> int:
        """Drop unknown-text hints mapped/dismissed in «Сверить стеки».

        Only the ``ocr_unknowns`` queue of the stack section is touched; the
        return value is the number of deleted hints (errors yield 0).
        """
        try:
            deleted = self.ocr_store.dismiss_unknowns(texts, section="stack")
        except Exception as exc:  # noqa: BLE001 - cleanup must not break the dialog
            log.warning("OCR unknown dismiss failed: %s", type(exc).__name__)
            return 0
        if deleted:
            self._refresh_ocr_unknown_status()
            self._emit_ocr_monitor_changed()
        return int(deleted)

    def _record_ocr_monitor_observations(
        self,
        token: int,
        observations: list[dict[str, Any]],
        *,
        skipped: int = 0,
    ) -> None:
        if skipped:
            self._ocr_monitor_status["skipped_count"] = int(
                self._ocr_monitor_status.get("skipped_count") or 0
            ) + int(skipped)
            log.info(
                "OCR %s monitor: skipped %d suggestion(s) without a unique owned tier",
                self._ocr_monitor_kind or "stack",
                int(skipped),
            )
        if not observations:
            if skipped:
                self._emit_ocr_monitor_changed()
            return
        try:
            self.ocr_store.record_observations(
                observations,
                session_id=self._ocr_monitor_session_id,
                source="ocr",
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("OCR monitor observation write failed: %s", type(exc).__name__)
            self._handle_ocr_monitor_error(
                token, f"Не удалось сохранить OCR-наблюдения: {type(exc).__name__}"
            )
            return
        summary = self._compute_ocr_monitor_summary()
        if summary is None:
            return
        self._set_ocr_monitor_summary_status(summary)
        self._emit_ocr_monitor_changed()

    def _ocr_relic_base_to_tiers(self) -> dict[str, tuple[str, ...]]:
        """All four refinement tier uids by base_name (read-only catalog)."""
        try:
            rows = self.db.query("SELECT base_name, uid FROM relics")
        except Exception as exc:  # noqa: BLE001
            log.warning("OCR relic tier map query failed: %s", type(exc).__name__)
            return {}
        out: dict[str, list[str]] = {}
        for row in rows or []:
            if not isinstance(row, Mapping):
                continue
            base = str(row.get("base_name") or "").strip()
            uid = str(row.get("uid") or "").strip()
            if base and uid:
                out.setdefault(base, []).append(uid)
        return {base: tuple(dict.fromkeys(uids)) for base, uids in out.items()}

    def _handle_ocr_monitor_relic_frame(
        self, token: int, result: InventoryScanResult
    ) -> None:
        """Map base-level relic cards to a single already-owned tier ref (or skip)."""
        current_rows = self._ocr_current_stack_rows()
        tiers_by_base = self._ocr_relic_base_to_tiers()
        conflict_bases = {
            str(ref) for ref in (getattr(result, "conflicts", ()) or ()) if str(ref)
        }
        skipped = len(conflict_bases)
        per_base: dict[str, set[int]] = {}
        meta_by_base: dict[str, Any] = {}
        for suggestion in result.suggestions:
            ref = getattr(suggestion, "ref", None)
            qty = getattr(suggestion, "qty", None)
            if not isinstance(ref, str) or not ref:
                skipped += 1
                continue
            if isinstance(qty, bool) or not isinstance(qty, int) or qty <= 0:
                skipped += 1
                continue
            per_base.setdefault(ref, set()).add(qty)
            meta_by_base.setdefault(ref, suggestion)
        tier_qtys: dict[str, set[int]] = {}
        meta_by_tier: dict[str, Any] = {}
        for base, quantities in per_base.items():
            if base in conflict_bases:
                continue
            if len(quantities) != 1:
                skipped += 1
                continue
            qty = next(iter(quantities))
            owned = [
                uid
                for uid in tiers_by_base.get(base, ())
                if current_rows.get(uid, 0) > 0
            ]
            if len(owned) != 1:
                skipped += 1
                log.debug(
                    "OCR relic monitor: skip %s: owned_tiers=%d", base, len(owned)
                )
                continue
            tier_ref = owned[0]
            tier_qtys.setdefault(tier_ref, set()).add(qty)
            meta_by_tier.setdefault(tier_ref, meta_by_base[base])
        observations: list[dict[str, Any]] = []
        for tier_ref, quantities in tier_qtys.items():
            if len(quantities) != 1:
                skipped += 1
                continue
            suggestion = meta_by_tier.get(tier_ref)
            raw_name = (
                getattr(suggestion, "ocr_name", "")
                or getattr(suggestion, "name", "")
                or ""
            )
            observations.append({
                "section": "stack",
                "ref": tier_ref,
                "qty": next(iter(quantities)),
                "raw_name": str(raw_name),
            })
        self._record_ocr_monitor_observations(token, observations, skipped=skipped)

    def _handle_ocr_monitor_error(self, token: int, message: str) -> None:
        if (
            self._shutdown
            or not self._ocr_monitor_active
            or token != self._ocr_monitor_token
        ):
            return
        self._stop_ocr_monitor_session(announce=False)
        prefix = (
            "OCR-монитор реликвий"
            if self._ocr_monitor_kind == "relic"
            else "OCR-монитор инвентаря"
        )
        text = f"{prefix} остановлен: {str(message or 'ошибка OCR-монитора')}"
        self._ocr_monitor_status["last_summary"] = text
        self._emit_ocr_monitor_changed()
        self.error.emit(text)

    def _confirm_ocr_monitor_observations(
        self,
        changed_targets: Mapping[str, int],
        *,
        auto_applied: int = 0,
        auto_added: int = 0,
    ) -> int:
        """After a successful reconcile: confirm only the truly changed refs."""
        if not changed_targets:
            return 0
        try:
            updated = self.ocr_store.confirm_applied(
                dict(changed_targets), section="stack"
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("OCR observation confirm failed: %s", type(exc).__name__)
            return 0
        if not updated:
            return 0
        summary = self._compute_ocr_monitor_summary()
        if summary is not None:
            self._set_ocr_monitor_summary_status(
                summary, auto_applied=auto_applied, auto_added=auto_added
            )
        self._emit_ocr_monitor_changed()
        return int(updated)

    def _dismiss_ocr_new_observations(self, refs: list[str]) -> int:
        """Drop provisional new-item sightings the user declined (absent + 0)."""
        if not refs:
            return 0
        try:
            deleted = self.ocr_store.dismiss_provisional(refs, section="stack")
        except Exception as exc:  # noqa: BLE001 - cleanup must not fail the commit
            log.warning("OCR new-item dismiss failed: %s", type(exc).__name__)
            return 0
        if not deleted:
            return 0
        summary = self._compute_ocr_monitor_summary()
        if summary is not None:
            self._set_ocr_monitor_summary_status(summary)
        self._emit_ocr_monitor_changed()
        return int(deleted)

    def _auto_apply_ocr_observations(
        self,
        ending_session_id: str,
        *,
        allowed_unseen: Optional[frozenset[str]] = None,
    ) -> int:
        """Apply reliable OCR observations after an announced session end.

        Main-thread only.  Reads a fresh read-only stack token, selects quantity
        updates for owned rows and reliable new catalog additions for the
        just-ended session (``ending_session_id``, captured before the monitor
        clears its session id) with
        :meth:`OcrObservationStore.auto_apply_targets` and
        :meth:`OcrObservationStore.auto_add_targets`, merges both target maps
        and commits them in one optimistic-concurrency
        ``ledger.reconcile_stack`` call (the same path as the manual dialog;
        ``expected_rows``/``event_hi``/``revision``/``epoch`` are checked
        there).  Additions are restricted to the unseen refs actually included
        in the ended session's capped candidate pool (the full registry or the
        WFM Prime fallback) and to clean provisional OCR sightings from at
        least two distinct sessions; unknown, single-session, conflicting,
        icon-only and out-of-pool refs remain manual.  It never touches
        ``_stack_reconcile_session``: an open manual dialog makes this a no-op
        and observations remain for that dialog or a later session.  On success
        only the refs whose quantity actually differs from the token snapshot
        are confirmed in the observation store.  A stale token or any ledger/DB
        error leaves observations unconfirmed.  Returns the number of applied
        refs (0 when skipped, nothing eligible, or failed).
        """
        self._ocr_monitor_status.update({
            "last_auto_applied": 0,
            "last_auto_added": 0,
            "last_auto_targets": {},
            "last_auto_revision": None,
        })
        if (
            self._shutdown
            or not self.ocr_auto_monitor_enabled()
            or not self.ocr_auto_apply_enabled()
        ):
            return 0
        if self.inventory_mode() != "ledgerx":
            return 0
        if self._stack_reconcile_session:
            log.info("OCR auto-apply deferred: manual stack reconcile session is open")
            return 0
        if self._ocr_monitor_active:
            return 0
        try:
            token = self.ledger.stack_reconcile_token()
        except Exception as exc:  # noqa: BLE001
            log.warning("OCR auto-apply token failed: %s", type(exc).__name__)
            return 0
        if not isinstance(token, Mapping):
            return 0
        rows = token.get("rows")
        if not isinstance(rows, Mapping):
            return 0
        try:
            update_targets = self.ocr_store.auto_apply_targets(
                rows, session_id=ending_session_id, section="stack"
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("OCR auto-apply target selection failed: %s", type(exc).__name__)
            return 0
        targets: dict[str, int] = (
            dict(update_targets) if isinstance(update_targets, Mapping) else {}
        )
        try:
            add_targets = self.ocr_store.auto_add_targets(
                rows,
                session_id=ending_session_id,
                allowed_refs=self._ocr_auto_add_allowed_refs(
                    rows, universe=allowed_unseen
                ),
                section="stack",
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("OCR auto-add target selection failed: %s", type(exc).__name__)
            add_targets = {}
        if isinstance(add_targets, Mapping):
            for ref, qty in add_targets.items():
                if ref not in rows:
                    targets[ref] = qty
        if not targets:
            return 0
        outcome = self._reconcile_stack_apply(
            token, targets, detail="OCR-монитор (авто)"
        )
        if not outcome.get("ok"):
            log.warning(
                "OCR auto-apply skipped (%s): %s",
                "conflict" if outcome.get("conflict") else "error",
                str(outcome.get("error") or "unknown"),
            )
            return 0
        result = outcome.get("result")
        if not isinstance(result, Mapping):
            result = {}
        confirmed_targets = self._stack_changed_targets(rows, targets)
        if not confirmed_targets:
            return 0
        added_count = sum(1 for ref in confirmed_targets if ref not in rows)
        self._refresh_after_stack_reconcile()
        updated = self._confirm_ocr_monitor_observations(
            confirmed_targets,
            auto_applied=len(confirmed_targets),
            auto_added=added_count,
        )
        if updated <= 0:
            log.warning(
                "OCR auto-apply: observations were not confirmed after ledger update"
            )
        self._ocr_monitor_status.update({
            "last_auto_applied": len(confirmed_targets),
            "last_auto_added": added_count,
            "last_auto_targets": dict(confirmed_targets),
            "last_auto_revision": result.get("revision"),
        })
        self._emit_ocr_monitor_changed()
        return len(confirmed_targets)

    # ------------------------------------------------------------------ Stage 9: manual upgrade/ranks reconcile
    def _upgrade_rows_meta(self, rows: Mapping[str, Any]) -> list[dict[str, Any]]:
        """Enrich the token's upgrade map with catalog names/rank caps (read-only)."""
        refs = [str(ref) for ref in rows]
        catalog: dict[str, dict[str, Any]] = {}
        try:
            for start in range(0, len(refs), 400):
                chunk = refs[start:start + 400]
                if not chunk:
                    continue
                marks = ",".join("?" * len(chunk))
                for r in self.db.query(
                    "SELECT game_ref, ru_name, en_name, category, max_rank, tags_json FROM items "
                    f"WHERE game_ref IN ({marks})",
                    tuple(chunk),
                ):
                    catalog.setdefault(str(r.get("game_ref") or ""), r)
        except Exception:  # noqa: BLE001
            log.debug("upgrade reconcile catalog lookup failed", exc_info=True)
        out: list[dict[str, Any]] = []
        for ref, raw in rows.items():
            if not isinstance(raw, Mapping):
                continue
            ref = str(ref)
            try:
                total = int(raw.get("total") or 0)
            except (TypeError, ValueError):
                continue
            raw_ranks = raw.get("ranks")
            ranks: Optional[dict[int, int]] = None
            if isinstance(raw_ranks, Mapping):
                ranks = {}
                for rk, qty in raw_ranks.items():
                    try:
                        rk_i, qty_i = int(rk), int(qty)
                    except (TypeError, ValueError):
                        continue
                    if rk_i >= 0 and qty_i > 0:
                        ranks[rk_i] = qty_i
            info = catalog.get(ref) or {}
            rankable = bool(info) and is_rankable_item(info)
            max_rank = item_max_rank(info) if info else None
            reason = ""
            if not info:
                reason = "Нет в каталоге — только чтение"
            elif not rankable:
                reason = "Не мод/аркан — ранги вне сверки (только чтение)"
            elif max_rank is None:
                reason = "Максимальный ранг неизвестен (max_rank не задан) — вне MVP"
            elif total > UPGRADE_RECONCILE_MAX_QTY:
                reason = "Слишком большое количество — только чтение"
            out.append(
                {
                    "ref": ref,
                    "name": self._stack_row_display_name(
                        ref, info.get("ru_name"), info.get("en_name")
                    ),
                    "en_name": str(info.get("en_name") or ""),
                    "category": str(info.get("category") or ""),
                    "total": total,
                    "ranks": ranks,
                    "known": ranks is not None,
                    "max_rank": max_rank,
                    "rankable": rankable,
                    "editable": not reason,
                    "readonly_reason": reason,
                }
            )
        out.sort(key=lambda r: (str(r.get("name") or "").casefold(), str(r.get("ref") or "")))
        return out

    def upgrade_reconcile_open(self) -> Optional[dict[str, Any]]:
        """Start a manual upgrade/ranks reconciliation session; None outside LedgerX."""
        if self.inventory_mode() != "ledgerx":
            return None
        try:
            token = self.ledger.upgrade_reconcile_token()
        except Exception as exc:  # noqa: BLE001
            log.warning("upgrade reconcile token failed: %s", type(exc).__name__)
            return {"ok": False, "conflict": False, "error": "Не удалось открыть сверку модов и рангов"}
        try:
            rows = self._upgrade_rows_meta(token.get("rows") or {})
        except Exception:  # noqa: BLE001
            rows = []
        sid = str(token.get("session_id") or "")
        self._upgrade_reconcile_session = sid
        return {
            "ok": True,
            "token": token,
            "session_id": sid,
            "rows": rows,
            "event_hi": int(token.get("event_hi") or 0),
            "revision": int(token.get("revision") or 0),
        }

    def upgrade_reconcile_search(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        """Rankable-only catalog search (known max_rank) for adding a new upgrade ref."""
        if self.inventory_mode() != "ledgerx":
            return []
        try:
            return [dict(r) for r in self.ledger_search_rankable_items(query, limit=limit)]
        except Exception:  # noqa: BLE001
            return []

    def upgrade_reconcile_close(self, session_id: str) -> bool:
        """Forget the open upgrade session (closing the dialog invalidates its token)."""
        sid = str(session_id or "")
        if not sid or sid != self._upgrade_reconcile_session:
            return False
        self._upgrade_reconcile_session = None
        return True

    def upgrade_reconcile_commit(self, token: Any, targets: Any) -> dict[str, Any]:
        """Apply a reviewed upgrade-ranks draft (single-use token).

        Mirrors ``stack_reconcile_commit``: validate the session, let the ledger
        own the transaction/optimistic checks, turn domain errors into a safe
        result dict and refresh the live read model after success.  A failed
        attempt consumes the session too (no automatic retry).
        """
        stale = {
            "ok": False,
            "conflict": True,
            "error": "Сессия сверки устарела — обновите и проверьте снова",
        }
        if not isinstance(token, Mapping):
            return stale
        sid = str(token.get("session_id") or "")
        if self.inventory_mode() != "ledgerx":
            return {
                "ok": False,
                "conflict": True,
                "error": "Сверка модов и рангов доступна только в режиме LedgerX",
            }
        if not sid or sid != self._upgrade_reconcile_session:
            return stale
        # Single-use: even a failed commit invalidates this token.
        self._upgrade_reconcile_session = None
        if not isinstance(targets, Mapping):
            return {"ok": False, "conflict": False, "error": "Неверный список рангов"}
        expected_rows = token.get("rows")
        if not isinstance(expected_rows, Mapping):
            return {"ok": False, "conflict": False, "error": "Повреждённый токен сверки"}
        try:
            result = self.ledger.reconcile_upgrades(
                expected_rows,
                targets,
                token.get("event_hi"),
                revision=token.get("revision", 0),
                detail="ручная сверка модов и рангов",
                session_id=sid,
            )
        except UpgradeReconcileConflict as exc:
            return {"ok": False, "conflict": True, "error": str(exc) or stale["error"]}
        except UpgradeReconcileError as exc:
            return {"ok": False, "conflict": False, "error": str(exc) or "Сверка отклонена"}
        except Exception as exc:  # noqa: BLE001
            log.warning("upgrade reconcile commit failed: %s", type(exc).__name__)
            return {
                "ok": False,
                "conflict": False,
                "error": f"Не удалось применить сверку: {type(exc).__name__}",
            }
        try:
            self._apply_inventory_view()  # emits inventory_changed + status_changed
        except Exception:  # noqa: BLE001
            try:
                self.status_changed.emit()
            except Exception:  # noqa: BLE001
                pass
        checked = int(result.get("checked_count") or 0)
        changed = int(result.get("changed_count") or 0)
        self.notice.emit(
            f"Моды и ранги сверены вручную: проверено {checked}, изменено {changed}. "
            "Только upgrade-ранги (без ривенов)."
        )
        return {
            "ok": True,
            "conflict": False,
            "result": dict(result),
            "checked_count": checked,
            "changed_count": changed,
            "confirmed_at": result.get("confirmed_at"),
        }

    # ------------------------------------------------------------------ Stage 10: manual equipment reconcile
    def _equip_rows_meta(self, rows: Mapping[str, int]) -> list[dict[str, Any]]:
        """Enrich the equip count map with catalog names/categories (read-only).

        Only aggregate instance counts are shown: LedgerX stores no instance ids,
        XP or mods, and market ``category`` / recipe products are NOT a «built»
        signal — the category is displayed as catalog metadata only.
        """
        refs = list(rows)
        catalog: dict[str, dict[str, Any]] = {}
        try:
            for start in range(0, len(refs), 400):
                chunk = refs[start:start + 400]
                if not chunk:
                    continue
                marks = ",".join("?" * len(chunk))
                for r in self.db.query(
                    "SELECT game_ref, ru_name, en_name, category FROM items "
                    f"WHERE game_ref IN ({marks})",
                    tuple(chunk),
                ):
                    catalog.setdefault(str(r.get("game_ref") or ""), r)
        except Exception:  # noqa: BLE001
            log.debug("equip reconcile catalog lookup failed", exc_info=True)
        out: list[dict[str, Any]] = []
        for ref, qty in rows.items():
            ref = str(ref)
            try:
                qty_i = int(qty or 0)
            except (TypeError, ValueError):
                qty_i = 0
            if qty_i <= 0:
                continue
            info = catalog.get(ref) or {}
            editable = qty_i <= EQUIP_RECONCILE_MAX_QTY
            out.append(
                {
                    "ref": ref,
                    "name": self._stack_row_display_name(
                        ref, info.get("ru_name"), info.get("en_name")
                    ),
                    "en_name": str(info.get("en_name") or ""),
                    "category": str(info.get("category") or ""),
                    "qty": qty_i,
                    "known": bool(str(info.get("ru_name") or info.get("en_name") or "").strip()),
                    "editable": editable,
                    "readonly_reason": (
                        ""
                        if editable
                        else "Слишком большое количество — только чтение (значение не клампится)"
                    ),
                }
            )
        out.sort(key=lambda r: (str(r.get("name") or "").casefold(), str(r.get("ref") or "")))
        return out

    def equip_reconcile_open(self) -> Optional[dict[str, Any]]:
        """Start a manual equipment-count reconciliation session; None outside LedgerX."""
        if self.inventory_mode() != "ledgerx":
            return None
        try:
            token = self.ledger.equip_reconcile_token()
        except Exception as exc:  # noqa: BLE001
            log.warning("equip reconcile token failed: %s", type(exc).__name__)
            return {"ok": False, "conflict": False, "error": "Не удалось открыть сверку оборудования"}
        try:
            rows = self._equip_rows_meta(token.get("rows") or {})
        except Exception:  # noqa: BLE001
            rows = []
        sid = str(token.get("session_id") or "")
        self._equip_reconcile_session = sid
        return {
            "ok": True,
            "token": token,
            "session_id": sid,
            "rows": rows,
            "event_hi": int(token.get("event_hi") or 0),
            "revision": int(token.get("revision") or 0),
        }

    def equip_reconcile_search(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        """Narrow exact-match catalog lookup by ``game_ref`` or exact RU/EN name.

        Only an explicit exact hit may be added to the equipment reconcile draft:
        no substring / market-category / recipe-product search is offered, because
        the catalog does not confirm that an item is a built piece of equipment.
        """
        if self.inventory_mode() != "ledgerx":
            return []
        q = str(query or "").strip().casefold()
        if not q:
            return []
        try:
            all_rows = self.db.query(
                "SELECT game_ref, ru_name, en_name, category FROM items "
                "WHERE game_ref IS NOT NULL AND game_ref != ''"
            )
        except Exception:  # noqa: BLE001
            return []
        matched = [
            r
            for r in all_rows
            if str(r.get("game_ref") or "").casefold() == q
            or str(r.get("ru_name") or "").casefold() == q
            or str(r.get("en_name") or "").casefold() == q
        ]
        matched.sort(
            key=lambda r: (
                str(r.get("ru_name") or r.get("en_name") or "").casefold(),
                str(r.get("game_ref") or ""),
            )
        )
        try:
            limit_n = max(1, int(limit))
        except (TypeError, ValueError):
            limit_n = 10
        out: list[dict[str, Any]] = []
        for r in matched[:limit_n]:
            ref = str(r.get("game_ref") or "")
            if not ref:
                continue
            out.append(
                {
                    "ref": ref,
                    "name": str(r.get("ru_name") or r.get("en_name") or ref),
                    "en_name": str(r.get("en_name") or ""),
                    "category": str(r.get("category") or ""),
                }
            )
        return out

    def equip_reconcile_close(self, session_id: str) -> bool:
        """Forget the open equipment session (closing the dialog invalidates its token)."""
        sid = str(session_id or "")
        if not sid or sid != self._equip_reconcile_session:
            return False
        self._equip_reconcile_session = None
        return True

    def equip_reconcile_commit(self, token: Any, targets: Any) -> dict[str, Any]:
        """Apply a reviewed equipment-counts draft (single-use token).

        Mirrors the stack/upgrade wrappers: validate the session, let the ledger
        own the transaction/optimistic checks, turn domain errors into a safe
        result dict and refresh the live read model after success.  A failed
        attempt consumes the session too (no automatic retry).
        """
        stale = {
            "ok": False,
            "conflict": True,
            "error": "Сессия сверки устарела — обновите и проверьте снова",
        }
        if not isinstance(token, Mapping):
            return stale
        sid = str(token.get("session_id") or "")
        if self.inventory_mode() != "ledgerx":
            return {
                "ok": False,
                "conflict": True,
                "error": "Сверка оборудования доступна только в режиме LedgerX",
            }
        if not sid or sid != self._equip_reconcile_session:
            return stale
        # Single-use: even a failed commit invalidates this token.
        self._equip_reconcile_session = None
        if not isinstance(targets, Mapping):
            return {"ok": False, "conflict": False, "error": "Неверный список количеств"}
        expected_rows = token.get("rows")
        if not isinstance(expected_rows, Mapping):
            return {"ok": False, "conflict": False, "error": "Повреждённый токен сверки"}
        try:
            result = self.ledger.reconcile_equipment(
                expected_rows,
                targets,
                token.get("event_hi"),
                revision=token.get("revision", 0),
                detail="ручная сверка оборудования",
                session_id=sid,
            )
        except EquipReconcileConflict as exc:
            return {"ok": False, "conflict": True, "error": str(exc) or stale["error"]}
        except EquipReconcileError as exc:
            return {"ok": False, "conflict": False, "error": str(exc) or "Сверка отклонена"}
        except Exception as exc:  # noqa: BLE001
            log.warning("equip reconcile commit failed: %s", type(exc).__name__)
            return {
                "ok": False,
                "conflict": False,
                "error": f"Не удалось применить сверку: {type(exc).__name__}",
            }
        try:
            self._apply_inventory_view()  # emits inventory_changed + status_changed
        except Exception:  # noqa: BLE001
            try:
                self.status_changed.emit()
            except Exception:  # noqa: BLE001
                pass
        checked = int(result.get("checked_count") or 0)
        changed = int(result.get("changed_count") or 0)
        self.notice.emit(
            f"Оборудование сверено вручную: проверено {checked}, изменено {changed}. "
            "Только количество собранных экземпляров."
        )
        return {
            "ok": True,
            "conflict": False,
            "result": dict(result),
            "checked_count": checked,
            "changed_count": changed,
            "confirmed_at": result.get("confirmed_at"),
        }

    # ------------------------------------------------------------------ Stage 11: manual profile/currency reconcile
    def profile_reconcile_open(self) -> Optional[dict[str, Any]]:
        """Start a manual profile/currency reconciliation session; None outside LedgerX."""
        if self.inventory_mode() != "ledgerx":
            return None
        try:
            token = self.ledger.profile_reconcile_token()
        except Exception as exc:  # noqa: BLE001
            log.warning("profile reconcile token failed: %s", type(exc).__name__)
            return {"ok": False, "conflict": False, "error": "Не удалось открыть сверку валют и профиля"}
        sid = str(token.get("session_id") or "")
        self._profile_reconcile_session = sid
        return {
            "ok": True,
            "token": token,
            "session_id": sid,
            "values": dict(token.get("values") or {}),
            "provenance": dict(token.get("provenance") or {}),
            "event_hi": int(token.get("event_hi") or 0),
            "revision": int(token.get("epoch") or 0),
        }

    def profile_reconcile_close(self, session_id: str) -> bool:
        """Forget the open profile session (closing the dialog invalidates its token)."""
        sid = str(session_id or "")
        if not sid or sid != self._profile_reconcile_session:
            return False
        self._profile_reconcile_session = None
        return True

    def profile_reconcile_commit(self, token: Any, targets: Any) -> dict[str, Any]:
        """Apply a reviewed profile/currency draft (single-use token).

        Mirrors the other reconcile wrappers: validate the session, let the
        ledger own the transaction/optimistic checks, turn domain errors into a
        safe result dict and refresh the live views after success.  A failed
        attempt consumes the session too (no automatic retry).  After success
        the inventory view, the cached/background platinum report and the status
        signals are refreshed (the wallet anchor/report may have changed).
        """
        stale = {
            "ok": False,
            "conflict": True,
            "error": "Сессия сверки устарела — обновите и проверьте снова",
        }
        if not isinstance(token, Mapping):
            return stale
        sid = str(token.get("session_id") or "")
        if self.inventory_mode() != "ledgerx":
            return {
                "ok": False,
                "conflict": True,
                "error": "Сверка валют и профиля доступна только в режиме LedgerX",
            }
        if not sid or sid != self._profile_reconcile_session:
            return stale
        # Single-use: even a failed commit invalidates this token.
        self._profile_reconcile_session = None
        if not isinstance(targets, Mapping):
            return {"ok": False, "conflict": False, "error": "Неверный список полей профиля"}
        expected = token.get("values")
        if not isinstance(expected, Mapping):
            return {"ok": False, "conflict": False, "error": "Повреждённый токен сверки"}
        try:
            result = self.ledger.reconcile_profile(
                expected,
                targets,
                token.get("event_hi"),
                revision=token.get("epoch", token.get("revision", 0)),
                session_id=sid,
                expected_provenance=token.get("provenance"),
            )
        except ProfileReconcileConflict as exc:
            return {"ok": False, "conflict": True, "error": str(exc) or stale["error"]}
        except ProfileReconcileError as exc:
            return {"ok": False, "conflict": False, "error": str(exc) or "Сверка отклонена"}
        except Exception as exc:  # noqa: BLE001
            log.warning("profile reconcile commit failed: %s", type(exc).__name__)
            return {
                "ok": False,
                "conflict": False,
                "error": f"Не удалось применить сверку: {type(exc).__name__}",
            }
        try:
            self._apply_inventory_view()  # emits inventory_changed + status_changed
        except Exception:  # noqa: BLE001
            try:
                self.status_changed.emit()
            except Exception:  # noqa: BLE001
                pass
        try:
            self.request_platinum_report()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.status_changed.emit()
        except Exception:  # noqa: BLE001
            pass
        checked = result.get("checked_fields") or []
        changed = result.get("changed_fields") or []
        self.notice.emit(
            f"Валюты и профиль сверены вручную: подтверждено {len(checked)}, изменено {len(changed)}. "
            "Только platinum/credits/ducats/endo/player_level на момент сверки."
        )
        return {
            "ok": True,
            "conflict": False,
            "result": dict(result),
            "checked_fields": list(checked),
            "changed_fields": list(changed),
            "confirmed_at": result.get("confirmed_at"),
        }

    # ------------------------------------------------------------------ Stage 12: manual foundry/pending reconcile
    def _foundry_rows_meta(
        self, rows: Mapping[str, Any], broken: Any = ()
    ) -> list[dict[str, Any]]:
        """Enrich the foundry pending map with catalog names/categories (read-only).

        LedgerX stores only aggregated blueprint orders: a count and one optional
        completion for the single-order case.  There are no job ids/ItemIds and no
        ingredients/results; the category is catalog metadata only.  A positive
        count without a ``pending`` key is flagged (``pending_present`` False) so
        the UI can materialize the missing membership on the next commit.
        """
        refs = [str(ref) for ref in rows]
        catalog: dict[str, dict[str, Any]] = {}
        try:
            for start in range(0, len(refs), 400):
                chunk = refs[start:start + 400]
                if not chunk:
                    continue
                marks = ",".join("?" * len(chunk))
                for r in self.db.query(
                    "SELECT game_ref, ru_name, en_name, category FROM items "
                    f"WHERE game_ref IN ({marks})",
                    tuple(chunk),
                ):
                    catalog.setdefault(str(r.get("game_ref") or ""), r)
        except Exception:  # noqa: BLE001
            log.debug("foundry reconcile catalog lookup failed", exc_info=True)
        # Membership is read directly from the pending section only: deriving it
        # from ``ledger.state()`` would be all-or-nothing (one broken qty in ANY
        # other section used to wipe every flag and make an untouched draft
        # overwrite a real completion with 0).
        try:
            pending_present = {
                str(r.get("ref") or "")
                for r in self.db.query(
                    "SELECT ref FROM ledger_state WHERE section = 'pending'"
                )
            }
        except Exception:  # noqa: BLE001
            pending_present = set()
        broken_refs = {str(ref) for ref in (broken or ())}
        out: list[dict[str, Any]] = []
        for raw_ref, spec in rows.items():
            ref = str(raw_ref)
            if not isinstance(spec, Mapping):
                continue
            try:
                count = int(spec.get("count") or 0)
            except (TypeError, ValueError):
                count = 0
            try:
                completion = int(spec.get("completion_ms") or 0)
            except (TypeError, ValueError):
                completion = 0
            info = catalog.get(ref) or {}
            count_editable = 0 <= count <= FOUNDRY_RECONCILE_MAX_COUNT
            completion_editable = (
                count == 1
                and 0 <= completion <= FOUNDRY_RECONCILE_MAX_COMPLETION_MS
            )
            reason = ""
            if not count_editable:
                reason = (
                    "Число заказов вне допустимого диапазона — только чтение "
                    "(значение не клампится)"
                )
            elif count == 1 and not completion_editable:
                reason = (
                    "Время готовности вне допустимого диапазона — только чтение "
                    "(значение не клампится)"
                )
            out.append(
                {
                    "ref": ref,
                    "name": self._stack_row_display_name(
                        ref, info.get("ru_name"), info.get("en_name")
                    ),
                    "en_name": str(info.get("en_name") or ""),
                    "category": str(info.get("category") or ""),
                    "count": count,
                    "completion_ms": completion,
                    "known": bool(
                        str(info.get("ru_name") or info.get("en_name") or "").strip()
                    ),
                    "editable": count_editable,
                    "count_editable": count_editable,
                    "completion_editable": completion_editable,
                    "readonly_reason": reason,
                    "pending_present": ref in pending_present,
                    "broken": ref in broken_refs,
                }
            )
        out.sort(key=lambda r: (str(r.get("name") or "").casefold(), str(r.get("ref") or "")))
        return out

    def foundry_reconcile_open(self) -> Optional[dict[str, Any]]:
        """Start a manual foundry/pending reconciliation session; None outside LedgerX."""
        if self.inventory_mode() != "ledgerx":
            return None
        try:
            token = self.ledger.foundry_reconcile_token()
        except Exception as exc:  # noqa: BLE001
            log.warning("foundry reconcile token failed: %s", type(exc).__name__)
            return {"ok": False, "conflict": False, "error": "Не удалось открыть сверку кузницы"}
        try:
            rows = self._foundry_rows_meta(
                token.get("rows") or {}, token.get("broken") or ()
            )
        except Exception:  # noqa: BLE001
            rows = []
        sid = str(token.get("session_id") or "")
        self._foundry_reconcile_session = sid
        return {
            "ok": True,
            "token": token,
            "session_id": sid,
            "rows": rows,
            "event_hi": int(token.get("event_hi") or 0),
            "revision": int(token.get("revision") or 0),
            "now_ms": int(time.time() * 1000),
        }

    def foundry_reconcile_search(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        """Catalog RU/EN search limited to blueprint refs from ``recipe_products``.

        Only a blueprint reference that has a recipe-product row may be offered for
        adding to the foundry reconcile draft (bounded read-only lookup).  Random
        stacks/equipment/mods are never returned: the general ``ledger_search_items``
        is deliberately not used here.
        """
        if self.inventory_mode() != "ledgerx":
            return []
        q = str(query or "").strip().casefold()
        if len(q) < 2:
            return []
        try:
            limit_n = max(1, int(limit))
        except (TypeError, ValueError):
            limit_n = 10
        try:
            recipe_rows = self.db.query(
                "SELECT DISTINCT blueprint_game_ref FROM recipe_products "
                "WHERE blueprint_game_ref IS NOT NULL AND blueprint_game_ref != ''"
            )
        except Exception:  # noqa: BLE001
            log.debug("foundry reconcile recipe lookup failed", exc_info=True)
            return []
        refs = sorted(
            {
                str(r.get("blueprint_game_ref") or "")
                for r in recipe_rows
                if str(r.get("blueprint_game_ref") or "")
            }
        )
        catalog: dict[str, dict[str, Any]] = {}
        try:
            for start in range(0, len(refs), 400):
                chunk = refs[start:start + 400]
                if not chunk:
                    continue
                marks = ",".join("?" * len(chunk))
                for r in self.db.query(
                    "SELECT game_ref, ru_name, en_name, category FROM items "
                    f"WHERE game_ref IN ({marks})",
                    tuple(chunk),
                ):
                    catalog[str(r.get("game_ref") or "")] = r
        except Exception:  # noqa: BLE001
            log.debug("foundry reconcile blueprint names lookup failed", exc_info=True)
            catalog = {}
        out: list[dict[str, Any]] = []
        for ref in refs:
            info = catalog.get(ref) or {}
            ru = str(info.get("ru_name") or "")
            en = str(info.get("en_name") or "")
            base = ref.rsplit("/", 1)[-1].strip()
            name = ru or en or base or ref
            hay = " ".join((ru, en, ref, base)).casefold()
            if q not in hay:
                continue
            out.append(
                {
                    "ref": ref,
                    "name": name,
                    "en_name": en,
                    "category": str(info.get("category") or ""),
                }
            )
        out.sort(
            key=lambda r: (
                str(r.get("name") or "").casefold(),
                str(r.get("ref") or ""),
            )
        )
        return out[:limit_n]

    def foundry_reconcile_close(self, session_id: str) -> bool:
        """Forget the open foundry session (closing the dialog invalidates its token)."""
        sid = str(session_id or "")
        if not sid or sid != self._foundry_reconcile_session:
            return False
        self._foundry_reconcile_session = None
        return True

    def foundry_reconcile_commit(self, token: Any, targets: Any) -> dict[str, Any]:
        """Apply a reviewed foundry/pending draft (single-use token).

        Mirrors the other reconcile wrappers: validate the session, let the ledger
        own the transaction/optimistic checks, turn domain errors into a safe
        result dict and refresh the live read model after success.  A failed
        attempt consumes the session too (no automatic retry).  No
        ``ledger_events`` are written and no craft is started/finished.
        """
        stale = {
            "ok": False,
            "conflict": True,
            "error": "Сессия сверки устарела — обновите и проверьте снова",
        }
        if not isinstance(token, Mapping):
            return stale
        sid = str(token.get("session_id") or "")
        if self.inventory_mode() != "ledgerx":
            return {
                "ok": False,
                "conflict": True,
                "error": "Сверка кузницы доступна только в режиме LedgerX",
            }
        if not sid or sid != self._foundry_reconcile_session:
            return stale
        # Single-use: even a failed commit invalidates this token.
        self._foundry_reconcile_session = None
        if not isinstance(targets, Mapping):
            return {"ok": False, "conflict": False, "error": "Неверный список заказов"}
        expected_rows = token.get("rows")
        if not isinstance(expected_rows, Mapping):
            return {"ok": False, "conflict": False, "error": "Повреждённый токен сверки"}
        try:
            result = self.ledger.reconcile_foundry(
                expected_rows,
                targets,
                token.get("event_hi"),
                revision=token.get("revision", 0),
                detail="ручная сверка кузницы",
                session_id=sid,
            )
        except FoundryReconcileConflict as exc:
            return {"ok": False, "conflict": True, "error": str(exc) or stale["error"]}
        except FoundryReconcileError as exc:
            return {"ok": False, "conflict": False, "error": str(exc) or "Сверка отклонена"}
        except Exception as exc:  # noqa: BLE001
            log.warning("foundry reconcile commit failed: %s", type(exc).__name__)
            return {
                "ok": False,
                "conflict": False,
                "error": f"Не удалось применить сверку: {type(exc).__name__}",
            }
        try:
            self._apply_inventory_view()  # emits inventory_changed + status_changed
        except Exception:  # noqa: BLE001
            try:
                self.status_changed.emit()
            except Exception:  # noqa: BLE001
                pass
        checked = int(result.get("checked_count") or 0)
        changed = int(result.get("changed_count") or 0)
        self.notice.emit(
            f"Кузница сверена вручную: проверено {checked}, изменено {changed}. "
            "Только заказы по чертежам; крафт не запускался и не завершался."
        )
        return {
            "ok": True,
            "conflict": False,
            "result": dict(result),
            "checked_count": checked,
            "changed_count": changed,
            "confirmed_at": result.get("confirmed_at"),
        }

    # ------------------------------------------------------------------ 0.6.4/этап 6: продажи WFM
    def _wf_account_key(self) -> str:
        """Stable WFM user id (from /v2/me, sign-in or TokenStore) — never a nick."""
        user = self._account_user
        if not isinstance(user, dict):
            return ""
        raw = user.get("id")
        if raw is None or isinstance(raw, bool):
            return ""
        return str(raw).strip()

    def _wf_item_name(self, item_id: str) -> str:
        try:
            item = self.catalog.get_item(str(item_id)) if item_id else None
        except Exception:  # noqa: BLE001
            item = None
        if isinstance(item, dict):
            name = str(item.get("ru_name") or item.get("en_name") or "")
            if name:
                return name
        return str(item_id or "?")

    @staticmethod
    def _wf_pending_total(platinum: Any, per_trade: Any, qty: Any) -> int:
        return sale_total(platinum, per_trade, qty)

    def _wf_legacy_orders_hooks(self, new_orders: list[dict[str, Any]]) -> None:
        """No stable account id: no persistent diff and no sale — only consume our
        in-memory own-action hints (kept for legacy responses / older callers)."""
        cur = {
            str(o.get("id")): o
            for o in new_orders
            if isinstance(o, dict) and o.get("id") is not None
        }
        for oid in list(self._wf_update_expected):
            exp = self._wf_update_expected.get(oid)
            o = cur.get(oid)
            if o is None:
                continue
            try:
                if int(o.get("quantity") or 0) == int(exp):
                    self._wf_update_expected.pop(oid, None)
            except (TypeError, ValueError):
                continue
        for oid in list(self._wf_order_removed):
            if oid not in cur:
                self._wf_order_removed.discard(oid)

    def _wf_notify_new_pending(self, account: str, ids: list[int]) -> None:
        fresh = [i for i in ids if i not in self._wf_pending_notified]
        self._wf_pending_notified.update(ids)
        if not fresh:
            return
        if not bool(getattr(self.config, "notifications_enabled", True)):
            return
        try:
            total = int(self._wf_store.pending_count(account))
        except Exception:  # noqa: BLE001 - the notice itself is best effort
            total = len(ids)
        self.notice.emit(
            f"Warframe.Market: есть возможные продажи WFM ({total}) — проверьте «Мои ордера»"
        )

    def _ledger_wf_orders_changed(self, new_orders: list[dict[str, Any]]) -> None:
        """Stage 6: persistent baseline/pending reconcile for a full valid sell list.

        Never credits a sale or touches LedgerX/platinum — a decrease only opens
        (or refreshes) a pending observation that the user must confirm/reject.
        """
        key = self._wf_account_key()
        if not key:
            return
        now = time.time()
        cur = {
            str(o.get("id")): o
            for o in new_orders
            if isinstance(o, dict) and o.get("id") is not None
        }
        matched: list[str] = []
        for oid, exp in list(self._wf_update_expected.items()):
            o = cur.get(oid)
            if o is None:
                continue
            try:
                if int(o.get("quantity") or 0) == int(exp):
                    matched.append(oid)
            except (TypeError, ValueError):
                continue
        removals = list(self._wf_order_removed)
        with self.db.transaction():
            for oid in matched:
                self._wf_store.mark_own_updated(
                    key, oid, int(self._wf_update_expected[oid]), order=cur.get(oid), now=now
                )
            for oid in removals:
                self._wf_store.mark_own_removed(key, oid, now=now)
            result = self._wf_store.reconcile(key, new_orders, now=now)
        for oid in matched:
            self._wf_update_expected.pop(oid, None)
        for oid in removals:
            self._wf_order_removed.discard(oid)
        ids = [int(x) for x in (result.get("pending_new") or []) if x]
        ids += [int(x) for x in (result.get("pending_updated") or []) if x]
        self._wf_notify_new_pending(key, ids)

    # ---- stage 6: explicit pending sale confirm/reject (no HTTP) -----------------
    def _wf_pending_view(self, row: dict[str, Any]) -> dict[str, Any]:
        delta = max(0, int(row.get("delta_qty") or 0))
        observed = int(row.get("observed_qty") or 0)
        baseline = int(row.get("baseline_qty") or 0)
        platinum = int(row.get("platinum") or 0)
        per_trade = max(1, int(row.get("per_trade") or 1))
        reason = str(row.get("reason") or "")
        if reason == "disappeared":
            reason_text = "ордер исчез"
        elif reason == "quantity_reduced":
            reason_text = f"количество {baseline}→{observed}"
        else:
            reason_text = reason or "изменение ордера"
        return {
            "id": int(row.get("id") or 0),
            "obs_id": int(row.get("id") or 0),
            "order_id": str(row.get("order_id") or ""),
            "item_id": str(row.get("item_id") or ""),
            "name": self._wf_item_name(str(row.get("item_id") or "")),
            "rank": row.get("rank"),
            "delta_qty": delta,
            "qty": delta,
            "delta": delta,
            "baseline_qty": baseline,
            "observed_qty": observed,
            "platinum": platinum,
            "price": platinum,
            "per_trade": per_trade,
            "total": self._wf_pending_total(platinum, per_trade, delta),
            "reason": reason,
            "reason_text": reason_text,
            "first_detected": float(row.get("first_detected") or 0.0),
            "last_checked": float(row.get("last_checked") or 0.0),
        }

    def market_pending_sales(self) -> list[dict[str, Any]]:
        """Pending WFM sale observations for the current account (persisted)."""
        key = self._wf_account_key()
        if not key:
            return []
        try:
            rows = self._wf_store.pending_rows(key)
        except Exception:  # noqa: BLE001 - UI read must not break the page
            log.error("wf pending observations read failed", exc_info=True)
            return []
        return [self._wf_pending_view(r) for r in rows]

    def market_confirm_wf_sale(self, obs_id: int, qty: Optional[int] = None) -> bool:
        """Confirm a pending observation as a sale — no HTTP, one DB transaction.

        Claims the pending row (pending→applied, rowcount=1), writes the sale via
        the existing ``_ledger_wf_sale`` logic (inventory −qty, platinum +total,
        rank/set/perTrade aware), records ``wf_sale_applied`` and lowers the
        persistent baseline — all atomically.  A repeated confirm is a no-op;
        any DB error rolls everything back and leaves the observation pending.
        """
        key = self._wf_account_key()
        if not key:
            return False
        try:
            oid_int = int(obs_id)
        except (TypeError, ValueError):
            return False
        try:
            obs = self._wf_store.get_pending(oid_int, key)
        except Exception as exc:  # noqa: BLE001 - visible DB error
            log.error("wf pending observation read failed", exc_info=True)
            self.error.emit(f"Warframe.Market: не удалось прочитать наблюдение: {exc}")
            return False
        if obs is None:
            return False
        delta = int(obs.get("delta_qty") or 0)
        if delta <= 0:
            return False
        if qty is None:
            confirm_qty = delta
        else:
            if isinstance(qty, bool) or not isinstance(qty, int):
                self.error.emit("Warframe.Market: количество должно быть целым числом")
                return False
            if qty < 1 or qty > delta:
                self.error.emit(
                    f"Warframe.Market: можно подтвердить от 1 до {delta} шт."
                )
                return False
            confirm_qty = qty
        now = time.time()
        sale_key = f"wf-sale:{key}:{obs['order_id']}:{oid_int}"
        order = self._wf_store._order_from_obs(obs)
        rank = obs.get("rank")
        info: dict[str, Any] = {}
        try:
            with self.db.transaction():
                # Claim first: a second click / another caller sees rowcount 0.
                if not self._wf_store.claim_pending(oid_int, key, confirm_qty, sale_key, now):
                    return False
                # Unified sale key: ledger events + platinum are deduplicated by it.
                info = self._write_wf_sale(order, confirm_qty, rank=rank, sale_key=sale_key)
                if not info.get("duplicate"):
                    self._wf_store.record_applied(
                        sale_key,
                        key,
                        str(obs["order_id"]),
                        oid_int,
                        confirm_qty,
                        int(obs.get("platinum") or 0),
                        self._wf_pending_total(
                            obs.get("platinum"), obs.get("per_trade"), confirm_qty
                        ),
                        now,
                    )
                self._wf_store.reduce_baseline(obs, confirm_qty, now)
                remaining = delta - confirm_qty
                if remaining > 0:
                    self._wf_store.insert_remainder(obs, remaining, confirm_qty, now)
        except Exception as exc:  # noqa: BLE001 - transaction rolled back
            log.error("wf sale confirm failed", exc_info=True)
            self.error.emit(
                f"Warframe.Market: не удалось применить продажу — {exc or type(exc).__name__}"
            )
            return False
        self._after_wf_sale(info, explicit=True)
        self.account_changed.emit()
        return True

    def market_reject_wf_sale(self, obs_id: int) -> bool:
        """Reject a pending observation («Не продажа»): baseline := observed, no ledger."""
        key = self._wf_account_key()
        if not key:
            return False
        try:
            oid_int = int(obs_id)
        except (TypeError, ValueError):
            return False
        try:
            ok = self._wf_store.reject(oid_int, key, time.time())
        except Exception as exc:  # noqa: BLE001 - visible DB error
            log.error("wf sale reject failed", exc_info=True)
            self.error.emit(f"Warframe.Market: не удалось отклонить наблюдение: {exc}")
            return False
        if not ok:
            return False
        self._wf_pending_notified.discard(oid_int)
        self.notice.emit("Warframe.Market: наблюдение отклонено — это не продажа")
        self.account_changed.emit()
        self.status_changed.emit()
        return True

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

    def _wf_sale_details(
        self,
        order: dict[str, Any],
        sold: int,
        *,
        rank: Optional[int] = None,
    ) -> dict[str, Any]:
        """Compute amount/name/targets of a WFM sale (no DB writes)."""
        try:
            trade_price = int(order.get("platinum") or 0)
        except (TypeError, ValueError):
            trade_price = 0
        try:
            per_trade = max(1, int(order.get("perTrade") or order.get("per_trade") or 1))
        except (TypeError, ValueError):
            per_trade = 1
        # WFM «platinum» — цена за трейд (пачку из perTrade шт.), а sold — штуки:
        # всего = platinum × sold / perTrade (для perTrade=1 — как раньше).
        total = int(trade_price) * int(sold) // per_trade
        unit_price = int(round(total / int(sold))) if int(sold) > 0 else 0
        iid = str(order.get("itemId") or order.get("item_id") or "")
        # The order carries the sold rank for mods/arcanes.  A missing rank is NOT
        # rank 0: an upgrade sale without it changes the aggregate only.
        sale_rank = self._norm_sell_rank(order.get("rank"))
        if sale_rank is None and rank is not None:
            sale_rank = self._norm_sell_rank(rank)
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
        # Для сета WFM продаётся «Комплект» — списываем его ЧАСТИ, а не built-root.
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
        return {
            "order": order,
            "sold": int(sold),
            "trade_price": trade_price,
            "per_trade": per_trade,
            "total": total,
            "unit_price": unit_price,
            "iid": iid,
            "sale_rank": sale_rank,
            "item": item,
            "name": name,
            "ref": ref,
            "detail": detail,
            "is_set": is_set,
            "targets": targets,
            "applied": False,
            "recorded": False,
        }

    def _write_wf_sale(
        self,
        order: dict[str, Any],
        sold: int,
        *,
        rank: Optional[int] = None,
        sale_key: Optional[str] = None,
    ) -> dict[str, Any]:
        """Write the sale to LedgerX inside the caller's transaction.

        ``sale_key`` (stage 6) is the unified sale idempotency key: every target's
        ``ledger.add_event`` gets a dedupe key derived from it and ``add_plat``
        gets ``{sale_key}:plat``.  A sale already recorded in ``wf_sale_applied``
        under this key is not written again.  Raises on DB error (no swallowing)
        so an outer transaction can roll back; a deduplicated event/platinum is a
        no-op, not an error.
        """
        info = self._wf_sale_details(order, sold, rank=rank)
        info["sale_key"] = sale_key or ""
        if sale_key and self._wf_store.has_applied(sale_key):
            # Already recorded under this exact key: nothing was written now, so
            # record it as a swallowed duplicate — never as a fresh «записано».
            info["duplicate"] = True
            info["applied"] = False
            info["recorded"] = False
            return info
        applied = False
        recorded = False
        with self.ledger.db.transaction():
            for idx, (tref, tqty) in enumerate(info["targets"]):
                if tqty <= 0:
                    continue
                st = self.ledger.state()
                section = next(
                    (sec for sec in ("stack", "upgrade", "equip") if tref in st.get(sec, {})),
                    "stack",
                )
                # Only the sold upgrade copy itself has a rank: set parts (stacks)
                # and equipment never use the order's rank.
                trank = info["sale_rank"] if (section == "upgrade" and not info["is_set"]) else None
                dedupe = None
                if sale_key:
                    dedupe = (
                        f"{sale_key}:ev:{idx}:{section}:{tref}:"
                        f"{'-' if trank is None else trank}"
                    )
                if self.ledger.add_event(
                    section,
                    tref,
                    -int(tqty),
                    "sale",
                    "wfmarket",
                    detail=info["detail"],
                    dedupe=dedupe,
                    rank=trank,
                ):
                    applied = True
            plat_id = self.ledger.add_plat(
                delta=info["total"],
                category=self._wf_sale_category(info["item"]),
                item=info["name"],
                qty=int(sold),
                unit_price=info["unit_price"],
                source="wfmarket",
                note=info["detail"],
                ts=time.time(),
                dedupe=(f"{sale_key}:plat" if sale_key else None),
            )
            # add_plat returns 0 for a duplicate dedupe key (or a zero total).
            recorded = bool(plat_id) or int(info["total"]) == 0
        info["applied"] = applied
        info["recorded"] = recorded
        return info

    def _wf_commit_own_sale(
        self,
        key: str,
        order: dict[str, Any],
        sold: int,
        *,
        rank: Optional[int],
        remaining: int,
        sale_key: str,
        obs_id: Optional[int],
    ) -> bool:
        """Explicit «Продано» success: LedgerX sale + baseline/pending suppression
        + ``wf_sale_applied`` journal in ONE transaction.

        There is no window between the ledger write and ``mark_own_sold``: a DB
        error rolls the ledger back too (notice «учёт не обновлён»), so a later
        pending confirm can never credit the same sale a second time.
        """
        now = time.time()
        info: dict[str, Any] = {}
        committed = False
        try:
            with self.db.transaction():
                info = self._write_wf_sale(
                    order, sold, rank=rank, sale_key=(sale_key or None)
                )
                # Our own sale settles the order's baseline and obsoletes pending
                # observations of this order in the same transaction.
                self._wf_store.mark_own_sold(key, order, sold, remaining=remaining, now=now)
                if sale_key and not info.get("duplicate"):
                    self._wf_store.record_applied(
                        sale_key,
                        key,
                        str(order.get("id") or ""),
                        obs_id,
                        int(sold),
                        int(info.get("trade_price") or 0),
                        int(info.get("total") or 0),
                        now,
                    )
            committed = True
        except Exception as exc:  # noqa: BLE001 - tx rolled back; reported, not swallowed
            log.error("wf own-sale commit failed", exc_info=True)
            self.error.emit(
                f"Warframe.Market: продажа не записана в LedgerX — {exc or type(exc).__name__}"
            )
            info = self._wf_sale_details(order, sold, rank=rank)
        self._after_wf_sale(info, explicit=True)
        return committed

    def _after_wf_sale(self, info: dict[str, Any], *, explicit: bool) -> None:
        """Post-commit notifications/UI refresh for a written WFM sale."""
        applied = bool(info.get("applied"))
        recorded = bool(info.get("recorded"))
        name = str(info.get("name") or "?")
        sold = int(info.get("sold") or 0)
        total = int(info.get("total") or 0)
        if (applied or recorded) and self.inventory_mode() == "ledgerx":
            self._apply_inventory_view()
        if explicit:
            if info.get("duplicate"):
                # A swallowed duplicate did not write anything now: never claim
                # «записано» for it.
                self.notice.emit(
                    f"Warframe.Market: эта продажа уже учтена ранее — {name} ×{sold} "
                    f"за {total} пл."
                )
            else:
                self.notice.emit(
                    f"Warframe.Market: продано — {name} ×{sold} за {total} пл."
                    + (" (записано в LedgerX)" if recorded else " (учёт не обновлён)")
                )
        else:
            self.notice.emit(
                f"Warframe.Market: есть возможная продажа — {name} ×{sold} за {total} пл. "
                "Подтвердите её в «Моих ордерах»."
            )
        try:
            # 0.6.10: после notice о продаже — «цель выполнена» остаётся видимой последней.
            self._check_platinum_goals()
        except Exception:  # noqa: BLE001
            pass
        self.status_changed.emit()

    def _ledger_wf_sale(
        self,
        order: dict[str, Any],
        sold: int,
        *,
        explicit: bool = False,
        rank: Optional[int] = None,
        sale_key: Optional[str] = None,
    ) -> None:
        """Explicit WFM sale path: −sold предмета, +платина (ledger_plat), sale."""
        try:
            info = self._write_wf_sale(order, sold, rank=rank, sale_key=sale_key)
        except Exception:  # noqa: BLE001
            # The transaction rolled back: no partial inventory writes / platinum.
            log.debug("wf sale ledger update failed", exc_info=True)
            info = self._wf_sale_details(order, sold, rank=rank)
        self._after_wf_sale(info, explicit=explicit)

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
        if source in ("alecaframe", "import") and self.inventory_mode() == "ledgerx":
            # 0.6.0: in LedgerX mode an incoming (or already queued) AlecaFrame/import
            # payload is a no-op: it must not touch inventory_*, ledger_* or snapshot.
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
        if self.inventory_mode() == "ledgerx":
            # A non-Aleca source may still feed the book; the visible snapshot stays
            # the ledger read model (never a raw payload copy).
            self._apply_inventory_view()
            return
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

    @staticmethod
    def _norm_sell_rank(rank: Any) -> Optional[int]:
        """Validated non-negative rank for sale/reservation bookkeeping."""
        if rank is None or isinstance(rank, bool):
            return None
        try:
            value = int(rank)
        except (TypeError, ValueError):
            return None
        return value if value >= 0 else None

    def _catalog_item_for_sell(self, item_id: Any) -> Optional[dict[str, Any]]:
        try:
            item = self.catalog.get_item(str(item_id))
        except Exception:  # noqa: BLE001
            item = None
        return item if isinstance(item, dict) else None

    @staticmethod
    def _is_rankable_item(item: Any) -> bool:
        """True only for really ranked upgrade items: mods/rivens and arcanes.

        Shared predicate (``inventory.rankable``): the ``/Lotus/Upgrades/`` tree
        also contains lenses, helmets, skins and other non-ranked entries; they
        live in the upgrades inventory section but must keep the old aggregate
        sale limit.  Mods/rivens are classified by category, arcanes by the
        CosmeticEnhancers path (or the ``arcane_enhancement`` catalog tag).
        """
        return is_rankable_item(item)

    def _item_is_rankable(self, item_id: Any) -> bool:
        return self._is_rankable_item(self._catalog_item_for_sell(item_id))

    def _sell_reserve_key(self, item_id: str, rank: Any, rankable: bool) -> Any:
        """Reservation key: item_id for stacks, (item_id, rank) for upgrades."""
        iid = str(item_id or "")
        if not rankable:
            return iid
        return (iid, self._norm_sell_rank(rank))

    def _sellable_quantity(
        self, item_id: str, rank: Optional[int] = None
    ) -> Optional[int]:
        """Available copies of a catalog item for a NEW sell order.

        Known items are checked against the current inventory view: available stack
        copies (raw stack minus every foundry row reserving the blueprint) plus
        upgrade copies.  Copies already listed in ANY of our active sell orders
        (visible or hidden) plus orders created in this session / batch and not yet
        seen in ``_my_orders`` are reserved and subtracted.

        0.9.x: in LedgerX a rankable item (mod/arcane) is sold by its EXACT rank —
        the returned cap is that rank's bucket from ``snapshot.upgrade_levels``,
        minus reservations for that rank (an order/reservation without a rank is
        unknown and conservatively reserves against every rank; another rank's
        order does not reduce this bucket).  An unknown breakdown or a
        missing/invalid rank returns 0: never sell unknown ranks as rank 0.

        AlecaFrame keeps its legacy contract: an exact bucket is used when the
        archive has the distribution and a rank was chosen; otherwise (old
        archive without ``inventory_upgrade_levels`` or the rank-less mods tab)
        the old aggregate cap applies.  Non-ranked upgrade items (lenses,
        helmets, skins) and stack items always keep the aggregate semantics.
        ``None`` means the id is unknown to the catalog (legacy/fake callers).
        """
        item = self._catalog_item_for_sell(item_id)
        if item is None:
            return None
        ref = str(item.get("game_ref") or "")
        if not ref:
            return None
        try:
            snap = self.inventory.load_snapshot()
        except Exception:  # noqa: BLE001
            return None
        if self._is_rankable_item(item):
            rk = self._norm_sell_rank(rank)
            levels = getattr(snap, "upgrade_levels", None)
            dist = levels.get(ref) if isinstance(levels, dict) else None
            known = isinstance(dist, dict) and bool(dist)
            ledgerx = self.inventory_mode() == "ledgerx"
            if known and (ledgerx or rk is not None):
                if rk is None:
                    return 0  # ledgerx: rank not selected — never guess one
                try:
                    bucket = int(dist.get(rk, 0) or 0)
                except (TypeError, ValueError):
                    bucket = 0
                if bucket <= 0:
                    return 0
                return max(0, bucket - self._reserved_sell_quantity(str(item_id), rk))
            if ledgerx:
                # Unknown breakdown / missing rank in LedgerX is never sold.
                return 0
            # AlecaFrame legacy: aggregate cap when the exact distribution/rank is
            # not available (old archive DB, rank-less mods tab).  Falls through.
        # available_count() is max(raw stack - foundry rows, 0); upgrades are the
        # separate mod/arcane storage.
        total = int(snap.available_count(ref)) + int(snap.upgrades.get(ref, 0) or 0)
        return max(0, total - self._reserved_sell_quantity(str(item_id)))

    def _reserved_sell_quantity(self, item_id: str, rank: Optional[int] = None) -> int:
        """Copies of ``item_id`` already promised to our own sell orders.

        Rankable items: when a ``rank`` is requested only that bucket counts —
        reservations/orders with the same rank or WITHOUT a rank (unknown,
        conservatively reserved against every rank); another explicit rank is
        ignored.  ``rank=None`` is the aggregate/legacy query and counts every
        reservation of the item.  Stack items: unchanged.
        """
        iid = str(item_id or "")
        if not iid:
            return 0
        rankable = self._item_is_rankable(iid)
        wanted = self._norm_sell_rank(rank)

        def applies(entry_rank: Any) -> bool:
            if not rankable:
                return True
            if wanted is None:
                return True  # aggregate/legacy cap: every rank is reserved
            rk = self._norm_sell_rank(entry_rank)
            if rk is None:
                return True  # rank-less order/reservation of a rankable item = unknown
            return rk == wanted

        reserved = 0
        for o in self._my_orders:
            if not isinstance(o, dict) or str(o.get("type") or "") != "sell":
                continue
            if str(o.get("itemId") or o.get("item_id") or "") != iid:
                continue
            if not applies(o.get("rank")):
                continue
            try:
                reserved += max(0, int(o.get("quantity") or 0))
            except (TypeError, ValueError):
                pass
        for key, qty in list(self._wf_sell_inflight.items()):
            if isinstance(key, tuple) and len(key) == 2:
                kitem, krank = key
                if str(kitem) != iid:
                    continue
                if not applies(krank):
                    continue
            else:
                if str(key) != iid:
                    continue
                # Legacy string key: no rank recorded → unknown for a rankable item.
                if not applies(None):
                    continue
            try:
                reserved += max(0, int(qty or 0))
            except (TypeError, ValueError):
                pass
        for entries in (self._wf_sell_unreflected, self._wf_sell_uncertain):
            for r in entries:
                if not isinstance(r, dict) or str(r.get("item_id") or "") != iid:
                    continue
                if not applies(r.get("rank")):
                    continue
                try:
                    reserved += max(0, int(r.get("quantity") or 0))
                except (TypeError, ValueError):
                    pass
        return reserved

    def _release_sell_inflight(
        self, item_id: str, quantity: int, rank: Optional[int] = None
    ) -> None:
        """Return an in-flight sell reservation (failure / completed request)."""
        iid = str(item_id or "")
        try:
            q = max(0, int(quantity or 0))
        except (TypeError, ValueError):
            q = 0
        if not iid or q <= 0:
            return
        key = self._sell_reserve_key(iid, rank, self._item_is_rankable(iid))
        left = int(self._wf_sell_inflight.get(key, 0) or 0) - q
        if left > 0:
            self._wf_sell_inflight[key] = left
        else:
            self._wf_sell_inflight.pop(key, None)

    def _settle_sell_create(
        self, context: Any, order: Any = None, *, ok: bool, uncertain: bool = True
    ) -> None:
        """Finish a new-sell reservation: it stays reserved until an authoritative
        ``/orders/my`` response started after this outcome arrives.

        Success -> ``_wf_sell_unreflected`` (by its WFM id when the POST returned one);
        failure/timeout -> ``_wf_sell_uncertain`` because the server may have created
        the order before the client lost the response.  Only a definitely-unsent
        request (``uncertain=False``, e.g. no account) releases immediately.  Both
        entries carry ``gen`` = the last own-orders request generation at settle
        time; a response with ``seq > gen`` is authoritative and drops them.
        0.9.x: both entries also carry ``rank`` so reservations are rank-aware.
        """
        if not isinstance(context, dict):
            return
        iid = str(context.get("item_id") or "")
        try:
            qty = int(context.get("quantity") or 0)
        except (TypeError, ValueError):
            qty = 0
        if not iid or qty <= 0:
            return
        rank = self._norm_sell_rank(context.get("rank"))
        self._release_sell_inflight(iid, qty, rank=rank)
        gen = int(self._wf_sell_seq)
        if ok:
            info = order if isinstance(order, dict) else {}
            self._wf_sell_unreflected.append(
                {
                    "id": str(info.get("id") or ""),
                    "item_id": iid,
                    "quantity": qty,
                    "rank": rank,
                    "gen": gen,
                }
            )
        elif uncertain:
            self._wf_sell_uncertain.append(
                {"item_id": iid, "quantity": qty, "rank": rank, "gen": gen}
            )

    def _reject_order_action(self, action: str, message: str) -> None:
        self.error.emit(f"Warframe.Market: {message}")
        self._emit_order_action(action, False, message)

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
        # Tag every request with a generation: its response may release sell
        # reservations settled BEFORE the request was started, never newer ones.
        self._wf_sell_seq += 1
        seq = self._wf_sell_seq
        account_key = self._wf_account_key()
        self._market_account_work(
            "orders",
            "orders_err",
            lambda acc: {"seq": seq, "orders": acc.my_orders(), "account": account_key},
        )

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
    def _market_order_work(
        self,
        action: str,
        fn: Any,
        *,
        order_id: str = "",
        context: Optional[dict[str, Any]] = None,
    ) -> None:
        acc = self.account
        if acc is None:
            if context:
                # No request was sent at all -> the reservation can be freed now.
                self._settle_sell_create(context, ok=False, uncertain=False)
            self.error.emit("Warframe.Market: аккаунт недоступен")
            self._emit_order_action(action, False, "аккаунт недоступен")
            return

        oid = str(order_id or "")
        account_key = self._wf_account_key()

        def work() -> None:
            try:
                result = fn(acc)
                payload: dict[str, Any] = {
                    "action": action,
                    "order": result,
                    "id": oid,
                    "account": account_key,
                }
                if context:
                    payload["context"] = dict(context)
                self._account_result.emit("order_ok", payload)
            except Exception as exc:  # noqa: BLE001 - message is user-facing
                payload = {
                    "action": action,
                    "message": str(exc) or type(exc).__name__,
                    "id": oid,
                    "account": account_key,
                }
                if context:
                    payload["context"] = dict(context)
                self._account_result.emit("order_err", payload)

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
        try:
            wanted = int(quantity)
        except (TypeError, ValueError):
            wanted = 0
        # 0.9.x: rank-aware cap for mods/arcanes (unknown rank/distribution → 0,
        # rejected locally before any POST).  Stack items keep the old aggregate cap.
        cap = self._sellable_quantity(item_id, rank=rank)
        if cap is not None:
            # Never POST more copies than are actually free (foundry copies excluded).
            wanted = min(wanted, cap)
            if wanted <= 0:
                message = "недостаточно предметов в инвентаре для продажи"
                self._reject_order_action("create", message)
                return
        iid = str(item_id)
        if wanted <= 0:
            self._reject_order_action("create", "количество должно быть больше нуля")
            return
        # Reserve before the worker starts: a second create (or a parallel batch)
        # must not reuse these copies while the POST is in flight / before a refresh.
        rankable = self._item_is_rankable(iid)
        rank_value = self._norm_sell_rank(rank)
        reserve_key = self._sell_reserve_key(iid, rank_value, rankable)
        self._wf_sell_inflight[reserve_key] = (
            int(self._wf_sell_inflight.get(reserve_key, 0) or 0) + wanted
        )
        self._market_order_work(
            "create",
            lambda acc: acc.create_sell_order(
                item_id,
                int(platinum),
                wanted,
                visible=bool(visible),
                rank=rank,
                per_trade=per_trade,
            ),
            context={"item_id": iid, "quantity": wanted, "rank": rank_value},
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
            order_qty = int(order.get("quantity") or 0)
        except (TypeError, ValueError):
            order_qty = 0
        if qty is None:
            sold = order_qty
        elif isinstance(qty, bool) or not isinstance(qty, int):
            self._reject_order_action("sold", "количество проданных должно быть целым числом")
            return
        else:
            sold = qty
        if sold <= 0:
            self._reject_order_action("sold", "количество проданных должно быть больше нуля")
            return
        if sold > order_qty:
            self._reject_order_action(
                "sold",
                f"нельзя продать {sold} шт. — в ордере только {order_qty} шт.",
            )
            return
        # Own idempotency key for THIS explicit action — never the pending
        # observation's key: confirming an already disappeared delta and selling
        # the still-listed copies are two different sales.  Double credit is
        # excluded by the atomic _wf_commit_own_sale (ledger + journal + baseline
        # + pending obsolescence in one transaction), not by a shared key.
        sale_account = self._wf_account_key()
        sale_key = (
            f"wf-own-sale:{sale_account}:{oid}:{time.time_ns()}" if sale_account else ""
        )
        self._wf_sold_pending[oid] = {
            "order": order,
            "sold": sold,
            # 0.9.x: the sold rank survives to the LedgerX write-off (order JSON
            # carries it for mods/arcanes; missing = unknown, never assumed 0).
            "rank": self._norm_sell_rank(order.get("rank")),
            "sale_key": sale_key,
            "obs_id": None,
        }

        def work(acc: Any) -> dict[str, Any]:
            actual = sold
            fresh_qty = 0
            try:
                fresh_orders = acc.my_orders()
            except Exception as exc:  # noqa: BLE001 - message is user-facing
                # Stage 6: an invalid/partial/error fresh list is NOT «the order is
                # gone»: abort before DELETE/PATCH and before any ledger write.
                raise ValueError(
                    "не удалось получить свежий список ордеров WFM — повторите позже"
                ) from exc
            fresh = next(
                (
                    o
                    for o in fresh_orders
                    if isinstance(o, dict) and str(o.get("id") or "") == oid
                ),
                None,
            )
            fresh_qty = int((fresh or {}).get("quantity") or 0)
            if fresh_qty > 0:
                if sold > fresh_qty:
                    # The cached order said more than WFM actually has now: never
                    # delete/PATCH or credit more copies than the live order holds.
                    raise ValueError(
                        f"в ордере сейчас только {fresh_qty} шт. — обновите список ордеров"
                    )
                actual = fresh_qty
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
                try:
                    quantity = int(it.get("quantity") or 1)
                except (TypeError, ValueError):
                    quantity = 1
                rankable = self._item_is_rankable(iid)
                cap = self._sellable_quantity(iid, rank=rank)
                if cap is not None:
                    # Clamp every line to the available copies; 0 means: no POST.
                    quantity = min(quantity, cap)
                line = {
                    "item_id": iid,
                    # 0.8.3: key only goes to results (UI row identity), not to the API
                    "key": str(it.get("key") or iid),
                    "name": str(it.get("name") or iid),
                    "platinum": int(it.get("platinum") or 0),
                    "quantity": quantity,
                    "visible": bool(it.get("visible", True)),
                    "rank": rank,
                    "per_trade": per_trade,
                }
                # Lines of the same item in ONE batch must share the available
                # copies: each positive quantity is reserved before the next
                # _sellable_quantity call (which subtracts it).
                if quantity > 0:
                    reserve_key = self._sell_reserve_key(iid, rank, rankable)
                    self._wf_sell_inflight[reserve_key] = (
                        int(self._wf_sell_inflight.get(reserve_key, 0) or 0) + quantity
                    )
                clean.append(line)
            except (TypeError, ValueError):
                continue
        if not clean:
            return
        acc = self.account
        if acc is None:
            for it in clean:
                self._release_sell_inflight(
                    it["item_id"], it["quantity"], rank=it.get("rank")
                )
            self.error.emit("Warframe.Market: аккаунт недоступен")
            self.batch_sell_done.emit([])
            return

        batch_account = self._wf_account_key()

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
                if int(it["quantity"]) <= 0:
                    # Pending-only / not owned: fail the line locally, never call WFM.
                    results.append(
                        {
                            "item_id": it["item_id"],
                            "key": it["key"],
                            "rank": it["rank"],
                            "name": it["name"],
                            "ok": False,
                            "quantity": it["quantity"],
                            "message": "недостаточно предметов в инвентаре для продажи",
                            "order": None,
                        }
                    )
                    continue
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
                            "quantity": it["quantity"],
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
                            "quantity": it["quantity"],
                            "message": str(exc) or type(exc).__name__,
                            "order": None,
                        }
                    )
            self._account_result.emit(
                "batch_sell", {"results": results, "account": batch_account}
            )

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
        bulk_account = self._wf_account_key()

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
                    "account": bulk_account,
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

    def _wf_reset_account_memory(self) -> None:
        """Login/logout/account switch: drop in-memory orders, reserves and generations.

        Persistent WFM observations/baselines are NOT deleted — they belong to the
        stable WFM user id and are reloaded on the next refresh of that account.
        """
        self._my_orders = []
        self._orders_fetched_at = None
        # Any own-orders request still in flight predates this account switch.
        self._wf_orders_applied_seq = max(self._wf_orders_applied_seq, self._wf_sell_seq)
        self._wf_sell_inflight.clear()
        self._wf_sell_unreflected.clear()
        self._wf_sell_uncertain.clear()
        self._wf_order_removed.clear()
        self._wf_delete_pending.clear()
        self._wf_sold_pending.clear()
        self._wf_update_expected.clear()
        self._wf_pending_notified.clear()

    def _wf_result_for_current_account(self, data: object) -> bool:
        """True for legacy untagged results, or a result tagged with the current id."""
        if not isinstance(data, dict) or "account" not in data:
            return True
        return str(data.get("account") or "") == self._wf_account_key()

    def _handle_account_result(self, kind: str, data: object) -> None:
        if self._shutdown:
            return
        quiet = self._orders_quiet
        self._orders_quiet = False
        if kind in ("orders", "order_ok", "order_err", "batch_sell", "orders_bulk"):
            if not self._wf_result_for_current_account(data):
                # A late response from the previous account (or after logout).
                log.debug("market account: %s result for another account ignored", kind)
                return
        if kind == "login_ok":
            self._wf_reset_account_memory()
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
                        key = self._wf_account_key()
                        if key:
                            try:
                                self._wf_store.mark_own_removed(key, oid)
                            except Exception as exc:  # noqa: BLE001 - visible DB error
                                log.error("wf own-delete baseline update failed", exc_info=True)
                                self.error.emit(
                                    f"Warframe.Market: наблюдения WFM не обновлены: {exc}"
                                )
            if action == "update":
                key = self._wf_account_key()
                if key and oid and oid in self._wf_update_expected:
                    try:
                        exp_qty = int(self._wf_update_expected.get(oid))
                        self._wf_store.mark_own_updated(key, oid, exp_qty, now=time.time())
                        self._wf_update_expected.pop(oid, None)
                    except Exception as exc:  # noqa: BLE001 - visible DB error
                        log.error("wf own-update baseline update failed", exc_info=True)
                        self.error.emit(
                            f"Warframe.Market: наблюдения WFM не обновлены: {exc}"
                        )
            if action == "sold":
                # 0.6.10: pending/итог — по id конкретного ордера (параллельные «Продано» не путаются).
                if not oid and self._wf_sold_pending:
                    oid = next(iter(self._wf_sold_pending))
                pend = self._wf_sold_pending.pop(oid, None) if oid else None
                if pend is not None:
                    try:
                        order = pend.get("order") or {}
                        sold = int(pend.get("sold") or 0)
                        mode = str(info.get("mode") or "full")
                        remaining = (
                            max(0, int(info.get("remaining") or 0)) if mode == "partial" else 0
                        )
                        key = self._wf_account_key()
                        committed = True
                        if sold > 0 and key:
                            # One transaction: ledger sale + wf_sale_applied + baseline
                            # (remaining/0) + pending obsolescence.  No window in which
                            # a later confirm could credit the same sale twice.
                            committed = self._wf_commit_own_sale(
                                key,
                                order,
                                sold,
                                rank=pend.get("rank"),
                                remaining=remaining,
                                sale_key=str(pend.get("sale_key") or ""),
                                obs_id=pend.get("obs_id"),
                            )
                        elif sold > 0:
                            # Legacy keyless path (no stable WFM account id): keep the
                            # old explicit ledger-only write, no persistent baseline.
                            if mode == "partial":
                                try:
                                    self._wf_update_expected[oid] = remaining
                                except (TypeError, ValueError):
                                    pass
                            else:
                                self._wf_order_removed.add(oid)
                            self._ledger_wf_sale(
                                order, sold, explicit=True, rank=pend.get("rank")
                            )
                        if committed and key:
                            # In-memory hints only after the commit: a rolled-back
                            # explicit sale must not tombstone the order and hide the
                            # still-pending observation from a later poll.
                            if mode == "partial":
                                try:
                                    self._wf_update_expected[oid] = remaining
                                except (TypeError, ValueError):
                                    pass
                            else:
                                self._wf_order_removed.add(oid)
                    except Exception:  # noqa: BLE001
                        log.debug("wf explicit sale handling failed", exc_info=True)
            context = payload.get("context")
            if action == "create" and isinstance(context, dict):
                # The POST succeeded: keep the copies reserved until /orders/my
                # confirms the new order (then it is counted from _my_orders).
                self._settle_sell_create(context, info, ok=True)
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
            after_create_failure = action == "create"
            if after_create_failure:
                context = payload.get("context")
                if isinstance(context, dict):
                    # A timeout may hide a server-side created order: keep the
                    # copies reserved until /orders/my (requested below) answers.
                    self._settle_sell_create(context, ok=False)
            self.error.emit(f"Warframe.Market: {message}")
            self._emit_order_action(action, False, message)
            if after_create_failure:
                # Never retry the POST here; only read the authoritative list.
                self.refresh_my_orders(quiet=True)
        elif kind == "batch_sell":
            payload = data if isinstance(data, dict) else {}
            results = payload.get("results") if isinstance(payload.get("results"), list) else []
            uncertain = False
            for r in results:
                if not isinstance(r, dict):
                    continue
                # Every line with a positive quantity was reserved before its POST;
                # turn successes into "unreflected" orders and failures into
                # "uncertain" ones (a timeout may hide a server-created order).
                try:
                    reserved_qty = int(r.get("quantity") or 0)
                except (TypeError, ValueError):
                    reserved_qty = 0
                if not r.get("ok") and reserved_qty > 0:
                    uncertain = True
                self._settle_sell_create(
                    {
                        "item_id": r.get("item_id"),
                        "quantity": r.get("quantity"),
                        "rank": r.get("rank"),
                    },
                    r.get("order"),
                    ok=bool(r.get("ok")),
                )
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
            elif uncertain:
                self.refresh_my_orders(quiet=True)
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
                bulk_key = self._wf_account_key()
                for oid in ok_ids:
                    self._wf_delete_pending.discard(oid)
                    if oid not in gone_ids:
                        self._wf_order_removed.add(oid)
                        if bulk_key:
                            try:
                                self._wf_store.mark_own_removed(bulk_key, oid)
                            except Exception as exc:  # noqa: BLE001 - visible DB error
                                log.error("wf bulk-delete baseline update failed", exc_info=True)
                                self.error.emit(
                                    f"Warframe.Market: наблюдения WFM не обновлены: {exc}"
                                )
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
            self._wf_reset_account_memory()
            self.notice.emit("Warframe.Market: выход выполнен")
        elif kind == "orders":
            has_seq = isinstance(data, dict) and "seq" in data
            if isinstance(data, dict):
                raw_orders = data.get("orders")
                try:
                    resp_seq = int(data.get("seq") or 0) if has_seq else 0
                except (TypeError, ValueError):
                    resp_seq = 0
            else:
                raw_orders = data
                resp_seq = 0
            if not has_seq:
                # Legacy direct-list responses (old callers / tests) carry no seq:
                # apply them as the newest answer and keep the request counter ahead
                # so real refreshes issued later still apply.
                self._wf_sell_seq = max(self._wf_sell_seq, self._wf_orders_applied_seq) + 1
                resp_seq = self._wf_sell_seq
            if resp_seq <= self._wf_orders_applied_seq:
                # A newer response was already applied; this slow poll is stale.
                # Ignore it entirely: no _my_orders/_orders_fetched_at change and
                # no sale detection (otherwise a false sale and freed copies).
                log.debug(
                    "stale own-orders response ignored (seq %s <= %s)",
                    resp_seq,
                    self._wf_orders_applied_seq,
                )
                return
            # The full list is the ONLY basis for a diff: validate every record
            # before touching _my_orders / baselines / observations.
            try:
                new_orders = validate_orders_list(raw_orders)
            except MarketAccountError as exc:
                # Consume the generation (a late older poll must not apply later)
                # but change nothing else: orders, baselines, reservations, ledger.
                self._wf_orders_applied_seq = resp_seq
                log.error("invalid own-orders payload ignored: %s", exc)
                if not quiet:
                    self.error.emit(f"Warframe.Market: {exc}")
                return
            self._wf_orders_applied_seq = resp_seq
            key = self._wf_account_key()
            try:
                if key:
                    # Stage 6: persistent baseline/pending only — NEVER auto-credit.
                    self._ledger_wf_orders_changed(new_orders)
                else:
                    # No stable WFM user id: show the orders in memory, but do not
                    # persist and do not diff (a nickname/slug is not an account key).
                    self._wf_legacy_orders_hooks(new_orders)
            except Exception as exc:  # noqa: BLE001
                log.error("wf orders reconcile failed", exc_info=True)
                if not quiet:
                    self.error.emit(
                        f"Warframe.Market: не удалось сохранить наблюдения WFM: {exc}"
                    )
                return
            self._my_orders = new_orders
            self._orders_fetched_at = int(time.time())
            # A list requested AFTER the create outcome is authoritative: a
            # listed order is now counted from _my_orders, an absent one was
            # sold/removed before the first refresh, and a POST returning no
            # id is still safe to drop.  Older responses (seq <= gen) never
            # release reservations settled after they were requested.
            self._wf_sell_unreflected = [
                r
                for r in self._wf_sell_unreflected
                if not (isinstance(r, dict) and int(r.get("gen") or 0) < resp_seq)
            ]
            self._wf_sell_uncertain = [
                r
                for r in self._wf_sell_uncertain
                if not (isinstance(r, dict) and int(r.get("gen") or 0) < resp_seq)
            ]
            log.info("market account: %d own orders", len(self._my_orders))
        elif kind == "orders_err":
            log.info("market account: own orders failed")
            if not quiet:
                self.error.emit(f"Warframe.Market: {data}")
        self.account_changed.emit()
        self.status_changed.emit()

    def refresh_inventory(self) -> None:
        """Force a re-read of the AlecaFrame cache (user button)."""
        if self.inventory_mode() == "ledgerx":
            # Do not read the AlecaFrame cache or rewrite the archive in ledgerx: just
            # re-project the live ledger book (snapshot + inventory_changed signal).
            try:
                self._apply_inventory_view()
            except Exception:  # noqa: BLE001
                pass
            self.notice.emit(
                "LedgerX: инвентарь обновлён из книги учёта (кэш AlecaFrame не используется)"
            )
            return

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
        if self.inventory_mode() == "ledgerx":
            self.notice.emit(
                "Режим LedgerX: импорт отключён — сырой архив AlecaFrame не изменён"
            )
            return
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
        # 0.9.x: platinum is the live ledger wallet in both inventory modes (the shadow
        # ledger receives the same Aleca snapshots), so the profile shows the same
        # number as the report; the raw Aleca archive is not touched.
        try:
            wallet = self.ledger.wallet_state()
            inv = dict(inv)
            conflict = wallet.get("conflict")
            known_conflict = isinstance(conflict, dict)
            # Stage 7: the conflict flag/reason are always present, even when the
            # live amount is unknown (e.g. invalid_wallet) — the profile shows the
            # amber "не сверён" badge instead of silently hiding the problem.
            inv["platinum_as_of"] = wallet.get("as_of")
            inv["platinum_source"] = wallet.get("source")
            inv["platinum_confidence"] = wallet.get("confidence")
            inv["wallet_conflict"] = known_conflict
            inv["wallet_conflict_reason"] = (
                str(conflict.get("reason") or "") if known_conflict else ""
            )
            anchor = wallet.get("anchor")
            inv["wallet_conflict_can_ack"] = bool(
                known_conflict
                and isinstance(anchor, dict)
                and anchor.get("amount") is not None
            )
            inv["platinum"] = wallet.get("amount")
            inv["loaded"] = bool(inv.get("loaded") or wallet.get("amount") is not None)
            try:
                inv["profile_reconcile"] = self.ledger.profile_reconcile_status()
            except Exception:  # noqa: BLE001
                inv["profile_reconcile"] = None
            try:
                inv["foundry_reconcile"] = self.ledger.foundry_reconcile_status()
            except Exception:  # noqa: BLE001
                inv["foundry_reconcile"] = None
        except Exception:  # noqa: BLE001
            pass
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
