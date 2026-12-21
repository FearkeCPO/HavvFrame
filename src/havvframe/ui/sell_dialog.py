"""0.4.3: «Продать» dialog — list one item from «Прайм хлам» on Warframe.Market.

Human-in-the-loop: nothing is sent until the user presses the button.  The price
defaults to our realistic price (0.3.15), the order is created visible (WFM
creates hidden orders by default).  If the item already has a sell order
(visible or hidden) the same dialog edits it, hides/shows it or removes it.

All network calls go through ``controller.market_*`` (worker thread); the result
arrives via ``controller.order_action_done(action, ok, message)``.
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
from .dialogs import _DIALOG_STYLE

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

        self.setWindowTitle(f"Продать — {self._name}")
        self.setModal(False)
        self.resize(480, 330)
        self.setStyleSheet(_DIALOG_STYLE)
        self._build()
        try:
            controller.order_action_done.connect(self._on_action)
        except Exception:  # noqa: BLE001 - fake controllers in tests may lack the signal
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

    # ------------------------------------------------------------------ build
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(10)

        title = QLabel(f"Продать — {self._name}")
        title.setObjectName("dialogTitle")
        title.setWordWrap(True)
        root.addWidget(title)

        bits = ["Прайм хлам"]
        if self._have:
            bits.append(f"в наличии ×{self._have}")
        if self._price_default is not None:
            bits.append(f"наша цена: {self._price_default} пл.")
        sub = QLabel(" · ".join(bits))
        sub.setObjectName("subtitle")
        sub.setWordWrap(True)
        root.addWidget(sub)

        if self._order is not None:
            try:
                o_price = int(self._order.get("platinum") or 0)
                o_qty = int(self._order.get("quantity") or 0)
            except (TypeError, ValueError):
                o_price, o_qty = 0, 0
            state = "видимый" if self._order_visible() else "скрыт"
            other = len(self._orders) - 1
            extra = f" · ещё ордеров: {other}" if other > 0 else ""
            note = QLabel(
                f"Твой ордер уже есть: продажа {o_price} пл. ×{o_qty} шт. · {state}{extra}"
            )
            note.setObjectName("summary")
            note.setWordWrap(True)
            root.addWidget(note)

        card = QLabel("")
        card.setVisible(False)
        root.addWidget(card)

        form = QVBoxLayout()
        form.setSpacing(6)

        row1 = QHBoxLayout()
        row1.setSpacing(8)
        lab1 = QLabel("Цена за штуку, пл.:")
        lab1.setObjectName("field")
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
        row1.addWidget(self._price_spin)
        row1.addStretch(1)
        form.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(8)
        lab2 = QLabel("Количество:")
        lab2.setObjectName("field")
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
        row2.addWidget(self._qty_spin)
        if self._have:
            have_lbl = QLabel(f"из {self._have} шт.")
            have_lbl.setObjectName("subtitle")
            row2.addWidget(have_lbl)
        row2.addStretch(1)
        form.addLayout(row2)

        self._visible_cb = QCheckBox("Видимый (сразу в продаже)")
        self._visible_cb.setChecked(self._order_visible())
        form.addWidget(self._visible_cb)
        root.addLayout(form)

        self._summary = QLabel("")
        self._summary.setObjectName("summary")
        self._summary.setWordWrap(True)
        root.addWidget(self._summary)

        self._error = QLabel("")
        self._error.setWordWrap(True)
        self._error.setStyleSheet(f"color: {theme.RED}; font-size: 12px;")
        self._error.setVisible(False)
        root.addWidget(self._error)

        root.addStretch(1)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        if self._order is None:
            self._btn_primary = QPushButton("Выставить ордер")
            self._btn_primary.setObjectName("primary")
            self._btn_primary.clicked.connect(self._primary_clicked)
            buttons.addWidget(self._btn_primary)
        else:
            self._btn_primary = QPushButton("Сохранить")
            self._btn_primary.setObjectName("primary")
            self._btn_primary.clicked.connect(self._primary_clicked)
            buttons.addWidget(self._btn_primary)
            self._btn_visible = QPushButton("Скрыть" if self._order_visible() else "Показать")
            self._btn_visible.clicked.connect(self._toggle_visible)
            buttons.addWidget(self._btn_visible)
            self._btn_delete = QPushButton("Снять ордер")
            self._btn_delete.clicked.connect(self._delete_clicked)
            buttons.addWidget(self._btn_delete)
        buttons.addStretch(1)
        self._btn_cancel = QPushButton("Закрыть" if self._order is not None else "Отмена")
        self._btn_cancel.clicked.connect(self.reject)
        buttons.addWidget(self._btn_cancel)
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
        for name in ("_btn_primary", "_btn_visible", "_btn_delete", "_btn_cancel"):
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

    def _toggle_visible(self) -> None:
        if self._order is None or self._busy:
            return
        fn = getattr(self._controller, "market_update_order", None)
        if not callable(fn):
            return
        self._error.setVisible(False)
        self._set_busy(True)
        try:
            fn(str(self._order.get("id") or ""), visible=not self._order_visible())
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
                self._btn_delete.setText("Точно снять? Нажми ещё раз")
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
