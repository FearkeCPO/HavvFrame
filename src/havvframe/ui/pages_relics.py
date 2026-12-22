"""Relics page (0.8.2 «Warframe UI»): «РЕЛИКВИИ» — kicker + H1, ≤3 control rows, list/grid, rail.

0.8.2 (owner feedback): the tile price block follows the ACTIVE sort — for gold / silver / bronze
a two-line block «ЗОЛОТО  60 ◈» + «СРЕДНЕЕ  ≈ 11,5 ◈» (chosen rarity as the primary GOLD value +
the mean reward price in off-white); for «Средняя цена» — «СРЕДНЕЕ ≈ Y ◈»; for «Уже есть» and
«Фарм отголосков» — the plain mean «≈ Y ◈» as before.  The list header softly highlights the
column that drives the current sort (accent colour + 2 px underline): gold/silver/bronze, mean
(for «Средняя цена» / «Фарм отголосков») or «У тебя» (for «Уже есть»).  The «?» tooltip and the
dynamic sort-combo tooltip explain this.  Tile height is fixed per state: +18 px for the
two-line rarity sorts; missing quotes render as «—» (muted).
Round-4 polish: the tile price labels are 11 px (was 10); both price lines carry the small
platinum mark (and the single-line «СРЕДНЕЕ» does too; default «≈ Y ◈» keeps it); the
direction button lives in a fixed 94 px slot, so the toolbar does not shift on sort changes.

0.8.1 defaults (owner feedback — "just fix the initial order"):
- the FIRST tab is «МОИ РЕЛИКВИИ» (key ``mine``) and it is the default: the page opens on the
  player's own relics (``owned > 0``), «ВСЕ РЕЛИКВИИ» (key ``all``) is one click away; the
  choice is kept while the page lives (reloads / page switches do not reset it);
- the default view size is «СРЕДНИЙ» (``medium``) — 4 tile columns at 1200 px (3 at 1000 px) —
  regardless of the shared ``item_view_size`` config; СПИСОК / СРЕДНИЙ / БОЛЬШОЙ stay available
  (``_on_size`` still writes the user's pick to the config, so the Inventory page keeps following it;
  ``sync_size`` is a no-op hook so the config never overrides the «Средний» default on open);
- empty «Мои реликвии» (no owned relics, or none in the chosen era) shows a clear empty state with a
  ghost CTA «ПОКАЗАТЬ ВСЕ РЕЛИКВИИ» → switches to tab «Все реликвии» (era reset to «Все»);
  an empty search shows «СБРОСИТЬ ПОИСК» which clears only the query and keeps the current tab/era.

Layout follows the Inventory page / ANALYSIS §5.4 (same language as ref6), round-2 critique:
- header: gold CAPS kicker «КОЛЛЕКЦИЯ РЕЛИКВИЙ» + H1 «РЕЛИКВИИ» (Forum CAPS, GOLD_BRIGHT) + ghost
  «ОБНОВИТЬ»; 1 px gold rule with a diamond at the end (``chrome.GoldRule``);
- row 1: mode tabs «ВСЕ РЕЛИКВИИ» / «МОИ РЕЛИКВИИ» (#tab, CAPS) + collection counters on the right:
  «СОБРАНО 146 из 840» (distinct relic bases owned of all in game) and «СИЯЮЩИХ 14 из 146»
  (of your collected bases — how many are refined to Radiant);
- row 2: era filter chips (#chip, CAPS) + «?» help button (price/sort/counter legend in its tooltip,
  no legend line) + count label;
- row 3: toolbar — #search (gold frame), #sort, price-direction #chip, «Вид:» + #seg sizes (right);
- content: list (#row, 44 px, hairline, price-badge columns) or tile grid (#tile: medium 4 / large 3 columns
  at 1200 px, 3 columns at 1000 px, fixed height) on the left + fixed 232 px rail on the right
  (``chrome.ChamferPanel`` when available, else #rail);
- tiles never expand: the reward composition is shown only in the right rail and in the tooltip.
  When a search matches rewards, the matched rewards are highlighted in the rail (gold, weight 600),
  the rail header shows «СОВПАЛО: N» and the first hit is auto-selected; the tooltip marks them «→»;
- rail empty state: large translucent emblem (``icons.make_watermark_pixmap``) + «ВЫБЕРИТЕ РЕЛИКВИЮ»
+ «Чтобы посмотреть доступные награды, выберите реликвию слева.»;
  when the shown list is EMPTY the rail never asks to pick a relic — it shows a state-aware hint:
  no owned relics → «ПОКА НЕЧЕГО ПОКАЗАТЬ» + «В инвентаре нет реликвий — открой «Все реликвии»…»;
  empty search → «НИЧЕГО НЕ НАЙДЕНО» + «Измени запрос или сбрось поиск.»; empty era → «В ЭТОЙ ЭРЕ ПУСТО»;
- rail selected: name, era / ×N, badges (tier, «В ХРАНИЛИЩЕ», «НА WFM»), rewards grouped by rarity
  (Rare/Uncommon/Common with RARITY_* squares) and platinum prices, «СРЕДНЯЯ ЦЕНА» + platinum mark,
  ghost «СНЯТЬ ВЫДЕЛЕНИЕ». Clicking a row/tile selects it, clicking again clears the selection.
- empty search: message + ghost «СБРОСИТЬ ПОИСК» (clears only the query; the current tab/era stay);
  «ПОКАЗАТЬ ВСЕ РЕЛИКВИИ» (switches to ``all``).
- 1000 px: list rows become two-line (name + ×N, then era + compact badges), table head hidden;
  the grid stays 3 columns without horizontal scrolling.

Data / sorting / price prefetch logic is unchanged since 0.4.x:
- sorts: «УЖЕ ЕСТЬ» (owned desc, then era/code), ЗОЛОТО / СЕРЕБРО / БРОНЗА (max price of that rarity in the
  relic) or СРЕДНЯЯ ЦЕНА (mean price of its rewards — not expected value), «ФАРМ ОТГОЛОСКОВ»
  (cheapest rewards first);
- small = list; medium = 4 columns (at 1200); large = 3 columns with a wider tile and bigger icons;
- prices are prefetched only for «Мои реликвии» / a price sort / a search (no boot-time market flooding).

Test hooks kept: RelicsPage, set_mode / set_era, _mode / _era / _sort / _reverse / _size, _size_sel, _sort_box,
_dir_btn, _search / _query, _relics / _view, _filtered / _sorted / _reward_line / _rebuild / _select, _price_of,
_count_label, _make_icon, _tooltip, _relic_tier, _relic_icon_file.
"""
from __future__ import annotations

import time
from typing import Any, Optional

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..core.paths import assets_dir
from . import theme
from .data import ERA_ORDER, ERA_RU, RARITY_RU, apply_owned, relic_data, relic_prices
from .item_icons import key_for as icon_key_for
from .widgets import (
    SIZE_LIMIT,
    PriceBadges,
    SizeSelector,
    normalize_size,
)

MAX_ROWS = 250
#: 0.4.10: bundled per-era/tier relic art (WFCD/warframe-items, data/img/Relic*.png).
#: WFCD maps the Vanguard era to the Axi art and Requiem to the Immortal art.
_RELIC_ERA_ART = {
    "Axi": "Axi",
    "Lith": "Lith",
    "Meso": "Meso",
    "Neo": "Neo",
    "Requiem": "Immortal",
    "Vanguard": "Axi",
}
#: WFCD letters: A = Exceptional, B = Flawless, C = Radiant, D = Intact.
_RELIC_TIER_LETTER = {"Exceptional": "A", "Flawless": "B", "Radiant": "C", "Intact": "D"}
_RELIC_TIER_RANK = {"Intact": 0, "Exceptional": 1, "Flawless": 2, "Radiant": 3}
_RELIC_TIER_RU = {
    "Intact": "Неповреждённая",
    "Exceptional": "Улучшенная",
    "Flawless": "Безупречная",
    "Radiant": "Сияющая",
}
_RELIC_PIXMAPS: dict[str, Any] = {}
#: era-art letter -> resolved asset path (assets_dir() is not re-resolved per row).
_RELIC_ART_PATHS: dict[tuple[str, str], str] = {}
#: small generic pixmap cache (watermark emblem).
_PX_CACHE: dict[Any, Any] = {}
_SORT_MODES = [
    ("default", "УЖЕ ЕСТЬ"),
    ("gold", "ЗОЛОТО"),
    ("silver", "СЕРЕБРО"),
    ("bronze", "БРОНЗА"),
    ("avg", "СРЕДНЯЯ ЦЕНА"),
    # 0.3.10: cheapest rewards first — the junk relics you crack for Void Traces
    # («Отголоски Бездны»), not for loot.
    ("farm", "ФАРМ ОТГОЛОСКОВ"),
]
#: price-badge columns of the list view: (key, CAPS caption, fixed width px).
#: Widths are passed explicitly to PriceBadges so the table header lines up.
_PRICE_COLS = (
    ("gold", "ЗОЛОТО", 62),
    ("silver", "СЕРЕБРО", 62),
    ("bronze", "БРОНЗА", 62),
    ("avg", "СРЕДНЯЯ ЦЕНА", 100),
)
_PRICE_WIDTHS = {key: width for key, _caption, width in _PRICE_COLS}
#: compact badges for the two-line list rows on narrow (1000 px) windows.
_PRICE_COMPACT = {"gold": 54, "silver": 54, "bronze": 54, "avg": 68}
#: 0.8.2: the tile price block mirrors the active sort — rarity sorts show the chosen
#: rarity price + the mean reward price; «Средняя цена» shows a labelled mean; default/farm
#: stay a plain mean.  Labels/colors for the tile price block:
_RARITY_SORTS = ("gold", "silver", "bronze")
_PRICE_LABEL = {"gold": "ЗОЛОТО", "silver": "СЕРЕБРО", "bronze": "БРОНЗА", "avg": "СРЕДНЕЕ"}
_PRICE_COLOR = {
    "gold": theme.RARITY_GOLD,
    "silver": theme.RARITY_SILVER,
    "bronze": theme.RARITY_BRONZE,
    "avg": theme.GOLD_BRIGHT,
}
_PRICE_RARITY = {"gold": "Rare", "silver": "Uncommon", "bronze": "Common"}
#: prepositional forms for «сортировка по …» in the tooltips.
_SORT_RU_PREP = {
    "gold": "золоту",
    "silver": "серебру",
    "bronze": "бронзе",
    "avg": "средней цене",
    "farm": "средней цене",
}
_RARITY_ORDER = ("Rare", "Uncommon", "Common")
_RARITY_COLOR = {
    "Rare": theme.RARITY_GOLD,
    "Uncommon": theme.RARITY_SILVER,
    "Common": theme.RARITY_BRONZE,
}
#: relic art size (px) per view: list icon 28; tile icons 64 (medium) / 84 (large).
_ICON_PX = {"small": 28, "medium": 64, "large": 84}
#: tile grid: 1200 px → medium 4 columns × ~156, large 3 × ~212; 1000 px → 3 columns.
_GRID_COLUMNS = {"medium": 4, "large": 3}
_TILE_MIN_W = {"medium": 140, "large": 140}
#: fixed tile height (critique Б4: the tile must never grow with a search query).
_TILE_H = {"medium": 170, "large": 190}
#: 0.8.2: rarity sorts add a second price line («выбранная редкость» + «среднее») → +18 px.
_TILE_H_SORT = {"medium": 188, "large": 208}
_LIST_HEAD_H = 28
#: list rows: 40 → 44 px (critique W4).
_ROW_H = 44
#: below this viewport width the list switches to two-line rows and the table head is hidden.
_NARROW_W = 650
#: width of the fixed icon column in the list (icon + 4 px padding in _make_icon).
_LIST_ICON_W = _ICON_PX["small"] + 4
_LIST_ERA_W = 56
_LIST_OWNED_W = 52
_KICKER_TEXT = "Коллекция реликвий"
_HELP_TEXT = (
    "Цены — платина Warframe.Market:\n"
    "• ЗОЛОТО / СЕРЕБРО / БРОНЗА — самая дорогая награда этой редкости;\n"
    "• ≈ / СРЕДНЕЕ — средняя цена всех наград реликвии (не ожидаемая ценность).\n"
    "В плитке: при сортировке по золоту / серебру / бронзе — цена этой награды + средняя\n"
    "цена релика; при «УЖЕ ЕСТЬ» и «ФАРМ ОТГОЛОСКОВ» — только средняя.\n"
    "В списке активная колонка сортировки подчёркнута в шапке.\n"
    "Состав и цены наград — в панели справа; полный список цен — в подсказке к плитке.\n\n"
    "СОБРАНО — сколько разных реликвий есть у тебя из всех, что есть в игре.\n"
    "СИЯЮЩИХ — сколько из твоих собранных реликвий улучшено до «Сияющей».\n"
    "Сортировка «Средняя цена» — по средней цене наград, а не по шансу выпадения."
)
#: 0.8.2: dynamic tooltip of the sort combo — explains what the tile price block shows.
_SORT_TIPS = {
    "default": "Сортировка: сначала реликвии, которые уже есть у тебя (по количеству).\n"
    "В плитках — средняя цена релика.",
    "gold": "Сортировка по золоту: сначала реликвии с самой дорогой золотой наградой.\n"
    "В плитках — цена золотой награды и средняя цена релика; в списке подчёркнута колонка «ЗОЛОТО».",
    "silver": "Сортировка по серебру: сначала реликвии с самой дорогой серебряной наградой.\n"
    "В плитках — цена серебряной награды и средняя цена релика; в списке подчёркнута колонка «СЕРЕБРО».",
    "bronze": "Сортировка по бронзе: сначала реликвии с самой дорогой бронзовой наградой.\n"
    "В плитках — цена бронзовой награды и средняя цена релика; в списке подчёркнута колонка «БРОНЗА».",
    "avg": "Сортировка по средней цене наград реликвии (не ожидаемая ценность).\n"
    "В плитках — «СРЕДНЕЕ ≈ …», в списке подчёркнута колонка «СРЕДНЯЯ ЦЕНА».",
    "farm": "Сначала самые дешёвые реликвии — для фарма отголосков.\n"
    "В плитках — средняя цена релика; в списке подчёркнута колонка «СРЕДНЯЯ ЦЕНА».",
}
_RAIL_EMPTY_TITLE = "Выберите реликвию"
_RAIL_EMPTY_HINT = "Чтобы посмотреть доступные награды, выберите реликвию слева."


def _caps_qss(color: str, px: float = 11.0, tracking: float = 1.2) -> str:
    """Inline QSS for a short CAPS label (Exo 2, 600, letter-spaced)."""
    return (
        f"font-family: {theme.STACK_CAPS}; color: {color}; font-size: {px}px;"
        f" font-weight: 600; letter-spacing: {tracking}px; background: transparent;"
    )


def _make_kicker(text: str) -> QLabel:
    """Gold 10 px CAPS kicker above H1 (``chrome.kicker`` when present; local fallback)."""
    try:
        from .chrome import kicker as _chrome_kicker

        return _chrome_kicker(text)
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
        from PySide6.QtCore import QPointF
        from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF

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
            r = 2.5
            p.drawPolygon(
                QPolygonF(
                    [QPointF(cx, y - r), QPointF(cx + r, y), QPointF(cx, y + r), QPointF(cx - r, y)]
                )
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


def _watermark_pixmap(size: int = 108, opacity: float = 0.09) -> Any:
    """Translucent emblem for the empty rail (``icons.make_watermark_pixmap``; local fallback)."""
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
        try:
            from PySide6.QtGui import QPainter, QPixmap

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
            pm = None
    if pm is None:
        from PySide6.QtGui import QPixmap

        pm = QPixmap()
    _PX_CACHE[key] = pm
    return pm


class _ClickFrame(QFrame):
    """Clickable flat row/tile (0.4.6 pattern, local so the page does not depend on widgets.py)."""

    clicked = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def mouseReleaseEvent(self, ev: Any) -> None:  # noqa: N802
        try:
            from PySide6.QtCore import QPointF

            pos = ev.position() if hasattr(ev, "position") else QPointF(ev.pos())
            if ev.button() == Qt.MouseButton.LeftButton and self.rect().contains(pos.toPoint()):
                self.clicked.emit()
        except Exception:  # noqa: BLE001
            pass
        try:
            super().mouseReleaseEvent(ev)
        except Exception:  # noqa: BLE001
            pass


def _avg_text(avg: Any) -> str:
    """«≈ 11,5» (comma decimal, «≈» = mean of the relic's rewards — not expected value)."""
    if avg is None:
        return "—"
    return f"≈ {float(avg):.1f}".replace(".", ",")


def _plat_mark(px: int = 12) -> Optional[QLabel]:
    """Small platinum mark (currency icon), or None when icons are unavailable."""
    try:
        from .icons import currency_pixmap

        pm = currency_pixmap("platinum", int(px))
    except Exception:  # noqa: BLE001
        pm = None
    if pm is None or pm.isNull():
        return None
    lab = QLabel()
    lab.setPixmap(pm)
    lab.setFixedSize(int(px) + 2, int(px) + 2)
    lab.setAlignment(Qt.AlignmentFlag.AlignCenter)
    lab.setStyleSheet("background: transparent; border: none;")
    lab.setToolTip("Платина")
    return lab


class _TilePrice(QWidget):
    """0.8.2: the price block under a relic tile's name — it mirrors the active sort.

    - sort ``gold`` / ``silver`` / ``bronze``: two lines in a small grid —
      «ЗОЛОТО  60 ◈» (the sorted rarity, primary / GOLD) and
      «СРЕДНЕЕ  ≈ 11,5 ◈» (mean reward price, secondary / off-white);
    - sort ``avg``: one line «СРЕДНЕЕ ≈ 11,5 ◈»;
    - sort ``default`` / ``farm``: one line «≈ 11,5 ◈» (the mean price, as before).

    Missing quotes render as «—» (muted); ``set_prices`` updates labels/icons in place
    (used by ``_tick`` when fresh market quotes arrive).
    """

    def __init__(self, kind: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._kind = kind if kind in _RARITY_SORTS else "avg"
        self._two_line = self._kind in _RARITY_SORTS
        self._labelled_avg = kind == "avg"
        self._main_val: Optional[QLabel] = None
        self._main_icon: Optional[QLabel] = None
        self._avg_val: Optional[QLabel] = None
        self._avg_icon: Optional[QLabel] = None
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(1)

        avg_tip = (
            "Средняя цена наград реликвии по известным ценам Warframe.Market "
            "(не ожидаемая ценность)"
        )

        def _label(text: str, color: str, tip: str = "") -> QLabel:
            lab = QLabel(theme.caps(text))
            # 0.8.2 round 4 (design review): 10 px labels were "на пределе" — 11 px / +1.0
            # tracking is the table-head size and fits the 3-column 1000 px tile (~121 px inner).
            lab.setStyleSheet(_caps_qss(color, 11, 1.0))
            if tip:
                lab.setToolTip(tip)
            lab.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            return lab

        def _value(px: int, color: str, tip: str) -> QLabel:
            lab = QLabel("—")
            lab.setFont(theme.tabular_font(px, 600))
            lab.setStyleSheet(f"color: {color};")
            lab.setToolTip(tip)
            lab.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            return lab

        if self._two_line:
            rarity = _PRICE_RARITY.get(self._kind, "")
            rarity_ru = RARITY_RU.get(rarity, rarity)
            main_tip = (
                f"Цена награды «{rarity_ru}» — самая дорогая в этой редкости, платина "
                f"(сортировка по {_SORT_RU_PREP.get(self._kind, self._kind)})"
            )
            grid = QGridLayout()
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setHorizontalSpacing(3)
            grid.setVerticalSpacing(0)
            rlab = _label(
                _PRICE_LABEL[self._kind],
                _PRICE_COLOR.get(self._kind, theme.GOLD_BRIGHT),
                main_tip,
            )
            grid.addWidget(rlab, 0, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            self._main_val = _value(13, theme.GOLD, main_tip)
            grid.addWidget(
                self._main_val, 0, 1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            self._main_icon = _plat_mark(12)
            if self._main_icon is not None:
                grid.addWidget(
                    self._main_icon, 0, 2, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
                )
            alab = _label("Среднее", theme.TEXT_MUTED, avg_tip)
            grid.addWidget(alab, 1, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            self._avg_val = _value(12, theme.TEXT, avg_tip)
            grid.addWidget(
                self._avg_val, 1, 1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            # 0.8.2 round 4: the mean line carries the same small platinum mark as the
            # single-line «СРЕДНЕЕ ≈ Y ◈» variant (and as the default «≈ Y ◈»); tight 3 px
            # column gaps keep the block ≈114 px wide → fits the 1000 px 3-column tile.
            self._avg_icon = _plat_mark(12)
            if self._avg_icon is not None:
                grid.addWidget(
                    self._avg_icon, 1, 2, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
                )
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(0)
            row.addStretch(1)
            row.addLayout(grid)
            row.addStretch(1)
            lay.addLayout(row)
        else:
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(3)
            row.addStretch(1)
            if self._labelled_avg:
                row.addWidget(
                    _label("Среднее", theme.TEXT_MUTED, avg_tip),
                    0,
                    Qt.AlignmentFlag.AlignVCenter,
                )
            self._avg_val = _value(12, theme.GOLD, avg_tip)
            self._avg_val.setAlignment(Qt.AlignmentFlag.AlignCenter)
            row.addWidget(self._avg_val, 0, Qt.AlignmentFlag.AlignVCenter)
            self._avg_icon = _plat_mark(12)
            if self._avg_icon is not None:
                row.addWidget(self._avg_icon, 0, Qt.AlignmentFlag.AlignVCenter)
            row.addStretch(1)
            lay.addLayout(row)
        self.set_prices({})

    def set_prices(self, pm: Optional[dict[str, Any]]) -> None:
        """Update the block from a ``relic_prices`` dict; missing values → «—»."""
        pm = pm or {}
        if self._two_line and self._main_val is not None:
            raw = pm.get(self._kind)
            known = raw is not None
            try:
                text = f"{int(round(float(raw)))}" if known else "—"
            except (TypeError, ValueError):
                known, text = False, "—"
            self._main_val.setText(text)
            self._main_val.setStyleSheet(f"color: {theme.GOLD if known else theme.TEXT_MUTED};")
            if self._main_icon is not None:
                self._main_icon.setVisible(known)
        avg = pm.get("avg")
        if self._avg_val is not None:
            known_avg = avg is not None
            self._avg_val.setText(_avg_text(avg))
            if self._two_line:
                color = theme.TEXT if known_avg else theme.TEXT_MUTED
            else:
                color = theme.GOLD if known_avg else theme.TEXT_MUTED
            self._avg_val.setStyleSheet(f"color: {color};")
            if self._avg_icon is not None:
                self._avg_icon.setVisible(known_avg)


class RelicsPage(QWidget):
    def __init__(self, controller: Any, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("page")
        self._controller = controller
        #: 0.8.1 (owner feedback): the page opens on «Мои реликвии»; «Все реликвии» is the 2nd tab.
        #: Kept while the page object lives — reloads / page switches do not reset it.
        self._mode = "mine"
        self._era = "all"
        self._sort = "default"
        #: 0.3.10: reverse (ascending) direction for the price sorts — cheapest first.
        self._reverse = False
        self._query = ""
        self._relics: list[dict[str, Any]] = []
        self._stale = True
        self._sort_dirty = False
        #: 0.8.1 (owner feedback): «Средний» by default — NOT the shared ``item_view_size`` config.
        #: The switcher (СПИСОК / СРЕДНИЙ / БОЛЬШОЙ) still works via ``_on_size``.
        self._size = "medium"
        self._view: list[dict[str, Any]] = []
        self._prices: dict[str, dict[str, Any]] = {}
        self._mode_buttons: dict[str, QPushButton] = {}
        self._era_buttons: dict[str, QPushButton] = {}
        self._price_labels: list[tuple[str, PriceBadges]] = []
        #: 0.8.2: (base_name, _TilePrice) — the tile price block follows the active sort.
        self._tile_price_labels: list[tuple[str, _TilePrice]] = []
        self._icon_labels: dict[str, list[QLabel]] = {}
        #: 0.8.0: selected relic (base_name) shown in the right rail; None → empty hint.
        self._selected: Optional[str] = None
        self._row_widgets: dict[str, _ClickFrame] = {}
        self._name_labels: dict[str, QLabel] = {}
        #: 0.8.0: visible Warframe.Market sell orders for relics (base_name -> order), if any.
        self._listed: dict[str, dict[str, Any]] = {}
        #: 0.8.0 round 2: narrow window → two-line list rows + no table head.
        self._narrow = False
        self._icons = getattr(controller, "icons", None)
        if self._icons is not None:
            try:
                self._icons.icon_ready.connect(self._on_icon_ready)
            except Exception:  # noqa: BLE001
                pass
        self._cols = 0
        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.setInterval(120)
        self._resize_timer.timeout.connect(self._on_view_resize)
        self._build()
        self._timer = QTimer(self)
        self._timer.setInterval(1500)
        self._timer.timeout.connect(self._tick)
        self._timer.start()
        # NB: no reload() here — the page is hidden on startup; it loads lazily in
        # show_page('relics') (avoids building 250 rows / 300-item prefetch at boot).
        self._last_rebuild_ts = 0.0

    # ------------------------------------------------------------------ build
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(int(theme.PAGE_PAD_X), 18, int(theme.PAGE_PAD_X), 16)
        root.setSpacing(0)

        # header: kicker + H1 + ghost refresh, then the gold rule with a diamond ------
        head = QHBoxLayout()
        head.setSpacing(10)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        self._kicker = _make_kicker(_KICKER_TEXT)
        titles.addWidget(self._kicker)
        title = QLabel(theme.caps("Реликвии"))
        title.setObjectName("pageTitle")
        titles.addWidget(title)
        head.addLayout(titles)
        head.addStretch(1)
        self._btn_refresh = QPushButton(theme.caps("Обновить"))
        self._btn_refresh.setObjectName("ghost")
        self._btn_refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_refresh.setToolTip("Обновить инвентарь и цены реликвий")
        self._btn_refresh.clicked.connect(self._on_refresh)
        head.addWidget(self._btn_refresh, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(head)

        root.addSpacing(5)
        root.addWidget(_make_gold_rule())
        root.addSpacing(3)

        # row 1: mode tabs + collection counters --------------------------------------
        # 0.8.1: «Мои реликвии» first (default), then «Все реликвии»; keys stay mine/all.
        tabs_row = QHBoxLayout()
        tabs_row.setContentsMargins(0, 0, 0, 0)
        tabs_row.setSpacing(4)
        for key, label in (("mine", "Мои реликвии"), ("all", "Все реликвии")):
            b = QPushButton(theme.caps(label))
            b.setObjectName("tab")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setProperty("active", key == self._mode)
            b.clicked.connect(lambda _=False, k=key: self.set_mode(k))
            self._mode_buttons[key] = b
            tabs_row.addWidget(b)
        tabs_row.addStretch(1)
        tabs_row.addWidget(self._make_counters(), 0, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(tabs_row)
        tabs_line = QFrame()
        tabs_line.setFixedHeight(1)
        tabs_line.setStyleSheet(f"background: {theme.BORDER}; border: none;")
        root.addWidget(tabs_line)
        root.addSpacing(10)

        # row 2: era chips + «?» help + count hint ------------------------------------
        chips_row = QHBoxLayout()
        chips_row.setContentsMargins(0, 0, 0, 0)
        chips_row.setSpacing(6)
        era_choices = [("all", "Все")] + [(e, ERA_RU.get(e, e)) for e in ERA_ORDER]
        for key, label in era_choices:
            b = QPushButton(theme.caps(label))
            b.setObjectName("chip")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setProperty("active", key == self._era)
            b.clicked.connect(lambda _=False, k=key: self.set_era(k))
            self._era_buttons[key] = b
            chips_row.addWidget(b)
        chips_row.addStretch(1)
        self._help_btn = QPushButton("?")
        self._help_btn.setObjectName("chip")
        self._help_btn.setFixedSize(30, 28)
        self._help_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._help_btn.setToolTip(_HELP_TEXT)
        self._help_btn.setAccessibleName("Подсказка: цены наград, счётчики и сортировка")
        chips_row.addWidget(self._help_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self._count_label = QLabel("")
        self._count_label.setObjectName("muted")
        chips_row.addWidget(self._count_label, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(chips_row)
        root.addSpacing(8)

        # row 3: toolbar — search, sort, direction … «Вид:» + #seg sizes --------------
        # NB: the «Вид:» caption and the selector must stay right-aligned with a
        # spacer right before the caption (test_relics_view_selector_is_right_aligned).
        sort_row = QHBoxLayout()
        sort_row.setContentsMargins(0, 0, 0, 0)
        sort_row.setSpacing(8)
        self._search = QLineEdit()
        self._search.setObjectName("search")
        self._search.setPlaceholderText("Поиск реликвии или награды…")
        self._search.setClearButtonEnabled(True)
        self._search.setFixedHeight(34)
        self._search.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        # min 60: the row must still fit the 1000 px window when the price-direction
        # chip and the 3-button size selector are both visible.
        self._search.setMinimumWidth(60)
        self._search.setMaximumWidth(340)
        self._search.setToolTip(
            "Ищи по названию реликвии (например, Axi A1), эре (Акси) или награде (Бёрстон). "
            "Совпадение по награде подсвечивается в панели справа и в подсказке."
        )
        self._search.textChanged.connect(self._on_search)
        # stretch 5 + a 0-stretch trailing spacer: the search takes the slack up to its
        # 340 px cap, so with the reserved direction slot below its width is CONSTANT across
        # sorts (0.8.2 round 4: the toolbar no longer "jumps" 310→228 px).
        sort_row.addWidget(self._search, 5)
        self._sort_box = QComboBox()
        self._sort_box.setObjectName("sort")
        self._sort_box.setFixedHeight(32)
        self._sort_box.setToolTip(
            "Сортировка реликвий. «Средняя цена» — среднее по наградам, а не ожидаемая ценность."
        )
        # fixed 196: long «ФАРМ ОТГОЛОСКОВ» (189 px with padding) would otherwise stretch the
        # combo to 238 px and squeeze the search field on the 1000 px window.
        self._sort_box.setFixedWidth(196)
        for key, label in _SORT_MODES:
            self._sort_box.addItem(label, key)
        self._sort_box.currentIndexChanged.connect(self._on_sort)
        sort_row.addWidget(self._sort_box)
        self._dir_btn = QPushButton("↓ дорогие")
        self._dir_btn.setObjectName("chip")
        self._dir_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        # text() stays lowercase (tests assert «↓ дорогие» / «↑ дешёвые»), display is CAPS
        # like the other chips: QSS has no text-transform, QFont capitalization does.
        try:
            from PySide6.QtGui import QFont

            f = self._dir_btn.font()
            f.setCapitalization(QFont.Capitalization.AllUppercase)
            self._dir_btn.setFont(f)
        except Exception:  # noqa: BLE001
            pass
        self._dir_btn.clicked.connect(self._toggle_reverse)
        # 0.8.2 round 4: the direction button lives in a fixed-width slot that is ALWAYS in the
        # layout — when the sort has no direction («Уже есть» / «Фарм отголосков») only the
        # button is hidden, so the search/combo/view controls never shift.
        self._dir_slot = QWidget()
        self._dir_slot.setFixedWidth(94)
        slot_lay = QHBoxLayout(self._dir_slot)
        slot_lay.setContentsMargins(0, 0, 0, 0)
        slot_lay.setSpacing(0)
        slot_lay.addWidget(self._dir_btn)
        sort_row.addWidget(self._dir_slot)
        sort_row.addStretch(0)
        vlab = QLabel("Вид:")
        vlab.setObjectName("tileCaption")
        sort_row.addWidget(vlab)
        self._size_sel = SizeSelector(self._size)
        self._size_sel.changed.connect(self._on_size)
        sort_row.addWidget(self._size_sel)
        root.addLayout(sort_row)
        root.addSpacing(8)

        # content: list / grid on the left, rail on the right --------------------------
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
        content.addWidget(self._scroll, 1)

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
        rail.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        self._rail = rail
        self._rail_layout = QVBoxLayout(self._rail)
        self._rail_layout.setContentsMargins(16, 14, 16, 14)
        self._rail_layout.setSpacing(6)
        content.addWidget(self._rail)
        root.addLayout(content, 1)

        self._sync_dir_btn()
        self._rebuild_rail()

    # ---- small builders ------------------------------------------------------
    @staticmethod
    def _hline(color: str, *, parent: Optional[QWidget] = None) -> QFrame:
        line = QFrame(parent)
        line.setFixedHeight(1)
        line.setStyleSheet(f"background: {color}; border: none;")
        return line

    @staticmethod
    def _ghost_button(text: str, slot: Any) -> QPushButton:
        b = QPushButton(theme.caps(text))
        b.setObjectName("ghost")
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.clicked.connect(lambda _=False, fn=slot: fn())
        return b

    @staticmethod
    def _make_counter(title: str) -> tuple[QWidget, QLabel, QLabel]:
        """One collection metric: CAPS GOLD caption + off-white tabular value + muted «из N»."""
        box = QWidget()
        lay = QHBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        cap = QLabel(theme.caps(title))
        cap.setObjectName("sectionCap")
        lay.addWidget(cap)
        val = QLabel("0")
        val.setMinimumWidth(28)
        val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        val.setFont(theme.tabular_font(13, 600))
        val.setStyleSheet(f"color: {theme.TEXT};")
        lay.addWidget(val)
        total = QLabel("из 0")
        total.setFont(theme.tabular_font(12, 600))
        total.setStyleSheet(f"color: {theme.TEXT_MUTED};")
        lay.addWidget(total)
        return box, val, total

    def _make_counters(self) -> QWidget:
        box = QWidget()
        lay = QHBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        gathered, self._gathered_value, self._gathered_total = self._make_counter("Собрано")
        gathered.setToolTip(
            "Сколько разных реликвий есть в твоём инвентаре из всех, что есть в игре (840)."
        )
        lay.addWidget(gathered)
        sep = QFrame()
        sep.setFixedSize(1, 16)
        sep.setStyleSheet(f"background: {theme.BORDER}; border: none;")
        lay.addWidget(sep, 0, Qt.AlignmentFlag.AlignVCenter)
        radiant, self._radiant_value, self._radiant_total = self._make_counter("Сияющих")
        radiant.setToolTip(
            "Сколько из твоих собранных реликвий улучшено до состояния «Сияющая».\n"
            "Знаменатель — число собранных, а не всех реликвий в игре."
        )
        lay.addWidget(radiant)
        return box

    # ------------------------------------------------------------------ state
    def reload(self) -> None:
        try:
            db = self._controller.db
            self._relics = relic_data(db)
            try:
                counts = dict(getattr(self._controller, "snapshot", None).relic_counts or {})
            except Exception:  # noqa: BLE001
                counts = {}
            apply_owned(self._relics, counts, db)
        except Exception:  # noqa: BLE001
            self._relics = []
        self._listed = self._load_listed()
        market = self._market()
        if market is not None and hasattr(market, "warm_cache_from_store"):
            try:
                market.warm_cache_from_store()
            except Exception:  # noqa: BLE001
                pass
        self._prices = {}
        self._rebuild()
        self._stale = False

    def _on_refresh(self) -> None:
        fn = getattr(self._controller, "refresh_inventory", None)
        if callable(fn):
            try:
                fn()
            except Exception:  # noqa: BLE001
                pass

    def _listed_order(self, r: dict[str, Any]) -> Optional[dict[str, Any]]:
        """My visible Warframe.Market sell order for this relic, if any (listed state)."""
        order = self._listed.get(str(r.get("base_name") or ""))
        if not isinstance(order, dict) or order.get("visible") is False:
            return None
        return order

    def _load_listed(self) -> dict[str, dict[str, Any]]:
        """0.8.0: match my WFM sell orders to relics via items.slug == relic.market_slug."""
        fn = getattr(self._controller, "my_sell_orders_by_item", None)
        if not callable(fn):
            return {}
        try:
            orders = dict(fn() or {})
        except Exception:  # noqa: BLE001
            return {}
        if not orders:
            return {}
        db = getattr(self._controller, "db", None)
        if db is None:
            return {}
        try:
            rows = db.query(
                "SELECT id, slug FROM items WHERE category = 'relic' AND slug IS NOT NULL"
            )
        except Exception:  # noqa: BLE001
            return {}
        id_by_slug = {
            str(row.get("slug") or ""): str(row.get("id") or "")
            for row in rows
            if row.get("slug")
        }
        out: dict[str, dict[str, Any]] = {}
        for r in self._relics:
            oid = id_by_slug.get(str(r.get("market_slug") or ""))
            order = orders.get(oid) if oid else None
            if isinstance(order, dict) and order.get("visible") is not False:
                out[str(r.get("base_name") or "")] = order
        return out

    def set_mode(self, key: str) -> None:
        if key == self._mode:
            return
        self._mode = key
        self._paint_toggles(self._mode_buttons, key)
        self._rebuild()

    def set_era(self, key: str) -> None:
        if key == self._era:
            return
        self._era = key
        self._paint_toggles(self._era_buttons, key)
        self._rebuild()

    def _on_sort(self, _idx: int) -> None:
        self._sort = str(self._sort_box.currentData() or "default")
        self._sync_dir_btn()
        self._rebuild()

    def _toggle_reverse(self) -> None:
        """0.3.10: flip the price-sort direction (дорогие ↓ ↔ дешёвые ↑)."""
        self._reverse = not self._reverse
        self._sync_dir_btn()
        self._rebuild()

    def _sync_dir_btn(self) -> None:
        """0.3.12: the ↓/↑ button exists only for the price sorts.

        «УЖЕ ЕСТЬ» has its own order and «ФАРМ ОТГОЛОСКОВ» is always
        cheapest-first — the button is pointless there, so it is hidden.
        """
        self._sync_sort_tip()
        btn = getattr(self, "_dir_btn", None)
        if btn is None:
            return
        price_sort = self._sort in ("gold", "silver", "bronze", "avg")
        btn.setVisible(price_sort)
        if not price_sort:
            return
        btn.setText("↑ дешёвые" if self._reverse else "↓ дорогие")
        btn.setToolTip(
            "Направление сортировки. Сейчас: "
            + (
                "сначала дешёвые реликвии (для фарма отголосков)."
                if self._reverse
                else "сначала дорогие."
            )
            + " Нажми, чтобы перевернуть."
        )

    def _sync_sort_tip(self) -> None:
        """0.8.2: the sort combo tooltip tells what the tiles show for the current sort."""
        box = getattr(self, "_sort_box", None)
        if box is not None:
            box.setToolTip(_SORT_TIPS.get(self._sort, _SORT_TIPS["default"]))

    def _active_sort_col(self) -> str:
        """0.8.2: list-header column key that reflects the current sort (soft highlight).

        Rarity sorts → their price column; «Средняя цена» / «Фарм отголосков» → the mean
        column; «Уже есть» → the owned count column.
        """
        if self._sort in _RARITY_SORTS:
            return self._sort
        if self._sort in ("avg", "farm"):
            return "avg"
        return "owned"

    def _on_search(self, text: str) -> None:
        self._query = (text or "").strip().casefold()
        self._rebuild()

    def _clear_search_field(self) -> None:
        """Clear the search box without emitting textChanged (callers rebuild once)."""
        self._query = ""
        try:
            self._search.blockSignals(True)
            self._search.clear()
        except Exception:  # noqa: BLE001
            pass
        finally:
            try:
                self._search.blockSignals(False)
            except Exception:  # noqa: BLE001
                pass

    def _reset_search(self) -> None:
        """Empty-search CTA «СБРОСИТЬ ПОИСК»: clear the query only; keep the current tab/era."""
        self._clear_search_field()
        self._rebuild()

    def _show_all_relics(self) -> None:
        """Empty «Мои реликвии» CTA «ПОКАЗАТЬ ВСЕ РЕЛИКВИИ»: switch to tab ``all`` (era «Все»)."""
        self._clear_search_field()
        if self._era != "all":
            self._era = "all"
            self._paint_toggles(self._era_buttons, "all")
        if self._mode != "all":
            self._mode = "all"
            self._paint_toggles(self._mode_buttons, "all")
        self._rebuild()

    def _query_tokens(self) -> list[str]:
        if not self._query:
            return []
        return [tok for tok in self._query.replace("ё", "е").split() if tok]

    def _reward_matches_query(self, rw: dict[str, Any]) -> bool:
        """True when the search query matches this reward's name (pair with _query)."""
        tokens = self._query_tokens()
        if not tokens:
            return False
        name = str(rw.get("ru_name") or "").casefold().replace("ё", "е")
        return any(tok in name for tok in tokens)

    def _matched_rewards(self, r: dict[str, Any]) -> list[dict[str, Any]]:
        return [rw for rw in (r.get("rewards") or []) if self._reward_matches_query(rw)]

    def _matches(self, r: dict[str, Any], tokens: list[str]) -> bool:
        hay = " ".join(
            [
                str(r.get("base_name") or ""),
                str(r.get("era") or ""),
                str(ERA_RU.get(r.get("era") or "", "")),
                str(r.get("code") or ""),
            ]
            + [str(rw.get("ru_name") or "") for rw in (r.get("rewards") or [])]
        ).casefold().replace("ё", "е")
        return all(tok in hay for tok in tokens)

    def _reward_line(self, r: dict[str, Any]) -> str:
        """Короткий состав реликвии: «Золото: … · Серебро: … · Бронза: …» (0.3.8 search)."""
        groups: dict[str, list[str]] = {}
        for rw in r.get("rewards") or []:
            key = str(rw.get("rarity") or "")
            groups.setdefault(key, []).append(str(rw.get("ru_name") or "—"))
        parts: list[str] = []
        for key in _RARITY_ORDER:
            names = groups.get(key) or []
            if names:
                parts.append(f"{RARITY_RU.get(key, key)}: {', '.join(names)}")
        return " · ".join(parts)

    def _on_size(self, key: str) -> None:
        self._size = normalize_size(key)
        try:
            fn = getattr(self._controller, "set_item_view_size", None)
            if callable(fn):
                fn(self._size)
            elif getattr(self._controller, "config", None) is not None:
                self._controller.config.item_view_size = self._size
        except Exception:  # noqa: BLE001
            pass
        self._rebuild()

    def sync_size(self) -> None:
        """Public hook kept for ``main_window.show_page`` — intentionally a no-op in 0.8.1.

        The relic tab opens in «Средний» by default and keeps the user's own choice for the
        lifetime of the page.  ``_on_size`` still persists a pick to the shared config
        (``item_view_size``) so the Inventory page continues to follow it; pulling that config
        back here would replace the owner-approved «Средний» default with the inventory's
        «Список» on the very first open.
        """
        return

    def _icon_px(self) -> int:
        return int(_ICON_PX.get(self._size, 28))

    def _tile_height(self) -> int:
        """0.8.2: fixed tile height — a rarity sort adds a second price line (+18 px)."""
        cfg = _TILE_H_SORT if self._sort in _RARITY_SORTS else _TILE_H
        return int(cfg.get("large" if self._size == "large" else "medium", 170))

    @staticmethod
    def _display_name(r: dict[str, Any]) -> str:
        """«Реликвия Мезо V10» — the in-game style name; falls back to base_name."""
        era = str(r.get("era") or "")
        code = str(r.get("code") or "")
        base = str(r.get("base_name") or "")
        era_ru = ERA_RU.get(era) or era
        if era_ru and code:
            return f"Реликвия {era_ru} {code}"
        return base or "—"

    # ------------------------------------------------------------------ responsive
    def _viewport_width(self) -> int:
        try:
            w = int(self._scroll.viewport().width())
        except Exception:  # noqa: BLE001
            w = 0
        if w < 50:
            # before the first layout pass: page width minus paddings, rail and gap
            w = max(
                0,
                int(self.width())
                - 2 * int(theme.PAGE_PAD_X)
                - int(theme.RAIL_W)
                - 16
                - 10,
            )
        return w

    def _is_narrow(self) -> bool:
        """Narrow viewport (1000 px window): two-line list rows, no table head."""
        return self._viewport_width() < _NARROW_W

    def _grid_columns(self) -> int:
        """Tile columns: medium up to 4, large up to 3; fewer on narrow windows."""
        base = int(_GRID_COLUMNS.get(self._size, 4))
        min_w = int(_TILE_MIN_W.get(self._size, 140))
        gap = int(theme.GRID_GAP)
        w = self._viewport_width()
        if w <= 0:
            return base
        fit = max(1, int((w + gap) // (min_w + gap)))
        return max(1, min(base, fit))

    def _sync_placeholder(self) -> None:
        """Placeholder for the current window width.

        0.8.2 round 4: the direction button has a reserved 94 px slot, so the search keeps the
        same width across sorts (304 px at 1200; 104 px at 1000) — the long placeholder fits
        on wide windows for every sort; on the narrow (1000 px) window «Поиск…» fits instead.
        """
        try:
            self._search.setPlaceholderText(
                "Поиск…" if self._narrow else "Поиск реликвии или награды…"
            )
        except Exception:  # noqa: BLE001
            pass
        try:
            # re-assert after the combo is polished: QComboBox would otherwise grow to its
            # contents minimum (~210 px for «ФАРМ ОТГОЛОСКОВ») on first show and eat the search.
            self._sort_box.setFixedWidth(196)
        except Exception:  # noqa: BLE001
            pass

    def _on_view_resize(self) -> None:
        if not self.isVisible():
            return
        narrow = self._is_narrow()
        if self._size == "small":
            if narrow != self._narrow:
                self._rebuild()
            return
        want = self._grid_columns()
        if want != self._cols or narrow != self._narrow:
            self._rebuild()
        else:
            self._sync_placeholder()

    def resizeEvent(self, ev: Any) -> None:  # noqa: N802
        super().resizeEvent(ev)
        try:
            # NB: also for the list — it switches between one-/two-line rows at 1000 px.
            self._resize_timer.start()
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _paint_toggles(buttons: dict[str, QPushButton], active: str) -> None:
        for k, b in buttons.items():
            b.setProperty("active", k == active)
            b.style().unpolish(b)
            b.style().polish(b)

    # ------------------------------------------------------------------ prices
    def _market(self) -> Any:
        return getattr(self._controller, "market", None)

    def _price_of(self, relic: dict[str, Any]) -> dict[str, Any]:
        market = self._market()
        if market is None:
            return {"gold": None, "silver": None, "bronze": None, "avg": None, "have": 0}
        pm = self._prices.get(relic.get("base_name") or "")
        if pm is None:
            # Deep lookup (memory + persisted price_cache), once per base & reload.
            pm = relic_prices(relic, self._lookup_any)
            self._prices[relic.get("base_name") or ""] = pm
        return pm

    def _peek(self, item_id: Optional[str]) -> Any:
        """Memory-only quote lookup (no SQLite / network) for ticks & tooltips."""
        market = self._market()
        if market is None or not item_id:
            return None
        fn = getattr(market, "peek_quote", None)
        if fn is None:
            return None
        try:
            return fn(item_id)
        except Exception:  # noqa: BLE001
            return None

    def _lookup_any(self, item_id: Optional[str]) -> Any:
        q = self._peek(item_id)
        if q is not None:
            return q
        market = self._market()
        if market is None or not item_id:
            return None
        try:
            return market.cached_quote(item_id)
        except Exception:  # noqa: BLE001
            return None

    def _filtered(self) -> list[dict[str, Any]]:
        rows = self._relics
        if self._mode == "mine":
            rows = [r for r in rows if int(r.get("owned") or 0) > 0]
        if self._era != "all":
            rows = [r for r in rows if r.get("era") == self._era]
        if self._query:
            tokens = self._query_tokens()
            rows = [r for r in rows if self._matches(r, tokens)]
        return list(rows)

    def _sorted(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        era_idx = {e: i for i, e in enumerate(ERA_ORDER)}
        if self._sort == "default":
            rows.sort(key=lambda r: (-int(r.get("owned") or 0), era_idx.get(r.get("era"), 99), r.get("code") or ""))
        elif self._sort == "farm":
            # 0.3.10: «для фарма отголосков» — реликвии с самыми дешёвыми наградами:
            # среднее значение ↑, затем золото ↑, серебро ↑, бронза ↑, имя.
            def farm_key(r: dict[str, Any]) -> tuple[int, float, float, float, float, str]:
                pm = self._price_of(r)
                avg = pm.get("avg")
                known = avg is not None
                g = pm.get("gold")
                s = pm.get("silver")
                b = pm.get("bronze")
                return (
                    0 if known else 1,
                    float(avg) if known else 0.0,
                    float(g) if g is not None else 1e9,
                    float(s) if s is not None else 1e9,
                    float(b) if b is not None else 1e9,
                    r.get("base_name") or "",
                )

            rows.sort(key=farm_key)
        else:
            desc = not self._reverse

            def key(r: dict[str, Any]) -> tuple[int, float]:
                val = self._price_of(r).get(self._sort)
                if val is None:
                    return (1, 0.0)
                return (0, -float(val) if desc else float(val))

            rows.sort(key=key)
        if self._query:
            # exact relic name ("Axi A1") first, then the rest
            exact = self._query
            rows.sort(key=lambda r: 0 if (r.get("base_name") or "").casefold() == exact else 1)
        return rows

    # ------------------------------------------------------------------ selection / rail
    def _on_relic_clicked(self, base: str) -> None:
        self._select(None if self._selected == base else base)

    def _select(self, key: Any) -> None:
        """Select a relic for the right rail (dict or base_name); ``None`` clears it."""
        if isinstance(key, dict):
            base = str(key.get("base_name") or "")
        else:
            base = str(key or "")
        if base and all((r.get("base_name") or "") != base for r in self._relics):
            base = ""
        old = self._selected
        if old == (base or None):
            return
        self._selected = base or None
        self._apply_selected(old, False)
        self._apply_selected(base, True)
        self._rebuild_rail()

    def _apply_selected(self, base: Optional[str], on: bool) -> None:
        if not base:
            return
        w = self._row_widgets.get(base)
        if w is not None:
            try:
                w.setProperty("selected", bool(on))
                w.style().unpolish(w)
                w.style().polish(w)
                w.update()
            except Exception:  # noqa: BLE001
                pass
        name = self._name_labels.get(base)
        if name is not None:
            try:
                kind = "tile" if name.objectName() == "tileName" else "row"
                name.setStyleSheet(self._name_style(kind, bool(on)))
                name.update()
            except Exception:  # noqa: BLE001
                pass

    @staticmethod
    def _clear_layout(layout: Any) -> None:
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
            elif item.layout() is not None:
                RelicsPage._clear_layout(item.layout())

    @staticmethod
    def _badge(text: str, tone: str, tip: str = "") -> QLabel:
        b = QLabel(theme.caps(text))
        b.setObjectName("badge")
        b.setProperty("tone", tone)
        if tip:
            b.setToolTip(tip)
        return b

    def _make_watermark(self) -> QLabel:
        wm = QLabel()
        wm.setPixmap(_watermark_pixmap(108, 0.09))
        wm.setFixedSize(108, 108)
        wm.setAlignment(Qt.AlignmentFlag.AlignCenter)
        wm.setStyleSheet("background: transparent; border: none;")
        wm.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        return wm

    def _rail_empty_texts(self) -> tuple[str, str]:
        """CAPS heading + one-sentence hint for the rail when no relic details are shown.

        0.8.1 (design round 3): the hint must match what the list actually shows —
        an empty «Мои реликвии» / empty search / empty era must not ask to "выберите
        реликвию" when there is nothing to choose from.
        """
        if not self._relics:
            return (
                "Пока нечего показать",
                "Загрузи инвентарь (кэш AlecaFrame) или нажми «Обновить».",
            )
        if self._view:
            # the list has rows, none selected → invite to pick one (as before).
            return (_RAIL_EMPTY_TITLE, _RAIL_EMPTY_HINT)
        if self._query:
            return ("Ничего не найдено", "Измени запрос или сбрось поиск.")
        if self._mode == "mine" and self._era != "all":
            return (
                "В этой эре пусто",
                "В этой эре нет твоих реликвий — выбери другую эру или открой «Все реликвии».",
            )
        if self._mode == "mine":
            return (
                "Пока нечего показать",
                "В инвентаре нет реликвий — открой «Все реликвии» или обнови инвентарь.",
            )
        if self._era != "all":
            return ("В этой эре пусто", "В этой эре нет реликвий — выбери другую эру.")
        return ("Пока нечего показать", "Загрузи инвентарь (кэш AlecaFrame) или обнови данные.")

    def _rebuild_rail(self) -> None:
        lay = getattr(self, "_rail_layout", None)
        if lay is None:
            return
        self._clear_layout(lay)
        relic: Optional[dict[str, Any]] = None
        if self._selected:
            for r in self._relics:
                if (r.get("base_name") or "") == self._selected:
                    relic = r
                    break
        # Nothing to show details for: no selection, OR the current list is empty
        # (mine without owned / empty search / empty era) → context-aware hint + watermark.
        if relic is None or not self._view:
            self._selected = None
            title, hint = self._rail_empty_texts()
            # W5: big translucent emblem + CAPS heading + one-sentence hint.
            lay.addStretch(1)
            lay.addWidget(self._make_watermark(), 0, Qt.AlignmentFlag.AlignHCenter)
            lay.addSpacing(8)
            cap = QLabel(theme.caps(title))
            cap.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
            cap.setWordWrap(True)
            cap.setStyleSheet(_caps_qss(theme.GOLD, 11.5, 1.0))
            lay.addWidget(cap)
            sub = QLabel(hint)
            sub.setObjectName("muted")
            sub.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
            sub.setWordWrap(True)
            sub.setStyleSheet(
                f"color: {theme.TEXT_MUTED}; font-size: 11.5px; background: transparent;"
            )
            lay.addWidget(sub)
            lay.addStretch(1)
            return

        # --- selected relic: name, meta, badges ------------------------------------
        cap = QLabel(theme.caps("Выбранная реликвия"))
        cap.setObjectName("sectionCap")
        lay.addWidget(cap)
        name = QLabel(self._display_name(relic))
        name.setWordWrap(True)
        name.setStyleSheet(f"color: {theme.TEXT}; font-size: 16px; font-weight: 600;")
        lay.addWidget(name)

        meta = QHBoxLayout()
        meta.setSpacing(8)
        era = QLabel(ERA_RU.get(str(relic.get("era") or ""), str(relic.get("era") or "")))
        era.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 12px;")
        meta.addWidget(era)
        owned = int(relic.get("owned") or 0)
        own = QLabel(f"×{owned}")
        own.setFont(theme.tabular_font(12, 600))
        own.setStyleSheet(f"color: {theme.GOLD if owned else theme.TEXT_MUTED};")
        own.setToolTip("Сколько копий этой реликвии у тебя в инвентаре, шт.")
        meta.addWidget(own)
        meta.addStretch(1)
        lay.addLayout(meta)

        tier = self._relic_tier(relic)
        order = self._listed_order(relic)
        badges: list[QLabel] = []
        if tier != "Intact":
            badges.append(
                self._badge(
                    _RELIC_TIER_RU.get(tier, tier),
                    "gold",
                    "Основное состояние улучшения среди твоих копий (по иконке реликвии)",
                )
            )
        if relic.get("vaulted"):
            badges.append(
                self._badge(
                    "В хранилище",
                    "muted",
                    "Реликвия в хранилище (Vaulted): недоступна в обычном дропе.",
                )
            )
        if order is not None:
            try:
                lp = int(order.get("platinum") or 0)
                lq = int(order.get("quantity") or 0)
            except (TypeError, ValueError):
                lp, lq = 0, 0
            badges.append(
                self._badge(
                    "На WFM",
                    "listed",
                    f"Выставлено на Warframe.Market: продажа {lp} пл. ×{lq} шт.",
                )
            )
        if badges:
            # greedy flow: 1 row normally, a second row only when the rare «НА WFM» badge
            # does not fit next to the tier / vault badges (rail inner width ≈ 200 px).
            rows: list[list[QLabel]] = []
            cur: list[QLabel] = []
            cur_w = 0
            for b in badges:
                try:
                    b.ensurePolished()
                    bw = int(b.sizeHint().width())
                except Exception:  # noqa: BLE001
                    bw = 80
                if cur and cur_w + 6 + bw > 188:
                    rows.append(cur)
                    cur = []
                    cur_w = 0
                cur.append(b)
                cur_w += (6 if cur_w else 0) + bw
            if cur:
                rows.append(cur)
            for rlist in rows:
                brow = QHBoxLayout()
                brow.setSpacing(6)
                for b in rlist:
                    brow.addWidget(b, 0, Qt.AlignmentFlag.AlignVCenter)
                brow.addStretch(1)
                lay.addLayout(brow)

        lay.addWidget(self._hline(theme.BORDER_SOFT))

        # --- rewards by rarity -------------------------------------------------------
        matched = self._matched_rewards(relic) if self._query else []
        rewards_head = QHBoxLayout()
        rewards_head.setSpacing(8)
        rewards_cap = QLabel(theme.caps("Награды"))
        rewards_cap.setObjectName("sectionCap")
        rewards_head.addWidget(rewards_cap)
        rewards_head.addStretch(1)
        if matched:
            hit = QLabel(theme.caps(f"Совпало: {len(matched)}"))
            hit.setStyleSheet(_caps_qss(theme.GOLD, 10, 1.1))
            hit.setToolTip(
                "Поиск совпал с наградами: " + " · ".join(str(rw.get("ru_name") or "—") for rw in matched)
            )
            rewards_head.addWidget(hit, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(rewards_head)

        groups: dict[str, list[dict[str, Any]]] = {}
        for rw in relic.get("rewards") or []:
            groups.setdefault(str(rw.get("rarity") or ""), []).append(rw)
        any_group = False
        for rarity in _RARITY_ORDER:
            items = groups.get(rarity) or []
            if not items:
                continue
            any_group = True
            color = _RARITY_COLOR.get(rarity, theme.TEXT_DIM)
            head_row = QHBoxLayout()
            head_row.setSpacing(6)
            head_row.setContentsMargins(0, 2, 0, 0)
            sq = QFrame()
            sq.setFixedSize(5, 5)
            sq.setStyleSheet(f"background: {color}; border: none;")
            head_row.addWidget(sq, 0, Qt.AlignmentFlag.AlignVCenter)
            rl = QLabel(theme.caps(RARITY_RU.get(rarity, rarity)))
            rl.setObjectName("railRarity")
            rl.setStyleSheet(
                f"color: {color}; font-family: {theme.STACK_CAPS};"
                " font-size: 10px; font-weight: 600; letter-spacing: 1.1px;"
            )
            head_row.addWidget(rl)
            head_row.addStretch(1)
            lay.addLayout(head_row)
            for rw in items:
                is_match = bool(self._query) and self._reward_matches_query(rw)
                row = QFrame()
                row.setObjectName("railRow")
                row.setStyleSheet(
                    "QFrame#railRow { background: transparent; border: none;"
                    f" border-bottom: 1px solid {theme.BORDER_SOFT}; }}"
                )
                row.setMinimumHeight(28)
                rh = QHBoxLayout(row)
                rh.setContentsMargins(0, 3, 0, 3)
                rh.setSpacing(8)
                nm = QLabel(str(rw.get("ru_name") or "—"))
                nm.setWordWrap(True)
                # matched reward → GOLD_BRIGHT / 600 (search-by-reward highlight in the rail)
                nm.setStyleSheet(
                    f"color: {theme.GOLD_BRIGHT if is_match else theme.TEXT}; font-size: 12px;"
                    + (" font-weight: 600;" if is_match else "")
                )
                nm.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
                if is_match:
                    nm.setToolTip("Совпадение с поисковым запросом")
                rh.addWidget(nm, 1)
                price = self._reward_price(rw.get("item_id"))
                pl = QLabel("—" if price is None else theme.price_text(price))
                pl.setFont(theme.tabular_font(12, 600))
                pl.setStyleSheet(f"color: {theme.GOLD if price is not None else theme.TEXT_MUTED};")
                pl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                pl.setToolTip("Цена награды на Warframe.Market, платина")
                rh.addWidget(pl, 0, Qt.AlignmentFlag.AlignVCenter)
                lay.addWidget(row)
        if not any_group:
            empty = QLabel("Нет данных о наградах этой реликвии.")
            empty.setObjectName("muted")
            empty.setWordWrap(True)
            lay.addWidget(empty)

        lay.addStretch(1)
        lay.addWidget(self._hline(theme.BORDER_SOFT))

        # --- mean reward price + ghost clear ------------------------------------------
        pm = self._price_of(relic)
        avg = pm.get("avg")
        srow = QHBoxLayout()
        srow.setSpacing(6)
        scap = QLabel(theme.caps("Средняя цена"))
        scap.setStyleSheet(_caps_qss(theme.GOLD, 11, 1.4))
        scap.setToolTip(
            "Средняя цена наград реликвии по известным ценам Warframe.Market.\n"
            "Это не ожидаемая ценность: шансы выпадения и продажа не учитываются."
        )
        srow.addWidget(scap, 0, Qt.AlignmentFlag.AlignBottom)
        srow.addStretch(1)
        if avg is not None:
            av = QLabel(_avg_text(avg))
            av.setFont(theme.tabular_font(18, 600))
            av.setStyleSheet(f"color: {theme.TEXT};")
            srow.addWidget(av, 0, Qt.AlignmentFlag.AlignVCenter)
            ic = _plat_mark(14)
            if ic is not None:
                srow.addWidget(ic, 0, Qt.AlignmentFlag.AlignVCenter)
        else:
            av = QLabel("—")
            av.setFont(theme.tabular_font(18, 600))
            av.setStyleSheet(f"color: {theme.TEXT_MUTED};")
            srow.addWidget(av, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(srow)

        brow = QHBoxLayout()
        brow.setSpacing(0)
        brow.addStretch(1)
        btn = QPushButton(theme.caps("Снять выделение"))
        btn.setObjectName("ghost")
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setToolTip("Снять выделение с реликвии")
        btn.clicked.connect(lambda _=False: self._select(None))
        brow.addWidget(btn)
        brow.addStretch(1)
        lay.addLayout(brow)

    def _reward_price(self, item_id: Optional[str]) -> Optional[int]:
        """Platinum quote for one reward (memory first, then the persisted cache)."""
        q = self._lookup_any(item_id)
        if q is None or getattr(q, "platinum", None) is None:
            return None
        try:
            return int(q.platinum)
        except (TypeError, ValueError):
            return None

    # ------------------------------------------------------------------ render
    def _clear_body(self) -> None:
        self._clear_layout(self._list_layout)

    @staticmethod
    def _name_style(kind: str, selected: bool) -> str:
        """Inline style for a row/tile name (selected → GOLD_BRIGHT, as in §5.3/§5.4)."""
        color = theme.GOLD_BRIGHT if selected else theme.TEXT
        size = 13 if kind == "row" else 12
        return f"color: {color}; font-size: {size}px; font-weight: 500;"

    def _update_counters(self) -> None:
        total = len(self._relics)
        gathered = 0
        radiant = 0
        for r in self._relics:
            if int(r.get("owned") or 0) > 0:
                gathered += 1
            tiers = r.get("tiers") or {}
            if isinstance(tiers, dict) and int(tiers.get("Radiant") or 0) > 0:
                radiant += 1
        for attr, val, tot_txt in (
            ("_gathered", gathered, f"из {total}"),
            # S6: «СИЯЮЩИХ» is a subset of the collected bases — denominator = gathered.
            ("_radiant", radiant, f"из {gathered}"),
        ):
            lab = getattr(self, f"{attr}_value", None)
            if lab is not None:
                lab.setText(str(val))
            tot = getattr(self, f"{attr}_total", None)
            if tot is not None:
                tot.setText(tot_txt)

    def _make_empty_state(self) -> QWidget:
        wrap = QWidget()
        wrap.setMinimumHeight(230)
        v = QVBoxLayout(wrap)
        v.setContentsMargins(24, 28, 24, 24)
        v.setSpacing(8)
        v.addStretch(1)
        cb: Any = None
        if self._query:
            title = f"Ничего не найдено по запросу «{self._query}»"
            hint = "Попробуй «Axi A1», «Акси» или название награды — например, «Бёрстон»."
            btn_text = "Сбросить поиск"
            cb = self._reset_search
        elif self._mode == "mine" and self._era != "all":
            title = "В этой эре нет твоих реликвий"
            hint = "Выбери другую эру или покажи все реликвии."
            btn_text = "Показать все реликвии"
            cb = self._show_all_relics
        elif self._mode == "mine":
            title = "В инвентаре пока нет реликвий"
            hint = "Загрузи инвентарь (кэш AlecaFrame) или открой «Все реликвии»."
            btn_text = "Показать все реликвии"
            cb = self._show_all_relics
        elif self._era != "all":
            title = "В этой эре нет реликвий"
            hint = "Выбери другую эру или покажи все реликвии."
            btn_text = "Показать все реликвии"
            cb = self._show_all_relics
        else:
            title = "Здесь пусто"
            hint = "Загрузи инвентарь (кэш AlecaFrame) или обнови данные."
            btn_text = ""
            cb = None
        t = QLabel(title)
        t.setWordWrap(True)
        t.setAlignment(Qt.AlignmentFlag.AlignCenter)
        t.setStyleSheet(f"color: {theme.TEXT_DIM}; font-size: 13px; font-weight: 500;")
        v.addWidget(t)
        h = QLabel(hint)
        h.setObjectName("muted")
        h.setWordWrap(True)
        h.setAlignment(Qt.AlignmentFlag.AlignCenter)
        h.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 11.5px; background: transparent;")
        v.addWidget(h)
        if btn_text and cb is not None:
            v.addSpacing(4)
            btn = self._ghost_button(btn_text, cb)
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.addStretch(1)
            row.addWidget(btn)
            row.addStretch(1)
            v.addLayout(row)
        v.addStretch(1)
        return wrap

    def _rebuild(self) -> None:
        self._clear_body()
        self._price_labels = []
        self._tile_price_labels = []
        self._icon_labels = {}
        self._row_widgets = {}
        self._name_labels = {}
        self._sort_dirty = False
        rows = self._sorted(self._filtered())
        limit = int(SIZE_LIMIT.get(self._size, MAX_ROWS))
        shown = rows[:limit]
        self._view = shown
        self._narrow = self._is_narrow()
        self._sync_placeholder()
        shown_bases = {str(r.get("base_name") or "") for r in shown}
        if self._selected and self._selected not in shown_bases:
            self._selected = None
        if self._query and not self._selected and shown:
            # search by name/reward: surface the first hit in the rail so the matching
            # reward can be highlighted there (critique Б4).
            self._selected = str(shown[0].get("base_name") or "") or None
        if self._size == "small":
            self._cols = 1
            if shown and not self._narrow:
                self._list_layout.addWidget(self._make_table_head())
            for r in shown:
                self._list_layout.addWidget(self._make_row(r))
        else:
            cols = self._grid_columns()
            self._cols = cols
            grid = QGridLayout()
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setHorizontalSpacing(int(theme.GRID_GAP))
            grid.setVerticalSpacing(int(theme.GRID_GAP))
            for i, r in enumerate(shown):
                grid.addWidget(self._make_tile(r), i // cols, i % cols)
            for c in range(cols):
                grid.setColumnStretch(c, 1)
            wrapper = QWidget()
            wrapper.setObjectName("page")
            wrapper.setLayout(grid)
            self._list_layout.addWidget(wrapper)
        if not shown:
            self._list_layout.addWidget(self._make_empty_state())
        elif len(rows) > len(shown):
            if self._query:
                more_text = (
                    f"Показано {len(shown)} из {len(rows)} — уточни поиск или увеличь размер блоков."
                )
            else:
                more_text = (
                    f"Показано {len(shown)} из {len(rows)} — выбери эру, включи сортировку по цене "
                    "или увеличь размер блоков."
                )
            more = QLabel(more_text)
            more.setObjectName("muted")
            more.setWordWrap(True)
            more.setAlignment(Qt.AlignmentFlag.AlignCenter)
            more.setContentsMargins(0, 8, 0, 4)
            self._list_layout.addWidget(more)
        self._list_layout.addStretch(1)
        total = len(self._relics)
        if self._query:
            if len(rows) > len(shown):
                self._count_label.setText(f"показано {len(shown)} из {len(rows)} · поиск")
            else:
                self._count_label.setText(f"найдено {len(rows)} · всего в игре {total}")
        elif len(rows) > len(shown):
            self._count_label.setText(f"показано {len(shown)} из {len(rows)}")
        else:
            self._count_label.setText(f"{len(rows)} шт. · всего в игре {total}")
        self._update_counters()
        self._rebuild_rail()
        self._last_rebuild_ts = time.monotonic()
        # Prices are only prefetched when they are actually useful on screen:
        # «Мои реликвии» (few rows) or a price-based sort.  Opening the page on
        # «Все реликвии» must not flood the shared 3 req/s market queue with 300
        # reward items (that starved the icon downloads and price prefetch).
        if self.isVisible() and (self._mode == "mine" or self._sort != "default" or self._query):
            self._prefetch_prices(rows)
        try:
            self._list_layout.activate()
            self._scroll.widget().updateGeometry()
        except Exception:  # noqa: BLE001
            pass

    # ---- list table head -----------------------------------------------------
    def _make_table_head(self) -> QWidget:
        head = QWidget()
        vbox = QVBoxLayout(head)
        vbox.setContentsMargins(0, 0, 0, 0)
        vbox.setSpacing(0)
        labels = QWidget()
        labels.setFixedHeight(_LIST_HEAD_H - 1)
        lay = QHBoxLayout(labels)
        lay.setContentsMargins(10, 0, 10, 0)
        lay.setSpacing(8)

        # 0.8.2: the column that drives the current sort is softly highlighted (accent
        # colour + 2 px underline) so the list shows WHY the rows are ordered this way.
        active = self._active_sort_col()

        def col(
            text: str,
            width: Optional[int] = None,
            align: Qt.AlignmentFlag = Qt.AlignmentFlag.AlignLeft,
            *,
            is_active: bool = False,
            accent: str = theme.GOLD_BRIGHT,
        ) -> QLabel:
            lab = QLabel(theme.caps(text))
            lab.setObjectName("tblCol")
            # W4: 11 px TEXT_DIM (7,6:1) instead of 10,5 px TEXT_MUTED — table heads readable.
            style = _caps_qss(accent if is_active else theme.TEXT_DIM, 11, 1.3)
            if is_active:
                style += f" border-bottom: 2px solid {accent};"
            lab.setStyleSheet(style)
            lab.setAlignment(align | Qt.AlignmentFlag.AlignVCenter)
            if width is not None:
                lab.setFixedWidth(int(width))
            return lab

        gap = QWidget()
        gap.setFixedWidth(_LIST_ICON_W)
        lay.addWidget(gap)
        lay.addWidget(col("Реликвия"), 1)
        lay.addWidget(col("Эра", _LIST_ERA_W))
        owned_active = active == "owned"
        owned_col = col(
            "У тебя",
            _LIST_OWNED_W,
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            is_active=owned_active,
        )
        owned_col.setToolTip(
            "Сколько копий реликвии у тебя в инвентаре, шт."
            + (" Сортировка сейчас по этой колонке (количество)." if owned_active else "")
        )
        lay.addWidget(owned_col)
        prices = QWidget()
        pl = QHBoxLayout(prices)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.setSpacing(4)
        for key, caption, width in _PRICE_COLS:
            is_active = key == active
            lab = col(
                caption,
                width,
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                is_active=is_active,
                accent=_PRICE_COLOR.get(key, theme.GOLD_BRIGHT),
            )
            tip = (
                "Максимальная цена награды этой редкости, платина"
                if key != "avg"
                else "Средняя цена наград реликвии по известным ценам Warframe.Market "
                "(не ожидаемая ценность)"
            )
            if is_active:
                tip += " Сортировка сейчас по этой колонке."
            lab.setToolTip(tip)
            pl.addWidget(lab)
        lay.addWidget(prices)
        vbox.addWidget(labels)
        vbox.addWidget(self._hline(theme.BORDER))
        return head

    # ---- small/list row -----------------------------------------------------
    def _make_row(self, r: dict[str, Any]) -> QWidget:
        base = r.get("base_name") or ""
        order = self._listed_order(r)
        narrow = self._narrow
        w = _ClickFrame()
        w.setObjectName("row")
        w.setMinimumHeight(_ROW_H)
        w.setProperty("selected", base == self._selected)
        w.setProperty("listed", order is not None)

        icon = self._make_icon(r)
        name = QLabel(self._display_name(r))
        name.setObjectName("rowName")
        name.setStyleSheet(self._name_style("row", base == self._selected))

        era = QLabel(ERA_RU.get(r.get("era") or "", r.get("era") or ""))
        era.setStyleSheet(f"color: {theme.TEXT_DIM}; font-size: 12px;")

        owned = int(r.get("owned") or 0)
        own = QLabel(f"×{owned}")
        own.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        own.setFont(theme.tabular_font(12, 600))
        # W4: «×0» is meaningful text — TEXT_MUTED (5,2:1), not TEXT_FAINT (3,2:1).
        own.setStyleSheet(f"color: {theme.GOLD if owned else theme.TEXT_MUTED};")
        own.setToolTip("Сколько копий этой реликвии у тебя в инвентаре, шт.")

        badges = PriceBadges(widths=_PRICE_COMPACT if narrow else _PRICE_WIDTHS)
        self._price_labels.append((base, badges))
        badges.set_prices(self._price_of(r))
        self._row_widgets[base] = w
        self._name_labels[base] = name

        if narrow:
            # 1000 px window: two-line row — name + ×N on top, era + compact prices below.
            outer = QVBoxLayout(w)
            outer.setContentsMargins(10, 5, 10, 5)
            outer.setSpacing(2)
            top = QHBoxLayout()
            top.setContentsMargins(0, 0, 0, 0)
            top.setSpacing(8)
            top.addWidget(icon, 0, Qt.AlignmentFlag.AlignVCenter)
            top.addWidget(name, 1)
            top.addWidget(own, 0, Qt.AlignmentFlag.AlignVCenter)
            outer.addLayout(top)
            bot = QHBoxLayout()
            bot.setContentsMargins(_LIST_ICON_W + 8, 0, 0, 0)
            bot.setSpacing(8)
            bot.addWidget(era, 0, Qt.AlignmentFlag.AlignVCenter)
            bot.addStretch(1)
            bot.addWidget(badges, 0, Qt.AlignmentFlag.AlignVCenter)
            outer.addLayout(bot)
        else:
            lay = QHBoxLayout(w)
            lay.setContentsMargins(10, 6, 10, 6)
            lay.setSpacing(8)
            lay.addWidget(icon, 0, Qt.AlignmentFlag.AlignVCenter)
            name.setMinimumWidth(120)
            lay.addWidget(name, 1)
            era.setFixedWidth(_LIST_ERA_W)
            lay.addWidget(era)
            own.setFixedWidth(_LIST_OWNED_W)
            lay.addWidget(own)
            lay.addWidget(badges, 0, Qt.AlignmentFlag.AlignVCenter)

        w.setToolTip(self._tooltip(r))
        w.clicked.connect(lambda b=base: self._on_relic_clicked(b))
        return w

    # ---- medium/large tile ---------------------------------------------------
    def _make_tile(self, r: dict[str, Any]) -> QWidget:
        base = r.get("base_name") or ""
        order = self._listed_order(r)
        tile = _ClickFrame()
        tile.setObjectName("tile")
        tile.setProperty("selected", base == self._selected)
        tile.setProperty("listed", order is not None)
        # Б4: fixed height — the tile never grows (even when the search query is active).
        tile.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        tile.setFixedHeight(self._tile_height())
        lay = QVBoxLayout(tile)
        lay.setContentsMargins(10, 8, 10, 10)
        lay.setSpacing(4)

        # top: owned ×N (GOLD / muted for 0) on the left, refinement tier badge on the right
        top = QHBoxLayout()
        top.setSpacing(6)
        owned = int(r.get("owned") or 0)
        cnt = QLabel(f"×{owned}")
        cnt.setFont(theme.tabular_font(12, 600))
        cnt.setStyleSheet(f"color: {theme.GOLD if owned else theme.TEXT_MUTED};")
        cnt.setToolTip("Сколько копий этой реликвии у тебя в инвентаре, шт.")
        top.addWidget(cnt, 0, Qt.AlignmentFlag.AlignVCenter)
        top.addStretch(1)
        tier = self._relic_tier(r)
        if tier != "Intact":
            tb = QLabel(theme.caps(_RELIC_TIER_RU.get(tier, tier)))
            tb.setObjectName("badge")
            tb.setProperty("tone", "gold")
            tb.setToolTip("Основное состояние улучшения среди твоих копий")
            top.addWidget(tb, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(top)

        lay.addWidget(self._make_icon(r), 0, Qt.AlignmentFlag.AlignHCenter)

        name = QLabel(self._display_name(r))
        name.setObjectName("tileName")
        name.setStyleSheet(self._name_style("tile", base == self._selected))
        name.setWordWrap(True)
        name.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        name.setMinimumHeight(32)
        lay.addWidget(name)

        # 0.8.2: price block follows the active sort — chosen rarity price + mean (for
        # gold/silver/bronze), labelled mean for «Средняя цена», plain mean for default/farm.
        # (composition — rail/tooltip only; the tile height stays fixed per sort/view.)
        tprice = _TilePrice(self._sort, tile)
        tprice.set_prices(self._price_of(r))
        lay.addWidget(tprice)
        self._tile_price_labels.append((base, tprice))

        tile.setToolTip(self._tooltip(r))
        tile.clicked.connect(lambda b=base: self._on_relic_clicked(b))
        self._row_widgets[base] = tile
        self._name_labels[base] = name
        return tile

    # ---- 0.4.10: the icon shows the relic's ACTUAL refinement tier -----------------
    def _relic_tier(self, r: dict[str, Any]) -> str:
        """Refinement tier of the icon: the dominant owned tier, or Intact if unowned."""
        tiers = r.get("tiers") or {}
        if isinstance(tiers, dict) and tiers:
            try:
                best = max(
                    tiers.items(),
                    key=lambda kv: (int(kv[1]), _RELIC_TIER_RANK.get(str(kv[0]), 0)),
                )
                name = str(best[0])
                if name in _RELIC_TIER_LETTER:
                    return name
            except Exception:  # noqa: BLE001
                pass
        return "Intact"

    def _relic_icon_file(self, r: dict[str, Any]) -> str:
        """Bundled WFCD relic art for this relic's era & tier ('' if the era is unknown)."""
        art = _RELIC_ERA_ART.get(str(r.get("era") or ""))
        if not art:
            return ""
        letter = _RELIC_TIER_LETTER.get(self._relic_tier(r), "D")
        key = (art, letter)
        cached = _RELIC_ART_PATHS.get(key)
        if cached is not None:
            return cached
        try:
            path = str(assets_dir() / "ui" / "relics" / f"Relic{art}{letter}.png")
        except Exception:  # noqa: BLE001
            return ""
        _RELIC_ART_PATHS[key] = path
        return path

    def _relic_pixmap(self, r: dict[str, Any]) -> Any:
        path = self._relic_icon_file(r)
        if not path:
            return None
        cached = _RELIC_PIXMAPS.get(path)
        if cached is not None:
            return cached
        try:
            from PySide6.QtGui import QPixmap

            pm = QPixmap(path)
        except Exception:  # noqa: BLE001
            return None
        if pm is None or pm.isNull():
            return None
        _RELIC_PIXMAPS[path] = pm
        return pm

    def _make_icon(self, r: dict[str, Any]) -> QLabel:
        px = self._icon_px()
        side = px + 4
        icon = QLabel()
        icon.setFixedSize(side, side)
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        # 0.8.0: no rounded placeholder square, no «◇» glyph — just the relic art.
        icon.setStyleSheet("background: transparent; border: none;")
        # 0.4.10: the WFM relic picture is always the Radiant-looking one — use the
        # bundled WFCD art for the relic's real tier instead (Intact look for unowned).
        relic_pm = self._relic_pixmap(r)
        if relic_pm is not None:
            self._paint_icon(icon, relic_pm)
            return icon
        if self._icons is not None and r.get("thumb"):
            key = icon_key_for(r.get("thumb"))
            if key:
                pm = self._icons.request(r.get("thumb"))
                if pm is not None:
                    self._paint_icon(icon, pm)
                self._icon_labels.setdefault(key, []).append(icon)
        return icon

    def _tooltip(self, r: dict[str, Any]) -> str:
        tips: list[str] = []
        matched = self._matched_rewards(r) if self._query else []
        if matched:
            tips.append(
                "Совпадение по награде: "
                + " · ".join(str(rw.get("ru_name") or "—") for rw in matched)
            )
            tips.append("")
        tiers = r.get("tiers") or {}
        if isinstance(tiers, dict) and tiers:
            try:
                order = sorted(tiers.items(), key=lambda kv: (-int(kv[1]), -_RELIC_TIER_RANK.get(str(kv[0]), 0)))
                tips.append("Твои: " + " · ".join(f"{k} ×{int(v)}" for k, v in order))
                tips.append("")
            except Exception:  # noqa: BLE001
                pass
        for rw in r.get("rewards") or []:
            p = self._price_for_item(rw.get("item_id"))
            mark = "→ " if (self._query and self._reward_matches_query(rw)) else ""
            tips.append(
                mark
                + f"{RARITY_RU.get(rw.get('rarity') or '', rw.get('rarity') or '')}: {rw.get('ru_name') or '—'}"
                + (f" — {p} пл." if p is not None else "")
            )
        if r.get("vaulted"):
            tips.append("")
            tips.append("В хранилище (Vaulted) — недоступна в обычном дропе.")
        if r.get("base_name"):
            try:
                pm = self._price_of(r)
            except Exception:  # noqa: BLE001
                pm = {}
            parts: list[str] = []
            for key, label in (("gold", "золото"), ("silver", "серебро"), ("bronze", "бронза")):
                if pm.get(key) is not None:
                    parts.append(f"{label} {int(pm[key])}")
            if pm.get("avg") is not None:
                parts.append(f"средняя {float(pm['avg']):.1f}".replace(".", ","))
            if parts:
                tips.append("")
                prep = _SORT_RU_PREP.get(self._sort)
                suffix = f"; сортировка по {prep}" if prep else ""
                tips.append(f"Цены (платина{suffix}): " + " · ".join(parts))
            if self._sort in _RARITY_SORTS:
                tips.append(
                    f"В плитке: {_PRICE_LABEL.get(self._sort, '')} + средняя цена релика."
                )
        order = self._listed_order(r)
        if order is not None:
            try:
                lp = int(order.get("platinum") or 0)
                lq = int(order.get("quantity") or 0)
            except (TypeError, ValueError):
                lp, lq = 0, 0
            tips.append("")
            tips.append(f"На Warframe.Market: продажа {lp} пл. ×{lq} шт.")
        return "\n".join(tips) if tips else ""

    def _price_for_item(self, item_id: Optional[str]) -> Optional[int]:
        q = self._peek(item_id)
        if q is None or getattr(q, "platinum", None) is None:
            return None
        return int(q.platinum)

    @staticmethod
    def _paint_price_badges(badges: PriceBadges, pm: dict[str, Any]) -> None:
        try:
            badges.set_prices(pm)
        except Exception:  # noqa: BLE001
            pass

    def _prefetch_prices(self, rows: list[dict[str, Any]]) -> None:
        market = self._market()
        if market is None:
            return
        items: dict[str, dict[str, Any]] = {}
        for r in rows:
            for rw in r.get("rewards") or []:
                iid = rw.get("item_id")
                if not iid or not rw.get("slug") or iid in items:
                    continue
                q = self._peek(iid)
                if q is not None and not getattr(q, "stale", False):
                    continue  # fresh quote already in memory — no need to queue
                items[iid] = {"id": iid, "slug": rw.get("slug")}
                if len(items) >= 300:
                    break
            if len(items) >= 300:
                break
        if items:
            try:
                market.prefetch(list(items.values()))
            except Exception:  # noqa: BLE001
                pass

    def _tick(self) -> None:
        if not self.isVisible() or (not self._price_labels and not self._tile_price_labels):
            return
        market = self._market()
        if market is None or not hasattr(market, "peek_quote"):
            return
        rows = self._filtered()
        if not rows:
            return
        changed = False
        # Memory-only peek (no SQLite): cheap enough for all filtered relics.
        for relic in rows:
            base = relic.get("base_name") or ""
            old = self._prices.get(base)
            new = relic_prices(relic, self._peek)
            if old is not None and int(new.get("have") or 0) < int(old.get("have") or 0):
                continue  # don't lose prices loaded from the persisted cache
            if new != old:
                self._prices[base] = new
                changed = True
        if changed:
            for base, badges in self._price_labels:
                pm = self._prices.get(base)
                if pm is not None:
                    self._paint_price_badges(badges, pm)
            for base, tprice in self._tile_price_labels:
                try:
                    tprice.set_prices(self._prices.get(base) or {})
                except Exception:  # noqa: BLE001
                    pass
            if self._selected:
                self._rebuild_rail()
            if self._sort != "default":
                self._sort_dirty = True
        # Re-sorting + rebuilding rows is the expensive part (~0.5-0.9 s):
        # do it only when the prefetch queue has drained or at most once per 5 s,
        # otherwise just update the badges in place (0.3.1 perf fix).
        if self._sort != "default" and self._sort_dirty:
            try:
                pending = int(market._queue.qsize())
            except Exception:  # noqa: BLE001
                pending = 0
            if pending == 0 or time.monotonic() - self._last_rebuild_ts >= 5.0:
                self._sort_dirty = False
                self._rebuild()

    # ---- icons -----------------------------------------------------------------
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
        except Exception:  # noqa: BLE001
            pass

    def _on_icon_ready(self, key: str) -> None:
        if self._icons is None:
            return
        pm = self._icons.pixmap(key)
        if pm is None:
            return
        for label in self._icon_labels.get(key, []):
            self._paint_icon(label, pm)
