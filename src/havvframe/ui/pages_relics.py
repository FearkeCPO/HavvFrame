"""Relics page (0.3.0): «Все реликвии» / «Мои реликвии», era filter, price sorts.

Sorts (per the user's spec):
- first, era: Все / Акси / Нео / Мезо / Лит / Реквием (+ Вангард);
- then: Все (owned count desc, then era/code), Золото, Серебро, Бронза (max price of
  that rarity in the relic) or Среднее значение (mean price of its rewards).
Prices come from MarketClient.cached_quote() (prefetch runs in the background).
"""
from __future__ import annotations

from typing import Any, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .data import ERA_ORDER, ERA_RU, RARITY_RU, apply_owned, relic_data, relic_prices

MAX_ROWS = 250
_SORT_MODES = [
    ("default", "По умолчанию"),
    ("gold", "Золото"),
    ("silver", "Серебро"),
    ("bronze", "Бронза"),
    ("avg", "Среднее значение"),
]


class RelicsPage(QWidget):
    def __init__(self, controller: Any, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("page")
        self._controller = controller
        self._mode = "all"
        self._era = "all"
        self._sort = "default"
        self._relics: list[dict[str, Any]] = []
        self._view: list[dict[str, Any]] = []
        self._prices: dict[str, dict[str, Any]] = {}
        self._mode_buttons: dict[str, QPushButton] = {}
        self._era_buttons: dict[str, QPushButton] = {}
        self._price_labels: list[tuple[str, dict[str, QLabel]]] = []
        self._build()
        self._timer = QTimer(self)
        self._timer.setInterval(1500)
        self._timer.timeout.connect(self._tick)
        self._timer.start()
        self.reload()

    # ------------------------------------------------------------------ build
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 22, 28, 18)
        root.setSpacing(10)

        title = QLabel("Реликвии")
        title.setObjectName("pageTitle")
        sub = QLabel(
            "Все реликвии игры и твой запас · сортировка по эре и по цене наград "
            "(мин. онлайн-цена Warframe.Market)"
        )
        sub.setObjectName("pageSub")
        root.addWidget(title)
        root.addWidget(sub)

        # mode tabs ----------------------------------------------------------
        mtabs = QHBoxLayout()
        mtabs.setSpacing(2)
        for key, label in (("all", "Все реликвии"), ("mine", "Мои реликвии")):
            b = QPushButton(label)
            b.setObjectName("tab")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setProperty("active", key == self._mode)
            b.clicked.connect(lambda _=False, k=key: self.set_mode(k))
            self._mode_buttons[key] = b
            mtabs.addWidget(b)
        mtabs.addStretch(1)
        root.addLayout(mtabs)
        line = QFrame()
        line.setFixedHeight(1)
        line.setStyleSheet(f"background: {theme.BORDER_SOFT}; border: none;")
        root.addWidget(line)

        # era chips ----------------------------------------------------------
        era_row = QHBoxLayout()
        era_row.setSpacing(6)
        era_choices = [("all", "Все")] + [(e, ERA_RU.get(e, e)) for e in ERA_ORDER]
        for key, label in era_choices:
            b = QPushButton(label)
            b.setObjectName("chip")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setProperty("active", key == self._era)
            b.clicked.connect(lambda _=False, k=key: self.set_era(k))
            self._era_buttons[key] = b
            era_row.addWidget(b)
        era_row.addStretch(1)
        root.addLayout(era_row)

        # sort ---------------------------------------------------------------
        sort_row = QHBoxLayout()
        sort_row.setSpacing(8)
        lab = QLabel("Сортировка:")
        lab.setObjectName("field")
        sort_row.addWidget(lab)
        self._sort_box = QComboBox()
        self._sort_box.setObjectName("sort")
        for key, label in _SORT_MODES:
            self._sort_box.addItem(label, key)
        self._sort_box.currentIndexChanged.connect(self._on_sort)
        sort_row.addWidget(self._sort_box)
        sort_row.addStretch(1)
        self._count_label = QLabel("")
        self._count_label.setObjectName("muted")
        sort_row.addWidget(self._count_label)
        root.addLayout(sort_row)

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

    # ------------------------------------------------------------------ state
    def reload(self) -> None:
        try:
            db = self._controller.db
            self._relics = relic_data(db)
            try:
                counts = dict(getattr(self._controller, "snapshot", None).relic_counts or {})
            except Exception:
                counts = {}
            apply_owned(self._relics, counts, db)
        except Exception:
            self._relics = []
        self._rebuild()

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
        self._rebuild()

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
            pm = relic_prices(relic, market.cached_quote)
            self._prices[relic.get("base_name") or ""] = pm
        return pm

    def _filtered(self) -> list[dict[str, Any]]:
        rows = self._relics
        if self._mode == "mine":
            rows = [r for r in rows if int(r.get("owned") or 0) > 0]
        if self._era != "all":
            rows = [r for r in rows if r.get("era") == self._era]
        return list(rows)

    def _sorted(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        era_idx = {e: i for i, e in enumerate(ERA_ORDER)}
        if self._sort == "default":
            if self._mode == "mine":
                rows.sort(key=lambda r: (-int(r.get("owned") or 0), era_idx.get(r.get("era"), 99), r.get("code") or ""))
            else:
                rows.sort(key=lambda r: (-int(r.get("owned") or 0), era_idx.get(r.get("era"), 99), r.get("code") or ""))
            return rows
        def key(r: dict[str, Any]) -> tuple[int, float]:
            val = self._price_of(r).get(self._sort)
            return (0 if val is not None else 1, -(val or 0.0))
        rows.sort(key=key)
        return rows

    # ------------------------------------------------------------------ render
    def _rebuild(self) -> None:
        while self._list_layout.count():
            item = self._list_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._price_labels = []
        self._prices = {}
        rows = self._sorted(self._filtered())
        shown = rows[:MAX_ROWS]
        self._view = shown
        for r in shown:
            self._list_layout.addWidget(self._make_row(r))
        if not shown:
            empty = QLabel("Здесь пусто. Загрузи инвентарь (кэш AlecaFrame) или выбери другую эру.")
            empty.setObjectName("dim")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setMinimumHeight(120)
            self._list_layout.addWidget(empty)
        elif len(rows) > len(shown):
            more = QLabel(f"Показано {len(shown)} из {len(rows)} — выбери эру или включи сортировку по цене.")
            more.setObjectName("muted")
            more.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._list_layout.addWidget(more)
        self._list_layout.addStretch(1)
        total = len(self._relics)
        self._count_label.setText(f"{len(rows)} шт. · всего в игре {total}")
        self._prefetch_prices(shown)

    def _make_row(self, r: dict[str, Any]) -> QWidget:
        w = QFrame()
        w.setObjectName("row")
        w.setMinimumHeight(40)
        lay = QHBoxLayout(w)
        lay.setContentsMargins(10, 5, 10, 5)
        lay.setSpacing(10)

        name = QLabel(r.get("base_name") or "—")
        name.setMinimumWidth(170)
        name.setStyleSheet(f"color: {theme.TEXT}; font-weight: 600;")
        lay.addWidget(name)

        era = QLabel(ERA_RU.get(r.get("era") or "", r.get("era") or ""))
        era.setFixedWidth(74)
        era.setStyleSheet(f"color: {theme.TEXT_DIM};")
        lay.addWidget(era)

        if r.get("vaulted"):
            v = QLabel("хранилище")
            v.setObjectName("badge")
            lay.addWidget(v)

        owned = int(r.get("owned") or 0)
        own = QLabel(f"×{owned}" if owned else "")
        own.setFixedWidth(44)
        own.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        own.setStyleSheet(f"color: {theme.GOLD if owned else theme.TEXT_MUTED}; font-weight: 600;")
        lay.addWidget(own)
        lay.addStretch(1)

        labels: dict[str, QLabel] = {}
        for key, color in (("gold", theme.GOLD_BRIGHT), ("silver", "#c9d3e2"), ("bronze", theme.TEXT_DIM), ("avg", theme.TEXT_DIM)):
            lab = QLabel("")
            lab.setFixedWidth(70)
            lab.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            lab.setStyleSheet(f"color: {color};")
            lay.addWidget(lab)
            labels[key] = lab
        self._price_labels.append((r.get("base_name") or "", labels))
        self._paint_prices(labels, self._price_of(r))

        tips = []
        for rw in r.get("rewards") or []:
            p = self._price_for_item(rw.get("item_id"))
            tips.append(
                f"{RARITY_RU.get(rw.get('rarity') or '', rw.get('rarity') or '')}: {rw.get('ru_name') or '—'}"
                + (f" — {p} пл." if p is not None else "")
            )
        w.setToolTip("\n".join(tips) if tips else "")
        return w

    def _price_for_item(self, item_id: Optional[str]) -> Optional[int]:
        market = self._market()
        if market is None or not item_id:
            return None
        try:
            q = market.cached_quote(item_id)
        except Exception:
            return None
        if q is None or getattr(q, "platinum", None) is None:
            return None
        return int(q.platinum)

    @staticmethod
    def _paint_prices(labels: dict[str, QLabel], pm: dict[str, Any]) -> None:
        for key, short in (("gold", "З"), ("silver", "С"), ("bronze", "Б"), ("avg", "≈")):
            val = pm.get(key)
            if val is None:
                labels[key].setText(f"{short} —")
                labels[key].setStyleSheet(f"color: {theme.TEXT_MUTED};")
            elif key == "avg":
                txt = f"{val:.1f}".replace(".", ",")
                labels[key].setText(f"{short} {txt}")
            else:
                labels[key].setText(f"{short} {int(val)}")

    def _prefetch_prices(self, rows: list[dict[str, Any]]) -> None:
        market = self._market()
        if market is None:
            return
        items: dict[str, dict[str, Any]] = {}
        for r in rows:
            for rw in r.get("rewards") or []:
                iid = rw.get("item_id")
                if iid and rw.get("slug") and iid not in items:
                    items[iid] = {"id": iid, "slug": rw.get("slug")}
            if len(items) >= 300:
                break
        if items:
            try:
                market.prefetch(list(items.values()))
            except Exception:
                pass

    def _tick(self) -> None:
        if not self.isVisible() or not self._price_labels:
            return
        before = len(self._prices)
        changed = False
        by_base = {r.get("base_name"): r for r in self._view}
        # recompute only caches that the market worker filled since the last tick
        for base, labels in self._price_labels:
            relic = by_base.get(base)
            if relic is None:
                continue
            pm = relic_prices(relic, self._market().cached_quote)
            if pm != self._prices.get(base):
                self._prices[base] = pm
                self._paint_prices(labels, pm)
                changed = True
        if changed and self._sort != "default":
            self._rebuild()
