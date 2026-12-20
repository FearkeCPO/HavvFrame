"""Inventory page (0.3.x): Warframe-style tabs + sort + block size (0.3.2).

Tabs: «Прайм хлам» (prime parts & blueprints), «Моды», «Мистификаторы», «Предметы».
Data: local DB (inventory_stacks / inventory_upgrades joined with `items`).
Prices: MarketClient.cached_quote() — prefetch runs in the market worker thread,
the page only reads the cache and refreshes labels on a timer (memory-only peek
in the tick, SQLite only on rebuild).
Block size: small (list) | medium (2-column cards) | large (3-column cards) —
persisted in AppConfig.item_view_size.
"""
from __future__ import annotations

import time
from typing import Any, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .data import INVENTORY_TABS, inventory_rows
from .item_icons import key_for as icon_key_for
from .widgets import SIZE_COLUMNS, SIZE_ICON, SIZE_LIMIT, SizeSelector, columns_for, normalize_size

MAX_ROWS = 250
_SORTS = [("count", "По количеству"), ("price", "По цене"), ("name", "По названию")]


class InventoryPage(QWidget):
    def __init__(self, controller: Any, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("page")
        self._controller = controller
        self._tab = "prime"
        self._sort = "count"
        self._query = ""
        self._stale = True
        self._size = normalize_size(getattr(getattr(controller, "config", None), "item_view_size", "small"))
        self._sort_dirty = False
        self._last_rebuild_ts = 0.0
        self._all_rows: list[dict[str, Any]] = []
        self._rows: list[dict[str, Any]] = []
        self._price_labels: list[tuple[str, QLabel]] = []
        self._icon_labels: dict[str, list[QLabel]] = {}
        self._tab_buttons: dict[str, QPushButton] = {}
        self._icons = getattr(controller, "icons", None)
        if self._icons is not None:
            try:
                self._icons.icon_ready.connect(self._on_icon_ready)
            except Exception:
                pass
        self._cols = 0
        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.setInterval(120)
        self._resize_timer.timeout.connect(self._on_view_resize)
        self._dirty = False
        self._build()
        self._timer = QTimer(self)
        self._timer.setInterval(1200)
        self._timer.timeout.connect(self._tick)
        self._timer.start()
        self.reload()

    # ------------------------------------------------------------------ build
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 22, 28, 18)
        root.setSpacing(10)

        head = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(2)
        title = QLabel("Инвентарь")
        title.setObjectName("pageTitle")
        sub = QLabel("Что у тебя есть — из кэша AlecaFrame · цены Warframe.Market (мин. онлайн)")
        sub.setObjectName("pageSub")
        titles.addWidget(title)
        titles.addWidget(sub)
        head.addLayout(titles)
        head.addStretch(1)
        self._btn_refresh = QPushButton("↻  Обновить инвентарь")
        self._btn_refresh.setObjectName("ghost")
        self._btn_refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_refresh.clicked.connect(self._on_refresh)
        head.addWidget(self._btn_refresh)
        root.addLayout(head)

        # tabs ---------------------------------------------------------------
        tabs = QHBoxLayout()
        tabs.setSpacing(2)
        for key, label in INVENTORY_TABS:
            b = QPushButton(label)
            b.setObjectName("tab")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setProperty("active", key == self._tab)
            b.clicked.connect(lambda _=False, k=key: self.set_tab(k))
            self._tab_buttons[key] = b
            tabs.addWidget(b)
        tabs.addStretch(1)
        root.addLayout(tabs)

        line = QFrame()
        line.setFixedHeight(1)
        line.setStyleSheet(f"background: {theme.BORDER_SOFT}; border: none;")
        root.addWidget(line)

        # toolbar ------------------------------------------------------------
        bar = QHBoxLayout()
        bar.setSpacing(8)
        self._search = QLineEdit()
        self._search.setObjectName("search")
        self._search.setPlaceholderText("Поиск по названию…")
        self._search.setClearButtonEnabled(True)
        self._search.setMinimumWidth(200)
        self._search.textChanged.connect(self._on_search)
        bar.addWidget(self._search, 1)
        bar.addWidget(self._dim_label("Сортировка:"))
        self._sort_box = QComboBox()
        self._sort_box.setObjectName("sort")
        for key, label in _SORTS:
            self._sort_box.addItem(label, key)
        self._sort_box.currentIndexChanged.connect(self._on_sort)
        bar.addWidget(self._sort_box)
        bar.addStretch(1)
        root.addLayout(bar)

        # count (left) + block size (right) on their own row: keeps the search box
        # wide enough on the 1000×660 minimum window (ui-review-032).
        bottom_row = QHBoxLayout()
        bottom_row.setSpacing(8)
        self._count_label = QLabel("")
        self._count_label.setObjectName("muted")
        bottom_row.addWidget(self._count_label)
        bottom_row.addStretch(1)
        bottom_row.addWidget(self._dim_label("Вид:"))
        self._size_sel = SizeSelector(self._size)
        self._size_sel.changed.connect(self._on_size)
        bottom_row.addWidget(self._size_sel)
        root.addLayout(bottom_row)

        # list ---------------------------------------------------------------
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
        root.addWidget(self._scroll, 1)

    @staticmethod
    def _dim_label(text: str) -> QLabel:
        lab = QLabel(text)
        lab.setObjectName("field")
        return lab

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
        return int(SIZE_ICON.get(self._size, 30))

    # ------------------------------------------------------------------ responsive columns
    def _viewport_width(self) -> int:
        try:
            w = int(self._scroll.viewport().width())
        except Exception:
            w = 0
        if w < 50:
            w = max(0, int(self.width()) - 64)
        return w

    def _on_view_resize(self) -> None:
        if not self.isVisible() or self._size == "small":
            return
        want = columns_for(self._size, self._viewport_width())
        if want != self._cols:
            self._rebuild()

    def resizeEvent(self, ev: Any) -> None:  # noqa: N802
        super().resizeEvent(ev)
        try:
            if self._size != "small":
                self._resize_timer.start()
        except Exception:
            pass

    # ------------------------------------------------------------------ data
    def reload(self) -> None:
        market = getattr(self._controller, "market", None)
        if market is not None and hasattr(market, "warm_cache_from_store"):
            try:
                market.warm_cache_from_store()
            except Exception:
                pass
        try:
            self._all_rows = inventory_rows(self._controller.db, self._tab)
        except Exception:
            self._all_rows = []
        self._rebuild()
        self._stale = False

    def set_tab(self, key: str) -> None:
        if key == self._tab:
            return
        self._tab = key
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

    def _on_search(self, text: str) -> None:
        self._query = (text or "").strip().casefold()
        self._rebuild()

    def _on_sort(self, _idx: int) -> None:
        self._sort = str(self._sort_box.currentData() or "count")
        self._rebuild()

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

    def _sorted_rows(self) -> list[dict[str, Any]]:
        rows = self._all_rows
        if self._query:
            rows = [r for r in rows if self._query in (r.get("ru_name") or "").casefold()]
        rows = list(rows)
        if self._sort == "name":
            rows.sort(key=lambda r: (r.get("ru_name") or ""))
        elif self._sort == "price":
            rows.sort(key=lambda r: (-(self._price(r.get("id")) or -1), -(r.get("count") or 0)))
            # unknown prices last
            rows.sort(key=lambda r: 0 if self._price(r.get("id")) is not None else 1)
        else:
            rows.sort(key=lambda r: (-(r.get("count") or 0), r.get("ru_name") or ""))
        return rows

    # ------------------------------------------------------------------ render
    def _clear_body(self) -> None:
        while self._list_layout.count():
            item = self._list_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

    def _rebuild(self) -> None:
        self._clear_body()
        self._price_labels = []
        self._icon_labels = {}
        self._sort_dirty = False
        self._rows = self._sorted_rows()
        limit = int(SIZE_LIMIT.get(self._size, MAX_ROWS))
        shown = self._rows[:limit]
        if self._size == "small":
            for row in shown:
                self._list_layout.addWidget(self._make_row(row))
        else:
            grid = QGridLayout()
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setHorizontalSpacing(10)
            grid.setVerticalSpacing(10)
            cols = columns_for(self._size, self._viewport_width())
            self._cols = cols
            for i, row in enumerate(shown):
                grid.addWidget(self._make_card(row), i // cols, i % cols)
            wrapper = QWidget()
            wrapper.setObjectName("page")
            wrapper.setLayout(grid)
            self._list_layout.addWidget(wrapper)
        if not shown:
            empty = QLabel("Ничего не найдено. Обнови инвентарь или измени фильтр.")
            empty.setObjectName("dim")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setMinimumHeight(120)
            self._list_layout.addWidget(empty)
        elif len(self._rows) > len(shown):
            more = QLabel(
                f"Показано {len(shown)} из {len(self._rows)} — уточни поиск или увеличь размер блоков, "
                "чтобы увидеть остальные."
            )
            more.setObjectName("muted")
            more.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._list_layout.addWidget(more)
        self._list_layout.addStretch(1)
        total = len(self._all_rows)
        tab_title = dict(INVENTORY_TABS)[self._tab]
        if len(self._rows) > len(shown):
            self._count_label.setText(f"показано {len(shown)} из {len(self._rows)} · {tab_title}")
        elif len(self._rows) != total:
            self._count_label.setText(f"{len(self._rows)} из {total} · {tab_title}")
        else:
            self._count_label.setText(f"{total} шт. · {tab_title}")
        self._last_rebuild_ts = time.monotonic()
        self._prefetch_prices(shown)
        try:
            self._list_layout.activate()
            self._scroll.widget().updateGeometry()
        except Exception:
            pass

    def _make_icon(self, row: dict[str, Any], px: Optional[int] = None) -> QLabel:
        side = int(px or self._icon_px()) + 4
        icon = QLabel("◇")
        icon.setFixedSize(side, side)
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon.setStyleSheet(
            f"color: {theme.TEXT_MUTED}; background: {theme.BG_PANEL}; border-radius: 8px;"
        )
        if self._icons is not None and row.get("thumb"):
            key = icon_key_for(row.get("thumb"))
            if key:
                pm = self._icons.request(row.get("thumb"))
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
        """Ducats: the original ducat icon + amount (no 'дук.' text, 0.3.7)."""
        box = QWidget()
        lay = QHBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        icon = QLabel()
        icon.setStyleSheet("background: transparent;")
        pm = self._currency_pm("ducats", 18 if card else 15)
        if pm is not None and not pm.isNull():
            icon.setPixmap(pm)
        lay.addWidget(icon)
        num = QLabel(str(int(value)))
        num.setStyleSheet(
            f"color: {theme.GOLD_DIM}; font-weight: 600; background: transparent;"
            + (f" font-size: {14 if card else 13}px;" if card else "")
        )
        lay.addWidget(num)
        box.setToolTip("Дукаты за продажу Баро Ки'Тиру")
        return box

    def _make_price_widget(self, row: dict[str, Any], *, card: bool = False) -> QWidget:
        """Price: the original platinum icon + amount (no 'пл.' text, 0.3.7)."""
        box = QWidget()
        lay = QHBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        lay.addStretch(1)
        icon = QLabel()
        icon.setStyleSheet("background: transparent;")
        pm = self._currency_pm("platinum", 18 if card else 16)
        if pm is not None and not pm.isNull():
            icon.setPixmap(pm)
        lay.addWidget(icon)
        label = QLabel("")
        label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(label)
        self._price_labels.append((str(row.get("id") or ""), label))
        self._paint_price(label, self._price(row.get("id")), card=card)
        box.setToolTip("Минимальная онлайн-цена Warframe.Market (платина)")
        return box

    def _make_row(self, row: dict[str, Any]) -> QWidget:
        w = QFrame()
        w.setObjectName("row")
        w.setMinimumHeight(40)
        lay = QHBoxLayout(w)
        lay.setContentsMargins(10, 5, 10, 5)
        lay.setSpacing(10)

        lay.addWidget(self._make_icon(row))

        cnt = QLabel(f"×{int(row.get('count') or 0)}")
        cnt.setFixedWidth(44)
        cnt.setStyleSheet(f"color: {theme.GOLD if (row.get('count') or 0) > 1 else theme.TEXT_DIM}; font-weight: 600;")
        lay.addWidget(cnt)

        name = QLabel(row.get("ru_name") or "—")
        name.setToolTip(row.get("ru_name") or "")
        lay.addWidget(name, 1)

        duc = row.get("ducats")
        if duc:
            lay.addWidget(self._make_ducats_widget(int(duc)))

        pw = self._make_price_widget(row)
        pw.setFixedWidth(64)
        lay.addWidget(pw)
        return w

    def _make_card(self, row: dict[str, Any]) -> QWidget:
        """Medium/large block: icon + name + count/ducats + platinum price."""
        card = QFrame()
        card.setObjectName("card")
        big = self._size == "large"
        lay = QVBoxLayout(card)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(6)
        top = QHBoxLayout()
        top.setSpacing(10)
        top.addWidget(self._make_icon(row))
        texts = QVBoxLayout()
        texts.setSpacing(2)
        name = QLabel(row.get("ru_name") or "—")
        name.setWordWrap(True)
        name.setStyleSheet(
            f"color: {theme.TEXT}; font-size: {15 if big else 13}px; font-weight: 600;"
        )
        texts.addWidget(name)
        cnt = int(row.get("count") or 0)
        meta_row = QHBoxLayout()
        meta_row.setContentsMargins(0, 0, 0, 0)
        meta_row.setSpacing(8)
        cnt_lbl = QLabel(f"×{cnt}")
        cnt_lbl.setStyleSheet(
            f"color: {theme.GOLD if cnt > 1 else theme.TEXT_DIM}; font-weight: 600; background: transparent;"
        )
        meta_row.addWidget(cnt_lbl)
        duc = row.get("ducats")
        if duc:
            meta_row.addWidget(self._make_ducats_widget(int(duc), card=True))
        meta_row.addStretch(1)
        texts.addLayout(meta_row)
        texts.addStretch(1)
        top.addLayout(texts, 1)
        top.addWidget(self._make_price_widget(row, card=True))
        lay.addLayout(top)
        card.setToolTip(row.get("ru_name") or "")
        return card

    @staticmethod
    def _paint_price(label: QLabel, platinum: Optional[int], *, card: bool = False) -> None:
        fs = "font-size: 16px; " if card else ""
        if platinum is None:
            label.setText("—")
            label.setStyleSheet(f"color: {theme.TEXT_MUTED}; {fs}")
        else:
            label.setText(str(int(platinum)))
            label.setStyleSheet(
                f"color: {theme.GOLD_BRIGHT}; {fs}font-weight: {'700' if card else '600'};"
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
        items = [
            {"id": r.get("id"), "slug": r.get("slug")}
            for r in rows
            if r.get("id") and r.get("slug")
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
        for item_id, label in self._price_labels:
            if not item_id:
                continue
            p = self._peek_price(item_id)
            want = "—" if p is None else str(p)
            if label.text() != want:
                self._paint_price(label, p, card=(self._size != "small"))
                changed = True
        if changed and self._sort == "price":
            self._sort_dirty = True
        if self._sort == "price" and self._sort_dirty:
            market = getattr(self._controller, "market", None)
            try:
                pending = int(market._queue.qsize())
            except Exception:
                pending = 0
            if pending == 0 or time.monotonic() - self._last_rebuild_ts >= 5.0:
                self._rebuild()
