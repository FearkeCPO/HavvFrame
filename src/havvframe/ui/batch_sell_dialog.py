"""0.4.6: «Продать выбранное» — several items at once.

Selection in «Прайм хлам» (click cards/rows) → «Продать (N)» in the selection bar:
  * 1 selected item  → the usual :class:`~havvframe.ui.sell_dialog.SellDialog`;
  * 2+ selected items → this dialog: one visible sell order per item, quantity =
    how many copies you own, price editable (default = our realistic price, 0.3.15).

Items that already have a sell order (visible or hidden, any price) are skipped:
they stay in «Мои ордера», where they can be changed / hidden / removed.  Nothing is
sent until «Выставить N ордеров» is pressed; the result comes back through
``controller.batch_progress`` / ``controller.batch_sell_done``.
"""
from __future__ import annotations

from typing import Any, Optional

from PySide6.QtCore import Qt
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
from .dialogs import _DIALOG_STYLE

__all__ = ["BatchSellDialog"]


def _plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not (12 <= n % 100 <= 14):
        return few
    return many


class BatchSellDialog(QDialog):
    """Sell the selected items: one visible sell order each, qty = owned copies."""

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
                {"item_id": iid, "name": str(it.get("name") or iid), "count": cnt, "price": price}
            )
        self._listed: set[str] = self._fetch_listed()
        self._existing_orders: int = self._fetch_existing_count()
        self._spins: list[tuple[dict[str, Any], QSpinBox, QLabel]] = []
        self._busy = False
        self._done = False
        self._results: list[dict[str, Any]] = []
        self._rows: list[QFrame] = []

        self.setWindowTitle("Продать выбранное")
        self.setModal(False)
        self.resize(620, 520)
        self.setStyleSheet(_DIALOG_STYLE)
        self._build()
        try:
            controller.batch_progress.connect(self._on_progress)
            controller.batch_sell_done.connect(self._on_done)
        except Exception:  # noqa: BLE001 - fake controllers in tests may lack the signals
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
        """How many sell orders are already on the market (for «Всего будет Z лотов»)."""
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
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(8)

        title = QLabel("Продать выбранное")
        title.setObjectName("dialogTitle")
        root.addWidget(title)

        self._sub = QLabel("")
        self._sub.setObjectName("subtitle")
        self._sub.setWordWrap(True)
        root.addWidget(self._sub)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        body.setObjectName("page")
        self._list_layout = QVBoxLayout(body)
        self._list_layout.setContentsMargins(0, 0, 4, 0)
        self._list_layout.setSpacing(6)
        for it in self._items:
            row = self._make_row(it)
            self._rows.append(row)
            self._list_layout.addWidget(row)
        self._list_layout.addStretch(1)
        self._scroll.setWidget(body)
        root.addWidget(self._scroll, 1)

        self._total = QLabel("")
        self._total.setObjectName("summary")
        self._total.setWordWrap(True)
        root.addWidget(self._total)

        self._status = QLabel("")
        self._status.setWordWrap(True)
        self._status.setStyleSheet(f"color: {theme.TEXT}; font-size: 12px;")
        self._status.setVisible(False)
        root.addWidget(self._status)

        self._error = QLabel("")
        self._error.setWordWrap(True)
        self._error.setStyleSheet(f"color: {theme.RED}; font-size: 12px;")
        self._error.setVisible(False)
        root.addWidget(self._error)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self._btn_sell = QPushButton("Продать")
        self._btn_sell.setObjectName("primary")
        self._btn_sell.clicked.connect(self._primary_clicked)
        buttons.addWidget(self._btn_sell)
        buttons.addStretch(1)
        self._btn_cancel = QPushButton("Отмена")
        self._btn_cancel.clicked.connect(self.reject)
        buttons.addWidget(self._btn_cancel)
        root.addLayout(buttons)

        self._refresh_summary()

    def _make_row(self, it: dict[str, Any]) -> QFrame:
        listed = it["item_id"] in self._listed
        row = QFrame()
        row.setObjectName("orderRow")
        row.setProperty("state", "hidden" if listed else "visible")
        lay = QHBoxLayout(row)
        lay.setContentsMargins(10, 7, 10, 7)
        lay.setSpacing(8)

        texts = QVBoxLayout()
        texts.setSpacing(1)
        name = QLabel(it["name"])
        name.setWordWrap(True)
        name.setStyleSheet(
            f"color: {theme.TEXT if not listed else theme.TEXT_DIM}; font-size: 12.5px; "
            "font-weight: 700; background: transparent;"
        )
        texts.addWidget(name)
        cnt = int(it["count"])
        sub_bits = [f"×{cnt} {_plural(cnt, 'шт.', 'шт.', 'шт.')}"]
        if listed:
            sub_bits.append("уже выставлен — пропустить")
        elif it["price"] is not None:
            sub_bits.append(f"наша цена: {int(it['price'])} пл.")
        else:
            sub_bits.append("цены нет — введи вручную")
        sub = QLabel(" · ".join(sub_bits))
        sub.setStyleSheet(f"color: {theme.TEXT_DIM}; font-size: 11px; background: transparent;")
        texts.addWidget(sub)
        lay.addLayout(texts, 1)

        if listed:
            badge = QLabel("на продаже")
            badge.setStyleSheet(
                f"color: {theme.TEXT_MUTED}; font-size: 11px; background: transparent;"
            )
            lay.addWidget(badge)
        else:
            spin = QSpinBox()
            spin.setRange(1, 900000)
            spin.setValue(max(1, int(it["price"] if it["price"] is not None else 1)))
            spin.setFixedWidth(96)
            spin.setSuffix(" пл.")
            lay.addWidget(spin)
            sum_lbl = QLabel("")
            sum_lbl.setFixedWidth(74)
            sum_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            sum_lbl.setStyleSheet(
                f"color: {theme.GOLD_BRIGHT}; font-size: 12px; font-weight: 700; background: transparent;"
            )
            lay.addWidget(sum_lbl)
            spin.valueChanged.connect(self._refresh_summary)
            self._spins.append((it, spin, sum_lbl))
        return row

    # ------------------------------------------------------------------ summary
    def _refresh_summary(self, *_args: Any) -> None:
        pending = self._pending()
        total = 0
        for it, spin, lbl in self._spins:
            try:
                v = int(spin.value()) * int(it["count"])
            except Exception:  # noqa: BLE001
                v = 0
            total += v
            try:
                lbl.setText(f"= {v} пл.")
            except Exception:  # noqa: BLE001
                pass
        # 0.4.7: confirmation wording — N items → X new lots → Z lots in total
        n_items = len(self._items)
        x_new = len(pending)
        z_total = self._existing_orders + x_new
        self._sub.setText(
            f"Вы хотите продать {n_items} {_plural(n_items, 'предмет', 'предмета', 'предметов')}. "
            f"Это создаст {x_new} {_plural(x_new, 'лот', 'лота', 'лотов')}. "
            f"Всего будет {z_total} {_plural(z_total, 'лот', 'лота', 'лотов')} "
            "(то есть с теми, что уже есть)."
        )
        self._total.setText(
            f"Итого ≈ {total} пл. · "
            + (f"по нашей цене; количество = сколько у тебя есть" if pending else "выставлять нечего")
        )
        if not self._busy and not self._done:
            self._btn_sell.setEnabled(x_new > 0)
            self._btn_sell.setText("Продать" if x_new else "Выставлять нечего")

    # ------------------------------------------------------------------ actions
    def _primary_clicked(self) -> None:
        if self._done:
            self.accept()
            return
        if self._busy:
            return
        fn = getattr(self._controller, "market_batch_sell", None)
        if not callable(fn):
            self._show_error("Массовая продажа недоступна в этой сборке.")
            return
        items: list[dict[str, Any]] = []
        for it, spin, _lbl in self._spins:
            items.append(
                {
                    "item_id": it["item_id"],
                    "name": it["name"],
                    "platinum": int(spin.value()),
                    "quantity": int(it["count"]),
                    "visible": True,
                }
            )
        if not items:
            return
        self._error.setVisible(False)
        self._status.setVisible(True)
        self._status.setStyleSheet(f"color: {theme.TEXT}; font-size: 12px;")
        self._status.setText(f"Выставляю ордера: 0 из {len(items)}…")
        self._busy = True
        self._btn_sell.setEnabled(False)
        self._btn_cancel.setEnabled(False)
        for _it, spin, _lbl in self._spins:
            spin.setEnabled(False)
        try:
            fn(items)
        except Exception as exc:  # noqa: BLE001
            self._busy = False
            self._btn_cancel.setEnabled(True)
            for _it, spin, _lbl in self._spins:
                spin.setEnabled(True)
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
            f"color: {theme.GREEN if not bad else theme.GOLD_BRIGHT}; font-size: 12px;"
        )
        self._status.setVisible(True)
        self._btn_sell.setEnabled(True)
        self._btn_sell.setText("Закрыть")
        self._btn_cancel.setEnabled(True)
        try:
            self._btn_cancel.setText("Закрыть")
        except Exception:  # noqa: BLE001
            pass
