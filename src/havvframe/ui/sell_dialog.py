"""0.4.3: «Продать» dialog — list one item from «Прайм хлам» on Warframe.Market.

Human-in-the-loop: nothing is sent until the user presses the button.  The price
defaults to our realistic price (0.3.15), the order is created visible (WFM
creates hidden orders by default).  If the item already has a sell order
(visible or hidden) the same dialog edits it, hides/shows it or removes it.

All network calls go through ``controller.market_*`` (worker thread); the result
arrives via ``controller.order_action_done(action, ok, message)``.

0.8.0 «Warframe UI»: GOLD-CAPS kicker «НОВЫЙ ОРДЕР» / «ТЕКУЩИЙ ОРДЕР», Forum-заголовок
«ПРОДАТЬ», имя предмета, 1 px BORDER_GOLD hairline, квадратные поля 32 px, summary
13/600, футер: danger «СНЯТЬ ОРДЕР» слева, справа ghost «ЗАКРЫТЬ» → primary
«СОХРАНИТЬ» (один primary).

0.8.0 (B3): видимость ордера меняется В ОДНОМ МЕСТЕ — чекбокс «Показывать на
Warframe.Market», который применяется по «СОХРАНИТЬ»; прежняя кнопка «СКРЫТЬ/ПОКАЗАТЬ»
из футера убрана (она слала PATCH и закрывала диалог, теряя несохранённые цену/кол-во).
Тексты, которые проверяют тесты («Выставить ордер», «Сохранить», «Обновить цену»,
«Обновляю…», «Точно снять…»), сохранены в исходном регистре; визуально они CAPS через
``_caps_display`` (QFont capitalization), поэтому ``text()`` не меняется.  Юникод-«↻»
убран (W6): кнопка называется просто «Обновить цену».
"""
from __future__ import annotations

from typing import Any, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

from . import theme
from .dialogs import _DIALOG_FULL_STYLE, _caps_display, _kicker, _rule

__all__ = ["SellDialog"]


class SellDialog(QDialog):
    """Create / update / hide / show / delete one sell order for an inventory item."""

    def __init__(
        self,
        controller: Any,
        row: dict[str, Any],
        *,
        price: Optional[int] = None,
        parent: Optional[Any] = None,
    ) -> None:
        super().__init__(parent)
        self._controller = controller
        self._row = dict(row or {})
        self._item_id = str(self._row.get("id") or "")
        self._name = str(self._row.get("ru_name") or self._item_id or "—")
        try:
            self._have = int(self._row.get("count") or 0)
        except (TypeError, ValueError):
            self._have = 0
        try:
            self._price_default = int(price) if price is not None else None
        except (TypeError, ValueError):
            self._price_default = None
        self._orders = self._fetch_orders()
        # visible order first, then hidden ones
        self._orders.sort(key=lambda o: 0 if o.get("visible") is not False else 1)
        self._order: Optional[dict[str, Any]] = self._orders[0] if self._orders else None
        self._busy = False
        self._confirm_delete = False
        self._price_busy = False

        self.setWindowTitle(f"Продать — {self._name}")
        self.setModal(False)
        self.resize(520, 380)
        self.setStyleSheet(_DIALOG_FULL_STYLE)
        self._build()
        try:
            controller.order_action_done.connect(self._on_action)
        except Exception:  # noqa: BLE001 - fake controllers in tests may lack the signal
            pass
        try:
            controller.item_price_updated.connect(self._on_price_updated)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ helpers
    def _fetch_orders(self) -> list[dict[str, Any]]:
        fn = getattr(self._controller, "my_sell_orders_for", None)
        if not callable(fn):
            return []
        try:
            orders = fn(self._item_id)
        except Exception:  # noqa: BLE001
            return []
        return [dict(o) for o in (orders or []) if isinstance(o, dict)]

    def _order_visible(self) -> bool:
        return True if self._order is None else self._order.get("visible") is not False

    def _subtitle_text(self) -> str:
        bits = ["Прайм хлам"]
        if self._have:
            bits.append(f"в наличии ×{self._have}")
        if self._price_default is not None:
            bits.append(f"наша цена: {self._price_default} пл.")
        return " · ".join(bits)

    # ------------------------------------------------------------------ build
    def _build(self) -> None:
        is_new = self._order is None
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(8)

        # --- header: kicker → Forum CAPS title → name → meta → gold hairline
        root.addWidget(_kicker("Новый ордер" if is_new else "Текущий ордер"))
        title = QLabel(theme.caps("Продать"))
        title.setObjectName("dialogTitle")
        root.addWidget(title)

        name_lbl = QLabel(self._name)
        name_lbl.setObjectName("dialogName")
        name_lbl.setWordWrap(True)
        root.addWidget(name_lbl)

        self._sub_label = QLabel(self._subtitle_text())
        self._sub_label.setObjectName("subtitle")
        self._sub_label.setWordWrap(True)
        root.addWidget(self._sub_label)

        if self._order is not None:
            try:
                o_price = int(self._order.get("platinum") or 0)
                o_qty = int(self._order.get("quantity") or 0)
            except (TypeError, ValueError):
                o_price, o_qty = 0, 0
            state = "на Warframe.Market" if self._order_visible() else "скрыт"
            other = len(self._orders) - 1
            extra = f" · ещё ордеров: {other}" if other > 0 else ""
            note = QLabel(
                f"Твой ордер уже есть: продажа {o_price} пл. ×{o_qty} шт. · {state}{extra}"
            )
            note.setObjectName("summary")
            note.setWordWrap(True)
            root.addWidget(note)

        root.addSpacing(2)
        root.addWidget(_rule())

        # --- form: 32 px fields, labels in a fixed column so inputs line up
        form = QVBoxLayout()
        form.setSpacing(8)
        _LABEL_W = 136

        row1 = QHBoxLayout()
        row1.setSpacing(10)
        lab1 = QLabel("Цена за штуку, пл.:")
        lab1.setObjectName("field")
        lab1.setFixedWidth(_LABEL_W)
        row1.addWidget(lab1)
        self._price_spin = QSpinBox()
        self._price_spin.setRange(1, 900000)
        default_price = 1
        if self._order is not None:
            try:
                default_price = max(1, int(self._order.get("platinum") or 1))
            except (TypeError, ValueError):
                default_price = 1
        elif self._price_default:
            default_price = max(1, int(self._price_default))
        self._price_spin.setValue(default_price)
        self._price_spin.setFixedWidth(110)
        row1.addWidget(self._price_spin)
        # 0.4.4: «Обновить цену» — check the current price of this very item on WFM.
        # NB: текст «Обновить цену» / «Обновляю…» зафиксирован тестом — не менять;
        # визуально CAPS делает _caps_display ниже. 0.8.0 (W6): без юникод-«↻».
        self._btn_refresh_price = QPushButton("Обновить цену")
        self._btn_refresh_price.setObjectName("priceBtn")
        self._btn_refresh_price.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_refresh_price.setToolTip(
            "Запросить актуальную цену этого предмета на Warframe.Market"
        )
        self._btn_refresh_price.clicked.connect(self._refresh_price_clicked)
        _caps_display(self._btn_refresh_price)
        row1.addWidget(self._btn_refresh_price)
        row1.addStretch(1)
        form.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(10)
        lab2 = QLabel("Количество:")
        lab2.setObjectName("field")
        lab2.setFixedWidth(_LABEL_W)
        row2.addWidget(lab2)
        self._qty_spin = QSpinBox()
        upper = max(1, min(9999, self._have if self._have > 0 else 9999))
        self._qty_spin.setRange(1, upper)
        default_qty = 1
        if self._order is not None:
            try:
                default_qty = max(1, min(upper, int(self._order.get("quantity") or 1)))
            except (TypeError, ValueError):
                default_qty = 1
        self._qty_spin.setValue(default_qty)
        self._qty_spin.setFixedWidth(110)
        row2.addWidget(self._qty_spin)
        if self._have:
            have_lbl = QLabel(f"из {self._have} шт.")
            have_lbl.setObjectName("hint")
            row2.addWidget(have_lbl)
        row2.addStretch(1)
        form.addLayout(row2)

        cb_row = QHBoxLayout()
        cb_row.setSpacing(0)
        cb_row.addSpacing(_LABEL_W + 10)
        self._visible_cb = QCheckBox("Показывать на Warframe.Market")
        self._visible_cb.setChecked(self._order_visible())
        cb_row.addWidget(self._visible_cb)
        cb_row.addStretch(1)
        form.addLayout(cb_row)
        root.addLayout(form)

        self._summary = QLabel("")
        self._summary.setObjectName("summary")
        self._summary.setWordWrap(True)
        root.addWidget(self._summary)

        self._price_note = QLabel("")
        self._price_note.setObjectName("hint")
        self._price_note.setWordWrap(True)
        self._price_note.setVisible(False)
        root.addWidget(self._price_note)

        self._error = QLabel("")
        self._error.setObjectName("error")
        self._error.setWordWrap(True)
        self._error.setVisible(False)
        root.addWidget(self._error)

        root.addStretch(1)
        root.addWidget(_rule(soft=True))

        # --- footer: [danger delete] ... [ghost cancel] [primary]; видимость — только чекбокс
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        if self._order is not None:
            self._btn_delete = QPushButton("Снять ордер")
            self._btn_delete.setObjectName("danger")
            self._btn_delete.setCursor(Qt.CursorShape.PointingHandCursor)
            self._btn_delete.clicked.connect(self._delete_clicked)
            _caps_display(self._btn_delete)
            buttons.addWidget(self._btn_delete)
        buttons.addStretch(1)

        if self._order is None:
            self._btn_primary = QPushButton("Выставить ордер")
        else:
            self._btn_primary = QPushButton("Сохранить")
        self._btn_primary.setObjectName("primary")
        self._btn_primary.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_primary.setDefault(True)
        self._btn_primary.clicked.connect(self._primary_clicked)
        _caps_display(self._btn_primary)

        self._btn_cancel = QPushButton("Закрыть" if self._order is not None else "Отмена")
        self._btn_cancel.setObjectName("ghost")
        self._btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_cancel.clicked.connect(self.reject)
        _caps_display(self._btn_cancel)
        buttons.addWidget(self._btn_cancel)
        buttons.addWidget(self._btn_primary)
        root.addLayout(buttons)

        self._price_spin.valueChanged.connect(self._update_summary)
        self._qty_spin.valueChanged.connect(self._update_summary)
        self._visible_cb.toggled.connect(self._update_summary)
        self._update_summary()

    # ------------------------------------------------------------------ state
    def _update_summary(self, *_args: Any) -> None:
        try:
            price = int(self._price_spin.value())
            qty = int(self._qty_spin.value())
        except Exception:  # noqa: BLE001
            return
        visible = bool(self._visible_cb.isChecked())
        vis = "видимый" if visible else "скрытый"
        if self._order is None:
            text = f"Будет выставлен ордер: продажа {price} пл. ×{qty} шт. · всего {price * qty} пл. · {vis}"
        else:
            text = f"Ордер: продажа {price} пл. ×{qty} шт. · всего {price * qty} пл. · {vis}"
        self._summary.setText(text)

    def _set_busy(self, busy: bool) -> None:
        self._busy = bool(busy)
        for name in ("_btn_primary", "_btn_delete", "_btn_cancel"):
            w = getattr(self, name, None)
            if w is not None:
                try:
                    w.setEnabled(not busy)
                except Exception:  # noqa: BLE001
                    pass

    def _show_error(self, message: str) -> None:
        self._error.setText(message or "Не удалось выполнить действие.")
        self._error.setVisible(True)

    # ------------------------------------------------------------------ actions
    def _primary_clicked(self) -> None:
        if self._busy:
            return
        if self._order is None:
            self._create()
        else:
            self._update()

    def _create(self) -> None:
        fn = getattr(self._controller, "market_create_sell_order", None)
        if not callable(fn):
            self._show_error("Выставление ордеров недоступно в этой сборке.")
            return
        self._error.setVisible(False)
        self._set_busy(True)
        try:
            fn(
                self._item_id,
                int(self._price_spin.value()),
                int(self._qty_spin.value()),
                visible=bool(self._visible_cb.isChecked()),
            )
        except Exception as exc:  # noqa: BLE001
            self._set_busy(False)
            self._show_error(str(exc) or type(exc).__name__)

    def _update(self) -> None:
        if self._order is None:
            return
        fn = getattr(self._controller, "market_update_order", None)
        if not callable(fn):
            self._show_error("Изменение ордеров недоступно в этой сборке.")
            return
        self._error.setVisible(False)
        self._set_busy(True)
        order_id = str(self._order.get("id") or "")
        try:
            fn(
                order_id,
                platinum=int(self._price_spin.value()),
                quantity=int(self._qty_spin.value()),
                visible=bool(self._visible_cb.isChecked()),
            )
        except Exception as exc:  # noqa: BLE001
            self._set_busy(False)
            self._show_error(str(exc) or type(exc).__name__)

    def _delete_clicked(self) -> None:
        if self._order is None or self._busy:
            return
        if not self._confirm_delete:
            # two-step confirmation (no modal dialog: first click only «arms» it)
            self._confirm_delete = True
            try:
                # коротко: «Точно снять?» (тест ищет подстроку «Точно снять») — длинная
                # фраза распирала футер и расширяла диалог с 520 до 594 px.
                self._btn_delete.setText("Точно снять?")
            except Exception:  # noqa: BLE001
                pass
            return
        fn = getattr(self._controller, "market_delete_order", None)
        if not callable(fn):
            return
        self._error.setVisible(False)
        self._set_busy(True)
        try:
            fn(str(self._order.get("id") or ""))
        except Exception as exc:  # noqa: BLE001
            self._set_busy(False)
            self._show_error(str(exc) or type(exc).__name__)

    # ------------------------------------------------------------------ price refresh (0.4.4)
    def _refresh_price_clicked(self) -> None:
        if self._price_busy or self._busy:
            return
        fn = getattr(self._controller, "market_refresh_item_price", None)
        if not callable(fn):
            self._show_error("Обновление цены недоступно в этой сборке.")
            return
        self._price_busy = True
        try:
            self._btn_refresh_price.setEnabled(False)
            self._btn_refresh_price.setText("Обновляю…")
            self._price_note.setVisible(False)
        except Exception:  # noqa: BLE001
            pass
        try:
            fn(self._item_id)
        except Exception as exc:  # noqa: BLE001
            self._price_busy = False
            self._restore_price_button()
            self._show_error(str(exc) or type(exc).__name__)

    def _restore_price_button(self) -> None:
        try:
            self._btn_refresh_price.setEnabled(True)
            self._btn_refresh_price.setText("Обновить цену")
        except Exception:  # noqa: BLE001
            pass

    def _on_price_updated(self, item_id: str, quote: Any) -> None:
        """``controller.item_price_updated`` → update the spin box with the fresh price."""
        if str(item_id) != self._item_id:
            return
        self._price_busy = False
        self._restore_price_button()
        unit: Optional[float] = None
        try:
            if quote is not None:
                unit = getattr(quote, "unit_price", None)
                if unit is None:
                    plat = getattr(quote, "platinum", None)
                    per = int(getattr(quote, "per_trade", 0) or 0) or 1
                    if plat is not None:
                        unit = float(plat) / per
                if unit is not None:
                    unit = float(unit)
        except Exception:  # noqa: BLE001
            unit = None
        if unit is None or unit <= 0:
            err = getattr(quote, "error", None) if quote is not None else None
            self._price_note.setText(
                "Не удалось получить актуальную цену" + (f": {err}" if err else "")
            )
            self._price_note.setStyleSheet(f"color: {theme.RED};")
            self._price_note.setVisible(True)
            return
        new_price = max(1, int(round(unit)))
        old_price = int(self._price_spin.value())
        self._price_default = new_price
        self._price_spin.setValue(new_price)
        try:
            self._sub_label.setText(self._subtitle_text())
        except Exception:  # noqa: BLE001
            pass
        if new_price == old_price:
            text = f"Цена актуальна: {new_price} пл. (без изменений)"
        else:
            text = f"Цена обновлена: {old_price} → {new_price} пл."
        self._price_note.setText(text)
        self._price_note.setStyleSheet(f"color: {theme.GREEN};")
        self._price_note.setVisible(True)
        self._update_summary()

    # ------------------------------------------------------------------ result
    def _on_action(self, action: str, ok: bool, message: str) -> None:
        """``controller.order_action_done`` → close on success, show the error otherwise."""
        if not self._busy:
            return
        if ok:
            self._busy = False
            self.accept()
            return
        self._set_busy(False)
        self._show_error(message or "Не удалось выполнить действие.")
