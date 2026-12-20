"""Inventory page (0.3.0): Warframe-style tabs + sort by count / price / name.

Tabs: «Прайм хлам» (prime parts & blueprints), «Моды», «Мистификаторы», «Предметы».
Data: local DB (inventory_stacks / inventory_upgrades joined with `items`).
Prices: MarketClient.cached_quote() — prefetch runs in the market worker thread,
the page only reads the cache and refreshes labels on a timer.
"""
from __future__ import annotations

from typing import Any, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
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

        self._count_label = QLabel("")
        self._count_label.setObjectName("muted")
        root.addWidget(self._count_label)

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
    def _rebuild(self) -> None:
        while self._list_layout.count():
            item = self._list_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._price_labels = []
        self._icon_labels = {}
        self._rows = self._sorted_rows()
        shown = self._rows[:MAX_ROWS]
        for row in shown:
            self._list_layout.addWidget(self._make_row(row))
        if not shown:
            empty = QLabel("Ничего не найдено. Обнови инвентарь или измени фильтр.")
            empty.setObjectName("dim")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setMinimumHeight(120)
            self._list_layout.addWidget(empty)
        elif len(self._rows) > len(shown):
            more = QLabel(f"Показано {len(shown)} из {len(self._rows)} — уточни поиск, чтобы увидеть остальные.")
            more.setObjectName("muted")
            more.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._list_layout.addWidget(more)
        self._list_layout.addStretch(1)
        total = len(self._all_rows)
        if len(self._rows) != total:
            self._count_label.setText(f"{len(self._rows)} из {total} · {INVENTORY_TABS and dict(INVENTORY_TABS)[self._tab]}")
        else:
            self._count_label.setText(f"{total} шт. · {dict(INVENTORY_TABS)[self._tab]}")
        self._prefetch_prices(shown)

    def _make_row(self, row: dict[str, Any]) -> QWidget:
        w = QFrame()
        w.setObjectName("row")
        w.setMinimumHeight(40)
        lay = QHBoxLayout(w)
        lay.setContentsMargins(10, 5, 10, 5)
        lay.setSpacing(10)

        icon = QLabel("◇")
        icon.setFixedSize(34, 34)
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon.setStyleSheet(
            f"color: {theme.TEXT_MUTED}; background: {theme.BG_PANEL}; border-radius: 8px;"
        )
        lay.addWidget(icon)
        if self._icons is not None and row.get("thumb"):
            key = icon_key_for(row.get("thumb"))
            if key:
                pm = self._icons.request(row.get("thumb"))
                if pm is not None:
                    self._paint_icon(icon, pm)
                self._icon_labels.setdefault(key, []).append(icon)

        cnt = QLabel(f"×{int(row.get('count') or 0)}")
        cnt.setFixedWidth(44)
        cnt.setStyleSheet(f"color: {theme.GOLD if (row.get('count') or 0) > 1 else theme.TEXT_DIM}; font-weight: 600;")
        lay.addWidget(cnt)

        name = QLabel(row.get("ru_name") or "—")
        name.setToolTip(row.get("ru_name") or "")
        lay.addWidget(name, 1)

        duc = row.get("ducats")
        if duc:
            dl = QLabel(f"◆ {int(duc)}")
            dl.setToolTip("Дукаты за продажу Баро Ки'Тиру")
            dl.setStyleSheet(f"color: {theme.GOLD_DIM};")
            dl.setFixedWidth(64)
            dl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            lay.addWidget(dl)

        price = QLabel("")
        price.setFixedWidth(76)
        price.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(price)
        self._price_labels.append((str(row.get("id") or ""), price))
        self._paint_price(price, self._price(row.get("id")))
        return w

    @staticmethod
    def _paint_price(label: QLabel, platinum: Optional[int]) -> None:
        if platinum is None:
            label.setText("—")
            label.setStyleSheet(f"color: {theme.TEXT_MUTED};")
        else:
            label.setText(f"{platinum} пл.")
            label.setStyleSheet(f"color: {theme.GOLD_BRIGHT}; font-weight: 600;")

    @staticmethod
    def _paint_icon(label: QLabel, pm: Any) -> None:
        try:
            label.setText("")
            label.setPixmap(
                pm.scaled(
                    30,
                    30,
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
            p = self._price(item_id)
            want = "—" if p is None else f"{p} пл."
            if label.text() != want:
                self._paint_price(label, p)
                changed = True
        if changed and self._sort == "price":
            self._rebuild()
