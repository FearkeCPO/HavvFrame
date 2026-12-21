"""Relics page (0.3.x): «Все реликвии» / «Мои реликвии», era filter, price sorts, block size.

Sorts (per the user's spec):
- first, era: Все / Акси / Нео / Мезо / Лит / Реквием (+ Вангард);
- then: Все (owned count desc, then era/code), Золото, Серебро, Бронза (max price of
  that rarity in the relic) or Среднее значение (mean price of its rewards).

0.3.2: block size small (list) | medium (2-column cards) | large (3-column cards);
prices shown as colour-coded badges (gold / silver / bronze / ≈ average) with a
legend + column captions — the old "З 10 / С 5 / Б 2" letters were hard to read.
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

from ..core.paths import assets_dir
from . import theme
from .data import ERA_ORDER, ERA_RU, RARITY_RU, apply_owned, relic_data, relic_prices
from .item_icons import key_for as icon_key_for
from .widgets import (
    SIZE_COLUMNS,
    SIZE_ICON,
    SIZE_LIMIT,
    PriceBadges,
    SizeSelector,
    columns_for,
    normalize_size,
    price_headers,
    price_legend,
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
_RELIC_PIXMAPS: dict[str, Any] = {}
_SORT_MODES = [
    ("default", "По умолчанию"),
    ("gold", "Золото"),
    ("silver", "Серебро"),
    ("bronze", "Бронза"),
    ("avg", "Среднее значение"),
    # 0.3.10: cheapest rewards first — the junk relics you crack for Void Traces
    # («Отголоски Бездны»), not for loot.
    ("farm", "Для фарма отголосков"),
]


class RelicsPage(QWidget):
    def __init__(self, controller: Any, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("page")
        self._controller = controller
        self._mode = "all"
        self._era = "all"
        self._sort = "default"
        #: 0.3.10: reverse (ascending) direction for the price sorts — cheapest first.
        self._reverse = False
        self._query = ""
        self._relics: list[dict[str, Any]] = []
        self._stale = True
        self._sort_dirty = False
        self._size = normalize_size(getattr(getattr(controller, "config", None), "item_view_size", "small"))
        self._view: list[dict[str, Any]] = []
        self._prices: dict[str, dict[str, Any]] = {}
        self._mode_buttons: dict[str, QPushButton] = {}
        self._era_buttons: dict[str, QPushButton] = {}
        self._price_labels: list[tuple[str, PriceBadges]] = []
        self._icon_labels: dict[str, list[QLabel]] = {}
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
        root.setContentsMargins(28, 22, 28, 18)
        root.setSpacing(10)

        title = QLabel("Реликвии")
        title.setObjectName("pageTitle")
        # 0.4.9: the page subtitle is gone — «Реликвии» explains itself.
        root.addWidget(title)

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

        # search (0.3.8): relic name / era / reward name ----------------------
        search_row = QHBoxLayout()
        search_row.setSpacing(8)
        self._search = QLineEdit()
        self._search.setObjectName("search")
        self._search.setPlaceholderText("Поиск реликвии или награды: Axi A1 · Акси · Бёрстон…")
        self._search.setClearButtonEnabled(True)
        self._search.setToolTip(
            "Ищи по названию реликвии (например, Axi A1), эре (Акси) или награде (Бёрстон) — "
            "найденные реликвии показывают свой состав."
        )
        self._search.textChanged.connect(self._on_search)
        search_row.addWidget(self._search, 1)
        root.addLayout(search_row)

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

        # sort + size ---------------------------------------------------------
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
        self._dir_btn = QPushButton("↓ дорогие")
        self._dir_btn.setObjectName("chip")
        self._dir_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._dir_btn.clicked.connect(self._toggle_reverse)
        sort_row.addWidget(self._dir_btn)
        sort_row.addStretch(1)  # 0.4.10: «Вид:» is right-aligned like on the inventory page
        vlab = QLabel("Вид:")
        vlab.setObjectName("field")
        sort_row.addWidget(vlab)
        self._size_sel = SizeSelector(self._size)
        self._size_sel.changed.connect(self._on_size)
        sort_row.addWidget(self._size_sel)
        root.addLayout(sort_row)

        # price legend (coloured dots + ≈ mean) + count ---------------------------
        self._legend = price_legend()
        self._count_label = QLabel("")
        self._count_label.setObjectName("muted")
        legend_row = QHBoxLayout()
        legend_row.setSpacing(10)
        legend_row.addWidget(self._legend)
        legend_row.addStretch(1)
        legend_row.addWidget(self._count_label)
        root.addLayout(legend_row)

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
        self._sync_dir_btn()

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
        market = self._market()
        if market is not None and hasattr(market, "warm_cache_from_store"):
            try:
                market.warm_cache_from_store()
            except Exception:
                pass
        self._prices = {}
        self._rebuild()
        self._stale = False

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

        «По умолчанию» has its own order and «Для фарма отголосков» is always
        cheapest-first — the button is pointless there, so it is hidden (and the
        row becomes just «Сортировка: [...]»).
        """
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

    def _on_search(self, text: str) -> None:
        self._query = (text or "").strip().casefold()
        self._rebuild()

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
        for key in ("Rare", "Uncommon", "Common"):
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
        except Exception:
            pass
        self._rebuild()

    def sync_size(self) -> None:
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
        except Exception:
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
        except Exception:
            return None

    def _filtered(self) -> list[dict[str, Any]]:
        rows = self._relics
        if self._mode == "mine":
            rows = [r for r in rows if int(r.get("owned") or 0) > 0]
        if self._era != "all":
            rows = [r for r in rows if r.get("era") == self._era]
        if self._query:
            tokens = [tok for tok in self._query.replace("ё", "е").split() if tok]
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
        rows = self._sorted(self._filtered())
        limit = int(SIZE_LIMIT.get(self._size, MAX_ROWS))
        shown = rows[:limit]
        self._view = shown
        if self._size == "small":
            header = QWidget()
            hl = QHBoxLayout(header)
            hl.setContentsMargins(10, 0, 10, 4)
            hl.setSpacing(10)
            hl.addStretch(1)
            hl.addWidget(price_headers())
            self._list_layout.addWidget(header)
            for r in shown:
                self._list_layout.addWidget(self._make_row(r))
        else:
            grid = QGridLayout()
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setHorizontalSpacing(10)
            grid.setVerticalSpacing(10)
            cols = columns_for(self._size, self._viewport_width())
            self._cols = cols
            for i, r in enumerate(shown):
                grid.addWidget(self._make_card(r), i // cols, i % cols)
            wrapper = QWidget()
            wrapper.setObjectName("page")
            wrapper.setLayout(grid)
            self._list_layout.addWidget(wrapper)
        if not shown:
            if self._query:
                msg = (
                    f"Ничего не найдено по запросу «{self._query}». "
                    "Попробуй «Axi A1», «Акси» или название награды (например, «Бёрстон»)."
                )
            else:
                msg = "Здесь пусто. Загрузи инвентарь (кэш AlecaFrame) или выбери другую эру."
            empty = QLabel(msg)
            empty.setObjectName("dim")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setMinimumHeight(120)
            self._list_layout.addWidget(empty)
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
            more.setAlignment(Qt.AlignmentFlag.AlignCenter)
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
        except Exception:
            pass

    # ---- small/list row -----------------------------------------------------
    def _make_row(self, r: dict[str, Any]) -> QWidget:
        w = QFrame()
        w.setObjectName("row")
        w.setMinimumHeight(42)
        lay = QHBoxLayout(w)
        lay.setContentsMargins(10, 4, 10, 4)
        lay.setSpacing(8)

        lay.addWidget(self._make_icon(r))

        name = QLabel(r.get("base_name") or "—")
        name.setMinimumWidth(120)
        name.setStyleSheet(f"color: {theme.TEXT}; font-weight: 600;")
        if self._query:
            nv = QVBoxLayout()
            nv.setSpacing(1)
            nv.addWidget(name)
            rw_lbl = QLabel(self._reward_line(r))
            rw_lbl.setWordWrap(True)
            rw_lbl.setStyleSheet(f"color: {theme.TEXT_DIM}; font-size: 11px;")
            nv.addWidget(rw_lbl)
            lay.addLayout(nv, 1)
        else:
            lay.addWidget(name)

        era = QLabel(ERA_RU.get(r.get("era") or "", r.get("era") or ""))
        era.setFixedWidth(64)
        era.setStyleSheet(f"color: {theme.TEXT_DIM};")
        lay.addWidget(era)

        if r.get("vaulted"):
            v = QLabel("хранилище")
            v.setObjectName("badge")
            v.setAlignment(Qt.AlignmentFlag.AlignCenter)
            v.setMaximumHeight(22)
            lay.addWidget(v)

        owned = int(r.get("owned") or 0)
        own = QLabel(f"×{owned}" if owned else "")
        own.setFixedWidth(40)
        own.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        own.setStyleSheet(f"color: {theme.GOLD if owned else theme.TEXT_MUTED}; font-weight: 600;")
        lay.addWidget(own)
        if not self._query:
            lay.addStretch(1)

        badges = PriceBadges()
        base = r.get("base_name") or ""
        self._price_labels.append((base, badges))
        badges.set_prices(self._price_of(r))
        lay.addWidget(badges)

        w.setToolTip(self._tooltip(r))
        return w

    # ---- medium/large card ---------------------------------------------------
    def _make_card(self, r: dict[str, Any]) -> QWidget:
        card = QFrame()
        card.setObjectName("card")
        big = self._size == "large"
        lay = QVBoxLayout(card)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(8)
        top = QHBoxLayout()
        top.setSpacing(10)
        top.addWidget(self._make_icon(r))
        texts = QVBoxLayout()
        texts.setSpacing(2)
        name = QLabel(r.get("base_name") or "—")
        name.setStyleSheet(f"color: {theme.TEXT}; font-size: {16 if big else 14}px; font-weight: 700;")
        texts.addWidget(name)
        owned = int(r.get("owned") or 0)
        meta_parts = [f"<span style='color:{theme.TEXT_DIM}'>{ERA_RU.get(r.get('era') or '', r.get('era') or '')}</span>"]
        if owned:
            meta_parts.append(f"<span style='color:{theme.GOLD}; font-weight:600'>×{owned}</span>")
        if r.get("vaulted"):
            meta_parts.append(f"<span style='color:{theme.TEXT_MUTED}'>хранилище</span>")
        meta = QLabel("&nbsp;&nbsp;·&nbsp;&nbsp;".join(meta_parts))
        meta.setTextFormat(Qt.TextFormat.RichText)
        texts.addWidget(meta)
        texts.addStretch(1)
        top.addLayout(texts, 1)
        lay.addLayout(top)
        badges = PriceBadges(compact=True)
        self._price_labels.append((r.get("base_name") or "", badges))
        badges.set_prices(self._price_of(r))
        row = QHBoxLayout()
        row.addWidget(badges)
        row.addStretch(1)
        lay.addLayout(row)
        if self._query:
            rw_lbl = QLabel(self._reward_line(r))
            rw_lbl.setWordWrap(True)
            rw_lbl.setStyleSheet(f"color: {theme.TEXT_DIM}; font-size: {12 if big else 11}px;")
            lay.addWidget(rw_lbl)
        card.setToolTip(self._tooltip(r))
        return card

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
        try:
            return str(assets_dir() / "ui" / "relics" / f"Relic{art}{letter}.png")
        except Exception:  # noqa: BLE001
            return ""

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
        side = self._icon_px() + 4
        icon = QLabel("◇")
        icon.setFixedSize(side, side)
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon.setStyleSheet(
            f"color: {theme.TEXT_MUTED}; background: {theme.BG_PANEL}; border-radius: 8px;"
        )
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
        tips = []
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
            tips.append(
                f"{RARITY_RU.get(rw.get('rarity') or '', rw.get('rarity') or '')}: {rw.get('ru_name') or '—'}"
                + (f" — {p} пл." if p is not None else "")
            )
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
        except Exception:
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
            except Exception:
                pass

    def _tick(self) -> None:
        if not self.isVisible() or not self._price_labels:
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
            if self._sort != "default":
                self._sort_dirty = True
        # Re-sorting + rebuilding rows is the expensive part (~0.5-0.9 s):
        # do it only when the prefetch queue has drained or at most once per 5 s,
        # otherwise just update the badges in place (0.3.1 perf fix).
        if self._sort != "default" and self._sort_dirty:
            try:
                pending = int(market._queue.qsize())
            except Exception:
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
