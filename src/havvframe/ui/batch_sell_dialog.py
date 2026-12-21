"""0.4.6/0.4.8: «Продать выбранное» — several selected items at once.

Selection in «Прайм хлам» (click cards/rows) → «Продать» in the selection bar.
0.4.7: already-listed items cannot be selected; «Продать» always opens this dialog.
0.4.8: an interface instead of a sentence — three stat tiles (copies → new lots →
total lots), item pictures, «Проверить цены» (refresh only the items being sold)
and the platinum icon instead of the «пл.» text.

Nothing is sent until «Продать» is pressed; the result comes back through
``controller.batch_progress`` / ``controller.batch_sell_done``.

0.8.0 «Warframe UI»: Forum-заголовок «ПРОДАТЬ ВЫБРАННОЕ» + GOLD-CAPS kicker, 1 px
BORDER_GOLD hairline, три плитки ``#statTile`` (off-white Fira 600 tabular value,
``#tileCaption`` CAPS), шапка колонок ПРЕДМЕТ / ЦЕНА, ПЛ. / КОЛ-ВО, ШТ. / СУММА,
строки ``#orderRow`` с hairline, тонкие 1 px line-стрелки GOLD_DIM, бейдж «НА ПРОДАЖЕ»
(tone=listed), без inline-радиусов/старых hex; футер ghost «ОТМЕНА» → primary
«ПРОДАТЬ».

0.8.0, раунд 2 (B2): у каждой строки — поле «Кол-во, шт.» (QSpinBox 1..count, по
умолчанию count); итоги/плитки/суммы считаются по выбранному количеству; при
qty < count — «останется K шт.»; в ``market_batch_sell()`` уходит выбранный
``quantity`` (он же передаётся в ``account.create_sell_order``).  Тексты,
зафиксированные тестами («Продать», «Закрыть», «Проверить цены», «Проверяю цены…»,
подписи плиток в нижнем регистре), не меняются — визуально CAPS делает ``_caps_display``.
"""
from __future__ import annotations

from typing import Any, Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .dialogs import _DIALOG_FULL_STYLE, _caps_display, _kicker, _rule
from .icons import currency_pixmap
from .item_icons import key_for as icon_key_for

__all__ = ["BatchSellDialog"]


def _plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not (12 <= n % 100 <= 14):
        return few
    return many


def _quote_unit(quote: Any) -> Optional[float]:
    """Platinum per single item from a PriceQuote (unit_price or platinum / per_trade)."""
    try:
        if quote is None:
            return None
        unit = getattr(quote, "unit_price", None)
        if unit is None:
            plat = getattr(quote, "platinum", None)
            per = int(getattr(quote, "per_trade", 0) or 0) or 1
            if plat is not None:
                unit = float(plat) / per
        if unit is None:
            return None
        return float(unit)
    except Exception:  # noqa: BLE001
        return None


class _FlowArrow(QWidget):
    """0.8.0 (W6): тонкая 1 px line-стрелка между стат-плитками (вместо юникод-«→»)."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setFixedSize(22, 16)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def paintEvent(self, event: Any) -> None:  # noqa: N802 — Qt API
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            pen = QPen(QColor(theme.GOLD_DIM), 1.0)
            pen.setCapStyle(Qt.PenCapStyle.FlatCap)
            p.setPen(pen)
            cy = self.height() // 2
            x0, x1 = 2, self.width() - 3
            p.drawLine(x0, cy, x1, cy)
            p.drawLine(x1 - 4, cy - 3, x1, cy)
            p.drawLine(x1 - 4, cy + 3, x1, cy)
        finally:
            p.end()


class BatchSellDialog(QDialog):
    """Sell the selected items: one visible sell order each, qty = selected copies (1..count)."""

    def __init__(
        self,
        controller: Any,
        items: list[dict[str, Any]],
        *,
        parent: Optional[Any] = None,
    ) -> None:
        super().__init__(parent)
        self._controller = controller
        self._items: list[dict[str, Any]] = []
        for it in items or []:
            iid = str(it.get("item_id") or "")
            if not iid:
                continue
            try:
                cnt = max(1, int(it.get("count") or 1))
            except (TypeError, ValueError):
                cnt = 1
            raw_price = it.get("price")
            try:
                price = int(raw_price) if raw_price is not None else None
            except (TypeError, ValueError):
                price = None
            self._items.append(
                {
                    "item_id": iid,
                    "name": str(it.get("name") or iid),
                    "count": cnt,
                    "price": price,
                    "icon": str(it.get("icon") or ""),
                }
            )
        self._listed: set[str] = self._fetch_listed()
        self._existing_orders: int = self._fetch_existing_count()
        #: (item, price spin, "= сумма") — ценовые поля; структура закреплена тестами.
        self._spins: list[tuple[dict[str, Any], QSpinBox, QLabel]] = []
        #: (item, qty spin, sub-label строки) — 0.8.0: сколько штук выставить (1..count).
        self._qty_spins: list[tuple[dict[str, Any], QSpinBox, QLabel]] = []
        self._icon_labels: dict[str, list[Any]] = {}
        self._busy = False
        self._done = False
        self._price_busy = False
        self._price_wait: set[str] = set()
        self._price_ok = 0
        self._price_fail = 0
        self._results: list[dict[str, Any]] = []
        self._rows: list[QFrame] = []

        self.setWindowTitle("Продать выбранное")
        self.setModal(False)
        self.resize(640, 560)
        self.setStyleSheet(_DIALOG_FULL_STYLE)
        self._build()
        self._fit_height()
        try:
            controller.batch_progress.connect(self._on_progress)
        except Exception:  # noqa: BLE001 - fake controllers in tests may lack the signals
            pass
        try:
            controller.batch_sell_done.connect(self._on_done)
        except Exception:  # noqa: BLE001
            pass
        try:
            controller.item_price_updated.connect(self._on_price_updated)
        except Exception:  # noqa: BLE001
            pass
        icons = getattr(controller, "icons", None)
        if icons is not None:
            try:
                icons.icon_ready.connect(self._on_icon_ready)
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------ data
    def _fetch_listed(self) -> set[str]:
        """Items that already have a sell order (they are skipped, not duplicated)."""
        fn = getattr(self._controller, "my_sell_orders_for", None)
        out: set[str] = set()
        if not callable(fn):
            return out
        for it in self._items:
            try:
                orders = fn(it["item_id"])
            except Exception:  # noqa: BLE001
                orders = []
            if orders:
                out.add(it["item_id"])
        return out

    def _fetch_existing_count(self) -> int:
        """How many sell orders are already on the market (for the «всего ордеров» tile)."""
        fn = getattr(self._controller, "my_sell_orders", None)
        if callable(fn):
            try:
                return len(list(fn() or []))
            except Exception:  # noqa: BLE001
                pass
        fn = getattr(self._controller, "market_account_status", None)
        if callable(fn):
            try:
                return int(dict(fn() or {}).get("orders") or 0)
            except Exception:  # noqa: BLE001
                pass
        return 0

    def _pending(self) -> list[dict[str, Any]]:
        return [it for it in self._items if it["item_id"] not in self._listed]

    # ------------------------------------------------------------------ build
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(10)

        root.addWidget(_kicker("Прайм хлам"))
        title = QLabel(theme.caps("Продать выбранное"))
        title.setObjectName("dialogTitle")
        root.addWidget(title)
        lead = QLabel(
            "По умолчанию — все копии, количество можно изменить. "
            "Ордера создаются видимыми — скрыть их можно позже в «Моих ордерах»."
        )
        lead.setObjectName("subtitle")
        lead.setWordWrap(True)
        root.addWidget(lead)

        self._sub = QLabel("")
        self._sub.setObjectName("hint")
        self._sub.setWordWrap(True)
        self._sub.setVisible(False)
        root.addWidget(self._sub)

        root.addWidget(_rule())

        # --- 0.4.8: stat tiles instead of a sentence: copies → new lots → total lots
        tiles = QHBoxLayout()
        tiles.setSpacing(8)
        self._stat_copies, self._stat_copies_cap, self._stat_copies_tile = self._make_stat_tile(
            "0", "шт. к продаже"
        )
        self._stat_new, self._stat_new_cap, self._stat_new_tile = self._make_stat_tile(
            "0", "новых ордеров"
        )
        self._stat_total, self._stat_total_cap, self._stat_total_tile = self._make_stat_tile(
            "0", "ордеров всего"
        )
        tiles.addWidget(self._stat_copies_tile, 1)
        tiles.addWidget(self._arrow_label())
        tiles.addWidget(self._stat_new_tile, 1)
        tiles.addWidget(self._arrow_label())
        tiles.addWidget(self._stat_total_tile, 1)
        root.addLayout(tiles)

        # 0.8.0 (B2/W10): шапка колонок — у каждой строки теперь два поля: цена и кол-во
        root.addWidget(self._column_header())

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        body.setObjectName("page")
        self._list_layout = QVBoxLayout(body)
        self._list_layout.setContentsMargins(0, 0, 4, 0)
        self._list_layout.setSpacing(0)
        for it in self._items:
            row = self._make_row(it)
            self._rows.append(row)
            self._list_layout.addWidget(row)
        self._list_layout.addStretch(1)
        self._scroll.setWidget(body)
        root.addWidget(self._scroll, 1)

        # 0.8.0: «останется K шт.» — сколько копий НЕ попадёт в ордера при qty < count
        self._qty_hint = QLabel("")
        self._qty_hint.setObjectName("hint")
        self._qty_hint.setWordWrap(True)
        self._qty_hint.setVisible(False)
        root.addWidget(self._qty_hint)

        # total: «Итого ≈ 32 [platinum icon]» — no «пл.» text
        tot_row = QHBoxLayout()
        tot_row.setSpacing(6)
        self._total = QLabel("Итого ≈ 0")
        self._total.setObjectName("summary")
        self._total.setToolTip("Наша реалистичная цена × выбранное количество")
        tot_row.addWidget(self._total)
        self._total_icon = self._plat_icon(16)
        tot_row.addWidget(self._total_icon)
        tot_row.addStretch(1)
        root.addLayout(tot_row)

        self._status = QLabel("")
        self._status.setObjectName("status")
        self._status.setWordWrap(True)
        self._status.setVisible(False)
        root.addWidget(self._status)

        self._error = QLabel("")
        self._error.setObjectName("error")
        self._error.setWordWrap(True)
        self._error.setVisible(False)
        root.addWidget(self._error)

        root.addWidget(_rule(soft=True))

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self._btn_refresh = QPushButton("Проверить цены")
        self._btn_refresh.setObjectName("ghost")
        self._btn_refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_refresh.setToolTip("Запросить актуальные цены только у выбранных предметов")
        self._btn_refresh.clicked.connect(self._refresh_prices)
        _caps_display(self._btn_refresh)
        buttons.addWidget(self._btn_refresh)
        buttons.addStretch(1)
        self._btn_cancel = QPushButton("ОТМЕНА")
        self._btn_cancel.setObjectName("ghost")
        self._btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_cancel.clicked.connect(self.reject)
        _caps_display(self._btn_cancel)
        buttons.addWidget(self._btn_cancel)
        self._btn_sell = QPushButton("Продать")
        self._btn_sell.setObjectName("primary")
        self._btn_sell.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_sell.setDefault(True)
        self._btn_sell.clicked.connect(self._primary_clicked)
        _caps_display(self._btn_sell)
        buttons.addWidget(self._btn_sell)
        root.addLayout(buttons)

        self._refresh_summary()

    def _arrow_label(self) -> QWidget:
        # 0.8.0 (W6): тонкая line-стрелка вместо юникод-«→»
        return _FlowArrow()

    # ------------------------------------------------------------ 0.8.0 (B2): qty column
    _ICON_W = 36
    _PRICE_W = 78
    _QTY_W = 52
    _SUM_W = 56
    _UNIT_W = 24

    def _fit_height(self) -> None:
        """0.8.0 (W10): высота по числу позиций — без ~190 px пустоты при 2–3 строках."""
        n = len(self._items)
        self.resize(640, min(624, max(472, 404 + 46 * n)))

    def _col_caption(
        self,
        text: str,
        width: int = 0,
        align: Qt.AlignmentFlag = Qt.AlignmentFlag.AlignLeft,
    ) -> QLabel:
        lab = QLabel(theme.caps(text))
        lab.setObjectName("colHead")
        if width:
            lab.setFixedWidth(width)
        lab.setAlignment(align | Qt.AlignmentFlag.AlignVCenter)
        return lab

    def _column_header(self) -> QFrame:
        """Шапка таблицы: ПРЕДМЕТ · ЦЕНА, ПЛ. · КОЛ-ВО, ШТ. · СУММА (ширины = колонкам строк)."""
        head = QFrame()
        head.setObjectName("colHeadRow")
        h = QHBoxLayout(head)
        h.setContentsMargins(10, 2, 14, 4)
        h.setSpacing(10)
        h.addSpacing(self._ICON_W + 10)
        h.addWidget(self._col_caption("Предмет"), 1)
        h.addWidget(self._col_caption("Цена, пл.", self._PRICE_W + 10 + 14))
        h.addWidget(self._col_caption("Кол-во, шт.", self._QTY_W + 10 + self._UNIT_W))
        h.addWidget(
            self._col_caption("Сумма", self._SUM_W + 10 + 14, Qt.AlignmentFlag.AlignRight)
        )
        return head

    def _make_stat_tile(self, number: str, caption: str) -> tuple[QLabel, QLabel, QFrame]:
        frame = QFrame()
        frame.setObjectName("statTile")
        lay = QVBoxLayout(frame)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(2)
        num = QLabel(number)
        num.setObjectName("tileValue")
        num.setFont(theme.tabular_font(22, 600))
        cap = QLabel(caption)
        cap.setObjectName("tileCaption")
        # caption stays lowercase in text() (tests) but renders CAPS
        _caps_display(cap)
        lay.addWidget(num)
        lay.addWidget(cap)
        return num, cap, frame

    def _plat_icon(self, px: int = 14) -> QLabel:
        lab = QLabel()
        try:
            pm = currency_pixmap("platinum", px)
            if pm is not None and not pm.isNull():
                lab.setPixmap(pm)
        except Exception:  # noqa: BLE001
            pass
        lab.setToolTip("Платина")
        lab.setStyleSheet("background: transparent; border: none;")
        return lab

    def _paint_icon(self, lab: QLabel, pm: Any) -> None:
        try:
            lab.setPixmap(
                pm.scaled(
                    30,
                    30,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
        except Exception:  # noqa: BLE001
            pass

    def _make_icon(self, path: str) -> QLabel:
        # 0.8.0: no «◇» placeholder — a square BG_INPUT slot with a thin BORDER_SOFT frame
        # and a small 4-px-class diamond mark until the real picture arrives.
        lab = QLabel("◆")
        lab.setObjectName("iconSlot")
        lab.setFixedSize(36, 36)
        lab.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icons = getattr(self._controller, "icons", None)
        if icons is not None and path:
            try:
                key = icon_key_for(path)
                pm = icons.request(path)
                if pm is not None and not pm.isNull():
                    self._paint_icon(lab, pm)
                if key:
                    self._icon_labels.setdefault(key, []).append(lab)
            except Exception:  # noqa: BLE001
                pass
        return lab

    def _on_icon_ready(self, key: str) -> None:
        icons = getattr(self._controller, "icons", None)
        if icons is None:
            return
        try:
            pm = icons.pixmap(key)
        except Exception:  # noqa: BLE001
            pm = None
        if pm is None or pm.isNull():
            return
        for lab in self._icon_labels.get(key, []):
            try:
                self._paint_icon(lab, pm)
            except Exception:  # noqa: BLE001
                pass

    def _make_row(self, it: dict[str, Any]) -> QFrame:
        listed = it["item_id"] in self._listed
        row = QFrame()
        row.setObjectName("orderRow")
        row.setProperty("state", "hidden" if listed else "visible")
        lay = QHBoxLayout(row)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(10)
        lay.addWidget(self._make_icon(str(it.get("icon") or "")))

        texts = QVBoxLayout()
        texts.setSpacing(1)
        name = QLabel(it["name"])
        name.setObjectName("rowTitle")
        name.setWordWrap(True)
        if listed:
            name.setStyleSheet(f"color: {theme.TEXT_MUTED};")
        texts.addWidget(name)
        cnt = int(it["count"])
        sub_bits = [f"×{cnt} {_plural(cnt, 'шт.', 'шт.', 'шт.')}"]
        if listed:
            sub_bits.append("уже выставлен — пропустить")
        sub = QLabel(" · ".join(sub_bits))
        sub.setObjectName("rowHint")
        texts.addWidget(sub)
        lay.addLayout(texts, 1)

        if listed:
            badge = QLabel(theme.caps("на продаже"))
            badge.setObjectName("badge")
            badge.setProperty("tone", "listed")
            lay.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)
        else:
            price = QSpinBox()
            price.setObjectName("rowSpin")
            price.setRange(1, 900000)
            price.setValue(max(1, int(it["price"] if it["price"] is not None else 1)))
            price.setFixedWidth(self._PRICE_W)
            price.setToolTip("Цена за одну штуку (наша реалистичная цена по умолчанию)")
            lay.addWidget(price)
            lay.addWidget(self._plat_icon(14))
            # 0.8.0 (B2): сколько штук выставить — 1..count, по умолчанию все копии
            qty = QSpinBox()
            qty.setObjectName("rowSpin")
            qty.setRange(1, cnt)
            qty.setValue(cnt)
            qty.setFixedWidth(self._QTY_W)
            qty.setToolTip(f"Сколько штук выставить (в наличии {cnt})")
            lay.addWidget(qty)
            unit = QLabel("шт.")
            unit.setObjectName("rowHint")
            unit.setFixedWidth(self._UNIT_W)
            lay.addWidget(unit)
            sum_lbl = QLabel("")
            sum_lbl.setFixedWidth(self._SUM_W)
            sum_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            sum_lbl.setFont(theme.tabular_font(12, 600))
            sum_lbl.setStyleSheet(f"color: {theme.GOLD_BRIGHT}; background: transparent;")
            lay.addWidget(sum_lbl)
            lay.addWidget(self._plat_icon(14))
            price.valueChanged.connect(self._refresh_summary)
            qty.valueChanged.connect(self._refresh_summary)
            self._spins.append((it, price, sum_lbl))
            self._qty_spins.append((it, qty, sub))
        return row

    # ------------------------------------------------------------------ summary
    def _qty_by_id(self) -> dict[str, int]:
        """0.8.0 (B2): выбранное количество по item_id (1..count); без поля — все копии."""
        out: dict[str, int] = {}
        for it, spin, _sub in self._qty_spins:
            try:
                q = int(spin.value())
            except Exception:  # noqa: BLE001
                q = int(it["count"])
            out[it["item_id"]] = max(1, min(int(it["count"]), q))
        return out

    def _refresh_summary(self, *_args: Any) -> None:
        pending = self._pending()
        qty_by_id = self._qty_by_id()
        # «N шт. к продаже» = сколько ШТУК попадёт в новые ордера (выбранное кол-во)
        copies = sum(qty_by_id.get(it["item_id"], int(it["count"])) for it in pending)
        x_new = len(pending)
        z_total = self._existing_orders + x_new

        # 0.4.8/0.8.0: tiles — «4 шт. к продаже → 2 новых ордера → 9 ордеров всего»
        self._stat_copies.setText(str(copies))
        self._stat_copies_cap.setText("шт. к продаже")
        self._stat_new.setText(str(x_new))
        self._stat_new_cap.setText(
            _plural(x_new, "новый ордер", "новых ордера", "новых ордеров")
        )
        self._stat_total.setText(str(z_total))
        self._stat_total_cap.setText(f"{_plural(z_total, 'ордер', 'ордера', 'ордеров')} всего")
        self._stat_total_tile.setToolTip(
            f"Всего {z_total} {_plural(z_total, 'ордер', 'ордера', 'ордеров')}: "
            f"{x_new} {_plural(x_new, 'новый', 'новых', 'новых')} + "
            f"{self._existing_orders} уже на продаже"
        )
        if self._listed:
            n_skip = len(self._listed)
            self._sub.setText(f"Уже на продаже — пропуск: {n_skip} шт.")
            self._sub.setVisible(True)
        else:
            self._sub.setVisible(False)

        # 0.8.0 (B2): при qty < count — «останется K шт.» в строке и общей подсказке
        left = 0
        for it, _qspin, sub in self._qty_spins:
            cnt = int(it["count"])
            q = qty_by_id.get(it["item_id"], cnt)
            if q < cnt:
                left += cnt - q
                sub.setText(f"×{cnt} шт. · останется {cnt - q} шт.")
            else:
                sub.setText(f"×{cnt} шт.")
        if left > 0:
            self._qty_hint.setText(
                f"Останется в инвентаре: {left} {_plural(left, 'шт.', 'шт.', 'шт.')} — "
                "можно выставить позже."
            )
            self._qty_hint.setVisible(True)
        else:
            self._qty_hint.setVisible(False)

        total = 0
        for it, spin, lbl in self._spins:
            try:
                q = qty_by_id.get(it["item_id"], int(it["count"]))
                v = int(spin.value()) * q
            except Exception:  # noqa: BLE001
                v = 0
            total += v
            try:
                lbl.setText(f"= {v}")
            except Exception:  # noqa: BLE001
                pass
        self._total.setText(f"Итого ≈ {total}")
        try:
            self._total_icon.setVisible(True)
        except Exception:  # noqa: BLE001
            pass
        if not self._busy and not self._done:
            self._btn_sell.setEnabled(x_new > 0 and not self._price_busy)
            self._btn_sell.setText("Продать" if x_new else "Выставлять нечего")
            if not self._price_busy:
                self._btn_refresh.setEnabled(x_new > 0)

    # ------------------------------------------------------------------ price refresh (0.4.8)
    def _refresh_prices(self) -> None:
        """«Проверить цены» — refresh quotes only for the items being sold."""
        if self._busy or self._done or self._price_busy:
            return
        ids = [it["item_id"] for it in self._pending()]
        if not ids:
            return
        fn = getattr(self._controller, "market_refresh_prices", None)
        if not callable(fn):
            self._show_error("Проверка цен недоступна в этой сборке.")
            return
        self._price_busy = True
        self._price_wait = set(ids)
        self._price_ok = 0
        self._price_fail = 0
        self._error.setVisible(False)
        self._status.setStyleSheet(f"color: {theme.TEXT_DIM};")
        self._status.setText("Проверяю цены выбранных предметов…")
        self._status.setVisible(True)
        self._btn_refresh.setEnabled(False)
        self._btn_refresh.setText("Проверяю цены…")
        self._btn_sell.setEnabled(False)
        try:
            fn(ids)
        except Exception as exc:  # noqa: BLE001
            self._price_busy = False
            self._price_wait = set()
            self._btn_refresh.setEnabled(True)
            self._btn_refresh.setText("Проверить цены")
            self._show_error(str(exc) or type(exc).__name__)

    def _on_price_updated(self, item_id: str, quote: Any) -> None:
        """``controller.item_price_updated`` → put the fresh price into that row's spin box."""
        if not self._price_busy:
            return
        iid = str(item_id or "")
        if iid not in self._price_wait:
            return
        self._price_wait.discard(iid)
        unit = _quote_unit(quote)
        updated = False
        if unit is not None and unit > 0:
            new_price = max(1, int(round(unit)))
            for it, spin, _lbl in self._spins:
                if it["item_id"] == iid:
                    try:
                        spin.setValue(new_price)
                    except Exception:  # noqa: BLE001
                        pass
                    updated = True
                    break
        if updated:
            self._price_ok += 1
        else:
            self._price_fail += 1
        if self._price_wait:
            return
        self._price_busy = False
        self._btn_refresh.setEnabled(True)
        self._btn_refresh.setText("Проверить цены")
        parts: list[str] = []
        if self._price_ok:
            parts.append(f"цены обновлены: {self._price_ok}")
        if self._price_fail:
            parts.append(f"не удалось получить цену: {self._price_fail}")
        self._status.setText("Проверка цен — " + ", ".join(parts) + ".")
        self._status.setStyleSheet(f"color: {theme.TEXT_DIM};")
        self._status.setVisible(True)
        self._refresh_summary()

    # ------------------------------------------------------------------ actions
    def _primary_clicked(self) -> None:
        if self._done:
            self.accept()
            return
        if self._busy or self._price_busy:
            return
        fn = getattr(self._controller, "market_batch_sell", None)
        if not callable(fn):
            self._show_error("Массовая продажа недоступна в этой сборке.")
            return
        qty_by_id = self._qty_by_id()
        items: list[dict[str, Any]] = []
        for it, spin, _lbl in self._spins:
            items.append(
                {
                    "item_id": it["item_id"],
                    "name": it["name"],
                    "platinum": int(spin.value()),
                    # 0.8.0 (B2): в ордер идёт выбранное количество, а не все копии;
                    # market_batch_sell() передаёт quantity в account.create_sell_order()
                    "quantity": int(qty_by_id.get(it["item_id"], int(it["count"]))),
                    "visible": True,
                }
            )
        if not items:
            return
        self._error.setVisible(False)
        self._status.setVisible(True)
        self._status.setStyleSheet(f"color: {theme.TEXT};")
        self._status.setText(f"Выставляю ордера: 0 из {len(items)}…")
        self._busy = True
        self._btn_sell.setEnabled(False)
        self._btn_cancel.setEnabled(False)
        self._btn_refresh.setEnabled(False)
        for _it, spin, _lbl in self._spins:
            spin.setEnabled(False)
        for _it, qspin, _sub in self._qty_spins:
            qspin.setEnabled(False)
        try:
            fn(items)
        except Exception as exc:  # noqa: BLE001
            self._busy = False
            self._btn_cancel.setEnabled(True)
            for _it, spin, _lbl in self._spins:
                spin.setEnabled(True)
            for _it, qspin, _sub in self._qty_spins:
                qspin.setEnabled(True)
            self._show_error(str(exc) or type(exc).__name__)

    def _show_error(self, message: str) -> None:
        self._error.setText(message or "Не удалось выполнить действие.")
        self._error.setVisible(True)

    # ------------------------------------------------------------------ results
    def _on_progress(self, done: int, total: int, name: str) -> None:
        if not self._busy:
            return
        self._status.setText(f"Выставляю ордера: {int(done) + 1} из {int(total)} — {name}…")

    def _on_done(self, results: Any) -> None:
        if not self._busy:
            return
        self._busy = False
        self._done = True
        self._results = [r for r in (results or []) if isinstance(r, dict)]
        ok = [r for r in self._results if r.get("ok")]
        bad = [r for r in self._results if not r.get("ok")]
        lines = [f"Готово: выставлено ордеров: {len(ok)} из {len(self._results)}."]
        for r in bad[:10]:
            lines.append(f"• {r.get('name') or r.get('item_id')}: {r.get('message') or 'ошибка'}")
        self._status.setText("\n".join(lines))
        self._status.setStyleSheet(
            f"color: {theme.GREEN if not bad else theme.GOLD_BRIGHT};"
        )
        self._status.setVisible(True)
        self._btn_sell.setEnabled(True)
        self._btn_sell.setText("Закрыть")
        self._btn_cancel.setEnabled(True)
        try:
            self._btn_cancel.setText("Закрыть")
        except Exception:  # noqa: BLE001
            pass
