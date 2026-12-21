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

import math
import time
from typing import Any, Optional

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .data import INVENTORY_TABS, inventory_rows
from .icons import wfm_logo_pixmap
from .item_icons import key_for as icon_key_for
from .item_icons import preferred_path as preferred_icon_path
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
        try:
            controller.batch_sell_done.connect(self._on_batch_done)
        except Exception:  # noqa: BLE001 - fake controllers in tests may lack the signal
            pass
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
        sub = QLabel("Что у тебя есть — из кэша AlecaFrame · цены Warframe.Market (типичная онлайн-цена)")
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
        for key, label in self._sort_options():
            self._sort_box.addItem(label, key)
        self._sort_box.currentIndexChanged.connect(self._on_sort)
        bar.addWidget(self._sort_box)
        bar.addStretch(1)
        # 0.4.1: Warframe.Market orders — ALWAYS visible; opens the Market page
        # (login if needed, then the «Мои ордера» tab).  The count is added when
        # logged in (sync_account).
        self._btn_my_orders = QPushButton("Мои ордера")
        self._btn_my_orders.setObjectName("ghost")
        self._btn_my_orders.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_my_orders.setToolTip(
            "Warframe.Market: мои sell-ордера и вход в аккаунт (страница «Warframe.Market»)"
        )
        try:
            self._btn_my_orders.setIcon(QIcon(wfm_logo_pixmap(18)))
            self._btn_my_orders.setIconSize(QSize(20, 18))
        except Exception:
            pass
        self._btn_my_orders.clicked.connect(self.my_orders_requested.emit)
        bar.addWidget(self._btn_my_orders)
        root.addLayout(bar)

        # count (left) + block size (right) on their own row: keeps the search box
        # wide enough on the 1000×660 minimum window (ui-review-032).
        bottom_row = QHBoxLayout()
        bottom_row.setSpacing(8)
        self._count_label = QLabel("")
        self._count_label.setObjectName("muted")
        bottom_row.addWidget(self._count_label)
        bottom_row.addStretch(1)
        self._size_caption = self._dim_label("Вид:")
        bottom_row.addWidget(self._size_caption)
        self._size_sel = SizeSelector(self._size)
        self._size_sel.changed.connect(self._on_size)
        bottom_row.addWidget(self._size_sel)
        # 0.4.6: clicking cards selects them; then «Вид:» is replaced by this bar.
        self._sel_bar = QWidget()
        self._sel_bar.setObjectName("page")
        sb = QHBoxLayout(self._sel_bar)
        sb.setContentsMargins(0, 0, 0, 0)
        sb.setSpacing(8)
        self._sel_label = QLabel("")
        self._sel_label.setStyleSheet(f"color: {theme.GOLD_BRIGHT}; font-weight: 700;")
        sb.addWidget(self._sel_label)
        self._sel_total = QLabel("")
        self._sel_total.setObjectName("field")
        self._sel_total.setToolTip(
            "Примерная стоимость: наша реалистичная цена × количество всех копий выбранных предметов"
        )
        sb.addWidget(self._sel_total)
        # 0.4.7: «≈ 503 [значок платины]» instead of «≈ 503 пл.»
        self._sel_icon = QLabel()
        try:
            pm = self._currency_pm("platinum", 16)
            if pm is not None and not pm.isNull():
                self._sel_icon.setPixmap(pm)
        except Exception:  # noqa: BLE001
            pass
        self._sel_icon.setToolTip("Платина")
        self._sel_icon.setStyleSheet("background: transparent; border: none;")
        sb.addWidget(self._sel_icon)
        self._btn_sell_selected = QPushButton("Продать")
        self._btn_sell_selected.setObjectName("primary")
        self._btn_sell_selected.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_sell_selected.setToolTip("Выставить выбранные предметы на Warframe.Market")
        self._btn_sell_selected.clicked.connect(self._on_sell_selected)
        sb.addWidget(self._btn_sell_selected)
        self._btn_clear_sel = QPushButton("Снять выделение")
        self._btn_clear_sel.setObjectName("ghost")
        self._btn_clear_sel.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_clear_sel.clicked.connect(self._clear_selection)
        sb.addWidget(self._btn_clear_sel)
        self._sel_bar.setVisible(False)
        bottom_row.addWidget(self._sel_bar)
        root.addLayout(bottom_row)

        # ducat efficiency filter (0.3.8) — only on «Прайм хлам»:
        # show items whose ducats-per-platinum ratio is >= threshold (default 10 = community benchmark).
        self._ratio_bar = QWidget()
        self._ratio_bar.setObjectName("page")
        rb = QHBoxLayout(self._ratio_bar)
        rb.setContentsMargins(0, 0, 0, 0)
        rb.setSpacing(8)
        rlab = QLabel("Дукаты за платину:")
        rlab.setObjectName("field")
        rlab.setToolTip(
            "Выгода: сколько дукатов ты получаешь за 1 платину, которую мог бы выручить продажей.\n"
            "Всё, что ниже порога, выгоднее продать за платину.\n"
            "Фильтр и ползунок работают только в сортировке «По выгоде (дук./пл.)»."
        )
        rb.addWidget(rlab)
        self._ratio_slider = QSlider(Qt.Orientation.Horizontal)
        self._ratio_slider.setRange(0, 100)
        self._ratio_slider.setValue(self._ratio_pos(self._min_ratio))
        self._ratio_slider.setFixedWidth(240)
        self._ratio_slider.setToolTip(
            "Порог выгодности: дукатов за 1 платину (1..100). Шкала логарифмическая — около 10 "
            "шаг точнее; точное значение можно ввести в поле справа. Ориентир сообщества — 10."
        )
        rb.addWidget(self._ratio_slider)
        ge = QLabel("≥")
        ge.setObjectName("field")
        rb.addWidget(ge)
        self._ratio_spin = QSpinBox()
        self._ratio_spin.setRange(1, 100)
        self._ratio_spin.setValue(self._min_ratio)
        self._ratio_spin.setFixedWidth(62)
        self._ratio_spin.setToolTip("Точное значение порога: 1..100 дукатов за 1 платину.")
        rb.addWidget(self._ratio_spin)
        unit = QLabel("дук./пл.")
        unit.setObjectName("field")
        rb.addWidget(unit)
        self._ratio_default_btn = QPushButton("ориентир сообщества: 10")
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

        The row/card itself is highlighted (QSS ``[listed="true"]``); the mark is a
        transparent label with the WFM logo, its tooltip shows the order details.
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
        pm = wfm_logo_pixmap(18)
        if not pm.isNull():
            mark.setPixmap(pm)
        else:
            mark.setText("WFM")
            mark.setObjectName("badge")
        mark.setFixedHeight(22)
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mark.setStyleSheet("background: transparent;")
        mark.setToolTip(
            f"Выставлено на Warframe.Market: продажа {price} пл. ×{qty} шт.\n"
            "Подробности — вкладка «Warframe.Market» → «Мои ордера»."
        )
        return mark

    # ------------------------------------------------------------------ selection & sell (0.4.6)
    @staticmethod
    def _plural(n: int, one: str, few: str, many: str) -> str:
        n = abs(int(n))
        if n % 10 == 1 and n % 100 != 11:
            return one
        if 2 <= n % 10 <= 4 and not (12 <= n % 100 <= 14):
            return few
        return many

    def _set_widget_selected(self, iid: str, mark: bool) -> None:
        for w in self._item_widgets.get(iid, []):
            try:
                w.setProperty("selected", bool(mark))
                w.style().unpolish(w)
                w.style().polish(w)
            except Exception:  # noqa: BLE001
                pass

    def _on_item_clicked(self, row: dict[str, Any]) -> None:
        """0.4.6: click on a row/card toggles it in the sell selection.

        0.4.7: an item already listed on Warframe.Market (WFM mark + highlight) can
        NOT be selected — it is changed / hidden / removed in «Мои ордера».
        """
        iid = str(row.get("id") or "")
        if not iid:
            return
        if self._listed_order(row) is not None:
            if iid in self._selected:
                self._selected.discard(iid)
                self._set_widget_selected(iid, False)
                self._update_selection_bar()
            return
        if iid in self._selected:
            self._selected.discard(iid)
        else:
            self._selected.add(iid)
        self._set_widget_selected(iid, iid in self._selected)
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
            if str(r.get("id") or "") in self._selected and self._listed_order(r) is None
        ]

    def _update_selection_bar(self) -> None:
        """0.4.6: «Вид:» ↔ selection bar: «Выбрано: N · ≈ X [plat] · Продать · Снять выделение».

        0.4.7: no item count on the button (it was shown twice); the total is followed by
        the platinum icon instead of «пл.»; items that became listed are dropped.
        """
        rows = self._selected_rows()
        alive = {str(r.get("id") or "") for r in rows}
        dropped = self._selected - alive
        if dropped:
            self._selected = {i for i in self._selected if i in alive}
            for iid in dropped:
                self._set_widget_selected(iid, False)
        if not rows:
            try:
                self._sel_bar.setVisible(False)
                self._size_caption.setVisible(True)
                self._size_sel.setVisible(True)
            except Exception:  # noqa: BLE001
                pass
            return
        total = 0.0
        unknown = 0
        for r in rows:
            unit = self._unit_price(r.get("id"))
            cnt = int(r.get("count") or 1)
            if unit is None:
                unknown += 1
                continue
            total += float(unit) * cnt
        n = len(rows)
        copies = sum(max(1, int(r.get("count") or 1)) for r in rows)
        # 0.4.8: «Выбрано 2 (4 всего)» — 2 выбранных стека, а всего к продаже 4 штуки
        self._sel_label.setText(f"Выбрано {n} ({copies} всего)")
        if total > 0:
            txt = f"≈ {int(round(total))}"
            if unknown:
                txt += f" (без цены: {unknown})"
        else:
            txt = "≈ —"
        self._sel_total.setText(txt)
        try:
            self._sel_icon.setVisible(total > 0)
        except Exception:  # noqa: BLE001
            pass
        try:
            self._sel_bar.setVisible(True)
            self._size_caption.setVisible(False)
            self._size_sel.setVisible(False)
        except Exception:  # noqa: BLE001
            pass

    def _on_batch_done(self, results: Any) -> None:
        """After a bulk sell: successfully listed items leave the selection."""
        try:
            ok_ids = {
                str(r.get("item_id") or "")
                for r in (results or [])
                if isinstance(r, dict) and r.get("ok")
            }
        except Exception:  # noqa: BLE001
            return
        if not ok_ids or not self._selected:
            return
        self._selected -= ok_ids
        self._update_selection_bar()

    def _on_sell_selected(self) -> None:
        """«Продать (N)»: 1 item → SellDialog, 2+ → BatchSellDialog (0.4.6)."""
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

            items = []
            for r in rows:
                unit = self._unit_price(r.get("id"))
                items.append(
                    {
                        "item_id": str(r.get("id") or ""),
                        "name": str(r.get("ru_name") or ""),
                        "count": max(1, int(r.get("count") or 1)),
                        "price": int(round(unit)) if unit else None,
                        "icon": preferred_icon_path(r),
                    }
                )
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
        if not self.isVisible() or self._size == "small":
            return
        want = self._grid_columns(self._viewport_width())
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
        self._selected.clear()  # 0.4.6: selection does not survive tab switch / reload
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

    def _on_search(self, text: str) -> None:
        self._query = (text or "").strip().casefold()
        self._rebuild()

    def _on_sort(self, _idx: int) -> None:
        self._sort = str(self._sort_box.currentData() or "count")
        self._sync_ratio_bar()
        self._rebuild()

    def _sort_options(self) -> list[tuple[str, str]]:
        """0.3.14: sort choices depend on the tab (arcanes: rank instead of ducats)."""
        return _ARCANE_SORTS if self._tab == "arcanes" else _SORTS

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
        if sort == "rank" and self._tab != "arcanes":
            sort = "count"
        if sort == "name":
            rows.sort(key=lambda r: (r.get("ru_name") or ""))
        elif sort == "price":
            rows.sort(key=lambda r: (-(self._price(r.get("id")) or -1), -(r.get("count") or 0)))
            rows.sort(key=lambda r: 0 if self._price(r.get("id")) is not None else 1)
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
        self._ratio_labels = []
        self._icon_labels = {}
        self._item_widgets = {}
        self._sort_dirty = False
        self._rows = self._sorted_rows()
        self._last_unpriced = (self._filter_stats or {}).get("unknown")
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
            cards = [self._make_card(row) for row in shown]
            vw = self._viewport_width()
            need = max((int(c.minimumSizeHint().width()) for c in cards), default=0)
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
        stats = self._filter_stats
        if not shown:
            if self._query and stats is None:
                msg = f"Ничего не найдено по запросу «{self._query}». Обнови инвентарь или измени поиск."
            elif stats is not None:
                msg = (
                    f"При пороге ≥ {stats['threshold']} дук./пл ничего нет. "
                    "Сдвинь ползунок ниже или обнови цены."
                )
            else:
                msg = "Ничего не найдено. Обнови инвентарь или измени фильтр."
            empty = QLabel(msg)
            empty.setObjectName("dim")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setMinimumHeight(120)
            self._list_layout.addWidget(empty)
        elif len(self._rows) > len(shown):
            if stats is not None or self._query:
                hint = "уточни поиск или сдвинь порог" if stats is not None else "уточни поиск"
                more = QLabel(
                    f"Показано {len(shown)} из {len(self._rows)} — {hint} или увеличь размер блоков, "
                    "чтобы увидеть остальные."
                )
            else:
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
        if stats is not None:
            bits = [f"≥ {stats['threshold']} дук./пл — {stats['passing']} из {total}"]
            if self._query:
                bits.append(f"поиск: «{self._query}»")
            if stats.get("unknown"):
                bits.append(f"без цены: {stats['unknown']}")
            if stats.get("below"):
                bits.append(f"скрыто порогом: {stats['below']}")
            if len(shown) < len(self._rows):
                bits.insert(0, f"показано {len(shown)}")
            self._count_label.setText(" · ".join(bits) + f" · {tab_title}")
        elif len(self._rows) > len(shown):
            self._count_label.setText(f"показано {len(shown)} из {len(self._rows)} · {tab_title}")
        elif len(self._rows) != total:
            self._count_label.setText(f"{len(self._rows)} из {total} · {tab_title}")
        else:
            self._count_label.setText(f"{total} шт. · {tab_title}")
        self._last_rebuild_ts = time.monotonic()
        if self._ratio_filter_active():
            # hidden rows are waiting for prices too — prefetch the whole tab, not just `shown`
            self._prefetch_prices(self._all_rows)
        else:
            self._prefetch_prices(shown)
        try:
            self._list_layout.activate()
            self._scroll.widget().updateGeometry()
        except Exception:
            pass
        self._update_selection_bar()

    def _make_icon(self, row: dict[str, Any], px: Optional[int] = None) -> QLabel:
        side = int(px or self._icon_px()) + 4
        icon = QLabel("◇")
        icon.setFixedSize(side, side)
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon.setStyleSheet(
            f"color: {theme.TEXT_MUTED}; background: {theme.BG_PANEL}; border-radius: 8px;"
        )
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
        pm = self._currency_pm("platinum", 16)
        if pm is not None and not pm.isNull():
            icon.setPixmap(pm)
        lay.addWidget(icon)
        label = QLabel("")
        label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(label)
        self._price_labels.append((str(row.get("id") or ""), label))
        self._paint_price(label, self._price(row.get("id")), card=card)
        box.setToolTip(
            "Типичная онлайн-цена Warframe.Market (платина): самое частое значение "
            "среди 4 самых дешёвых предложений (не один самый дешёвый лот)"
        )
        return box

    def _make_row(self, row: dict[str, Any]) -> QWidget:
        w = SelectableFrame()
        w.setObjectName("row")
        if self._listed_order(row) is not None:
            w.setProperty("listed", True)  # 0.4.1: highlighted — listed on Warframe.Market
        iid = str(row.get("id") or "")
        if iid in self._selected:
            w.setProperty("selected", True)  # 0.4.6: selected for the bulk sale
        w.clicked.connect(lambda r=row: self._on_item_clicked(r))
        if self._listed_order(row) is not None:
            w.setToolTip(
                f"{row.get('ru_name') or ''} · уже на продаже — изменить можно в «Моих ордерах»"
            )
        else:
            w.setToolTip(f"{row.get('ru_name') or ''} · клик — выбрать для продажи")
        self._item_widgets.setdefault(iid, []).append(w)
        w.setMinimumHeight(40)
        lay = QHBoxLayout(w)
        lay.setContentsMargins(10, 5, 10, 5)
        lay.setSpacing(10)

        lay.addWidget(self._make_icon(row))

        cnt = QLabel(f"×{int(row.get('count') or 0)}")
        cnt.setFixedWidth(44)
        cnt.setStyleSheet(f"color: {theme.GOLD if (row.get('count') or 0) > 1 else theme.TEXT_DIM}; font-weight: 600;")
        lay.addWidget(cnt)

        mark = self._wfm_mark(row)
        if mark is not None:
            lay.addWidget(mark)

        name = QLabel(row.get("ru_name") or "—")
        name.setToolTip(row.get("ru_name") or "")
        lay.addWidget(name, 1)

        badge = self._make_rank_badge(row)
        if badge is not None:
            lay.addWidget(badge)

        duc = row.get("ducats")
        if duc:
            lay.addWidget(self._make_ducats_widget(int(duc)))
            unit = self._unit_price(row.get("id"))
            rv = (int(duc) / unit) if (unit and unit > 0) else None
            rl = QLabel("")
            rl.setFixedWidth(52)
            rl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self._ratio_labels.append((str(row.get("id") or ""), rl, int(duc)))
            self._paint_ratio(rl, rv, duc=int(duc), unit=unit)
            lay.addWidget(rl)

        pw = self._make_price_widget(row)
        pw.setFixedWidth(64)
        lay.addWidget(pw)
        return w

    def _make_card(self, row: dict[str, Any]) -> QWidget:
        """Medium/large block: icon + name + count/ducats + platinum price."""
        card = SelectableFrame()
        card.setObjectName("card")
        if self._listed_order(row) is not None:
            card.setProperty("listed", True)  # 0.4.1: highlighted — listed on Warframe.Market
        iid = str(row.get("id") or "")
        if iid in self._selected:
            card.setProperty("selected", True)  # 0.4.6: selected for the bulk sale
        card.clicked.connect(lambda r=row: self._on_item_clicked(r))
        self._item_widgets.setdefault(iid, []).append(card)
        big = self._size == "large"
        lay = QVBoxLayout(card)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(6)
        top = QHBoxLayout()
        top.setSpacing(8)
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
        meta_row.setSpacing(6)
        cnt_lbl = QLabel(f"×{cnt}")
        cnt_lbl.setStyleSheet(
            f"color: {theme.GOLD if cnt > 1 else theme.TEXT_DIM}; font-weight: 600; background: transparent;"
        )
        meta_row.addWidget(cnt_lbl)
        mark = self._wfm_mark(row)
        if mark is not None:
            meta_row.addWidget(mark)
        badge = self._make_rank_badge(row, card=True)
        if badge is not None:
            meta_row.addWidget(badge)
        duc = row.get("ducats")
        if duc:
            meta_row.addWidget(self._make_ducats_widget(int(duc), card=True))
            unit = self._unit_price(row.get("id"))
            rv = (int(duc) / unit) if (unit and unit > 0) else None
            rl = QLabel("")
            self._ratio_labels.append((str(row.get("id") or ""), rl, int(duc)))
            self._paint_ratio(rl, rv, duc=int(duc), unit=unit)
            meta_row.addWidget(rl)
        meta_row.addStretch(1)
        texts.addLayout(meta_row)
        texts.addStretch(1)
        top.addLayout(texts, 1)
        top.addWidget(self._make_price_widget(row, card=True))
        lay.addLayout(top)
        if self._listed_order(row) is not None:
            card.setToolTip(
                f"{row.get('ru_name') or ''} · уже на продаже — изменить можно в «Моих ордерах»"
            )
        else:
            card.setToolTip(f"{row.get('ru_name') or ''} · клик — выбрать для продажи")
        return card

    # ------------------------------------------------------------------ arcane rank (0.3.14)
    @staticmethod
    def _rank_text(row: dict[str, Any]) -> str:
        """«ур. 5» — the highest arcane rank; « (+4)» when lower-rank copies also exist."""
        ranks = row.get("ranks") or {}
        if not ranks:
            return ""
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
        """Rank pill «ур. N» for an arcane row (None for tabs/rows without rank data)."""
        text = self._rank_text(row)
        if not text:
            return None
        ranks = row.get("ranks") or {}
        try:
            top = max(int(k) for k in ranks)
        except (TypeError, ValueError):
            top = 0
        try:
            mr = int(row.get("max_rank")) if row.get("max_rank") is not None else None
        except (TypeError, ValueError):
            mr = None
        badge = QLabel(text)
        badge.setObjectName("badge")
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge.setMaximumHeight(22)
        if mr is not None and top < mr:
            badge.setStyleSheet(f"color: {theme.TEXT_DIM};")
        lines = [f"Уровень прокачки: {top}" + (f" из {mr}" if mr is not None else "")]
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
        """Colour-coded ducats-per-platinum badge («×7,5»); green = passes the threshold."""
        label.setText(self._ratio_text(rv))
        if rv is None:
            label.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-weight: 600;")
            label.setToolTip("Цена ещё не загружена — выгода неизвестна")
            return
        if rv >= self._min_ratio:
            color = theme.GREEN
        elif rv >= 10:
            color = theme.GOLD_BRIGHT
        else:
            color = theme.TEXT_DIM
        label.setStyleSheet(f"color: {color}; font-weight: 600;")
        extra = ""
        if duc and unit and unit > 0:
            u = f"{unit:g}".replace(".", ",")
            extra = f" ({duc} дук. / {u} плат)"
        label.setToolTip(
            f"Выгода: {self._fmt_num(rv)} дук. за 1 плат.{extra} · порог {self._min_ratio} дук./пл"
        )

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
