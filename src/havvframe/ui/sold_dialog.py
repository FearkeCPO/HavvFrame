"""0.6.10: диалог «Продано» — сколько штук продано из ордера.

Если продано меньше, чем в ордере, — остаток остаётся в лоте (PATCH quantity), а в LedgerX
списывается только проданное. Если продано всё — ордер снимается с WFM (как раньше).

0.8.0 «Warframe UI»: GOLD-CAPS kicker «ОРДЕР НА ПРОДАЖУ», Forum-заголовок «ПРОДАНО»,
под ним имя предмета и суть «Ордер: N шт. × P пл. · сколько штук продано?», 1 px
BORDER_GOLD hairline, спинбокс количества (по умолчанию 1 шт.), подсказка #hint и
футер ghost «ОТМЕНА» → primary «ОТМЕТИТЬ ПРОДАЖУ».
"""
from __future__ import annotations

from typing import Any, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .dialogs import _DIALOG_FULL_STYLE, _kicker, _rule

__all__ = ["SoldDialog", "PendingSaleDialog"]


class SoldDialog(QDialog):
    """Маленький диалог: «Продано — сколько штук?»."""

    def __init__(
        self, controller: Any, order: dict[str, Any], parent: Optional[QWidget] = None
    ) -> None:
        super().__init__(parent)
        self._controller = controller
        self._order = dict(order or {})
        self._order_id = str(self._order.get("id") or "")
        try:
            self._order_qty = max(1, int(self._order.get("quantity") or 1))
        except (TypeError, ValueError):
            self._order_qty = 1
        try:
            self._price = int(self._order.get("platinum") or 0)
        except (TypeError, ValueError):
            self._price = 0
        self._name = str(
            self._order.get("ru_name")
            or self._order.get("name")
            or self._order.get("itemId")
            or "ордер"
        )
        self.setWindowTitle("Продано")
        self.setModal(False)
        self.resize(500, 300)
        self.setStyleSheet(_DIALOG_FULL_STYLE)
        self._build()

    # ------------------------------------------------------------------ build
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(8)

        root.addWidget(_kicker("Ордер на продажу"))
        title = QLabel(theme.caps("Продано"))
        title.setObjectName("dialogTitle")
        root.addWidget(title)

        name = QLabel(self._name)
        name.setObjectName("dialogName")
        name.setWordWrap(True)
        root.addWidget(name)

        info = QLabel(
            f"Ордер: {self._order_qty} шт. × {self._price} пл.  ·  сколько штук продано?"
        )
        info.setObjectName("summary")
        info.setWordWrap(True)
        root.addWidget(info)

        root.addSpacing(2)
        root.addWidget(_rule())

        row = QHBoxLayout()
        row.setSpacing(10)
        lab = QLabel("Продано, шт.:")
        lab.setObjectName("field")
        row.addWidget(lab)
        self._qty_spin = QSpinBox()
        # Never offer more copies than the order actually holds.
        self._qty_spin.setRange(1, self._order_qty)
        # 0.7.0: по умолчанию 1 шт. (безопасно: весь лот — только осознанно)
        self._qty_spin.setValue(1)
        self._qty_spin.setFixedWidth(110)
        self._qty_spin.valueChanged.connect(self._update_hint)
        row.addWidget(self._qty_spin)
        row.addStretch(1)
        root.addLayout(row)

        self._hint = QLabel("")
        self._hint.setObjectName("hint")
        self._hint.setWordWrap(True)
        root.addWidget(self._hint)

        root.addStretch(1)
        root.addWidget(_rule(soft=True))

        btns = QHBoxLayout()
        btns.setSpacing(8)
        btns.addStretch(1)
        self._btn_cancel = QPushButton("ОТМЕНА")
        self._btn_cancel.setObjectName("ghost")
        self._btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_cancel.clicked.connect(self.reject)
        btns.addWidget(self._btn_cancel)
        self._btn_sold = QPushButton("ОТМЕТИТЬ ПРОДАЖУ")
        self._btn_sold.setObjectName("primary")
        self._btn_sold.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_sold.setDefault(True)
        self._btn_sold.clicked.connect(self._submit)
        btns.addWidget(self._btn_sold)
        root.addLayout(btns)

        self._update_hint()
        self._qty_spin.setFocus()

    # ------------------------------------------------------------------ logic
    def _update_hint(self, *_args: Any) -> None:
        try:
            q = int(self._qty_spin.value())
        except Exception:  # noqa: BLE001
            q = 0
        total = q * self._price
        if q >= self._order_qty:
            self._hint.setText(
                f"Продано всё: ордер снимется с Warframe.Market.\n"
                f"В LedgerX: −{q} шт., +{total} пл."
            )
        else:
            rem = self._order_qty - q
            self._hint.setText(
                f"Продано частично: остаток {rem} шт. останется в ордере (количество "
                f"уменьшится).\nВ LedgerX: −{q} шт., +{total} пл."
            )

    def _submit(self) -> None:
        try:
            qty = int(self._qty_spin.value())
        except Exception:  # noqa: BLE001
            qty = self._order_qty
        fn = getattr(self._controller, "market_mark_sold", None)
        if callable(fn):
            try:
                fn(self._order_id, qty)
            except Exception:  # noqa: BLE001
                pass
        self.accept()


class PendingSaleDialog(QDialog):
    """Stage 6: confirm a persisted WFM sale observation (no HTTP).

    Default quantity is the whole detected delta; a smaller confirmed quantity
    leaves the unexplained rest as a new pending observation.
    """

    def __init__(
        self, controller: Any, observation: dict[str, Any], parent: Optional[QWidget] = None
    ) -> None:
        super().__init__(parent)
        self._controller = controller
        self._obs = dict(observation or {})
        try:
            self._obs_id = int(self._obs.get("id") or self._obs.get("obs_id") or 0)
        except (TypeError, ValueError):
            self._obs_id = 0
        try:
            self._delta = max(1, int(self._obs.get("delta_qty") or self._obs.get("qty") or 1))
        except (TypeError, ValueError):
            self._delta = 1
        try:
            self._price = max(0, int(self._obs.get("platinum") or 0))
        except (TypeError, ValueError):
            self._price = 0
        try:
            self._per_trade = max(1, int(self._obs.get("per_trade") or 1))
        except (TypeError, ValueError):
            self._per_trade = 1
        self._name = str(self._obs.get("name") or self._obs.get("item_id") or "предмет")
        try:
            self._reason = str(
                self._obs.get("reason_text") or self._obs.get("reason") or "изменение ордера"
            )
        except Exception:  # noqa: BLE001
            self._reason = "изменение ордера"
        self.setWindowTitle("Подтвердить продажу")
        self.setModal(False)
        self.resize(520, 320)
        self.setStyleSheet(_DIALOG_FULL_STYLE)
        self._build()

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(8)
        root.addWidget(_kicker("Возможная продажа WFM"))
        title = QLabel(theme.caps("Подтвердить продажу"))
        title.setObjectName("dialogTitle")
        root.addWidget(title)
        name = QLabel(self._name)
        name.setObjectName("dialogName")
        name.setWordWrap(True)
        root.addWidget(name)
        info = QLabel(
            f"{self._reason}  ·  наблюдение: {self._delta} шт. × {self._price} пл."
            + (f" / {self._per_trade} шт." if self._per_trade > 1 else "")
        )
        info.setObjectName("summary")
        info.setWordWrap(True)
        root.addWidget(info)
        root.addSpacing(2)
        root.addWidget(_rule())
        row = QHBoxLayout()
        row.setSpacing(10)
        lab = QLabel("Продано, шт.:")
        lab.setObjectName("field")
        row.addWidget(lab)
        self._qty_spin = QSpinBox()
        self._qty_spin.setRange(1, self._delta)
        self._qty_spin.setValue(self._delta)  # default = detected delta
        self._qty_spin.setFixedWidth(110)
        self._qty_spin.valueChanged.connect(self._update_hint)
        row.addWidget(self._qty_spin)
        row.addStretch(1)
        root.addLayout(row)
        self._hint = QLabel("")
        self._hint.setObjectName("hint")
        self._hint.setWordWrap(True)
        root.addWidget(self._hint)
        root.addStretch(1)
        root.addWidget(_rule(soft=True))
        btns = QHBoxLayout()
        btns.setSpacing(8)
        btns.addStretch(1)
        self._btn_cancel = QPushButton("ОТМЕНА")
        self._btn_cancel.setObjectName("ghost")
        self._btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_cancel.clicked.connect(self.reject)
        btns.addWidget(self._btn_cancel)
        self._btn_confirm = QPushButton("ПОДТВЕРДИТЬ ПРОДАЖУ")
        self._btn_confirm.setObjectName("primary")
        self._btn_confirm.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_confirm.setDefault(True)
        self._btn_confirm.clicked.connect(self._submit)
        btns.addWidget(self._btn_confirm)
        root.addLayout(btns)
        self._update_hint()
        self._qty_spin.setFocus()

    def _total(self, qty: int) -> int:
        return int(self._price) * int(qty) // int(self._per_trade)

    def _update_hint(self, *_args: Any) -> None:
        try:
            q = int(self._qty_spin.value())
        except Exception:  # noqa: BLE001
            q = self._delta
        total = self._total(q)
        text = f"В LedgerX: −{q} шт., +{total} пл. (расчётная сумма)."
        if q < self._delta:
            text += (
                f"\nОстаток {self._delta - q} шт. останется в наблюдении и его можно будет "
                "подтвердить позже."
            )
        else:
            text += "\nНаблюдение будет закрыто как подтверждённая продажа."
        self._hint.setText(text)

    def _submit(self) -> None:
        try:
            qty = int(self._qty_spin.value())
        except Exception:  # noqa: BLE001
            qty = self._delta
        fn = getattr(self._controller, "market_confirm_wf_sale", None)
        if callable(fn):
            try:
                fn(self._obs_id, qty)
            except Exception:  # noqa: BLE001
                pass
        self.accept()
