"""Inventory page — 0.8.0 «Warframe UI» (cold graphite, hairline rows/tiles, restrained gold).

Tabs: «Прайм хлам» (prime parts & blueprints), «Моды», «Мистификаторы», «Предметы».
Data: local DB (inventory_stacks / inventory_upgrades joined with `items`).
Prices: MarketClient.cached_quote() — prefetch runs in the market worker thread,
the page only reads the cache and refreshes labels on a timer (memory-only peek
in the tick, SQLite only on rebuild).
Block size: small (list) | medium (2-column cards) | large (3-column cards) —
persisted in AppConfig.item_view_size.

Layout (ANALYSIS §5.3): kicker + H1 «ИНВЕНТАРЬ» + gold rule with a diamond → CAPS tabs →
toolbar (`#search` / `#sort` / `#seg` view size) → «ПОКАЗАНО …» CAPS counter →
list (`#row`) or tile grid (`#tile`) + right selection rail (`#rail`) with «ВСЕГО» and
the CTA «ПРОДАТЬ»; the «ТОЛЬКО ПРОДАВАЕМОЕ» filter sits in the counter row.

0.8.0 round 2 (critique): chamfered rail + brand watermark in the empty state, 2-line
selected names, cold selected surfaces, 16 px check marks, bigger tile art, plain-language
column headers («ДУКАТОВ ЗА 1 ПЛ.», «ЦЕНА WFM, ПЛ.»), no duplicate counter, «≈» explained.

Test hooks preserved: ``_cols``, ``_grid_need``, ``_size_sel``, ``_sel_bar``/``_sel_label``/
``_sel_total``/``_btn_sell_selected``/``_btn_clear_sel``, ``_rows``/``_item_widgets``,
``set_tab``/``_tab``, ``_search``, ``_sort``, ``_rebuild``/``_make_row``/``_make_card``,
``_filter_stats`` and the ``sell_dialog``/``batch_sell_dialog`` flow.
"""
from __future__ import annotations

import math
import time
from typing import Any, Optional

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .data import (
    INVENTORY_TABS,
    MOD_RARITY_ORDER,
    arcane_cells,
    inventory_rows,
    item_rarity,
)
from .icons import wfm_logo_pixmap
from .item_icons import key_for as icon_key_for
from .item_icons import preferred_path as preferred_icon_path
from .stack_reconcile_dialog import StackReconcileDialog
from .upgrade_reconcile_dialog import UpgradeReconcileDialog
from .equip_reconcile_dialog import EquipReconcileDialog
from .profile_reconcile_dialog import ProfileReconcileDialog
from .foundry_reconcile_dialog import FoundryReconcileDialog
from .widgets import (
    SIZE_COLUMNS,
    SIZE_ICON,
    SIZE_LIMIT,
    SelectableFrame,
    SizeSelector,
    columns_for,
    normalize_size,
)

MAX_ROWS = 250
_SORTS = [("count", "По количеству"), ("price", "По цене"), ("ratio", "По выгоде (дук./пл.)"), ("name", "По названию")]
#: 0.3.14: «Мистификаторы» have no ducats at all — «По выгоде (дук./пл.)» can never work
#: there, so the tab gets its own list: «По уровню прокачки» (arcane rank) instead.
_ARCANE_SORTS = [
    ("count", "По количеству"),
    ("price", "По цене"),
    ("rank", "По уровню прокачки"),
    ("name", "По названию"),
]
#: Mods have ranks (LedgerX) and catalog rarity tags, but no ducats: the ducat sort
#: is meaningless there, so it is replaced by «По уровню прокачки» and «По редкости».
_MOD_SORTS = [
    ("count", "По количеству"),
    ("price", "По цене"),
    ("rank", "По уровню прокачки"),
    ("rarity", "По редкости"),
    ("name", "По названию"),
]

#: Infinite list: how close to the bottom (px) the scrollbar must get to auto-load
#: the next page.  The explicit «Показать ещё» button is always the fallback.
_LOAD_MORE_MARGIN = 300

#: 0.8.0 r2: inventory item-art sizes per view mode (px of the pixmap; the slot is +4).
#: Local to this page — the shared ``SIZE_ICON`` also drives the relics grid.
_TILE_ICON_PX = {"small": 30, "medium": 56, "large": 72}

#: 0.8.3 r2 (MF1): below this viewport width the arcane list uses compact columns
#: (gap 4, count 24, price 60) so the short «макс. · N ур.» badge never squeezes the
#: item name at the 1000×660 minimum window.  1000×660 → viewport 456 (compact);
#: 1130×821 → viewport 586 (normal).
_NARROW_VW = 560


# --------------------------------------------------------------------------- 0.8.3 arcane helpers
try:  # the pricing layer (0.8.3) exposes ARCANE_NEED next to PriceQuote
    from ..core.models import ARCANE_NEED as _ARCANE_NEED  # type: ignore
except Exception:  # noqa: BLE001 - core.models may predate 0.8.3
    _ARCANE_NEED = (1, 3, 6, 10, 15, 21)


def _arcane_need(rank: Any) -> int:
    """Copies of rank-0 needed for ``rank``: 0→1, 1→3, 2→6, 3→10, 4→15, 5→21 (clamped)."""
    try:
        r = int(rank)
    except (TypeError, ValueError):
        return 1
    if r <= 0:
        return 1
    try:
        return int(_ARCANE_NEED[min(r, len(_ARCANE_NEED) - 1)])
    except Exception:  # noqa: BLE001
        return 1


def _round_platinum(unit: Optional[float]) -> Optional[int]:
    """WFM order price: integer, **half-up** (7.5→8, 22.5→23, 112.5→113); None stays None."""
    if unit is None:
        return None
    try:
        v = float(unit)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v) or v <= 0:
        return None
    return max(1, int(v + 0.5))


# --------------------------------------------------------------------------- 0.8.0 visual helpers
_PX_CACHE: dict[tuple[str, int, str], Any] = {}


def _force_caps(widget: QWidget) -> None:
    """Show a control in CAPS while keeping its ``.text()`` intact (tests assert the text)."""
    try:
        f = widget.font()
        f.setCapitalization(QFont.Capitalization.AllUppercase)
        widget.setFont(f)
    except Exception:  # noqa: BLE001
        pass


def _caps_qss(color: str = theme.GOLD, px: float = 11.5, spacing: float = 1.2) -> str:
    return (
        f"color: {color}; font-family: {theme.STACK_CAPS}; font-size: {px}px;"
        f" font-weight: 600; letter-spacing: {spacing}px; background: transparent;"
    )


def _wrap_elide(text: str, width: int, px: int = 12, weight: int = 400, max_lines: int = 2) -> str:
    """Word-wrap ``text`` to at most ``max_lines`` lines of ``width`` px (elide the last one)."""
    try:
        f = QFont(theme.FONT_BODY)
        f.setPixelSize(int(px))
        f.setWeight(QFont.Weight(int(weight)))
        fm = QFontMetrics(f)
        words = str(text or "").split()
        if not words:
            return ""
        lines: list[str] = []
        cur = ""
        for word in words:
            cand = f"{cur} {word}".strip()
            if not cur or fm.horizontalAdvance(cand) <= int(width):
                cur = cand
            else:
                lines.append(cur)
                cur = word
        if cur:
            lines.append(cur)
        if len(lines) > max_lines:
            rest = " ".join(lines[max_lines - 1 :])
            lines = lines[: max_lines - 1] + [fm.elidedText(rest, Qt.TextElideMode.ElideRight, int(width))]
        return "\n".join(lines)
    except Exception:  # noqa: BLE001
        return str(text or "")


def _make_kicker(text: str) -> QLabel:
    """Gold 10 px CAPS kicker above H1 (``chrome.kicker`` when present; local fallback)."""
    try:
        from .chrome import kicker as _chrome_kicker

        lab = _chrome_kicker(text)
        return lab
    except Exception:  # noqa: BLE001
        lab = QLabel(theme.caps(text))
        lab.setObjectName("kicker")
        lab.setStyleSheet(_caps_qss(theme.GOLD, 10, 2.0))
        return lab


class _LocalGoldRule(QWidget):
    """Fallback for ``chrome.GoldRule``: 1 px BORDER_GOLD rule + 5 px gold diamond at the end."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(8)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def paintEvent(self, ev: Any) -> None:  # noqa: N802
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            y = self.height() / 2.0
            w = self.width()
            p.setPen(QPen(QColor(theme.BORDER_GOLD), 1))
            p.drawLine(QPointF(0.0, y), QPointF(max(0.0, w - 9.0), y))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme.GOLD))
            cx = w - 5.0
            r = 3.0
            p.drawPolygon(
                QPolygonF([QPointF(cx, y - r), QPointF(cx + r, y), QPointF(cx, y + r), QPointF(cx - r, y)])
            )
        finally:
            p.end()


def _make_gold_rule() -> QWidget:
    """1 px gold rule with a diamond at the right end (``chrome.GoldRule`` when present)."""
    try:
        from .chrome import GoldRule as _ChromeGoldRule

        return _ChromeGoldRule()
    except Exception:  # noqa: BLE001
        return _LocalGoldRule()


def _watermark_pixmap(size: int = 112, opacity: float = 0.09) -> Any:
    """Large translucent brand emblem for the empty rail (icons.make_watermark_pixmap, 0.8.0)."""
    key = ("watermark", int(size), str(round(float(opacity), 3)))
    cached = _PX_CACHE.get(key)
    if cached is not None:
        return cached
    pm = None
    try:
        from . import icons as _icons

        fn = getattr(_icons, "make_watermark_pixmap", None)
        if callable(fn):
            try:
                pm = fn(int(size), float(opacity))
            except TypeError:
                pm = fn(int(size))
    except Exception:  # noqa: BLE001
        pm = None
    if pm is None or pm.isNull():
        # fallback: the brand mark with opacity applied locally
        try:
            from .icons import make_app_icon

            src = make_app_icon(int(size)).pixmap(int(size), int(size))
            out = QPixmap(int(size), int(size))
            out.fill(Qt.GlobalColor.transparent)
            p = QPainter(out)
            try:
                p.setOpacity(max(0.0, min(1.0, float(opacity))))
                p.drawPixmap(0, 0, src)
            finally:
                p.end()
            pm = out
        except Exception:  # noqa: BLE001
            pm = QPixmap()
    _PX_CACHE[key] = pm
    return pm


def _diamond_pixmap(size: int = 7, color: str = theme.GOLD_DIM) -> Any:
    """4–5 px gold diamond (empty state / rail marker) — drawn, never a «◇» text glyph."""
    key = ("diamond", int(size), str(color))
    cached = _PX_CACHE.get(key)
    if cached is not None:
        return cached
    side = max(4, int(size))
    pm = QPixmap(side, side)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    try:
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(color))
        c = side / 2.0
        r = max(2.0, side / 2.0 - 0.5)
        p.drawPolygon(QPolygonF([QPointF(c, c - r), QPointF(c + r, c), QPointF(c, c + r), QPointF(c - r, c)]))
    finally:
        p.end()
    _PX_CACHE[key] = pm
    return pm


def _placeholder_pixmap(px: int = 30) -> Any:
    """Flat «icon not loaded yet» slot: 1 px hairline square + tiny gold-dim diamond."""
    key = ("placeholder", int(px), "")
    cached = _PX_CACHE.get(key)
    if cached is not None:
        return cached
    side = max(12, int(px))
    pm = QPixmap(side, side)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    try:
        p.setPen(QPen(QColor(theme.BORDER_SOFT), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(QRectF(0.5, 0.5, side - 1.0, side - 1.0))
        if side >= 24:
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme.GOLD_DIM))
            c = side / 2.0
            r = max(2.5, side * 0.085)
            p.drawPolygon(QPolygonF([QPointF(c, c - r), QPointF(c + r, c), QPointF(c, c + r), QPointF(c - r, c)]))
    finally:
        p.end()
    _PX_CACHE[key] = pm
    return pm


class _ElidedLabel(QLabel):
    """Single-line label that elides on paint (QLabel itself has no ellipsis mode)."""

    def __init__(self, text: str = "", color: str = theme.TEXT, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._full = str(text or "")
        self._color = color
        self.setMinimumWidth(40)
        self.setFixedHeight(20)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        try:
            f = QFont(theme.FONT_BODY)
            f.setPixelSize(13)
            f.setWeight(QFont.Weight.Medium)
            self.setFont(f)
        except Exception:  # noqa: BLE001
            pass
        super().setText(self._full)

    def setText(self, text: str) -> None:  # noqa: N802
        self._full = str(text or "")
        super().setText(self._full)
        self.update()

    def set_color(self, color: str) -> None:
        self._color = color
        self.update()

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(40, 20)

    def paintEvent(self, ev: Any) -> None:  # noqa: N802
        try:
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
            p.setFont(self.font())
            p.setPen(QColor(self._color))
            fm = QFontMetrics(self.font())
            txt = fm.elidedText(self._full, Qt.TextElideMode.ElideRight, max(0, self.width()))
            p.drawText(self.rect(), int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), txt)
            p.end()
        except Exception:  # noqa: BLE001
            super().paintEvent(ev)


class _CheckMark(QWidget):
    """16×16 square selection mark: visible hairline square → gold frame + gold check (W8)."""

    def __init__(self, checked: bool = False, enabled: bool = True, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._checked = bool(checked)
        self._enabled = bool(enabled)
        self.setFixedSize(16, 16)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_checked(self, checked: bool) -> None:
        checked = bool(checked)
        if checked != self._checked:
            self._checked = checked
            self.update()

    def paintEvent(self, ev: Any) -> None:  # noqa: N802
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.fillRect(0, 0, 16, 16, QColor(theme.BG_INPUT))
            if not self._enabled:
                border = QColor(theme.TEXT_FAINT)
            elif self._checked:
                border = QColor(theme.GOLD)
            else:
                border = QColor(theme.TEXT_MUTED)  # ≥3:1 on BG_INPUT (W8)
            p.setPen(QPen(border, 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(QRectF(0.5, 0.5, 15.0, 15.0))
            if self._checked and self._enabled:
                pen = QPen(QColor(theme.GOLD_BRIGHT), 2.0)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                p.setPen(pen)
                p.drawPolyline(
                    QPolygonF([QPointF(3.8, 8.2), QPointF(6.7, 11.1), QPointF(12.2, 5.0)])
                )
        finally:
            p.end()


class InventoryPage(QWidget):
    #: 0.4.0: «Мои ордера» button asked the window to open the read-only orders dialog.
    my_orders_requested = Signal()

    def __init__(self, controller: Any, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("page")
        self._controller = controller
        self._tab = "prime"
        self._orders_map: dict[str, dict[str, Any]] = {}
        self._account_logged = False
        self._batch_dialog: Optional[Any] = None
        self._selected: set[str] = set()
        self._item_widgets: dict[str, list[Any]] = {}
        # 0.8.0: selection marks + name labels (recoloured on select), «только продаваемое» filter
        self._check_marks: dict[str, list[_CheckMark]] = {}
        self._name_labels: dict[str, list[Any]] = {}
        self._only_sellable = False
        self._sort = "count"
        self._query = ""
        self._stale = True
        self._size = normalize_size(getattr(getattr(controller, "config", None), "item_view_size", "small"))
        self._sort_dirty = False
        self._last_rebuild_ts = 0.0
        try:
            self._min_ratio = max(1, min(100, int(getattr(getattr(controller, "config", None), "ducat_min_ratio", 10))))
        except Exception:
            self._min_ratio = 10
        self._filter_stats: Optional[dict[str, Any]] = None
        self._ratio_labels: list[tuple[str, QLabel, int]] = []
        self._last_unpriced: Optional[int] = None
        self._ratio_timer = QTimer(self)
        self._ratio_timer.setSingleShot(True)
        self._ratio_timer.setInterval(140)
        self._ratio_timer.timeout.connect(self._rebuild)
        self._all_rows: list[dict[str, Any]] = []
        self._rows: list[dict[str, Any]] = []
        #: Paged list: how many rows of ``self._rows`` are rendered; the rest load on
        #: scroll (or the «Показать ещё» button) without a full rebuild.
        self._shown_count = 0
        self._view_sig: Optional[tuple[Any, ...]] = None
        self._rows_obj_ref: Optional[list[dict[str, Any]]] = None
        self._data_epoch = 0
        self._rows_vbox: Optional[QVBoxLayout] = None
        self._grid: Optional[QGridLayout] = None
        self._more_box: Optional[QWidget] = None
        self._load_more_btn: Optional[QPushButton] = None
        self._loading_more = False
        self._building = False
        #: 0.8.3: (cell key, item id, arcane rank | None, price label) — per-cell refresh
        self._price_labels: list[tuple[str, str, Optional[int], QLabel]] = []
        #: «Обновить цены» is a whole-inventory operation: ignore new clicks until
        #: every prefetch task of the current cycle has left the market queue.
        self._price_refresh_active = False
        #: LedgerX rows with an unknown rank breakdown: the price timer must skip them
        self._unknown_rank_keys: set[str] = set()
        self._icon_labels: dict[str, list[QLabel]] = {}
        self._tab_buttons: dict[str, QPushButton] = {}
        #: Stage 8: the currently open «Сверить стеки» dialog (if any)
        self._stack_dialog: Optional[Any] = None
        #: Stage 9: the currently open «Сверить моды и ранги» dialog (if any)
        self._upgrade_dialog: Optional[Any] = None
        #: Stage 10: the currently open «Сверить оборудование» dialog (if any)
        self._equip_dialog: Optional[Any] = None
        self._profile_dialog: Optional[Any] = None
        #: Stage 12: the currently open «Сверить кузницу» dialog (if any)
        self._foundry_dialog: Optional[Any] = None
        self._icons = getattr(controller, "icons", None)
        if self._icons is not None:
            try:
                self._icons.icon_ready.connect(self._on_icon_ready)
            except Exception:
                pass
        self._cols = 0
        self._narrow = False
        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.setInterval(120)
        self._resize_timer.timeout.connect(self._on_view_resize)
        self._dirty = False
        self._ocr_monitor_signal: Any = None
        self._build()
        try:
            controller.batch_sell_done.connect(self._on_batch_done)
        except Exception:  # noqa: BLE001 - fake controllers in tests may lack the signal
            pass
        try:
            sig = getattr(controller, "ocr_monitor_changed", None)
            if sig is not None:
                sig.connect(self._on_ocr_monitor_changed)
                self._ocr_monitor_signal = sig
        except Exception:  # noqa: BLE001 - fake controllers in tests may lack the signal
            pass
        self._timer = QTimer(self)
        self._timer.setInterval(1200)
        self._timer.timeout.connect(self._tick)
        self._timer.start()
        self._price_refresh_timer = QTimer(self)
        self._price_refresh_timer.setInterval(120)
        self._price_refresh_timer.timeout.connect(self._check_price_refresh_done)
        self.reload()

    # ------------------------------------------------------------------ build
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 18, 28, 16)
        root.setSpacing(0)

        # --- header: kicker + H1 + sub + ghost actions ------------------
        head = QHBoxLayout()
        head.setSpacing(10)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        # 0.8.0 round 2 (design Б1): gold kicker over H1, like the in-game headers
        self._kicker = _make_kicker("Коллекция")
        titles.addWidget(self._kicker)
        title = QLabel(theme.caps("Инвентарь"))
        title.setObjectName("pageTitle")
        titles.addWidget(title)
        self._title_label = title
        titles.addSpacing(1)
        self._sub_label = QLabel("")
        # NB: no objectName "pageSub" — test_page_subtitles_removed (0.4.9) forbids it on
        # the inventory page; styled inline instead (12 px TEXT_DIM one-liner per §5.3).
        self._sub_label.setStyleSheet(
            f"color: {theme.TEXT_DIM}; font-family: {theme.STACK_BODY}; font-size: 12px;"
            " font-weight: 400; background: transparent;"
        )
        titles.addWidget(self._sub_label)
        head.addLayout(titles)
        head.addStretch(1)
        self._btn_refresh = QPushButton(theme.caps("Обновить инвентарь"))
        self._btn_refresh.setObjectName("ghost")
        self._btn_refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_refresh.setToolTip("Обновить инвентарь из игры")
        self._btn_refresh.clicked.connect(self._on_refresh)
        head.addWidget(self._btn_refresh, 0, Qt.AlignmentFlag.AlignVCenter)
        # AlecaFrame only (see _update_price_refresh_button): force-refresh every
        # Warframe.Market quote of the inventory.  LedgerX keeps its own prices.
        # .text() stays sentence-case (tests/users), displayed in CAPS like the others.
        self._btn_refresh_prices = QPushButton("Обновить цены")
        self._btn_refresh_prices.setObjectName("ghost")
        self._btn_refresh_prices.setCursor(Qt.CursorShape.PointingHandCursor)
        _force_caps(self._btn_refresh_prices)
        self._btn_refresh_prices.setToolTip(
            "Warframe.Market: заново запросить цены всех предметов инвентаря "
            "(все вкладки, без учёта текущего поиска и фильтров)"
        )
        self._btn_refresh_prices.clicked.connect(self._on_refresh_prices)
        head.addWidget(self._btn_refresh_prices, 0, Qt.AlignmentFlag.AlignVCenter)
        # 0.4.1: Warframe.Market orders — ALWAYS visible; opens the Market page
        # (login if needed, then the «Мои ордера» tab).  The count is added when
        # logged in (sync_account).  .text() stays sentence-case (tests), displayed CAPS.
        self._btn_my_orders = QPushButton("Мои ордера")
        self._btn_my_orders.setObjectName("ghost")
        self._btn_my_orders.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_my_orders.setToolTip(
            "Warframe.Market: мои ордера на продажу и вход в аккаунт (страница «Warframe.Market»)"
        )
        _force_caps(self._btn_my_orders)
        self._btn_my_orders.clicked.connect(self.my_orders_requested.emit)
        head.addWidget(self._btn_my_orders, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(head)

        # LedgerX-only reconcile actions: the five ghost buttons do not fit beside
        # the title at 1000x660, so they live in their own two-row area (3+2) below
        # the header instead of squeezing the title/subtitle.  The container itself
        # is hidden in AlecaFrame (see _set_reconcile_actions_visible), so the empty
        # area adds no gap above the rule there.
        self._reconcile_actions = QWidget()
        actions = QVBoxLayout(self._reconcile_actions)
        actions.setContentsMargins(0, 6, 0, 0)
        actions.setSpacing(6)
        actions_row1 = QHBoxLayout()
        actions_row1.setContentsMargins(0, 0, 0, 0)
        actions_row1.setSpacing(12)
        actions_row2 = QHBoxLayout()
        actions_row2.setContentsMargins(0, 0, 0, 0)
        actions_row2.setSpacing(12)
        # Stage 8: manual stack reconciliation — enabled only in LedgerX mode (see
        # _update_stack_reconcile_button); never offered on top of the AlecaFrame source.
        self._btn_stack_reconcile = QPushButton("Сверить стеки")
        self._btn_stack_reconcile.setObjectName("ghost")
        self._btn_stack_reconcile.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_stack_reconcile.clicked.connect(self._on_stack_reconcile)
        actions_row1.addWidget(self._btn_stack_reconcile)
        # Stage 9: manual upgrade/ranks reconciliation — LedgerX only (same gate).
        self._btn_upgrade_reconcile = QPushButton("Сверить моды и ранги")
        self._btn_upgrade_reconcile.setObjectName("ghost")
        self._btn_upgrade_reconcile.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_upgrade_reconcile.clicked.connect(self._on_upgrade_reconcile)
        actions_row1.addWidget(self._btn_upgrade_reconcile)
        # Stage 10: manual equipment-count reconciliation — LedgerX only (same gate).
        self._btn_equip_reconcile = QPushButton("Сверить оборудование")
        self._btn_equip_reconcile.setObjectName("ghost")
        self._btn_equip_reconcile.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_equip_reconcile.clicked.connect(self._on_equip_reconcile)
        actions_row1.addWidget(self._btn_equip_reconcile)
        actions_row1.addStretch(1)
        self._btn_profile_reconcile = QPushButton("Сверить валюты и профиль")
        self._btn_profile_reconcile.setObjectName("ghost")
        self._btn_profile_reconcile.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_profile_reconcile.clicked.connect(self._on_profile_reconcile)
        actions_row2.addWidget(self._btn_profile_reconcile)
        # Stage 12: manual foundry/pending reconciliation — LedgerX only (same gate).
        self._btn_foundry_reconcile = QPushButton("Сверить кузницу")
        self._btn_foundry_reconcile.setObjectName("ghost")
        self._btn_foundry_reconcile.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_foundry_reconcile.clicked.connect(self._on_foundry_reconcile)
        actions_row2.addWidget(self._btn_foundry_reconcile)
        actions_row2.addStretch(1)
        actions.addLayout(actions_row1)
        actions.addLayout(actions_row2)
        root.addWidget(self._reconcile_actions)

        # Stage 19B: persistent automatic OCR monitor indicator (LedgerX only).
        self._ocr_monitor_label = QLabel("")
        self._ocr_monitor_label.setObjectName("hint")
        self._ocr_monitor_label.setWordWrap(True)
        self._ocr_monitor_label.setVisible(False)
        root.addWidget(self._ocr_monitor_label)

        # gold rule with a diamond at the right end under the header (ANALYSIS §4.6 / Б1)
        root.addSpacing(5)
        root.addWidget(_make_gold_rule())
        root.addSpacing(3)

        # --- tabs: CAPS categories on a common hairline ----------------
        tabs = QHBoxLayout()
        tabs.setContentsMargins(0, 0, 0, 0)
        tabs.setSpacing(4)
        for key, label in INVENTORY_TABS:
            b = QPushButton(theme.caps(label))
            b.setObjectName("tab")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setProperty("active", key == self._tab)
            b.clicked.connect(lambda _=False, k=key: self.set_tab(k))
            self._tab_buttons[key] = b
            tabs.addWidget(b)
        tabs.addStretch(1)
        root.addLayout(tabs)
        tabs_line = QFrame()
        tabs_line.setFixedHeight(1)
        tabs_line.setStyleSheet(f"background: {theme.BORDER}; border: none;")
        root.addWidget(tabs_line)
        root.addSpacing(12)

        # --- toolbar: search | sort | view size -------------------------
        bar = QHBoxLayout()
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(8)
        self._search = QLineEdit()
        self._search.setObjectName("search")
        self._search.setPlaceholderText("Поиск по названию…")
        self._search.setClearButtonEnabled(True)
        self._search.setMinimumWidth(170)
        self._search.setMaximumWidth(320)
        self._search.setFixedHeight(34)
        self._search.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._search.textChanged.connect(self._on_search)
        # stretch 5 so the search really grows up to its 320 px cap on wide windows
        # (with factor 1 QBoxLayout gives most of the slack to the trailing spacer)
        bar.addWidget(self._search, 5)
        self._sort_box = QComboBox()
        self._sort_box.setObjectName("sort")
        self._sort_box.setFixedHeight(32)
        self._sort_box.setFixedWidth(206)  # «ПО ВЫГОДЕ (ДУК./ПЛ.)» + шеврон, без «прыжков» тулбара
        for key, label in self._sort_options():
            self._sort_box.addItem(label, key)
        _force_caps(self._sort_box)  # items stay «По количеству» (tests), shown CAPS
        self._sort_box.currentIndexChanged.connect(self._on_sort)
        bar.addWidget(self._sort_box)
        bar.addStretch(1)
        self._size_caption = QLabel("Вид:")
        self._size_caption.setObjectName("tileCaption")
        bar.addWidget(self._size_caption, 0, Qt.AlignmentFlag.AlignVCenter)
        self._size_sel = SizeSelector(self._size)
        self._size_sel.changed.connect(self._on_size)
        bar.addWidget(self._size_sel)
        root.addLayout(bar)
        root.addSpacing(8)

        # --- meta: «ПОКАЗАНО N ИЗ M · ПРАЙМ ХЛАМ» (CAPS) ----------------
        meta = QHBoxLayout()
        meta.setContentsMargins(0, 0, 0, 0)
        meta.setSpacing(8)
        self._count_label = QLabel("")
        self._count_label.setStyleSheet(
            f"color: {theme.TEXT_DIM}; font-family: {theme.STACK_CAPS}; font-size: 11px;"
            " font-weight: 600; letter-spacing: 1.1px; background: transparent;"
        )
        _force_caps(self._count_label)  # .text() stays sentence-case (tests assert substrings)
        meta.addWidget(self._count_label)
        # 0.8.0 r2 (S5): explain the green ratio values — shown in the default sort only
        # (with «По выгоде» the threshold slider right above is the explanation).
        self._legend_ratio = QLabel("")
        self._legend_ratio.setStyleSheet(
            f"color: {theme.TEXT_MUTED}; font-family: {theme.STACK_CAPS}; font-size: 10.5px;"
            " font-weight: 600; letter-spacing: 1.0px; background: transparent;"
        )
        _force_caps(self._legend_ratio)
        self._legend_ratio.setToolTip(
            "Зелёным показана выгода не ниже порога: сколько дукатов ты получишь за 1 платину.\n"
            "Порог меняется в сортировке «По выгоде (дук./пл.)»."
        )
        meta.addWidget(self._legend_ratio)
        meta.addStretch(1)
        # 0.8.0 r2 (nit): «ТОЛЬКО ПРОДАВАЕМОЕ» filters the list → sits in the counter row,
        # not under the CTA in the rail.
        self._chk_sellable = QCheckBox(theme.caps("Только продаваемое"))
        self._chk_sellable.setObjectName("chkSellable")
        self._chk_sellable.setCursor(Qt.CursorShape.PointingHandCursor)
        self._chk_sellable.setToolTip(
            "Скрыть предметы, которые уже выставлены на Warframe.Market или недоступны для продажи"
        )
        self._chk_sellable.setStyleSheet(
            f"QCheckBox#chkSellable {{ color: {theme.TEXT_DIM}; font-family: {theme.STACK_CAPS};"
            " font-size: 11px; font-weight: 600; letter-spacing: 1.0px; background: transparent; }"
            f"QCheckBox#chkSellable:hover {{ color: {theme.TEXT}; }}"
        )
        self._chk_sellable.toggled.connect(self._on_only_sellable)
        meta.addWidget(self._chk_sellable)
        root.addLayout(meta)
        root.addSpacing(6)

        # ducat efficiency filter (0.3.8) — only on «Прайм хлам»:
        # show items whose ducats-per-platinum ratio is >= threshold (default 10 = community benchmark).
        self._ratio_bar = QWidget()
        self._ratio_bar.setObjectName("page")
        rb = QHBoxLayout(self._ratio_bar)
        rb.setContentsMargins(0, 0, 0, 0)
        rb.setSpacing(8)
        rlab = QLabel(theme.caps("Дукаты за платину:"))
        rlab.setStyleSheet(_caps_qss(theme.GOLD, 11, 1.1))
        rlab.setToolTip(
            "Выгода: сколько дукатов ты получаешь за 1 платину, которую мог бы выручить продажей.\n"
            "Всё, что ниже порога, выгоднее продать за платину.\n"
            "Фильтр и ползунок работают только в сортировке «По выгоде (дук./пл.)»."
        )
        rb.addWidget(rlab)
        self._ratio_slider = QSlider(Qt.Orientation.Horizontal)
        self._ratio_slider.setRange(0, 100)
        self._ratio_slider.setValue(self._ratio_pos(self._min_ratio))
        self._ratio_slider.setFixedWidth(200)
        self._ratio_slider.setToolTip(
            "Порог выгодности: дукатов за 1 платину (1..100). Шкала логарифмическая — около 10 "
            "шаг точнее; точное значение можно ввести в поле справа. Ориентир сообщества — 10."
        )
        rb.addWidget(self._ratio_slider)
        ge = QLabel("≥")
        ge.setStyleSheet(f"color: {theme.TEXT_DIM}; font-size: 12px; background: transparent;")
        rb.addWidget(ge)
        self._ratio_spin = QSpinBox()
        self._ratio_spin.setRange(1, 100)
        self._ratio_spin.setValue(self._min_ratio)
        self._ratio_spin.setFixedWidth(62)
        self._ratio_spin.setToolTip("Точное значение порога: 1..100 дукатов за 1 платину.")
        rb.addWidget(self._ratio_spin)
        unit = QLabel("дук./пл.")
        unit.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 11.5px; background: transparent;")
        rb.addWidget(unit)
        self._ratio_default_btn = QPushButton(theme.caps("Ориентир: 10"))
        self._ratio_default_btn.setObjectName("chip")
        self._ratio_default_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._ratio_default_btn.setToolTip(
            "10 дукатов за 1 платину — ориентир сообщества: WFinfo (10:1), "
            "WarframeRelics Ducat Calculator (default 10), iGuideSmart (≥10 — в дукаты).\n"
            "Нажми, чтобы вернуть порог 10."
        )
        self._ratio_default_btn.clicked.connect(lambda: self._apply_ratio(10))
        rb.addWidget(self._ratio_default_btn)
        rb.addStretch(1)
        root.addWidget(self._ratio_bar)
        self._ratio_bar.setVisible(self._ratio_sort_active())
        self._ratio_slider.valueChanged.connect(self._on_ratio_slider)
        self._ratio_spin.valueChanged.connect(self._on_ratio_spin)
        root.addSpacing(8)

        # --- content: list/grid (left) + selection rail (right) ---------
        content = QHBoxLayout()
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(16)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        holder = QWidget()
        holder.setObjectName("page")
        self._list_layout = QVBoxLayout(holder)
        self._list_layout.setContentsMargins(0, 0, 8, 0)
        self._list_layout.setSpacing(0)
        self._list_layout.addStretch(1)
        self._scroll.setWidget(holder)
        self._scroll.verticalScrollBar().valueChanged.connect(self._on_list_scrolled)
        content.addWidget(self._scroll, 1)
        content.addWidget(self._build_rail(), 0)
        root.addLayout(content, 1)

    def _build_rail(self) -> QFrame:
        """Right-hand selection rail (ANALYSIS §5.3 / Б1): «ВЫБРАНО» list, «ВСЕГО», CTA.

        The rail is always visible (like ref5); ``_sel_bar`` inside it is the old
        selection block (test hook) that switches between the empty state (watermark +
        hint, W5) and the selected-items summary.  Uses ``chrome.ChamferPanel`` when
        available (chamfered gold frame), else the plain ``#rail``.
        """
        rail: Optional[QFrame] = None
        try:
            from .chrome import ChamferPanel

            rail = ChamferPanel()
            rail.setFixedWidth(int(theme.RAIL_W))
        except Exception:  # noqa: BLE001
            rail = None
        if rail is None:
            rail = QFrame()
            rail.setObjectName("rail")
            rail.setFixedWidth(int(theme.RAIL_W))
        lay = QVBoxLayout(rail)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(0)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(7)
        dot = QFrame()
        dot.setFixedSize(5, 5)
        dot.setStyleSheet(f"background: {theme.GOLD}; border: none;")
        head.addWidget(dot, 0, Qt.AlignmentFlag.AlignVCenter)
        cap = QLabel(theme.caps("Выбрано"))
        cap.setStyleSheet(_caps_qss(theme.GOLD, 11.5, 1.3))
        head.addWidget(cap, 0, Qt.AlignmentFlag.AlignVCenter)
        head.addStretch(1)
        lay.addLayout(head)
        lay.addSpacing(10)

        # empty state (W5): large translucent brand watermark + CAPS heading + hint.
        self._sel_empty = QWidget()
        ev = QVBoxLayout(self._sel_empty)
        ev.setContentsMargins(2, 26, 2, 0)
        ev.setSpacing(6)
        wm = QLabel()
        wm.setPixmap(_watermark_pixmap(108, 0.09))
        wm.setFixedSize(108, 108)
        wm.setAlignment(Qt.AlignmentFlag.AlignCenter)
        wm.setStyleSheet("background: transparent; border: none;")
        wm.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        ev.addWidget(wm, 0, Qt.AlignmentFlag.AlignHCenter)
        ev.addSpacing(10)
        empty_title = QLabel(theme.caps("Выберите предметы для продажи"))
        empty_title.setWordWrap(True)
        empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_title.setStyleSheet(_caps_qss(theme.GOLD, 11.5, 1.0))
        ev.addWidget(empty_title)
        empty_hint = QLabel("Отметьте строки или плитки слева")
        empty_hint.setWordWrap(True)
        empty_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_hint.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 11.5px; background: transparent;")
        ev.addWidget(empty_hint)
        lay.addWidget(self._sel_empty)

        # selected summary (hidden while nothing is selected)
        self._sel_bar = QWidget()
        self._sel_bar.setObjectName("railSel")
        sb = QVBoxLayout(self._sel_bar)
        sb.setContentsMargins(0, 0, 0, 0)
        sb.setSpacing(0)
        # W12: «2 ПОЗИЦИИ · 4 ШТ.» (how many stacks · how many copies), not «2 (4 всего)».
        # Own line under «ВЫБРАНО» so long counts never squeeze the rail header.
        self._sel_label = QLabel("")
        self._sel_label.setStyleSheet(_caps_qss(theme.TEXT, 11.5, 1.1))
        _force_caps(self._sel_label)
        self._sel_label.setToolTip("Сколько позиций (стеков) выбрано и сколько всего штук к продаже")
        sb.addWidget(self._sel_label)
        sb.addSpacing(6)
        self._sel_items = QWidget()
        self._sel_items.setObjectName("railSelItems")
        self._sel_items_layout = QVBoxLayout(self._sel_items)
        self._sel_items_layout.setContentsMargins(0, 0, 0, 0)
        self._sel_items_layout.setSpacing(0)
        sb.addWidget(self._sel_items)
        self._sel_more = QLabel("")
        self._sel_more.setStyleSheet(
            f"color: {theme.TEXT_MUTED}; font-size: 11px; background: transparent;"
        )
        self._sel_more.setVisible(False)
        sb.addWidget(self._sel_more)
        sb.addSpacing(6)
        sep = QFrame()
        sep.setFixedHeight(1)
        sep.setStyleSheet(f"background: {theme.BORDER_SOFT}; border: none;")
        sb.addWidget(sep)
        sb.addSpacing(8)
        total_row = QHBoxLayout()
        total_row.setContentsMargins(0, 0, 0, 0)
        total_row.setSpacing(6)
        total_cap = QLabel(theme.caps("Всего"))
        total_cap.setStyleSheet(_caps_qss(theme.TEXT, 11.5, 1.2))
        total_row.addWidget(total_cap, 0, Qt.AlignmentFlag.AlignBottom)
        total_row.addStretch(1)
        self._sel_icon = QLabel()
        try:
            pm = self._currency_pm("platinum", 16)
            if pm is not None and not pm.isNull():
                self._sel_icon.setPixmap(pm)
        except Exception:  # noqa: BLE001
            pass
        self._sel_icon.setStyleSheet("background: transparent; border: none;")
        self._sel_icon.setToolTip("Платина · ≈ — оценка по типичным ценам Warframe.Market")
        self._sel_total = QLabel("≈ —")
        self._sel_total.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._sel_total.setToolTip(
            "≈ — оценка по типичным ценам Warframe.Market; фактическая продажа может отличаться"
        )
        self._style_sel_total("≈ —")
        total_row.addWidget(self._sel_total, 0, Qt.AlignmentFlag.AlignVCenter)
        total_row.addWidget(self._sel_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        sb.addLayout(total_row)
        # S5: «≈» is explained right under the sum (and in the tooltip)
        self._sel_approx = QLabel("≈ — оценка по типичным ценам Warframe.Market")
        self._sel_approx.setWordWrap(True)
        self._sel_approx.setStyleSheet(
            f"color: {theme.TEXT_MUTED}; font-size: 10.5px; background: transparent;"
        )
        self._sel_approx.setToolTip(
            "≈ — оценка по типичным ценам Warframe.Market; фактическая продажа может отличаться"
        )
        sb.addSpacing(2)
        sb.addWidget(self._sel_approx)
        lay.addWidget(self._sel_bar)
        self._sel_bar.setVisible(False)
        lay.addStretch(1)

        # footer: CTA (primary/cta) + ghost clear.  «ТОЛЬКО ПРОДАВАЕМОЕ» lives in the
        # counter row (it filters the list, not the selection).
        self._btn_sell_selected = QPushButton("Продать")
        self._btn_sell_selected.setObjectName("primary")
        self._btn_sell_selected.setProperty("cta", True)
        _force_caps(self._btn_sell_selected)
        self._btn_sell_selected.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_sell_selected.setToolTip("Выставить выбранные предметы на Warframe.Market")
        self._btn_sell_selected.clicked.connect(self._on_sell_selected)
        self._btn_sell_selected.setEnabled(False)
        self._btn_sell_selected.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        lay.addWidget(self._btn_sell_selected)
        lay.addSpacing(6)
        self._btn_clear_sel = QPushButton(theme.caps("Снять выделение"))
        self._btn_clear_sel.setObjectName("ghost")
        self._btn_clear_sel.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_clear_sel.clicked.connect(self._clear_selection)
        self._btn_clear_sel.setEnabled(False)
        lay.addWidget(self._btn_clear_sel, 0, Qt.AlignmentFlag.AlignHCenter)
        return rail

    def _style_sel_total(self, text: str) -> None:
        """«≈ 17» — 22 px Fira 600 GOLD_BRIGHT (tabular); the «(без цены: N)» note shrinks."""
        big = "(" not in (text or "")
        size = 22 if big else 12.5
        try:
            self._sel_total.setFont(theme.tabular_font(size, 600))
        except Exception:  # noqa: BLE001
            pass
        self._sel_total.setStyleSheet(
            f"color: {theme.GOLD_BRIGHT}; font-size: {size}px; font-weight: 600; background: transparent;"
        )

    @staticmethod
    def _dim_label(text: str) -> QLabel:
        lab = QLabel(text)
        lab.setObjectName("field")
        return lab

    # ------------------------------------------------------------------ listed on Warframe.Market (0.4.1)
    def sync_account(self, state: Optional[dict[str, Any]] = None) -> None:
        """0.4.1: reload own-order marks (Warframe.Market logo) for the inventory.

        The «Мои ордера» button is always visible (it opens the Market page: login
        when needed, then the «Мои ордера» tab); the count is shown when logged in.
        Marks are shown only in «Прайм хлам» so far.
        """
        if state is None:
            fn = getattr(self._controller, "market_account_status", None)
            try:
                state = dict(fn() or {}) if callable(fn) else {}
            except Exception:
                state = {}
        self._account_logged = bool(state.get("logged_in"))
        count = int(state.get("orders") or 0)
        btn = getattr(self, "_btn_my_orders", None)
        if btn is not None:
            btn.setText(f"Мои ордера ({count})" if count else "Мои ордера")
            btn.setVisible(True)
        self._load_orders()
        self._rebuild()

    def _load_orders(self) -> None:
        self._orders_map = {}
        if not self._account_logged:
            return
        fn = getattr(self._controller, "my_sell_orders_by_item", None)
        if callable(fn):
            try:
                self._orders_map = dict(fn() or {})
            except Exception:
                self._orders_map = {}

    def _listed_order(self, row: dict[str, Any]) -> Optional[dict[str, Any]]:
        """0.4.1: my VISIBLE sell order for this row (only «Прайм хлам» so far)."""
        if self._tab != "prime":
            return None
        order = self._orders_map.get(str(row.get("id") or ""))
        if not isinstance(order, dict) or order.get("visible") is False:
            return None
        return order

    def _wfm_mark(self, row: dict[str, Any]) -> Optional[QLabel]:
        """0.4.1: the Warframe.Market logo mark on an item listed for sale.

        The row/card itself is highlighted (QSS ``[listed="true"]``); the mark is a flat
        ``#badge[tone=listed]`` chip carrying the WFM logo (pixmap kept — tests check it),
        its tooltip shows the order details.
        """
        order = self._listed_order(row)
        if order is None:
            return None
        try:
            price = int(order.get("platinum") or 0)
        except (TypeError, ValueError):
            price = 0
        try:
            qty = int(order.get("quantity") or 0)
        except (TypeError, ValueError):
            qty = 0
        mark = QLabel()
        pm = wfm_logo_pixmap(16)
        if not pm.isNull():
            mark.setPixmap(pm)
        else:
            mark.setText("WFM")
        mark.setObjectName("badge")
        mark.setProperty("tone", "listed")
        mark.setFixedHeight(18)
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mark.setToolTip(
            f"Выставлено на Warframe.Market: продажа {price} пл. ×{qty} шт.\n"
            "Подробности — вкладка «Warframe.Market» → «Мои ордера»."
        )
        return mark

    # ------------------------------------------------------------------ selection & sell (0.4.6)
    @staticmethod
    def _row_key(row: dict[str, Any]) -> str:
        """0.8.3: identity of a row/cell — the cell ``key`` (``id:rank``) or the item id.

        Non-arcane tabs never set ``key`` → ``id`` (old behaviour, old tests).
        """
        return str(row.get("key") or row.get("id") or "")

    @staticmethod
    def _plural(n: int, one: str, few: str, many: str) -> str:
        n = abs(int(n))
        if n % 10 == 1 and n % 100 != 11:
            return one
        if 2 <= n % 10 <= 4 and not (12 <= n % 100 <= 14):
            return few
        return many

    @staticmethod
    def _rank_unknown(row: dict[str, Any]) -> bool:
        """True when a LedgerX upgrade row/cell has no known rank breakdown.

        Applies to every rank-relevant tab (arcanes AND mods), not only to the
        arcane-cell UI: such a row has no price, is not selectable/sellable and
        is never prefetched as a rank-0 item.
        """
        if row.get("ranks_known") is False:
            return True
        if "ranks_known" in row:
            return row.get("rank") is None
        return "rank" in row and row.get("rank") is None

    @staticmethod
    def _has_stock(row: dict[str, Any]) -> bool:
        """True when the row has at least one copy available for sale.

        A LedgerX arcane cell with unknown ranks (``ranks_known=False`` /
        ``rank=None``) is NOT sellable — it must never be treated as rank 0.
        """
        if InventoryPage._rank_unknown(row):
            return False
        try:
            count = row["count"] if "count" in row else 1
            return int(count) > 0
        except (TypeError, ValueError, KeyError):
            return False

    def _set_widget_selected(self, iid: str, mark: bool) -> None:
        mark = bool(mark)
        for w in self._item_widgets.get(iid, []):
            try:
                w.setProperty("selected", mark)
                w.style().unpolish(w)
                w.style().polish(w)
            except Exception:  # noqa: BLE001
                pass
        # 0.8.0: the square selection mark + the name colour follow the state
        for m in self._check_marks.get(iid, []):
            try:
                m.set_checked(mark)
            except Exception:  # noqa: BLE001
                pass
        for name, base in self._name_labels.get(iid, []):
            try:
                if isinstance(name, _ElidedLabel):
                    name.set_color(theme.GOLD_BRIGHT if mark else base)
                else:
                    name.setStyleSheet(
                        f"color: {theme.GOLD_BRIGHT if mark else base};"
                        " font-family: Fira Sans; font-size: 12px; font-weight: 500; background: transparent;"
                    )
            except Exception:  # noqa: BLE001
                pass

    def _on_item_clicked(self, row: dict[str, Any]) -> None:
        """0.4.6: click on a row/card toggles it in the sell selection.

        0.4.7: an item already listed on Warframe.Market (WFM mark + highlight) can
        NOT be selected — it is changed / hidden / removed in «Мои ордера».
        0.8.3: selection identity is ``_row_key`` (``id:rank`` for arcane cells).
        """
        key = self._row_key(row)
        if not key:
            return
        if not self._has_stock(row):
            return
        if self._listed_order(row) is not None:
            if key in self._selected:
                self._selected.discard(key)
                self._set_widget_selected(key, False)
                self._update_selection_bar()
            return
        if key in self._selected:
            self._selected.discard(key)
        else:
            self._selected.add(key)
        self._set_widget_selected(key, key in self._selected)
        self._update_selection_bar()

    def _clear_selection(self) -> None:
        if not self._selected:
            return
        self._selected.clear()
        for iid in list(self._item_widgets):
            self._set_widget_selected(iid, False)
        self._update_selection_bar()

    def _selected_rows(self) -> list[dict[str, Any]]:
        if not self._selected:
            return []
        # 0.4.7: listed items are never part of the selection
        return [
            r
            for r in self._all_rows
            if self._row_key(r) in self._selected
            and self._listed_order(r) is None
            and self._has_stock(r)
        ]

    def _update_selection_bar(self) -> None:
        """Selection rail: «ВЫБРАНО  N ПОЗИЦИЙ · M ШТ.» + per-item list + «ВСЕГО» + CTA.

        0.4.7: no item count on the button (it was shown twice); the total is followed by
        the platinum icon instead of «пл.»; items that became listed are dropped.
        Test hooks: ``_sel_bar`` (hidden ↔ shown), ``_sel_label`` / ``_sel_total`` text,
        ``_sel_icon``, ``_size_sel`` / ``_size_caption`` (hidden while selecting).
        NB (round 2, W12): ``_sel_label`` now holds «2 позиции · 4 шт.» instead of
        «Выбрано 2 (4 всего)» — tests :996/:1003/:1051 pinned the old wording and
        need the new strings.
        """
        rows = self._selected_rows()
        alive = {self._row_key(r) for r in rows}
        dropped = self._selected - alive
        if dropped:
            self._selected = {i for i in self._selected if i in alive}
            for iid in dropped:
                self._set_widget_selected(iid, False)
        if not rows:
            try:
                self._sel_label.setText("")
                self._sel_bar.setVisible(False)
                self._sel_empty.setVisible(True)
                self._fill_rail_items([])
                self._btn_sell_selected.setEnabled(False)
                self._btn_clear_sel.setEnabled(False)
                self._size_caption.setVisible(True)
                self._size_sel.setVisible(True)
            except Exception:  # noqa: BLE001
                pass
            return
        total = 0.0
        unknown = 0
        units: list[Optional[float]] = []
        rounds: list[tuple[float, float]] = []
        for r in rows:
            # 0.8.3 r2 (MF3): the rail total uses the same half-up per-unit price that
            # goes to Warframe.Market (7,5 → 8), so «≈ ВСЕГО» == BatchSellDialog total.
            unit = self._sell_unit(r)
            display = self._cell_unit(r)  # exact price shown in the list/tile
            cnt = int(r.get("count") or 1)
            units.append(unit)
            if unit is None:
                unknown += 1
                continue
            if display is not None and abs(float(unit) - float(display)) > 1e-9:
                pair = (float(display), float(unit))
                if pair not in rounds:
                    rounds.append(pair)
            total += float(unit) * cnt
        n = len(rows)
        copies = sum(max(1, int(r.get("count") or 1)) for r in rows)
        # W12: «2 позиции · 4 шт.» — stacks (positions) vs copies, no ambiguous «всего»
        self._sel_label.setText(f"{n} {self._plural(n, 'позиция', 'позиции', 'позиций')} · {copies} шт.")
        if total > 0:
            txt = f"≈ {int(round(total))}"
            if unknown:
                txt += f" (без цены: {unknown})"
        else:
            txt = "≈ —"
        self._sel_total.setText(txt)
        tip = self._SEL_TIP_BASE
        if rounds:
            tip += " · " + "; ".join(
                f"{self._fmt_platinum(d)} → {self._fmt_platinum(s)} при продаже (округление)"
                for d, s in rounds[:3]
            )
        try:
            self._sel_total.setToolTip(tip)
            self._sel_approx.setToolTip(tip)
        except Exception:  # noqa: BLE001
            pass
        try:
            self._style_sel_total(txt)
            self._sel_icon.setVisible(total > 0)
        except Exception:  # noqa: BLE001
            pass
        try:
            self._sel_bar.setVisible(True)
            self._sel_empty.setVisible(False)
            self._fill_rail_items(rows, units)
            self._btn_sell_selected.setEnabled(True)
            self._btn_clear_sel.setEnabled(True)
            self._size_caption.setVisible(False)
            self._size_sel.setVisible(False)
        except Exception:  # noqa: BLE001
            pass

    #: How many selected stacks the rail lists inline (rest → «+ ещё N»).
    _RAIL_ITEMS_MAX = 4

    def _fill_rail_items(
        self, rows: list[dict[str, Any]], units: Optional[list[Optional[float]]] = None
    ) -> None:
        """Rebuild the «selected» mini-list in the rail.

        W12: a name is never cut mid-word — it wraps to up to 2 lines (full text in the
        tooltip) and ×qty / sum sit on the second line.  Up to 4 stacks inline, then
        «+ ещё N» (the rail is 200 px wide, so a 2-line row is ~40–54 px tall).
        """
        lay = getattr(self, "_sel_items_layout", None)
        if lay is None:
            return
        while lay.count():
            item = lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        if not rows:
            self._sel_more.setVisible(False)
            self._sel_more.setText("")
            return
        if units is None:
            units = [self._sell_unit(r) for r in rows]
        limit = int(self._RAIL_ITEMS_MAX)
        for r, unit in list(zip(rows, units))[:limit]:
            name = str(r.get("ru_name") or "—")
            cnt = max(1, int(r.get("count") or 1))
            short = self._cell_short(r)  # 0.8.3: «макс. · 5 ур.» / «4 ур.» / «0 ур.» / ""
            est = self._cell_estimated(r)  # MF2: estimates get «≈» in the rail too
            display = self._cell_unit(r)  # exact unit for the rounding note
            cnt_text = f"×{cnt}" + (f" · {short}" if short else "")
            row_w = QWidget()
            row_w.setObjectName("railSelRow")
            v = QVBoxLayout(row_w)
            v.setContentsMargins(0, 4, 0, 4)
            v.setSpacing(1)
            nm = QLabel(_wrap_elide(name, 196, 12, 400, 2))
            nm.setToolTip(name)
            nm.setStyleSheet(
                f"color: {theme.TEXT}; font-family: {theme.STACK_BODY}; font-size: 11.5px;"
                " font-weight: 400; background: transparent;"
            )
            v.addWidget(nm)
            h = QHBoxLayout()
            h.setContentsMargins(0, 0, 0, 0)
            h.setSpacing(6)
            c = QLabel(cnt_text)
            c.setStyleSheet(
                f"color: {theme.TEXT_MUTED}; font-size: 11px; font-weight: 500; background: transparent;"
            )
            h.addWidget(c, 0, Qt.AlignmentFlag.AlignVCenter)
            h.addStretch(1)
            p_txt = (
                "—"
                if unit is None
                else (("≈ " if est else "") + f"{int(round(float(unit) * cnt))} пл.")
            )
            p = QLabel(p_txt)
            p.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            p.setStyleSheet(
                f"color: {theme.GOLD if unit is not None else theme.TEXT_MUTED};"
                " font-size: 11.5px; font-weight: 600; background: transparent;"
            )
            try:
                p.setFont(theme.tabular_font(11.5, 600))
            except Exception:  # noqa: BLE001
                pass
            h.addWidget(p, 0, Qt.AlignmentFlag.AlignVCenter)
            v.addLayout(h)
            round_note = ""
            if (
                unit is not None
                and display is not None
                and abs(float(unit) - float(display)) > 1e-9
            ):
                round_note = (
                    f" · {self._fmt_platinum(display)} → {self._fmt_platinum(unit)}"
                    " при продаже (округление)"
                )
            row_w.setToolTip(
                f"{name} · {cnt_text}"
                + ("" if unit is None else f" · {p_txt} за позицию")
                + round_note
            )
            lay.addWidget(row_w)
        more = len(rows) - limit
        if more > 0:
            self._sel_more.setText(f"+ ещё {more}")
            self._sel_more.setVisible(True)
        else:
            self._sel_more.setVisible(False)
            self._sel_more.setText("")

    def _on_batch_done(self, results: Any) -> None:
        """After a bulk sell: successfully listed items leave the selection (by cell key)."""
        try:
            ok_keys = {
                str(r.get("key") or r.get("item_id") or "")
                for r in (results or [])
                if isinstance(r, dict) and r.get("ok")
            }
        except Exception:  # noqa: BLE001
            return
        if not ok_keys or not self._selected:
            return
        self._selected -= ok_keys
        for key in ok_keys:
            self._set_widget_selected(key, False)  # sold lots leave the selection visually too
        self._update_selection_bar()

    def _on_sell_selected(self) -> None:
        """«Продать»: always BatchSellDialog; 0.8.3 sends arcane cells (key/rank/per_trade)."""
        rows = self._selected_rows()
        if not rows:
            return
        state: dict[str, Any] = {}
        fn = getattr(self._controller, "market_account_status", None)
        if callable(fn):
            try:
                state = dict(fn() or {})
            except Exception:  # noqa: BLE001
                state = {}
        if not state.get("logged_in"):
            self.my_orders_requested.emit()  # → страница Warframe.Market (вход)
            return
        try:
            # 0.4.7: «Продать» always opens the «Вы хотите продать N предметов…» dialog
            # (1 selected item too); the per-item editor stays in «Мои ордера → Изменить».
            from .batch_sell_dialog import BatchSellDialog

            arcanes = self._tab == "arcanes"
            mods = self._tab == "mods"
            items = []
            for r in rows:
                try:
                    cnt = int(r.get("count") or 0)
                except (TypeError, ValueError):
                    cnt = 0
                if cnt <= 0:
                    continue  # pending-only blueprint / stale zero row: never sellable
                if self._rank_unknown(r):
                    continue  # unknown rank (arcanes or mods): no price / no sale as rank 0
                # Exact-rank upgrade cells: all arcanes, and LedgerX mods (their rows
                # were expanded by arcane_cells; an AlecaFrame archive mod has no
                # ranks/is_maxed and therefore keeps the old aggregate sale).
                rank_cell = bool(
                    r.get("rank") is not None
                    and (arcanes or (mods and "is_maxed" in r and bool(r.get("ranks"))))
                )
                unit = self._cell_unit(r)
                if rank_cell:
                    price = _round_platinum(unit)  # half-up integer for the WFM order
                else:
                    price = int(round(unit)) if unit else None  # non-arcanes: unchanged
                item: dict[str, Any] = {
                    "item_id": str(r.get("id") or ""),
                    "name": str(r.get("ru_name") or ""),
                    "count": cnt,
                    "price": price,
                    "icon": preferred_icon_path(r),
                }
                if rank_cell:
                    rank = int(r["rank"])
                    item.update(
                        {
                            "key": self._row_key(r),
                            "rank": rank,
                            "per_trade": 1,
                            "is_maxed": bool(r.get("is_maxed")),
                            "rank_label": self._cell_short(r) or f"{rank} ур.",
                            # mod quotes are item-level (not rank-aware): the dialog
                            # must refresh them via the plain unit, unlike arcane ranks.
                            "quote_ranked": not mods,
                            # 0.8.3 r2 (UX-5): exact per-piece unit (7,5 / 112,5) and the
                            # estimate flag — BatchSellDialog shows «≈ 30 (оценка)» and
                            # «7,5 → 8 при продаже» instead of guessing from `price`.
                            "unit": unit,
                            "is_estimated": self._cell_estimated(r),
                        }
                    )
                items.append(item)
            try:
                dlg = BatchSellDialog(
                    self._controller,
                    items,
                    parent=self.window(),
                    kicker=dict(INVENTORY_TABS).get(self._tab, "Прайм хлам"),
                )
            except TypeError:
                # 0.8.3 dialog not saved yet (no ``kicker=`` kwarg) — stay usable
                dlg = BatchSellDialog(self._controller, items, parent=self.window())
            dlg.show()
            dlg.raise_()
            dlg.activateWindow()
            self._batch_dialog = dlg
        except Exception:  # noqa: BLE001 - dialogs are optional UI
            self._batch_dialog = None

    # ------------------------------------------------------------------ sizing
    def _on_size(self, key: str) -> None:
        self._size = normalize_size(key)
        try:
            fn = getattr(self._controller, "set_item_view_size", None)
            if callable(fn):
                fn(self._size)
            elif getattr(self._controller, "config", None) is not None:
                self._controller.config.item_view_size = self._size
        except Exception:
            pass
        self._rebuild()

    def sync_size(self) -> None:
        """Pick up a size change made on another page (and rebuild only if needed)."""
        want = normalize_size(getattr(getattr(self._controller, "config", None), "item_view_size", self._size))
        if want != self._size:
            self._size = want
            self._size_sel.set_value(want, emit=False)
            self._rebuild()

    def _icon_px(self) -> int:
        # 0.8.0 r2 (design Б1): bigger item art in tiles — medium 46→56, large 64→72.
        # Local mapping on purpose: SIZE_ICON is shared with the relics page.
        return int(_TILE_ICON_PX.get(self._size, SIZE_ICON.get(self._size, 30)))

    # ------------------------------------------------------------------ responsive columns
    def _viewport_width(self) -> int:
        try:
            w = int(self._scroll.viewport().width())
        except Exception:
            w = 0
        if w < 50:
            w = max(0, int(self.width()) - 64)
        return w

    def _grid_columns(self, vw: int) -> int:
        """0.4.4: how many cards really fit at this viewport width.

        The old heuristic used hard-coded card widths (268/300 px), but a real
        card's minimum width is larger (icon + name + marks + price + «Продать»).
        So we measure ``minimumSizeHint()`` of the cards themselves in ``_rebuild``
        and reuse that number here when the window is resized.
        """
        base = int(SIZE_COLUMNS.get(self._size, 1))
        if base <= 1 or vw <= 0:
            return max(1, base)
        need = int(getattr(self, "_grid_need", 0) or 0)
        if need <= 0:
            return columns_for(self._size, vw)
        gap = 10
        return max(1, min(base, int((vw + gap) // (need + gap))))

    def _on_view_resize(self) -> None:
        if not self.isVisible():
            return
        if self._size == "small":
            # 0.8.3 r2 (MF1): the arcane list switches between compact/normal columns
            if self._tab == "arcanes":
                try:
                    want = 0 < self._viewport_width() < _NARROW_VW
                except Exception:  # noqa: BLE001
                    want = False
                if want != self._narrow:
                    self._rebuild()
            return
        want = self._grid_columns(self._viewport_width())
        if want != self._cols:
            self._rebuild()

    def resizeEvent(self, ev: Any) -> None:  # noqa: N802
        super().resizeEvent(ev)
        try:
            if self._size != "small" or self._tab == "arcanes":
                self._resize_timer.start()
        except Exception:
            pass

    # ------------------------------------------------------------------ data
    @staticmethod
    def _expand_mod_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """LedgerX mod rows → exact-rank cells; AlecaFrame archive rows stay aggregate.

        ``inventory_rows("mods", mode="ledgerx")`` attaches ``ranks``/``rank`` to every
        mod (known buckets, or ``ranks_known=False`` with ``rank=None``).  Archive rows
        never have ``ranks`` and keep their old rank-less contract — no fake rank 0.
        """
        out: list[dict[str, Any]] = []
        for row in rows or []:
            if "is_maxed" in row:
                out.append(row)
            elif "ranks" in row:
                out.extend(arcane_cells([row]))
            else:
                out.append(row)
        return out

    def reload(self) -> None:
        market = getattr(self._controller, "market", None)
        if market is not None and hasattr(market, "warm_cache_from_store"):
            try:
                market.warm_cache_from_store()
            except Exception:
                pass
        self._selected.clear()  # 0.4.6: selection does not survive tab switch / reload
        try:
            # 0.6.0: in LedgerX mode the table reads the live ledger read-model,
            # never the stale AlecaFrame/import archive in ``inventory_*``.
            mode_fn = getattr(self._controller, "inventory_mode", None)
            mode = str(mode_fn() if callable(mode_fn) else "alecaframe") or "alecaframe"
            rows = inventory_rows(self._controller.db, self._tab, mode=mode)
            if self._tab == "arcanes":
                rows = arcane_cells(rows)  # 0.8.3: aggregated item rows → (item, rank) cells
            elif self._tab == "mods":
                rows = self._expand_mod_rows(rows)
            self._all_rows = rows
        except Exception:
            self._all_rows = []
        self._rebuild()
        self._stale = False
        self._update_price_refresh_button()
        self._update_stack_reconcile_button()
        self._update_upgrade_reconcile_button()
        self._update_equip_reconcile_button()
        self._update_profile_reconcile_button()
        self._update_foundry_reconcile_button()
        self._update_ocr_monitor_label()

    # ------------------------------------------------------------------ OCR monitor (stage 19B)
    def _on_ocr_monitor_changed(self) -> None:
        self._update_ocr_monitor_label()

    @staticmethod
    def _ocr_monitor_label_text(status: dict[str, Any]) -> str:
        prefix = "OCR-реликвии" if str(status.get("kind") or "") == "relic" else "OCR-инвентарь"
        try:
            new_count = int(status.get("new_count") or 0)
        except (TypeError, ValueError):
            new_count = 0
        try:
            unknown_count = max(0, int(status.get("unknown_count") or 0))
        except (TypeError, ValueError):
            unknown_count = 0
        if str(status.get("kind") or "") == "relic" and bool(status.get("active")):
            unknown_count = 0  # hide stack-only tips only while a relic screen is active
        if bool(status.get("active")):
            text = f"{prefix}: идёт наблюдение…"
            if new_count > 0:
                text += f"; новых позиций: {new_count}"
            if unknown_count > 0:
                text += f"; нераспознанных OCR-текстов: {unknown_count}"
            return text
        try:
            changed = int(status.get("changed_count") or 0)
            conflicts = int(status.get("conflict_count") or 0)
        except (TypeError, ValueError):
            changed, conflicts = 0, 0
        last = str(status.get("last_summary") or "")
        low = last.casefold()
        if last and (
            "остановлен" in low
            or "не удалось" in low
            or "нет положительных строк" in low
            or "нет кандидатов" in low
        ):
            return last
        raw_auto = status.get("last_auto_applied")
        auto_applied = (
            raw_auto
            if isinstance(raw_auto, int) and not isinstance(raw_auto, bool) and raw_auto > 0
            else 0
        )
        raw_added = status.get("last_auto_added")
        auto_added = (
            raw_added
            if isinstance(raw_added, int)
            and not isinstance(raw_added, bool)
            and 0 < raw_added <= auto_applied
            else 0
        )
        if auto_applied > 0:
            if auto_added > 0:
                text = (
                    f"{prefix}: авто-добавлено {auto_added}, "
                    f"обновлено {auto_applied - auto_added} строк"
                )
            else:
                text = f"{prefix}: авто-обновлено {auto_applied} строк"
            if changed > 0 or conflicts > 0 or new_count > 0 or unknown_count > 0:
                tail: list[str] = []
                if changed > 0 or conflicts > 0:
                    tail.append(f"осталось изменений {changed}, спорных {conflicts}")
                if new_count > 0:
                    tail.append(f"новых позиций: {new_count}")
                if unknown_count > 0:
                    tail.append(f"нераспознанных OCR-текстов: {unknown_count}")
                text += "; " + ", ".join(tail) + " — «Сверить стеки»"
            return text
        if changed > 0 or conflicts > 0 or new_count > 0 or unknown_count > 0:
            tail = []
            if changed > 0 or conflicts > 0:
                tail.append(f"изменений {changed}, спорных {conflicts}")
            if new_count > 0:
                tail.append(f"новых позиций: {new_count}")
            if unknown_count > 0:
                tail.append(f"нераспознанных OCR-текстов: {unknown_count}")
            return f"{prefix}: " + ", ".join(tail) + " — «Сверить стеки»"
        if last:
            return f"{prefix}: новых изменений нет"
        if bool(status.get("enabled")):
            return f"{prefix}: ждёт открытия инвентаря…"
        return ""

    def _update_ocr_monitor_label(self) -> None:
        label = getattr(self, "_ocr_monitor_label", None)
        if label is None:
            return
        mode_fn = getattr(self._controller, "inventory_mode", None)
        try:
            mode = str(mode_fn() if callable(mode_fn) else "alecaframe")
        except Exception:  # noqa: BLE001
            mode = "alecaframe"
        fn = getattr(self._controller, "ocr_monitor_status", None)
        if mode != "ledgerx" or not callable(fn):
            label.setText("")
            label.setVisible(False)
            return
        try:
            status = dict(fn() or {})
        except Exception:  # noqa: BLE001
            status = {}
        text = self._ocr_monitor_label_text(status)
        label.setText(text)
        label.setVisible(bool(text))
        if text:
            if bool(status.get("auto_apply", True)):
                label.setToolTip(
                    "OCR-монитор копит наблюдения в отдельной таблице. Надёжные "
                    "наблюдения (две разные сессии, правдоподобное количество) "
                    "применяются к LedgerX автоматически после закрытия экрана; "
                    "спорные и неоднозначные подтвердите в «Сверить стеки». "
                    "Новые известные позиции из Prime-каталога (чертежи и части), "
                    "надёжно распознанные OCR в двух разных сессиях, тоже "
                    "добавляются автоматически; остальные новые позиции ждут "
                    "подтверждения в «Сверить стеки»."
                )
            else:
                label.setToolTip(
                    "OCR-монитор только копит наблюдения в отдельной таблице и ничего "
                    "не меняет в LedgerX автоматически. Подтвердите количества в "
                    "«Сверить стеки»; новые известные позиции из каталога тоже ждут "
                    "подтверждения."
                )

    def _disconnect_ocr_monitor_signal(self) -> None:
        sig = getattr(self, "_ocr_monitor_signal", None)
        self._ocr_monitor_signal = None
        if sig is None:
            return
        try:
            sig.disconnect(self._on_ocr_monitor_changed)
        except Exception:  # noqa: BLE001 - already disconnected / deleted
            pass

    def closeEvent(self, event: Any) -> None:  # noqa: N802
        self._disconnect_ocr_monitor_signal()
        super().closeEvent(event)

    # ------------------------------------------------------------------ stack reconcile (stage 8)
    def _set_reconcile_actions_visible(self, visible: bool) -> None:
        box = getattr(self, "_reconcile_actions", None)
        if box is not None:
            box.setVisible(visible)

    def _update_price_refresh_button(self) -> None:
        """Show «Обновить цены» only in AlecaFrame mode (LedgerX prices are its own)."""
        btn = getattr(self, "_btn_refresh_prices", None)
        if btn is None:
            return
        mode_fn = getattr(self._controller, "inventory_mode", None)
        try:
            mode = str(mode_fn() if callable(mode_fn) else "alecaframe") or "alecaframe"
        except Exception:  # noqa: BLE001
            mode = "alecaframe"
        btn.setVisible(mode != "ledgerx")
        btn.setEnabled(not bool(getattr(self, "_price_refresh_active", False)))

    def _update_stack_reconcile_button(self) -> None:
        btn = getattr(self, "_btn_stack_reconcile", None)
        if btn is None:
            return
        mode_fn = getattr(self._controller, "inventory_mode", None)
        try:
            mode = str(mode_fn() if callable(mode_fn) else "alecaframe")
        except Exception:  # noqa: BLE001
            mode = "alecaframe"
        ledgerx = mode == "ledgerx"
        btn.setEnabled(ledgerx)
        btn.setVisible(ledgerx)
        self._set_reconcile_actions_visible(ledgerx)
        btn.setToolTip(
            "Ручная сверка стеков LedgerX: только стеки; моды, снаряжение, кузница и "
            "валюты не проверяются"
            if ledgerx
            else "Доступно только в режиме встроенного учёта LedgerX "
            "(Настройки → Инвентарь и учёт)"
        )

    def _on_stack_dialog_finished(self, _result: int = 0) -> None:
        dialog = self.sender()
        if dialog is None or self._stack_dialog is dialog:
            self._stack_dialog = None
            if dialog is not None:
                try:
                    dialog.deleteLater()  # free the whole widget tree, not just hide it
                except Exception:  # noqa: BLE001
                    pass
        try:
            self.reload()
        except Exception:  # noqa: BLE001
            pass

    def _on_stack_reconcile(self) -> None:
        mode_fn = getattr(self._controller, "inventory_mode", None)
        try:
            mode = str(mode_fn() if callable(mode_fn) else "alecaframe")
        except Exception:  # noqa: BLE001
            mode = "alecaframe"
        if mode != "ledgerx":
            self._update_stack_reconcile_button()
            return
        existing = self._stack_dialog
        if existing is not None:
            try:
                if existing.isVisible():
                    existing.raise_()
                    existing.activateWindow()
                    return
            except Exception:  # noqa: BLE001
                pass
        dialog = StackReconcileDialog(self._controller, self)
        # The dialog holds hundreds of spin boxes: free it (not just hide it) as soon
        # as it closes, and drop the page's reference in the finished handler.
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self._stack_dialog = dialog
        dialog.finished.connect(self._on_stack_dialog_finished)
        dialog.show()

    # ------------------------------------------------------------------ upgrade reconcile (stage 9)
    def _update_upgrade_reconcile_button(self) -> None:
        btn = getattr(self, "_btn_upgrade_reconcile", None)
        if btn is None:
            return
        mode_fn = getattr(self._controller, "inventory_mode", None)
        try:
            mode = str(mode_fn() if callable(mode_fn) else "alecaframe")
        except Exception:  # noqa: BLE001
            mode = "alecaframe"
        ledgerx = mode == "ledgerx"
        btn.setEnabled(ledgerx)
        btn.setVisible(ledgerx)
        self._set_reconcile_actions_visible(ledgerx)
        btn.setToolTip(
            "Ручная сверка рангов модов и аркан LedgerX: только upgrade-ранги (без ривенов); "
            "стеки, снаряжение, кузница и валюты не проверяются"
            if ledgerx
            else "Доступно только в режиме встроенного учёта LedgerX "
            "(Настройки → Инвентарь и учёт)"
        )

    def _on_upgrade_dialog_finished(self, _result: int = 0) -> None:
        dialog = self.sender()
        if dialog is None or self._upgrade_dialog is dialog:
            self._upgrade_dialog = None
            if dialog is not None:
                try:
                    dialog.deleteLater()  # free the whole widget tree, not just hide it
                except Exception:  # noqa: BLE001
                    pass
        try:
            self.reload()
        except Exception:  # noqa: BLE001
            pass

    def _on_upgrade_reconcile(self) -> None:
        mode_fn = getattr(self._controller, "inventory_mode", None)
        try:
            mode = str(mode_fn() if callable(mode_fn) else "alecaframe")
        except Exception:  # noqa: BLE001
            mode = "alecaframe"
        if mode != "ledgerx":
            self._update_upgrade_reconcile_button()
            return
        existing = self._upgrade_dialog
        if existing is not None:
            try:
                if existing.isVisible():
                    existing.raise_()
                    existing.activateWindow()
                    return
            except Exception:  # noqa: BLE001
                pass
        dialog = UpgradeReconcileDialog(self._controller, self)
        # The dialog holds many spin boxes per rank: free it (not just hide it) as
        # soon as it closes, and drop the page's reference in the finished handler.
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self._upgrade_dialog = dialog
        dialog.finished.connect(self._on_upgrade_dialog_finished)
        dialog.show()

    # ------------------------------------------------------------------ equip reconcile (stage 10)
    def _update_equip_reconcile_button(self) -> None:
        btn = getattr(self, "_btn_equip_reconcile", None)
        if btn is None:
            return
        mode_fn = getattr(self._controller, "inventory_mode", None)
        try:
            mode = str(mode_fn() if callable(mode_fn) else "alecaframe")
        except Exception:  # noqa: BLE001
            mode = "alecaframe"
        ledgerx = mode == "ledgerx"
        btn.setEnabled(ledgerx)
        btn.setVisible(ledgerx)
        self._set_reconcile_actions_visible(ledgerx)
        btn.setToolTip(
            "Ручная сверка количества собранных экземпляров LedgerX: только агрегатные "
            "equip-counts (без XP/инстансов/модов/кузницы); стеки, ранги и валюты не "
            "проверяются"
            if ledgerx
            else "Доступно только в режиме встроенного учёта LedgerX "
            "(Настройки → Инвентарь и учёт)"
        )

    def _on_equip_dialog_finished(self, _result: int = 0) -> None:
        dialog = self.sender()
        if dialog is None or self._equip_dialog is dialog:
            self._equip_dialog = None
            if dialog is not None:
                try:
                    dialog.deleteLater()  # free the whole widget tree, not just hide it
                except Exception:  # noqa: BLE001
                    pass
        try:
            self.reload()
        except Exception:  # noqa: BLE001
            pass

    def _on_equip_reconcile(self) -> None:
        mode_fn = getattr(self._controller, "inventory_mode", None)
        try:
            mode = str(mode_fn() if callable(mode_fn) else "alecaframe")
        except Exception:  # noqa: BLE001
            mode = "alecaframe"
        if mode != "ledgerx":
            self._update_equip_reconcile_button()
            return
        existing = self._equip_dialog
        if existing is not None:
            try:
                if existing.isVisible():
                    existing.raise_()
                    existing.activateWindow()
                    return
            except Exception:  # noqa: BLE001
                pass
        dialog = EquipReconcileDialog(self._controller, self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self._equip_dialog = dialog
        dialog.finished.connect(self._on_equip_dialog_finished)
        dialog.show()

    # ------------------------------------------------------------------ profile reconcile (stage 11)
    def _update_profile_reconcile_button(self) -> None:
        btn = getattr(self, "_btn_profile_reconcile", None)
        if btn is None:
            return
        mode_fn = getattr(self._controller, "inventory_mode", None)
        try:
            mode = str(mode_fn() if callable(mode_fn) else "alecaframe")
        except Exception:  # noqa: BLE001
            mode = "alecaframe"
        ledgerx = mode == "ledgerx"
        btn.setEnabled(ledgerx)
        btn.setVisible(ledgerx)
        self._set_reconcile_actions_visible(ledgerx)
        btn.setToolTip(
            "Ручная сверка пяти полей LedgerX: platinum/credits/ducats/endo/player_level "
            "на момент; mastery_xp, аватар, лоадаут, кузница и инвентарь не проверяются"
            if ledgerx
            else "Доступно только в режиме встроенного учёта LedgerX "
            "(Настройки → Инвентарь и учёт)"
        )

    def _on_profile_dialog_finished(self, _result: int = 0) -> None:
        dialog = self.sender()
        if dialog is None or self._profile_dialog is dialog:
            self._profile_dialog = None
            if dialog is not None:
                try:
                    dialog.deleteLater()  # free the whole widget tree, not just hide it
                except Exception:  # noqa: BLE001
                    pass
        try:
            self.reload()
        except Exception:  # noqa: BLE001
            pass

    def _on_profile_reconcile(self) -> None:
        mode_fn = getattr(self._controller, "inventory_mode", None)
        try:
            mode = str(mode_fn() if callable(mode_fn) else "alecaframe")
        except Exception:  # noqa: BLE001
            mode = "alecaframe"
        if mode != "ledgerx":
            self._update_profile_reconcile_button()
            return
        existing = self._profile_dialog
        if existing is not None:
            try:
                if existing.isVisible():
                    existing.raise_()
                    existing.activateWindow()
                    return
            except Exception:  # noqa: BLE001
                pass
        dialog = ProfileReconcileDialog(self._controller, self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self._profile_dialog = dialog
        dialog.finished.connect(self._on_profile_dialog_finished)
        dialog.show()

    # ------------------------------------------------------------------ foundry reconcile (stage 12)
    def _update_foundry_reconcile_button(self) -> None:
        btn = getattr(self, "_btn_foundry_reconcile", None)
        if btn is None:
            return
        mode_fn = getattr(self._controller, "inventory_mode", None)
        try:
            mode = str(mode_fn() if callable(mode_fn) else "alecaframe")
        except Exception:  # noqa: BLE001
            mode = "alecaframe"
        ledgerx = mode == "ledgerx"
        btn.setEnabled(ledgerx)
        btn.setVisible(ledgerx)
        self._set_reconcile_actions_visible(ledgerx)
        btn.setToolTip(
            "Ручная сверка кузницы LedgerX: только заказы по чертежам (число заказов и "
            "время только для одного заказа; без job-id/ItemId); ингредиенты/результаты, "
            "снаряжение, ранги и валюты не проверяются; снимок может заменить"
            if ledgerx
            else "Доступно только в режиме встроенного учёта LedgerX "
            "(Настройки → Инвентарь и учёт)"
        )

    def _on_foundry_dialog_finished(self, _result: int = 0) -> None:
        dialog = self.sender()
        if dialog is None or self._foundry_dialog is dialog:
            self._foundry_dialog = None
            if dialog is not None:
                try:
                    dialog.deleteLater()  # free the whole widget tree, not just hide it
                except Exception:  # noqa: BLE001
                    pass
        try:
            self.reload()
        except Exception:  # noqa: BLE001
            pass

    def _on_foundry_reconcile(self) -> None:
        mode_fn = getattr(self._controller, "inventory_mode", None)
        try:
            mode = str(mode_fn() if callable(mode_fn) else "alecaframe")
        except Exception:  # noqa: BLE001
            mode = "alecaframe"
        if mode != "ledgerx":
            self._update_foundry_reconcile_button()
            return
        existing = self._foundry_dialog
        if existing is not None:
            try:
                if existing.isVisible():
                    existing.raise_()
                    existing.activateWindow()
                    return
            except Exception:  # noqa: BLE001
                pass
        dialog = FoundryReconcileDialog(self._controller, self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self._foundry_dialog = dialog
        dialog.finished.connect(self._on_foundry_dialog_finished)
        dialog.show()

    def set_tab(self, key: str) -> None:
        if key == self._tab:
            return
        self._tab = key
        if key != "prime" and self._sort == "ratio":
            self._sort = "count"
        self._sync_sort_box()
        self._sync_ratio_bar()
        for k, b in self._tab_buttons.items():
            b.setProperty("active", k == key)
            b.style().unpolish(b)
            b.style().polish(b)
        self.reload()

    def _on_refresh(self) -> None:
        try:
            self._controller.refresh_inventory()
        except Exception:
            pass

    def _price_refresh_items(
        self, mode: str
    ) -> tuple[list[dict[str, Any]], list[str]]:
        """All inventory items with a Market slug, across every tab, deduped by id.

        The current tab/filter/page is deliberately ignored.  Rows without an id
        or slug and rows with an unknown rank are skipped like in ``_prefetch_prices``.
        Arcanes are passed WITHOUT ``ranks`` so the client refreshes both slices
        (rank 0 and max); a narrower forced slice could be dropped by a fresh
        wider quote already in the cache.

        Returns ``(descriptors, failed_tab_titles)``.  A failing tab is reported
        instead of being silently treated as empty: without the whole inventory
        a "nothing to refresh" or a plain success notice would be misleading.
        """
        by_id: dict[str, dict[str, Any]] = {}
        failed: list[str] = []
        for tab, title in INVENTORY_TABS:
            try:
                rows = inventory_rows(self._controller.db, tab, mode=mode)
            except Exception:  # noqa: BLE001 - a broken/old tab must not block the rest
                failed.append(title)
                continue
            for r in rows or ():
                if self._rank_unknown(r):
                    continue
                iid, slug = r.get("id"), r.get("slug")
                if not iid or not slug:
                    continue
                key = str(iid)
                if key in by_id:
                    continue
                by_id[key] = {"id": iid, "slug": slug}
        return list(by_id.values()), failed

    def _emit_price_notice(self, text: str) -> None:
        try:
            self._controller.notice.emit(text)
        except Exception:  # noqa: BLE001 - fake/test controllers may have no notice
            pass

    def _price_refresh_busy(self) -> bool:
        """True while the market client still has queued/in-flight prefetch work.

        ``wait_prefetch(timeout=0)`` is the public non-blocking check: its
        ``unfinished_tasks`` counter stays above zero from queueing until
        ``task_done`` after the HTTP fetch (and cache commit) finished, so it
        also covers the short gap between a task leaving ``_queued`` and
        entering ``_flights``.  The fallbacks let simple test doubles opt in.
        """
        market = getattr(self._controller, "market", None)
        if market is None:
            return False
        wait = getattr(market, "wait_prefetch", None)
        if callable(wait):
            try:
                if not wait(timeout=0):
                    return True
            except Exception:  # noqa: BLE001 - broken/legacy client must not freeze the button
                return False
        try:
            queue = getattr(market, "_queue", None)
            if queue is not None:
                if int(getattr(queue, "unfinished_tasks", 0)) > 0:
                    return True
                for name in ("_queued", "_flights"):
                    if getattr(market, name, None):
                        return True
        except Exception:  # noqa: BLE001
            pass
        return False

    def _check_price_refresh_done(self) -> None:
        if not self._price_refresh_active:
            self._price_refresh_timer.stop()
            return
        if self._price_refresh_busy():
            return
        self._price_refresh_active = False
        self._price_refresh_timer.stop()
        btn = getattr(self, "_btn_refresh_prices", None)
        if btn is not None:
            btn.setEnabled(True)

    def _start_price_refresh_guard(self) -> None:
        """Disable the button and poll the market queue until this cycle is done."""
        self._price_refresh_active = True
        btn = getattr(self, "_btn_refresh_prices", None)
        if btn is not None:
            btn.setEnabled(False)
        self._price_refresh_timer.start()
        self._check_price_refresh_done()

    def _on_refresh_prices(self) -> None:
        """«Обновить цены»: queue forced Warframe.Market refreshes for the whole inventory."""
        mode_fn = getattr(self._controller, "inventory_mode", None)
        try:
            mode = str(mode_fn() if callable(mode_fn) else "alecaframe") or "alecaframe"
        except Exception:  # noqa: BLE001
            mode = "alecaframe"
        if mode == "ledgerx":
            self._update_price_refresh_button()
            return
        if self._price_refresh_active:
            # The previous cycle may have completed some items while others are
            # still queued/in flight; a second click must not re-queue the done ones.
            self._emit_price_notice("Warframe.Market: обновление цен уже выполняется")
            return
        items, failed_tabs = self._price_refresh_items(mode)
        failed_names = ", ".join(failed_tabs)
        if failed_tabs and len(failed_tabs) >= len(INVENTORY_TABS):
            self._emit_price_notice(
                "Warframe.Market: не удалось обновить цены — ошибка чтения инвентаря "
                f"({failed_names})"
            )
            return
        if not items:
            if failed_tabs:
                self._emit_price_notice(
                    "Warframe.Market: не удалось прочитать вкладки "
                    f"({failed_names}); предметов для обновления цен нет"
                )
            else:
                self._emit_price_notice(
                    "Warframe.Market: в инвентаре нет предметов для обновления цен"
                )
            return
        try:
            queued = int(self._controller.market.prefetch(items, force=True) or 0)
        except Exception:  # noqa: BLE001 - keep the button responsive on a broken client
            self._emit_price_notice(
                "Warframe.Market: не удалось поставить обновление цен в очередь"
            )
            return
        if queued > 0:
            text = f"Warframe.Market: обновляю цены — в очереди {queued} из {len(items)} позиций"
        else:
            # prefetch coalesces in-flight/queued slices, so a repeated click lands here.
            text = "Warframe.Market: обновление цен уже выполняется"
        if failed_tabs:
            text += f"; не удалось прочитать вкладки: {failed_names}"
        self._emit_price_notice(text)
        self._start_price_refresh_guard()

    def _on_search(self, text: str) -> None:
        self._query = (text or "").strip().casefold()
        self._rebuild()

    def _on_sort(self, _idx: int) -> None:
        self._sort = str(self._sort_box.currentData() or "count")
        self._sync_ratio_bar()
        self._rebuild()

    def _on_only_sellable(self, checked: bool) -> None:
        """0.8.0 rail filter «ТОЛЬКО ПРОДАВАЕМОЕ»: hide listed stacks and empty rows."""
        self._only_sellable = bool(checked)
        self._rebuild()

    def _sort_options(self) -> list[tuple[str, str]]:
        """0.3.14: sort choices depend on the tab (arcanes: rank instead of ducats)."""
        if self._tab == "arcanes":
            return _ARCANE_SORTS
        if self._tab == "mods":
            return _MOD_SORTS
        return _SORTS

    def _sync_sort_box(self) -> None:
        """Rebuild the sort combo for the current tab, keeping a valid selection."""
        box = getattr(self, "_sort_box", None)
        if box is None:
            return
        options = self._sort_options()
        if self._sort not in [k for k, _ in options]:
            self._sort = "count"
        box.blockSignals(True)
        try:
            box.clear()
            for key, label in options:
                box.addItem(label, key)
            idx = box.findData(self._sort)
            if idx >= 0:
                box.setCurrentIndex(idx)
        finally:
            box.blockSignals(False)

    # ------------------------------------------------------------------ ducat threshold
    @staticmethod
    def _ratio_pos(value: int) -> int:
        """value (1..100) -> slider position (0..100), logarithmic (finer around 10)."""
        try:
            v = max(1, min(100, int(value)))
        except Exception:
            v = 10
        if v <= 1:
            return 0
        if v >= 100:
            return 100
        return int(round(100.0 * math.log(v) / math.log(100.0)))

    @staticmethod
    def _ratio_value(pos: int) -> int:
        """slider position (0..100) -> value (1..100): 0->1, 50->10, 100->100."""
        try:
            p = max(0, min(100, int(pos)))
        except Exception:
            p = 50
        return max(1, min(100, int(round(100.0 ** (p / 100.0)))))

    def _on_ratio_slider(self, value: int) -> None:
        self._apply_ratio(self._ratio_value(int(value)), from_slider=True)

    def _on_ratio_spin(self, value: int) -> None:
        self._apply_ratio(int(value), from_spin=True)

    def _apply_ratio(self, value: int, *, from_slider: bool = False, from_spin: bool = False) -> None:
        value = max(1, min(100, int(value)))
        if value == self._min_ratio:
            return
        self._min_ratio = value
        if not from_slider:
            try:
                self._ratio_slider.blockSignals(True)
                self._ratio_slider.setValue(self._ratio_pos(value))
                self._ratio_slider.blockSignals(False)
            except Exception:
                pass
        if not from_spin:
            try:
                self._ratio_spin.blockSignals(True)
                self._ratio_spin.setValue(value)
                self._ratio_spin.blockSignals(False)
            except Exception:
                pass
        self._save_ratio(value)
        if self.isVisible():
            self._ratio_timer.start()  # debounce: don't rebuild on every slider step
        else:
            self._rebuild()

    def _save_ratio(self, value: int) -> None:
        try:
            fn = getattr(self._controller, "set_ducat_min_ratio", None)
            if callable(fn):
                fn(value)
            elif getattr(self._controller, "config", None) is not None:
                self._controller.config.ducat_min_ratio = value
        except Exception:
            pass

    def _price(self, item_id: Optional[str]) -> Optional[int]:
        if not item_id:
            return None
        try:
            q = self._controller.market.cached_quote(item_id)
        except Exception:
            q = None
        if q is None or getattr(q, "platinum", None) is None:
            return None
        return int(q.platinum)

    def _peek_price(self, item_id: Optional[str]) -> Optional[int]:
        """Memory-only price lookup for the timer (no SQLite)."""
        if not item_id:
            return None
        market = getattr(self._controller, "market", None)
        fn = getattr(market, "peek_quote", None)
        if fn is None:
            return None
        try:
            q = fn(item_id)
        except Exception:
            return None
        if q is None or getattr(q, "platinum", None) is None:
            return None
        return int(q.platinum)

    @staticmethod
    def _quote_unit(q: Any) -> Optional[float]:
        """Platinum per single item (unit_price, or platinum / per_trade)."""
        if q is None:
            return None
        try:
            up = getattr(q, "unit_price", None)
            if up is not None and float(up) > 0:
                return float(up)
            plat = getattr(q, "platinum", None)
            if plat is None:
                return None
            per = int(getattr(q, "per_trade", 0) or 0) or 1
            return float(plat) / per
        except Exception:
            return None

    def _unit_price(self, item_id: Optional[str]) -> Optional[float]:
        if not item_id:
            return None
        try:
            q = self._controller.market.cached_quote(item_id)
        except Exception:
            q = None
        return self._quote_unit(q)

    def _peek_unit(self, item_id: Optional[str]) -> Optional[float]:
        if not item_id:
            return None
        market = getattr(self._controller, "market", None)
        fn = getattr(market, "peek_quote", None)
        if fn is None:
            return None
        try:
            q = fn(item_id)
        except Exception:
            return None
        return self._quote_unit(q)

    # ------------------------------------------------------------------ 0.8.3: cell prices
    def _cached_quote(self, item_id: Optional[str]) -> Any:
        if not item_id:
            return None
        try:
            return self._controller.market.cached_quote(item_id)
        except Exception:  # noqa: BLE001
            return None

    def _peek_quote(self, item_id: Optional[str]) -> Any:
        if not item_id:
            return None
        market = getattr(self._controller, "market", None)
        fn = getattr(market, "peek_quote", None)
        if fn is None:
            return None
        try:
            return fn(item_id)
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _arcane_unit(q: Any, rank: Any) -> Optional[float]:
        """0.8.3: price per piece for an arcane rank (``quote.arcane_unit``).

        None when the quote is not rank-aware (old 0.8.2 cache → UI shows «—») or has no price.
        """
        if q is None or not getattr(q, "arcane", False):
            return None
        if rank is None:
            return None
        fn = getattr(q, "arcane_unit", None)
        if not callable(fn):
            return None
        try:
            val = fn(int(rank or 0))
        except Exception:  # noqa: BLE001
            return None
        if val is None:
            return None
        try:
            v = float(val)
        except (TypeError, ValueError):
            return None
        return v if math.isfinite(v) and v > 0 else None

    def _cell_price(self, row: dict[str, Any]) -> Optional[float]:
        """0.8.3: display/sort price of a cell (per piece for arcane ranks).

        Arcanes — ``quote.arcane_unit(rank)`` (None while there is no rank-aware
        quote); other tabs — the old ``int(q.platinum)`` → float.
        """
        if self._rank_unknown(row):
            return None  # unknown LedgerX rank (mods too): never show a price
        iid = row.get("id")
        if self._tab == "arcanes":
            q = self._cached_quote(iid)
            return self._arcane_unit(q, row.get("rank"))
        p = self._price(iid)
        return float(p) if p is not None else None

    def _cell_unit(self, row: dict[str, Any]) -> Optional[float]:
        """0.8.3: unit price for the cart / sale — arcane rank price, else the old unit."""
        if self._rank_unknown(row):
            return None
        if self._tab == "arcanes":
            return self._cell_price(row)
        return self._unit_price(row.get("id"))

    @staticmethod
    def _arcane_estimated(q: Any, rank: Any) -> bool:
        """0.8.3 r2 (MF2): True when the rank price is a formula estimate, not a market order.

        Delegates to ``quote.arcane_estimated(rank)``: r0 / max are market only when
        their own slice exists; r = 1..max−1 is always an estimate.
        """
        if q is None or not getattr(q, "arcane", False):
            return False
        if rank is None:
            return False
        fn = getattr(q, "arcane_estimated", None)
        if callable(fn):
            try:
                return bool(fn(int(rank or 0)))
            except Exception:  # noqa: BLE001
                pass
        try:
            r = int(rank or 0)
        except (TypeError, ValueError):
            r = 0
        mr_raw = getattr(q, "max_rank", None)
        try:
            mr = int(mr_raw) if mr_raw is not None else 5
        except (TypeError, ValueError):
            mr = 5
        r = min(max(0, r), mr)
        if r >= mr:
            return not (getattr(q, "max_unit", None) and float(q.max_unit) > 0)
        if r == 0:
            return not (getattr(q, "rank0_unit", None) and float(q.rank0_unit) > 0)
        return True

    def _cell_estimated(self, row: dict[str, Any]) -> bool:
        """0.8.3 r2: is the shown cell price an estimate (gets the «≈ » prefix)?"""
        if self._rank_unknown(row):
            return False
        if self._tab != "arcanes":
            return False
        return self._arcane_estimated(self._cached_quote(row.get("id")), row.get("rank"))

    def _peek_cell_estimated(self, item_id: Optional[str], rank: Any) -> bool:
        """Memory-only :meth:`_cell_estimated` for the timer."""
        if self._tab != "arcanes":
            return False
        return self._arcane_estimated(self._peek_quote(item_id), rank)

    def _sell_unit(self, row: dict[str, Any]) -> Optional[float]:
        """0.8.3 r2 (MF3): per-unit price used by the rail total and by the sale.

        Arcanes: the **same half-up integer** that goes to Warframe.Market
        (7.5 → 8, 22.5 → 23, 112.5 → 113; integers unchanged), so «≈ ВСЕГО» equals the
        BatchSellDialog total.  Other tabs: the old float unit (no change).
        """
        unit = self._cell_unit(row)
        if unit is None:
            return None
        if self._tab == "arcanes" or (self._tab == "mods" and "is_maxed" in row):
            rp = _round_platinum(unit)
            return float(rp) if rp is not None else None
        return unit

    def _selection_unit(self, row: dict[str, Any]) -> Optional[float]:
        """Unit for the selection rail total — == :meth:`_sell_unit` (half-up for arcanes)."""
        return self._sell_unit(row)

    def _peek_cell_price(self, item_id: Optional[str], rank: Any = None) -> Optional[float]:
        """Memory-only price for the timer: arcane rank unit or the old platinum price."""
        if self._tab == "arcanes":
            q = self._peek_quote(item_id)
            return self._arcane_unit(q, rank)
        p = self._peek_price(item_id)
        return float(p) if p is not None else None

    def _ratio(self, row: dict[str, Any]) -> Optional[float]:
        """Ducats per 1 platinum; None when ducats or the price are unknown."""
        try:
            duc = int(row.get("ducats") or 0)
        except (TypeError, ValueError):
            return None
        if duc <= 0:
            return None
        unit = self._unit_price(row.get("id"))
        if not unit or unit <= 0:
            return None
        return duc / unit

    def _ratio_sort_active(self) -> bool:
        """0.3.11: the ducat slider/filter belongs ONLY to «По выгоде (дук./пл.)»."""
        return self._tab == "prime" and self._sort == "ratio"

    def _show_ducats(self) -> bool:
        """Ducat columns/values belong to stack tabs; mods and arcanes have none."""
        return self._tab in ("prime", "items")

    def _sync_ratio_bar(self) -> None:
        """Show the «Дукаты за платину» slider only while the ducat sort is selected."""
        bar = getattr(self, "_ratio_bar", None)
        if bar is None:
            return
        try:
            bar.setVisible(self._ratio_sort_active())
        except Exception:
            pass

    def _ratio_filter_active(self) -> bool:
        return self._ratio_sort_active() and self._min_ratio >= 1

    def _count_unpriced(self) -> int:
        n = 0
        for r in self._all_rows:
            if int(r.get("ducats") or 0) > 0 and self._peek_unit(r.get("id")) is None:
                n += 1
        return n

    def _sorted_rows(self) -> list[dict[str, Any]]:
        rows = self._all_rows
        if self._query:
            rows = [r for r in rows if self._query in (r.get("ru_name") or "").casefold()]
        if self._only_sellable:
            # «ТОЛЬКО ПРОДАВАЕМОЕ»: a stack already listed on WFM cannot be sold again
            rows = [
                r
                for r in rows
                if int(r.get("count") or 0) > 0
                and self._listed_order(r) is None
                and not self._rank_unknown(r)
            ]
        rows = list(rows)
        unknown: list[dict[str, Any]] = []
        self._filter_stats = None
        if self._ratio_filter_active():
            passing: list[dict[str, Any]] = []
            unpriced: list[dict[str, Any]] = []
            below = 0
            for r in rows:
                rv = self._ratio(r)
                if rv is None:
                    unpriced.append(r)
                elif rv >= self._min_ratio:
                    passing.append(r)
                else:
                    below += 1
            rows = passing
            unknown = unpriced
            self._filter_stats = {
                "threshold": self._min_ratio,
                "passing": len(passing),
                "unknown": len(unpriced),
                "below": below,
            }
        sort = self._sort
        if sort == "ratio" and self._tab != "prime":
            sort = "count"
        if sort == "rank" and self._tab not in ("arcanes", "mods"):
            sort = "count"
        if sort == "rarity" and self._tab != "mods":
            sort = "count"
        if self._tab == "mods" and sort == "rarity":
            return self._sorted_mod_rarity_rows(rows)
        if self._tab == "mods" and sort == "price":
            # Mod quotes are item-level (not rank-aware), so «По цене» must stay a
            # plain price order — the arcane «maxed group first» rule does not apply.
            return self._sorted_mod_price_rows(rows)
        if self._tab in ("arcanes", "mods"):
            # 0.8.3: cells of one item stay together.  Arcanes' «По цене» puts the whole
            # maxed group first (the rank formula is an over-estimate); mods have their
            # own plain-price branch above.
            return self._sorted_arcane_rows(rows, sort)
        if sort == "name":
            rows.sort(key=lambda r: (r.get("ru_name") or ""))
        elif sort == "price":
            rows.sort(key=lambda r: (-(self._cell_price(r) or -1), -(r.get("count") or 0)))
            rows.sort(key=lambda r: 0 if self._cell_price(r) is not None else 1)
        elif sort == "rank":
            # 0.3.14: highest arcane rank first, then more copies, then name.
            rows.sort(
                key=lambda r: (-int(r.get("rank") or 0), -(r.get("count") or 0), r.get("ru_name") or "")
            )
        elif sort == "ratio":
            rows.sort(key=lambda r: (-(self._ratio(r) or -1.0), -(r.get("count") or 0), r.get("ru_name") or ""))
            rows.sort(key=lambda r: 0 if self._ratio(r) is not None else 1)
        else:
            rows.sort(key=lambda r: (-(r.get("count") or 0), r.get("ru_name") or ""))
        if unknown:
            # rows without a known price cannot be judged — keep them visible at the end
            unknown.sort(key=lambda r: (-(r.get("count") or 0), r.get("ru_name") or ""))
            rows = rows + unknown
        return rows

    def _sorted_mod_price_rows(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Mods by plain WFM price (desc), unknown prices last; no arcane maxed priority."""
        prices = {self._row_key(r): self._cell_price(r) for r in rows}

        def _total(r: dict[str, Any]) -> int:
            try:
                if r.get("total_count") is not None:
                    return int(r.get("total_count") or 0)
                return int(r.get("count") or 0)
            except (TypeError, ValueError):
                return 0

        def _rank(r: dict[str, Any]) -> int:
            if r.get("rank") is None:
                return -1
            try:
                return int(r.get("rank") or 0)
            except (TypeError, ValueError):
                return 0

        def _tail(r: dict[str, Any]) -> tuple[Any, ...]:
            return (
                -_total(r),
                str(r.get("ru_name") or ""),
                -_rank(r),
                self._row_key(r),
            )

        known: list[dict[str, Any]] = []
        unknown: list[dict[str, Any]] = []
        for row in rows:
            price = prices.get(self._row_key(row))
            (known if price is not None else unknown).append(row)
        known.sort(key=lambda r: (-float(prices[self._row_key(r)] or 0.0), *_tail(r)))
        unknown.sort(key=_tail)
        return known + unknown

    def _sorted_mod_rarity_rows(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Mods by catalog rarity tags: legendary → rare → uncommon → common, unknown last."""

        def _total(r: dict[str, Any]) -> int:
            try:
                if r.get("total_count") is not None:
                    return int(r.get("total_count") or 0)
                return int(r.get("count") or 0)
            except (TypeError, ValueError):
                return 0

        rows = list(rows)
        rows.sort(
            key=lambda r: (
                MOD_RARITY_ORDER.get(item_rarity(r), len(MOD_RARITY_ORDER) + 1),
                -_total(r),
                str(r.get("ru_name") or ""),
                self._row_key(r),
            )
        )
        return rows

    def _sorted_arcane_rows(self, rows: list[dict[str, Any]], sort: str) -> list[dict[str, Any]]:
        """0.8.3: sort (item, rank) cells (arcanes; LedgerX mod cells share the layout)."""
        prices = {self._row_key(r): self._cell_price(r) for r in rows}

        def _total(r: dict[str, Any]) -> int:
            try:
                if r.get("total_count") is not None:
                    return int(r.get("total_count") or 0)
                return int(r.get("count") or 0)
            except (TypeError, ValueError):
                return 0

        def _rk(r: dict[str, Any]) -> int:
            if r.get("rank") is None:
                return -1  # unknown rank sorts below every real rank
            try:
                return int(r.get("rank") or 0)
            except (TypeError, ValueError):
                return 0

        def _name(r: dict[str, Any]) -> str:
            return str(r.get("ru_name") or "")

        def _key(r: dict[str, Any]) -> str:
            return self._row_key(r)

        rows = list(rows)
        if sort == "price":
            known = [r for r in rows if prices.get(self._row_key(r)) is not None]
            unk = [r for r in rows if prices.get(self._row_key(r)) is None]
            known.sort(
                key=lambda r: (
                    0 if r.get("is_maxed") else 1,  # the whole maxed group first
                    -(prices.get(self._row_key(r)) or 0.0),  # then by price, desc
                    -_total(r),
                    _name(r),
                    -_rk(r),
                    _key(r),
                )
            )
            unk.sort(key=lambda r: (-_total(r), _name(r), -_rk(r), _key(r)))
            return known + unk
        if sort == "rank":
            rows.sort(key=lambda r: (-_rk(r), -_total(r), _name(r), _key(r)))
        elif sort == "name":
            rows.sort(key=lambda r: (_name(r), -_rk(r), _key(r)))
        else:  # «По количеству»: by the item's TOTAL copies, cells of one item adjacent,
            # inside the group the maxed (top) rank goes first
            rows.sort(key=lambda r: (-_total(r), _name(r), -_rk(r), _key(r)))
        return rows

    # ------------------------------------------------------------------ render
    def _clear_body(self) -> None:
        # The «Показать ещё» footer is reused across rebuilds: dropping it with
        # deleteLater would leave stale Python references to a dead button.
        keep = getattr(self, "_more_box", None)
        while self._list_layout.count():
            item = self._list_layout.takeAt(0)
            w = item.widget()
            if w is not None and w is not keep:
                w.deleteLater()

    def _page_size(self) -> int:
        try:
            return max(1, int(SIZE_LIMIT.get(self._size, MAX_ROWS)))
        except Exception:  # noqa: BLE001
            return MAX_ROWS

    def _view_signature(self) -> tuple[Any, ...]:
        """State that resets paging: tab/filter/sort/size or a new row list."""
        return (
            self._tab,
            self._size,
            self._sort,
            self._query,
            bool(self._only_sellable),
            int(self._min_ratio),
            self._data_epoch,
            len(self._all_rows),
        )

    def _build_more_box(self) -> None:
        """Footer with the explicit «Показать ещё» fallback (auto-load lives on scroll)."""
        if getattr(self, "_more_box", None) is not None:
            self._list_layout.addWidget(self._more_box)
            return
        box = QWidget()
        box.setObjectName("page")
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 10, 0, 6)
        lay.setSpacing(0)
        btn = QPushButton("Показать ещё")
        btn.setObjectName("ghost")
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setToolTip("Догрузить следующую порцию списка")
        btn.clicked.connect(self._on_load_more_clicked)
        lay.addWidget(btn, 0, Qt.AlignmentFlag.AlignHCenter)
        self._more_box = box
        self._load_more_btn = btn
        self._list_layout.addWidget(box)

    def _update_more_ui(self, shown: int) -> None:
        has_more = shown < len(self._rows)
        box = getattr(self, "_more_box", None)
        if box is not None:
            box.setVisible(bool(has_more))
        btn = getattr(self, "_load_more_btn", None)
        if btn is not None:
            btn.setEnabled(bool(has_more))

    def _on_load_more_clicked(self) -> None:
        self._load_more()

    def _on_list_scrolled(self, value: int) -> None:
        """Infinite scroll: load the next page near the bottom (button = fallback)."""
        if self._building or self._loading_more or self._shown_count >= len(self._rows):
            return
        try:
            maximum = int(self._scroll.verticalScrollBar().maximum())
            near_bottom = maximum <= 0 or maximum - int(value) <= _LOAD_MORE_MARGIN
        except Exception:  # noqa: BLE001
            near_bottom = False
        if near_bottom:
            self._load_more()

    def _append_loaded(self, start: int, end: int) -> None:
        """Append only the newly loaded rows (prior widgets stay untouched)."""
        rows = self._rows[start:end]
        if not rows:
            return
        if self._size == "small":
            lay = self._rows_vbox
            if lay is None:
                return
            for row in rows:
                lay.addWidget(self._make_row(row))
            return
        grid = self._grid
        if grid is None:
            return
        cols = max(1, int(self._cols or 1))
        for pos, row in enumerate(rows, start=start):
            grid.addWidget(self._make_card(row), pos // cols, pos % cols)

    def _load_more(self) -> None:
        """Append the next page; no full rebuild of the rows already on screen."""
        if self._loading_more:
            return
        start = min(int(self._shown_count), len(self._rows))
        if start >= len(self._rows):
            return
        end = min(start + self._page_size(), len(self._rows))
        self._loading_more = True
        try:
            self._append_loaded(start, end)
            self._shown_count = end
            self._update_more_ui(end)
            self._render_counter(end)
            if self._ratio_filter_active():
                self._prefetch_prices(self._all_rows)
            else:
                self._prefetch_prices(self._rows[start:end])
            try:
                self._list_layout.activate()
                self._scroll.widget().updateGeometry()
            except Exception:  # noqa: BLE001
                pass
        finally:
            self._loading_more = False

    def _render_counter(self, shown: int) -> None:
        stats = self._filter_stats
        total = len(self._all_rows)
        visible_total = len(self._rows)
        tab_title = dict(INVENTORY_TABS)[self._tab]
        paging = visible_total > self._page_size()
        truncated = shown < visible_total
        if stats is not None:
            bits = [f"≥ {stats['threshold']} дук./пл — {stats['passing']} из {total}"]
            if self._query:
                bits.append(f"поиск: «{self._query}»")
            if stats.get("unknown"):
                bits.append(f"без цены: {stats['unknown']}")
            if stats.get("below"):
                bits.append(f"скрыто порогом: {stats['below']}")
            if truncated:
                bits.insert(0, f"показано {shown}")
            count_text = " · ".join(bits) + f" · {tab_title}"
        elif truncated:
            count_text = f"показано {shown} из {visible_total} · {tab_title}"
        elif self._query:
            count_text = f"найдено {visible_total} из {total}"
            if paging:
                count_text += f" · показано {shown} из {visible_total}"
            count_text += f" · {tab_title}"
        elif paging:
            count_text = f"показано {shown} из {visible_total} · {tab_title}"
        elif visible_total != total:
            count_text = f"показано {visible_total} из {total} · {tab_title}"
        else:
            count_text = f"{total} шт. · {tab_title}"
        # W12: no duplicate counter — the header sub already says «68 предметов · Прайм хлам».
        # The CAPS counter appears when the view is filtered, truncated, or paged
        # («ПОКАЗАНО 12 ИЗ 68 · ПРАЙМ ХЛАМ», threshold stats, search).
        filtered = (
            stats is not None
            or bool(self._query)
            or visible_total != total
            or truncated
            or paging
        )
        self._count_label.setText(count_text if filtered else "")
        self._count_label.setVisible(filtered)

    def _rebuild(self) -> None:
        self._building = True
        tab_title = dict(INVENTORY_TABS)[self._tab]
        try:
            self._clear_body()
            self._rows_vbox = None
            self._grid = None
            self._price_labels = []
            self._ratio_labels = []
            self._icon_labels = {}
            self._item_widgets = {}
            self._check_marks = {}
            self._name_labels = {}
            self._sort_dirty = False
            # 0.8.3 r2 (MF1): compact list columns for arcane cells at narrow viewports
            try:
                self._narrow = bool(
                    self._tab == "arcanes"
                    and self._size == "small"
                    and 0 < self._viewport_width() < _NARROW_VW
                )
            except Exception:  # noqa: BLE001
                self._narrow = False
            if self._tab == "arcanes" and self._all_rows and not all(
                "is_maxed" in r for r in self._all_rows
            ):
                # 0.8.3: tolerate aggregate rows put into _all_rows directly (tests / old
                # callers) — expand them into (item, rank) cells before sorting.  Idempotent.
                try:
                    self._all_rows = arcane_cells(self._all_rows)
                except Exception:  # noqa: BLE001
                    pass
            if self._tab == "mods" and any(
                "is_maxed" not in r and "ranks" in r for r in self._all_rows
            ):
                # LedgerX mods: rank buckets → cells.  Archive rows (no ``ranks``) stay
                # aggregate and are never assigned a fake rank.
                try:
                    self._all_rows = self._expand_mod_rows(self._all_rows)
                except Exception:  # noqa: BLE001
                    pass
            self._rows = self._sorted_rows()
            if self._rows_obj_ref is not self._all_rows:
                # Keep the previous list reference alive so a fresh list (reload /
                # test swap) is always detected instead of a recycled ``id()``.
                self._rows_obj_ref = self._all_rows
                self._data_epoch += 1
            self._unknown_rank_keys = {
                self._row_key(r) for r in self._rows if self._rank_unknown(r)
            }
            self._last_unpriced = (self._filter_stats or {}).get("unknown")
            sig = self._view_signature()
            page_size = self._page_size()
            view_changed = sig != self._view_sig or int(self._shown_count) <= 0
            if view_changed:
                self._shown_count = min(page_size, len(self._rows))
                self._view_sig = sig
            else:
                self._shown_count = min(max(0, int(self._shown_count)), len(self._rows))
            shown = int(self._shown_count)
            if self._size == "small":
                if shown:
                    self._list_layout.addWidget(self._make_table_head())
                    host = QWidget()
                    host.setObjectName("page")
                    self._rows_vbox = QVBoxLayout(host)
                    self._rows_vbox.setContentsMargins(0, 0, 0, 0)
                    self._rows_vbox.setSpacing(0)
                    self._list_layout.addWidget(host)
                    self._append_loaded(0, shown)
            else:
                grid = QGridLayout()
                grid.setContentsMargins(0, 0, 0, 0)
                grid.setHorizontalSpacing(10)
                grid.setVerticalSpacing(10)
                cards = [self._make_card(row) for row in self._rows[:shown]]
                vw = self._viewport_width()
                # 0.8.0: tiles use a vertical, centred layout with their own minimum width;
                # the real floor is max(minimumSizeHint, explicit minimumWidth) so the
                # responsive column count (3 cols at 1130, fewer at ~930) still holds.
                need = max(
                    (max(int(c.minimumSizeHint().width()), int(c.minimumWidth())) for c in cards),
                    default=0,
                )
                self._grid_need = need
                base_cols = int(SIZE_COLUMNS.get(self._size, 1))
                cols = base_cols
                if need > 0 and vw > 0 and base_cols > 1:
                    cols = max(1, min(base_cols, int((vw + 10) // (need + 10))))
                self._cols = cols
                for i, card in enumerate(cards):
                    grid.addWidget(card, i // cols, i % cols)
                wrapper = QWidget()
                wrapper.setObjectName("page")
                wrapper.setLayout(grid)
                self._list_layout.addWidget(wrapper)
                self._grid = grid
            self._build_more_box()
            self._update_more_ui(shown)
            if not shown:
                self._list_layout.addWidget(self._make_empty_state())
            self._list_layout.addStretch(1)
            self._render_counter(shown)
            try:
                # S5: always explain the green ratio values (except in the «По выгоде» sort,
                # where the threshold bar right above does it).
                self._legend_ratio.setText(f"Зелёным — выгода ≥ {self._min_ratio} дук./пл")
                self._legend_ratio.setVisible(self._tab == "prime" and not self._ratio_sort_active())
            except Exception:  # noqa: BLE001
                pass
            try:
                total = len(self._all_rows)
                if self._tab in ("arcanes", "mods"):
                    # 0.8.3: cells, not items — «55 предметов · 63 позиции · Мистификаторы»
                    items_total = len({str(r.get("id") or "") for r in self._all_rows})
                    sub = (
                        f"{items_total} "
                        f"{self._plural(items_total, 'предмет', 'предмета', 'предметов')}"
                    )
                    if total != items_total:
                        sub += f" · {total} {self._plural(total, 'позиция', 'позиции', 'позиций')}"
                    self._sub_label.setText(f"{sub} · {tab_title}")
                else:
                    self._sub_label.setText(
                        f"{total} {self._plural(total, 'предмет', 'предмета', 'предметов')} · {tab_title}"
                    )
            except Exception:  # noqa: BLE001
                pass
            self._last_rebuild_ts = time.monotonic()
            if self._ratio_filter_active():
                # hidden rows are waiting for prices too — prefetch the whole tab, not just `shown`
                self._prefetch_prices(self._all_rows)
            else:
                self._prefetch_prices(self._rows[:shown])
            try:
                self._list_layout.activate()
                self._scroll.widget().updateGeometry()
            except Exception:  # noqa: BLE001
                pass
            if view_changed:
                try:
                    self._scroll.verticalScrollBar().setValue(0)
                except Exception:  # noqa: BLE001
                    pass
            self._update_selection_bar()
        finally:
            self._building = False

    def _reset_search(self) -> None:
        try:
            self._search.clear()
        except Exception:  # noqa: BLE001
            pass

    def _make_empty_state(self) -> QWidget:
        """Empty state (ANALYSIS §4.8): drawn diamond + CAPS heading + hint (+ СБРОСИТЬ ПОИСК)."""
        stats = self._filter_stats
        tab_title = dict(INVENTORY_TABS)[self._tab]
        if self._query and stats is None:
            title = "Ничего не найдено"
            hint = f"По запросу «{self._query}» ничего нет. Измените поиск или обновите инвентарь."
        elif stats is not None:
            title = "Ничего не найдено"
            hint = (
                f"При пороге ≥ {stats['threshold']} дук./пл ничего нет. "
                "Сдвиньте ползунок ниже или обновите цены."
            )
        elif self._only_sellable and self._all_rows:
            title = "Ничего не найдено"
            hint = (
                "Все предметы категории уже выставлены на продажу или недоступны. "
                "Снимите фильтр «Только продаваемое»."
            )
        else:
            title = "Пока пусто"
            hint = f"В категории «{tab_title}» пока нет предметов. Обновите инвентарь."
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(24, 48, 24, 24)
        lay.setSpacing(8)
        icon = QLabel()
        icon.setPixmap(_diamond_pixmap(7, theme.GOLD_DIM))
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon.setStyleSheet("background: transparent; border: none;")
        lay.addWidget(icon, 0, Qt.AlignmentFlag.AlignHCenter)
        t = QLabel(theme.caps(title))
        t.setAlignment(Qt.AlignmentFlag.AlignCenter)
        t.setStyleSheet(_caps_qss(theme.GOLD, 11.5, 1.4))
        lay.addWidget(t, 0, Qt.AlignmentFlag.AlignHCenter)
        h = QLabel(hint)
        h.setWordWrap(True)
        h.setAlignment(Qt.AlignmentFlag.AlignCenter)
        h.setMaximumWidth(380)
        h.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 12px; background: transparent;")
        lay.addWidget(h, 0, Qt.AlignmentFlag.AlignHCenter)
        if self._query:
            btn = QPushButton(theme.caps("Сбросить поиск"))
            btn.setObjectName("ghost")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(self._reset_search)
            lay.addSpacing(4)
            lay.addWidget(btn, 0, Qt.AlignmentFlag.AlignHCenter)
        return box

    def _make_table_head(self) -> QWidget:
        """List header (W4/B5): 11 px TEXT_DIM caps, plain-language column names.

        «ДУКАТОВ ЗА 1 ПЛ.» and «ЦЕНА WFM, ПЛ.» are two-line so they stay clear without
        stealing width from the item name; the values stay right-aligned under them.
        """
        box = QWidget()
        box.setObjectName("invTableHead")
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        row = QWidget()
        row.setFixedHeight(36)
        arcanes = self._tab == "arcanes"
        narrow = arcanes and bool(getattr(self, "_narrow", False))
        gap = 4 if narrow else 8
        count_w = 24 if narrow else 38
        price_w = 60 if narrow else 62
        h = QHBoxLayout(row)
        h.setContentsMargins(12, 0, 12, 2)
        h.setSpacing(gap)
        # NB: QBoxLayout does not put its spacing around addSpacing() items, so the gap
        # is included in each spacer — otherwise «ПРЕДМЕТ» sits left of the row names.
        h.addSpacing(16 + gap)  # selection mark (16×16) + gap
        h.addSpacing(int(_TILE_ICON_PX.get("small", 30)) + 4 + gap)  # icon slot + gap
        h.addSpacing(count_w + gap)  # count + gap
        h.addWidget(self._head_label("Предмет", right=False), 1)
        if self._show_ducats():
            # arcane/mod cells have no ducats/ratio columns — only «ПРЕДМЕТ» and «ЦЕНА WFM, ПЛ.»
            h.addWidget(
                self._head_label(
                    "Дукаты",
                    54,
                    tip="Дукаты, которые ты получишь за продажу Баро Ки'Тиру",
                )
            )
            h.addWidget(
                self._head_label(
                    "Дукатов\nза 1 пл.",
                    66,
                    tip="Выгода: сколько дукатов ты получишь за 1 платину. Зелёным — не ниже порога.",
                )
            )
        price_tip = (
            "Цена за штуку по рангу: максимальный ранг — типичная цена ордеров этого ранга "
            "на Warframe.Market; остальные ранги — оценка «цена 0 ур. × N» (в списке — со знаком ≈)."
            if arcanes
            else "Типичная цена на Warframe.Market в платине: не самый дешёвый лот, "
            "а самое частое значение среди 4 самых дешёвых предложений."
        )
        h.addWidget(
            self._head_label(
                "Цена\nWFM, пл.",
                price_w,
                tip=price_tip,
            )
        )
        lay.addWidget(row)
        line = QFrame()
        line.setFixedHeight(1)
        line.setStyleSheet(f"background: {theme.BORDER}; border: none;")
        lay.addWidget(line)
        return box

    @staticmethod
    def _head_label(text: str, width: int = 0, *, right: bool = True, tip: str = "") -> QLabel:
        lab = QLabel(theme.caps(text))
        if width:
            lab.setFixedWidth(int(width))
        align = Qt.AlignmentFlag.AlignRight if right else Qt.AlignmentFlag.AlignLeft
        lab.setAlignment(align | Qt.AlignmentFlag.AlignBottom)
        lab.setStyleSheet(_caps_qss(theme.TEXT_DIM, 11, 1.2))
        if tip:
            lab.setToolTip(tip)
        return lab

    def _make_icon(self, row: dict[str, Any], px: Optional[int] = None) -> QLabel:
        """Icon slot: flat placeholder plate (no «◇» glyph) until the async icon arrives."""
        size = int(px or self._icon_px())
        side = size + 4
        icon = QLabel()
        icon.setFixedSize(side, side)
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon.setStyleSheet("background: transparent; border: none;")
        icon.setPixmap(_placeholder_pixmap(size))
        # 0.4.5: component sub-icon (Нейрооптика/Система/Ствол/…) instead of the whole
        # warframe/weapon picture; falls back to the usual thumb.
        path = preferred_icon_path(row)
        if self._icons is not None and path:
            key = icon_key_for(path)
            if key:
                pm = self._icons.request(path)
                if pm is not None:
                    self._paint_icon(icon, pm)
                self._icon_labels.setdefault(key, []).append(icon)
        return icon

    def _currency_pm(self, name: str, px: int) -> Any:
        try:
            from .icons import currency_pixmap

            return currency_pixmap(name, px)
        except Exception:
            return None

    def _make_ducats_widget(self, value: int, *, card: bool = False) -> QWidget:
        """Ducats: original ducat icon + amount (no 'дук.' text); muted, tabular."""
        box = QWidget()
        lay = QHBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        lay.addStretch(1)
        icon = QLabel()
        icon.setStyleSheet("background: transparent; border: none;")
        pm = self._currency_pm("ducats", 16 if card else 14)
        if pm is not None and not pm.isNull():
            icon.setPixmap(pm)
        lay.addWidget(icon, 0, Qt.AlignmentFlag.AlignVCenter)
        size = 12.5 if card else 11.5
        num = QLabel(str(int(value)))
        num.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        try:
            num.setFont(theme.tabular_font(size, 600 if card else 500))
        except Exception:  # noqa: BLE001
            pass
        num.setStyleSheet(
            f"color: {theme.TEXT if card else theme.TEXT_DIM}; font-size: {size}px;"
            f" font-weight: {'600' if card else '500'}; background: transparent;"
        )
        lay.addWidget(num, 0, Qt.AlignmentFlag.AlignVCenter)
        box.setToolTip("Дукаты за продажу Баро Ки'Тиру")
        return box

    _PRICE_TIP_OLD = (
        "Типичная онлайн-цена Warframe.Market (платина): самое частое значение "
        "среди 4 самых дешёвых предложений (не один самый дешёвый лот)"
    )
    #: Tooltip of «≈ ВСЕГО» / the «≈ — оценка …» hint (MF3 appends the rounding note).
    _SEL_TIP_BASE = (
        "≈ — оценка по типичным ценам Warframe.Market; фактическая продажа может отличаться"
    )

    @staticmethod
    def _fmt_platinum(value: Optional[float]) -> str:
        """0.8.3: display price — None→«—», integer→«90», fraction→«7,5» (one decimal, comma)."""
        if value is None:
            return "—"
        try:
            v = float(value)
        except (TypeError, ValueError):
            return "—"
        if not math.isfinite(v):
            return "—"
        if abs(v - round(v)) < 1e-9:
            return str(int(round(v)))
        return f"{v:.1f}".replace(".", ",")

    @classmethod
    def _price_text(cls, value: Optional[float], estimated: bool = False) -> str:
        """0.8.3 r2 (MF2): «≈ 30» for a formula estimate, «80» for a market price, «—» for none.

        The «≈» prefix is the on-screen cue that separates estimates (r=1..max−1,
        or a fallback formula) from real market orders (r0 / maxed with their slice).
        """
        txt = cls._fmt_platinum(value)
        if txt == "—" or not estimated:
            return txt
        return f"≈ {txt}"

    def _price_tooltip_for(self, item_id: Optional[str], rank: Optional[int], q: Any) -> str:
        """0.8.3: explain the arcane price (market vs formula estimate); old text otherwise."""
        if self._tab != "arcanes":
            return self._PRICE_TIP_OLD
        if rank is None:
            return "Ранг неизвестен — цена и продажа недоступны"
        if q is None or not getattr(q, "arcane", False):
            return "Цена ещё не загружена"
        try:
            r = int(rank or 0)
        except (TypeError, ValueError):
            r = 0
        mr_raw = getattr(q, "max_rank", None)
        if mr_raw is None:
            mr_raw = 5
        try:
            mr = int(mr_raw)
        except (TypeError, ValueError):
            mr = 5
        unit = self._arcane_unit(q, r)
        if unit is None:
            return "Цена ещё не загружена"
        ps = self._fmt_platinum(unit)
        r0 = getattr(q, "rank0_unit", None)
        mx = getattr(q, "max_unit", None)
        try:
            r0v = float(r0) if r0 is not None else None
        except (TypeError, ValueError):
            r0v = None
        try:
            mxv = float(mx) if mx is not None else None
        except (TypeError, ValueError):
            mxv = None
        est = self._arcane_estimated(q, r)
        if r >= mr:
            if mxv is not None and mxv > 0:
                return (
                    f"Максимальный ранг ({mr} ур.): типичная онлайн-цена "
                    f"Warframe.Market — {ps} пл. за шт."
                )
            return f"Ордеров {mr} ур. в онлайне нет — оценка: цена 0 ур. × {_arcane_need(mr)} = {ps} пл."
        if r == 0:
            if est:
                # F2: no rank-0 slice → inverse estimate from the max slice; it is NOT a
                # «typical online price» and must not be labelled as one.
                return (
                    "Нулевой ранг: ордеров 0 ур. в онлайне нет — оценка от максимума: "
                    f"{self._fmt_platinum(mxv)} / {_arcane_need(mr)} = {ps} пл. за шт."
                )
            txt = f"Нулевой ранг: типичная онлайн-цена Warframe.Market — {ps} пл. за шт."
            try:
                plat = getattr(q, "platinum", None)
                per = int(getattr(q, "per_trade", 0) or 0)
                if r0v is not None and r0v > 0 and per > 1 and plat is not None:
                    txt += (
                        f" (ордер {int(plat)} пл. за {per} шт. → {self._fmt_platinum(r0v)} пл./шт.)"
                    )
            except (TypeError, ValueError):
                pass
            return txt
        if r0v is not None and r0v > 0:
            return (
                f"Оценка для {r} ур.: цена 0 ур. ({self._fmt_platinum(r0v)} пл.) × "
                f"{_arcane_need(r)} = {ps} пл. за шт."
            )
        return (
            f"Ордеров 0 ур. в онлайне нет — оценка от цены макс. ранга: "
            f"{self._fmt_platinum(mxv)} × {_arcane_need(r)}/{_arcane_need(mr)}"
        )

    def _price_tooltip(self, row: dict[str, Any]) -> str:
        if self._rank_unknown(row):
            return "Ранг неизвестен — цена и продажа недоступны"
        if self._tab != "arcanes":
            return self._PRICE_TIP_OLD
        rank = row.get("rank")
        q = self._cached_quote(row.get("id"))
        return self._price_tooltip_for(row.get("id"), rank, q)

    def _make_price_widget(self, row: dict[str, Any], *, card: bool = False) -> QWidget:
        """Price: platinum icon + amount (no 'пл.' text); GOLD, tabular, right.

        0.8.3: the value is the **per-piece** cell price (``_cell_price`` — arcane rank
        unit or the old platinum price); ``_price_labels`` keeps ``(key, item_id, rank, label)``
        so the timer can refresh each cell by its own rank.
        """
        box = QWidget()
        lay = QHBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        lay.addStretch(1)
        icon = QLabel()
        icon.setStyleSheet("background: transparent; border: none;")
        pm = self._currency_pm("platinum", 15 if card else 13)
        if pm is not None and not pm.isNull():
            icon.setPixmap(pm)
        lay.addWidget(icon, 0, Qt.AlignmentFlag.AlignVCenter)
        label = QLabel("")
        label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(label, 0, Qt.AlignmentFlag.AlignVCenter)
        rank: Optional[int]
        try:
            rank = int(row["rank"]) if row.get("rank") is not None else None
        except (TypeError, ValueError):
            rank = None
        self._price_labels.append((self._row_key(row), str(row.get("id") or ""), rank, label))
        self._paint_price(
            label,
            self._cell_price(row),
            card=card,
            estimated=self._cell_estimated(row),
        )
        tip = self._price_tooltip(row)
        box.setToolTip(tip)
        label.setToolTip(tip)
        return box

    def _make_check_mark(self, iid: str, selected: bool, *, enabled: bool = True) -> _CheckMark:
        mark = _CheckMark(checked=selected, enabled=enabled)
        if enabled:
            self._check_marks.setdefault(iid, []).append(mark)
        return mark

    def _make_row(self, row: dict[str, Any]) -> QWidget:
        """List row (#row, 42 px): [✓] [icon] [×N] [name …] [rank/WFM] [дукаты] [выгода] [цена]."""
        w = SelectableFrame()
        w.setObjectName("row")
        listed = self._listed_order(row) is not None
        if listed:
            w.setProperty("listed", True)  # 0.4.1: highlighted — listed on Warframe.Market
        iid = self._row_key(row)
        selected = iid in self._selected
        if selected:
            w.setProperty("selected", True)  # 0.4.6: selected for the bulk sale
        w.clicked.connect(lambda r=row: self._on_item_clicked(r))
        if listed:
            w.setToolTip(
                f"{row.get('ru_name') or ''} · уже на продаже — изменить можно в «Моих ордерах»"
            )
        else:
            rank_note = self._rank_text(row)
            if self._rank_unknown(row):
                w.setToolTip(
                    f"{row.get('ru_name') or ''} · ранг неизвестен — продажа недоступна"
                )
            else:
                w.setToolTip(
                    f"{row.get('ru_name') or ''} · клик — выбрать для продажи"
                    + (f" · {rank_note}" if rank_note else "")
                )
        self._item_widgets.setdefault(iid, []).append(w)
        w.setFixedHeight(42)
        # 0.8.3 r2 (MF1): compact columns at the 1000×660 minimum window so the short
        # «макс. · N ур.» badge never forces the item name into an ellipsis.
        narrow = bool(getattr(self, "_narrow", False))
        gap = 4 if narrow else 8
        count_w = 24 if narrow else 38
        price_w = 60 if narrow else 62
        lay = QHBoxLayout(w)
        lay.setContentsMargins(12, 0, 12, 0)
        lay.setSpacing(gap)

        lay.addWidget(self._make_check_mark(iid, selected, enabled=not listed), 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(self._make_icon(row), 0, Qt.AlignmentFlag.AlignVCenter)

        count = int(row.get("count") or 0)
        cnt = QLabel(f"×{count}")
        cnt.setFixedWidth(count_w)
        cnt.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        try:
            cnt.setFont(theme.tabular_font(11.5, 600))
        except Exception:  # noqa: BLE001
            pass
        cnt.setStyleSheet(
            f"color: {theme.GOLD if count > 1 else theme.TEXT_MUTED}; font-size: 11.5px;"
            " font-weight: 600; background: transparent;"
        )
        lay.addWidget(cnt, 0, Qt.AlignmentFlag.AlignVCenter)

        name_color = theme.GOLD_BRIGHT if selected else theme.TEXT
        name = _ElidedLabel(str(row.get("ru_name") or "—"), name_color)
        name.setToolTip(str(row.get("ru_name") or ""))
        lay.addWidget(name, 1)
        self._name_labels.setdefault(iid, []).append((name, theme.TEXT))

        badge = self._make_rank_badge(row)
        if badge is not None:
            lay.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)

        wfm = self._wfm_mark(row)
        if wfm is not None:
            lay.addWidget(wfm, 0, Qt.AlignmentFlag.AlignVCenter)

        duc = row.get("ducats")
        if self._show_ducats() and duc:
            dw = self._make_ducats_widget(int(duc))
            dw.setFixedWidth(54)
            lay.addWidget(dw, 0, Qt.AlignmentFlag.AlignVCenter)
            unit = self._unit_price(row.get("id"))
            rv = (int(duc) / unit) if (unit and unit > 0) else None
            rl = QLabel("")
            rl.setFixedWidth(66)
            rl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            try:
                rl.setFont(theme.tabular_font(11.5, 600))
            except Exception:  # noqa: BLE001
                pass
            self._ratio_labels.append((str(row.get("id") or ""), rl, int(duc)))
            self._paint_ratio(rl, rv, duc=int(duc), unit=unit)
            lay.addWidget(rl, 0, Qt.AlignmentFlag.AlignVCenter)

        pw = self._make_price_widget(row)
        pw.setFixedWidth(price_w)
        lay.addWidget(pw, 0, Qt.AlignmentFlag.AlignVCenter)
        return w

    def _make_card(self, row: dict[str, Any]) -> QWidget:
        """Medium/large tile (#tile): [✓ ×N … rank/WFM] → centred icon → 2-line name →
        ducats/ratio → platinum price.  Vertical layout keeps the tile floor ~170 px so
        the responsive grid keeps 3 columns at 1130 px and drops to 2 at ~930 px."""
        card = SelectableFrame()
        card.setObjectName("tile")
        listed = self._listed_order(row) is not None
        if listed:
            card.setProperty("listed", True)  # 0.4.1: highlighted — listed on Warframe.Market
        iid = self._row_key(row)
        selected = iid in self._selected
        if selected:
            card.setProperty("selected", True)  # 0.4.6: selected for the bulk sale
        card.clicked.connect(lambda r=row: self._on_item_clicked(r))
        self._item_widgets.setdefault(iid, []).append(card)
        big = self._size == "large"
        card.setMinimumWidth(170 if big else 164)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(10, 8, 10, 10)
        lay.setSpacing(5)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)
        top.addWidget(
            self._make_check_mark(iid, selected, enabled=not listed), 0, Qt.AlignmentFlag.AlignVCenter
        )
        count = int(row.get("count") or 0)
        cnt_lbl = QLabel(f"×{count}")
        try:
            cnt_lbl.setFont(theme.tabular_font(11.5, 600))
        except Exception:  # noqa: BLE001
            pass
        # Б1: the tile carries the count as a corner gold label (like the ref5 tiles)
        cnt_lbl.setStyleSheet(
            f"color: {theme.GOLD}; font-size: 12px;"
            " font-weight: 600; background: transparent;"
        )
        top.addWidget(cnt_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        top.addStretch(1)
        badge = self._make_rank_badge(row, card=True)
        if badge is not None:
            top.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)
        wfm = self._wfm_mark(row)
        if wfm is not None:
            top.addWidget(wfm, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(top)

        icon_row = QHBoxLayout()
        icon_row.setContentsMargins(0, 0, 0, 0)
        icon_row.setSpacing(0)
        icon_row.addStretch(1)
        icon_row.addWidget(self._make_icon(row), 0, Qt.AlignmentFlag.AlignVCenter)
        icon_row.addStretch(1)
        lay.addLayout(icon_row)

        name_color = theme.GOLD_BRIGHT if selected else theme.TEXT
        name = QLabel(str(row.get("ru_name") or "—"))
        name.setWordWrap(True)
        name.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        name.setStyleSheet(
            f"color: {name_color}; font-family: {theme.STACK_BODY}; font-size: 12px;"
            " font-weight: 500; background: transparent;"
        )
        name.setMinimumWidth(140)
        lay.addWidget(name)
        self._name_labels.setdefault(iid, []).append((name, theme.TEXT))

        duc = row.get("ducats")
        meta = QHBoxLayout()
        meta.setContentsMargins(0, 0, 0, 0)
        meta.setSpacing(6)
        meta.addStretch(1)
        if self._show_ducats() and duc:
            meta.addWidget(
                self._make_ducats_widget(int(duc), card=True), 0, Qt.AlignmentFlag.AlignVCenter
            )
            unit = self._unit_price(row.get("id"))
            rv = (int(duc) / unit) if (unit and unit > 0) else None
            rl = QLabel("")
            rl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            try:
                rl.setFont(theme.tabular_font(11.5, 600))
            except Exception:  # noqa: BLE001
                pass
            self._ratio_labels.append((str(row.get("id") or ""), rl, int(duc)))
            self._paint_ratio(rl, rv, duc=int(duc), unit=unit)
            meta.addWidget(rl, 0, Qt.AlignmentFlag.AlignVCenter)
        meta.addStretch(1)
        lay.addLayout(meta)

        price_row = QHBoxLayout()
        price_row.setContentsMargins(0, 0, 0, 0)
        price_row.setSpacing(0)
        price_row.addStretch(1)
        price_row.addWidget(self._make_price_widget(row, card=True), 0, Qt.AlignmentFlag.AlignVCenter)
        price_row.addStretch(1)
        lay.addLayout(price_row)

        if listed:
            card.setToolTip(
                f"{row.get('ru_name') or ''} · уже на продаже — изменить можно в «Моих ордерах»"
            )
        else:
            rank_note = self._rank_text(row)
            card.setToolTip(
                f"{row.get('ru_name') or ''} · клик — выбрать для продажи"
                + (f" · {rank_note}" if rank_note else "")
            )
        return card

    # ------------------------------------------------------------------ arcane rank (0.3.14)
    @staticmethod
    def _cell_short(row: dict[str, Any]) -> str:
        """0.8.3: short cell label for the rail / BatchSellDialog: «макс. · 5 ур.» / «4 ур.»."""
        if InventoryPage._rank_unknown(row):
            return "ранг неизвестен"
        if "is_maxed" not in row:
            return ""
        try:
            rank = int(row.get("rank") or 0)
        except (TypeError, ValueError):
            rank = 0
        return f"макс. · {rank} ур." if row.get("is_maxed") else f"{rank} ур."

    @staticmethod
    def _rank_text(row: dict[str, Any]) -> str:
        """Badge text: cells → «макс. · 5 ур.» / «4 ур.» / «0 ур.» (0.8.3 r2, MF1).

        The short form is used for the badge in **both** list rows and tiles so it never
        clips at 1000×660 / 1130×821; the full wording («Максимальный ранг — цена по
        ордерам N ур. …») lives in the badge tooltip.

        Legacy aggregate rows (no ``is_maxed``) keep the old «ур. 5 (+4)» wording —
        it stays as the fallback for aggregates/other callers.
        """
        if InventoryPage._rank_unknown(row):
            return "ранг неизвестен"
        ranks = row.get("ranks") or {}
        if not ranks:
            return ""
        if "is_maxed" in row:
            try:
                rank = int(row.get("rank") or 0)
            except (TypeError, ValueError):
                rank = 0
            return f"макс. · {rank} ур." if row.get("is_maxed") else f"{rank} ур."
        try:
            items = sorted(((int(k), int(v)) for k, v in ranks.items()), key=lambda kv: -kv[0])
        except (TypeError, ValueError):
            return ""
        top = items[0][0]
        extra = sum(v for _, v in items[1:])
        text = f"ур. {top}"
        if extra:
            text += f" (+{extra})"
        return text

    def _make_rank_badge(self, row: dict[str, Any], *, card: bool = False) -> Optional[QLabel]:
        """Rank badge for an arcane cell — flat ``#badge`` (gold / muted), CAPS display.

        0.8.3: maxed → «макс. · 5 ур.» (gold, tooltip «цена по ордерам N ур.»);
        other cells → «4 ур.» / «0 ур.» (muted, tooltip «цена-оценка: цена 0 ур. × N»).
        Legacy aggregates (no ``is_maxed``) keep the old «ур. N (+M)» rules.
        """
        text = self._rank_text(row)
        if not text:
            return None
        cell = "is_maxed" in row
        ranks = row.get("ranks") or {}
        mr_raw = row.get("max_rank")
        try:
            top = max(int(k) for k in ranks) if ranks else int(row.get("rank") or 0)
        except (TypeError, ValueError):
            top = int(row.get("rank") or 0) if cell else 0
        try:
            mr = int(mr_raw) if mr_raw is not None else 5
        except (TypeError, ValueError):
            mr = 5
        badge = QLabel(text)
        badge.setObjectName("badge")
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge.setFixedHeight(18)
        badge.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        _force_caps(badge)
        if self._rank_unknown(row):
            badge.setProperty("tone", "muted")
            badge.setToolTip("Ранг неизвестен — цена и продажа недоступны")
            return badge
        if cell:
            if row.get("rank") is None:
                badge.setProperty("tone", "muted")
                badge.setToolTip("Ранг неизвестен — цена и продажа недоступны")
                return badge
            badge.setProperty("tone", "gold" if row.get("is_maxed") else "muted")
            rank = top
            lines = [f"Уровень прокачки: {rank} из {mr}"]
            if row.get("is_maxed"):
                lines.append(f"Максимальный ранг — цена по ордерам {mr} ур. Warframe.Market")
            else:
                lines.append(
                    f"Не максимальный ранг — цена-оценка: цена 0 ур. × {_arcane_need(rank)}"
                )
            copies_src = row.get("all_ranks") or ranks
            try:
                total_copies = sum(int(v) for v in copies_src.values())
            except Exception:  # noqa: BLE001
                total_copies = 0
            if total_copies > 1:
                try:
                    lines.append(
                        "Копии: "
                        + ", ".join(
                            f"ур. {lvl} ×{n}"
                            for lvl, n in sorted(
                                ((int(k), int(v)) for k, v in copies_src.items()),
                                key=lambda kv: -kv[0],
                            )
                        )
                    )
                except Exception:  # noqa: BLE001
                    pass
            badge.setToolTip("\n".join(lines))
            return badge
        # incomplete rank -> muted hairline badge; maxed -> gold hairline badge
        badge.setProperty("tone", "muted" if (mr_raw is not None and top < mr) else "gold")
        lines = [f"Уровень прокачки: {top}" + (f" из {mr}" if mr_raw is not None else "")]
        if sum(int(v) for v in ranks.values()) > 1:
            lines.append(
                "Копии: "
                + ", ".join(
                    f"ур. {lvl} ×{n}"
                    for lvl, n in sorted(
                        ((int(k), int(v)) for k, v in ranks.items()), key=lambda kv: -kv[0]
                    )
                )
            )
        badge.setToolTip("\n".join(lines))
        return badge

    @staticmethod
    def _fmt_num(value: float, digits: int = 1) -> str:
        return f"{value:.{digits}f}".replace(".", ",")

    @classmethod
    def _ratio_text(cls, rv: Optional[float]) -> str:
        if rv is None:
            return "—"
        txt = cls._fmt_num(rv, 1)
        if txt.endswith(",0"):
            txt = txt[:-2]
        return "×" + txt

    def _paint_ratio(
        self,
        label: QLabel,
        rv: Optional[float],
        *,
        duc: int = 0,
        unit: Optional[float] = None,
    ) -> None:
        """Ducats-per-platinum value («×7,5»): TEXT_DIM, GREEN only when it passes the threshold."""
        label.setText(self._ratio_text(rv))
        size = 11.5
        if rv is None:
            label.setStyleSheet(
                f"color: {theme.TEXT_MUTED}; font-size: {size}px; font-weight: 500; background: transparent;"
            )
            label.setToolTip("Цена ещё не загружена — выгода неизвестна")
            return
        if rv >= self._min_ratio:
            color = theme.GREEN
        else:
            color = theme.TEXT_DIM
        label.setStyleSheet(
            f"color: {color}; font-size: {size}px; font-weight: 600; background: transparent;"
        )
        extra = ""
        if duc and unit and unit > 0:
            u = f"{unit:g}".replace(".", ",")
            extra = f" ({duc} дук. / {u} плат)"
        label.setToolTip(
            f"Выгода: {self._fmt_num(rv)} дук. за 1 плат.{extra} · порог {self._min_ratio} дук./пл"
        )

    @classmethod
    def _paint_price(
        cls,
        label: QLabel,
        platinum: Optional[float],
        *,
        card: bool = False,
        estimated: bool = False,
    ) -> None:
        """Price value: GOLD (GOLD_BRIGHT on tiles) with tabular digits; «—» muted.

        0.8.3: accepts a float per-piece price — integer («90») or one decimal («7,5», «112,5»).
        0.8.3 r2 (MF2): formula estimates are shown as «≈ 30» (market orders stay «80»).
        """
        size = 15.0 if card else 12.5
        try:
            label.setFont(theme.tabular_font(size, 600))
        except Exception:  # noqa: BLE001
            pass
        if platinum is None:
            label.setText("—")
            label.setStyleSheet(
                f"color: {theme.TEXT_MUTED}; font-size: {size}px; font-weight: 500; background: transparent;"
            )
        else:
            label.setText(cls._price_text(platinum, estimated))
            color = theme.GOLD_BRIGHT if card else theme.GOLD
            label.setStyleSheet(
                f"color: {color}; font-size: {size}px; font-weight: 600; background: transparent;"
            )

    def _paint_icon(self, label: QLabel, pm: Any) -> None:
        px = self._icon_px()
        try:
            label.setText("")
            label.setPixmap(
                pm.scaled(
                    px,
                    px,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
        except Exception:
            pass

    def _on_icon_ready(self, key: str) -> None:
        if self._icons is None:
            return
        pm = self._icons.pixmap(key)
        if pm is None:
            return
        for label in self._icon_labels.get(key, []):
            self._paint_icon(label, pm)

    # ------------------------------------------------------------------ prices
    def _prefetch_prices(self, rows: list[dict[str, Any]]) -> None:
        """0.8.3: group cells by item and pass the needed ranks to ``MarketClient.prefetch``.

        Non-arcanes: the old ``[{"id", "slug"}]`` shape (no ``ranks`` key → 1 GET).
        Arcanes: one entry per item with ``ranks=[0, 5, …]`` — the union of the ranks
        of its cells (e.g. ``{0, 5}`` for an item with a maxed + an unmaxed copy).
        """
        by_id: dict[str, dict[str, Any]] = {}
        for r in rows:
            if self._rank_unknown(r):
                continue  # unknown rank (arcanes or mods): no price request at all
            iid, slug = r.get("id"), r.get("slug")
            if not iid or not slug:
                continue
            ent = by_id.setdefault(str(iid), {"id": iid, "slug": slug})
            if self._tab == "arcanes" and r.get("rank") is not None:
                try:
                    ent.setdefault("ranks", set()).add(int(r["rank"]))
                except (TypeError, ValueError):
                    pass
        items = [
            ({**e, "ranks": sorted(e["ranks"])} if "ranks" in e else e) for e in by_id.values()
        ]
        if not items:
            return
        try:
            self._controller.market.prefetch(items)
        except Exception:
            pass

    def _tick(self) -> None:
        if not self.isVisible():
            return
        changed = False
        unknown_keys = getattr(self, "_unknown_rank_keys", set())
        for _key, item_id, rank, label in self._price_labels:
            if not item_id or _key in unknown_keys:
                continue  # unknown rank: never paint a cached price into the row
            p = self._peek_cell_price(item_id, rank)  # 0.8.3: per-rank price for arcane cells
            est = self._peek_cell_estimated(item_id, rank)  # MF2: «≈» for formula estimates
            want = self._price_text(p, est)
            if label.text() != want:
                self._paint_price(label, p, card=(self._size != "small"), estimated=est)
                # the tooltip explains market-vs-estimate, so it follows the quote too
                tip = self._price_tooltip_for(item_id, rank, self._peek_quote(item_id))
                try:
                    label.setToolTip(tip)
                    parent = label.parentWidget()
                    if parent is not None:
                        parent.setToolTip(tip)
                except Exception:  # noqa: BLE001
                    pass
                changed = True
        if changed and self._selected:
            # 0.8.3: prices arrive asynchronously — keep the rail total / per-cell sums fresh
            try:
                self._update_selection_bar()
            except Exception:  # noqa: BLE001
                pass
        for item_id, label, duc in self._ratio_labels:
            unit = self._peek_unit(item_id)
            rv = (duc / unit) if (duc and unit and unit > 0) else None
            if label.text() != self._ratio_text(rv):
                self._paint_ratio(label, rv, duc=duc, unit=unit)
                changed = True
        filter_active = self._ratio_filter_active()
        if filter_active:
            # hidden rows wait for their price too — watch the unpriced count and re-filter
            unpriced = self._count_unpriced()
            if unpriced != self._last_unpriced:
                self._last_unpriced = unpriced
                self._sort_dirty = True
        if changed and (self._sort == "price" or filter_active):
            self._sort_dirty = True
        if self._sort_dirty and (self._sort == "price" or filter_active):
            market = getattr(self._controller, "market", None)
            try:
                pending = int(market._queue.qsize())
            except Exception:
                pending = 0
            if pending == 0 or time.monotonic() - self._last_rebuild_ts >= 5.0:
                self._rebuild()
