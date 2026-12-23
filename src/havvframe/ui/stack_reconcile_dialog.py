"""Stage 8: «Сверить стеки» — ручная сверка секции ``stack`` LedgerX.

This is an explicit *manual baseline* for stackable items only: mods, equipment,
foundry jobs and currencies are NOT checked here.  The dialog shows every positive
stack row of the LedgerX book with its catalog name/category and current quantity,
lets the user type the final quantities (0 removes the row), and can add an item
that is missing from the book via the RU/EN catalog search.  Applying calls the
controller → ``InventoryLedger.reconcile_stack`` (one short SQLite transaction);
no networking or heavy work happens in the UI thread.

Optimistic concurrency: the token read at open becomes stale as soon as LedgerX
changes.  On a conflict/DB error the draft is kept, a message is shown and the
user can refresh the token explicitly («Обновить и проверить снова»); there is no
automatic retry.  Closing the dialog or switching away from LedgerX invalidates it.
"""
from __future__ import annotations

import time
from typing import Any, Mapping, Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..inventory.ledger import STACK_RECONCILE_MAX_QTY
from . import theme
from .dialogs import _DIALOG_FULL_STYLE, _kicker, _rule

__all__ = [
    "StackReconcileDialog",
    "stack_reconcile_status_text",
    "STACK_RECONCILE_MAX_QTY",
]

_COVERAGE_TEXT = (
    "Ручная сверка только секции стеков LedgerX. Моды, снаряжение, кузница и валюты "
    "не проверяются."
)


def stack_reconcile_status_text(status: Any) -> str:
    """Honest one-line coverage label for the last manual stack confirmation."""
    if not isinstance(status, Mapping):
        return "Стеки вручную не сверялись."
    if status.get("scope") != "stack" or status.get("source") != "manual_reconcile":
        return "Стеки вручную не сверялись."
    try:
        ts = float(status.get("confirmed_at"))
        when = time.strftime("%d.%m.%Y %H:%M", time.localtime(ts))
    except (TypeError, ValueError, OverflowError, OSError):
        return "Стеки вручную не сверялись."
    try:
        checked = int(status.get("checked_count") or 0)
        changed = int(status.get("changed_count") or 0)
    except (TypeError, ValueError):
        checked, changed = 0, 0
    return (
        f"Стеки сверены вручную: {when}; только стеки; моды, снаряжение, кузница и "
        f"валюты не проверялись. Проверено: {checked}, изменено: {changed}."
    )


class StackReconcileDialog(QDialog):
    """«Сверить стеки» — editable draft over the stack section of LedgerX."""

    _COL_NAME = 0
    _COL_CAT = 1
    _COL_BEFORE = 2
    _COL_AFTER = 3
    _COL_DELTA = 4

    def __init__(self, controller: Any, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._controller = controller
        #: the single-use token from ``controller.stack_reconcile_open()``
        self._token: Optional[dict[str, Any]] = None
        #: ref → {name, en_name, category, row, spin, base, target, new, delta_item}
        self._row_info: dict[str, dict[str, Any]] = {}
        #: base info of every draft row (including catalog-added ones with base 0)
        self._base_meta: dict[str, dict[str, Any]] = {}
        #: refs explicitly added from the catalog in this draft (not in the book at open)
        self._draft_added: set[str] = set()
        self._conflict = False
        self._applying = False
        self._closed = False
        self._result: Optional[dict[str, Any]] = None
        #: controller signal we connected to (disconnected on close/done)
        self._inv_signal: Any = None
        self.setWindowTitle("Сверить стеки")
        self.setModal(True)
        self.resize(880, 640)
        self.setStyleSheet(_DIALOG_FULL_STYLE)
        self._build()
        try:
            sig = getattr(controller, "inventory_changed", None)
            if sig is not None:
                sig.connect(self._on_inventory_changed)
                self._inv_signal = sig
        except Exception:  # noqa: BLE001 - fake controllers in tests may lack the signal
            pass
        self._load_initial()

    # ------------------------------------------------------------------ build
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(8)

        root.addWidget(_kicker("LedgerX"))
        title = QLabel(theme.caps("Сверить стеки"))
        title.setObjectName("dialogTitle")
        root.addWidget(title)
        coverage = QLabel(_COVERAGE_TEXT)
        coverage.setObjectName("hint")
        coverage.setWordWrap(True)
        root.addWidget(coverage)

        flt = QHBoxLayout()
        flt.setSpacing(8)
        self._filter_edit = QLineEdit()
        self._filter_edit.setObjectName("search")
        self._filter_edit.setPlaceholderText("Поиск по строкам стеков: название, ref, категория…")
        self._filter_edit.setClearButtonEnabled(True)
        self._filter_edit.textChanged.connect(self._apply_filter)
        flt.addWidget(self._filter_edit, 1)
        root.addLayout(flt)

        self._table = QTableWidget(0, 5, self)
        self._table.setObjectName("reconcileTable")
        self._table.setHorizontalHeaderLabels(
            ["Предмет", "Категория", "Было", "Стало", "Изменение"]
        )
        self._table.verticalHeader().setVisible(False)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setShowGrid(False)
        self._table.setAlternatingRowColors(False)
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(self._COL_NAME, QHeaderView.ResizeMode.Stretch)
        for col in (self._COL_CAT, self._COL_BEFORE, self._COL_AFTER, self._COL_DELTA):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self._table.setColumnWidth(self._COL_AFTER, 116)
        self._table.setStyleSheet(
            f"QTableWidget {{ background: {theme.BG_INPUT}; color: {theme.TEXT};"
            f" border: 1px solid {theme.BORDER}; gridline-color: {theme.BORDER_SOFT};"
            f" font-family: {theme.STACK_BODY}; font-size: 12px; }}"
            f"QHeaderView::section {{ background: {theme.BG_INPUT}; color: {theme.TEXT_DIM};"
            f" border: 0; border-bottom: 1px solid {theme.BORDER}; padding: 4px 6px;"
            f" font-family: {theme.STACK_CAPS}; font-size: 10px; letter-spacing: 1px; }}"
            f"QTableWidget::item {{ padding: 2px 6px; }}"
            f"QSpinBox {{ background: {theme.BG_INPUT}; color: {theme.TEXT};"
            f" border: 1px solid {theme.BORDER}; padding: 2px 4px; min-height: 22px; }}"
        )
        root.addWidget(self._table, 1)

        self._counters_label = QLabel("")
        self._counters_label.setObjectName("hint")
        self._counters_label.setWordWrap(True)
        root.addWidget(self._counters_label)
        # Rows above the editable int range are shown read-only (never clamped).
        self._readonly_label = QLabel("")
        self._readonly_label.setObjectName("hint")
        self._readonly_label.setWordWrap(True)
        self._readonly_label.setVisible(False)
        root.addWidget(self._readonly_label)

        root.addWidget(_rule(soft=True))

        self._catalog_edit = QLineEdit()
        self._catalog_edit.setObjectName("search")
        self._catalog_edit.setPlaceholderText(
            "Добавить предмет в стеки: поиск по каталогу RU/EN (от 2 символов)…"
        )
        self._catalog_edit.setClearButtonEnabled(True)
        self._catalog_edit.textChanged.connect(self._on_catalog_search)
        root.addWidget(self._catalog_edit)

        cat_row = QHBoxLayout()
        cat_row.setSpacing(8)
        self._catalog_list = QListWidget()
        self._catalog_list.setMaximumHeight(130)
        self._catalog_list.setVisible(False)
        self._catalog_list.currentItemChanged.connect(self._on_catalog_selection)
        self._catalog_list.itemDoubleClicked.connect(lambda _item: self._add_selected())
        cat_row.addWidget(self._catalog_list, 1)
        self._btn_add = QPushButton("Добавить в стеки")
        self._btn_add.setObjectName("ghost")
        self._btn_add.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_add.setEnabled(False)
        self._btn_add.setToolTip(
            "Явно добавить выбранный предмет в черновик секции «Стеки» (старое количество 0). "
            "Количество задаётся в таблице."
        )
        self._btn_add.clicked.connect(self._add_selected)
        cat_row.addWidget(self._btn_add, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(cat_row)

        self._catalog_hint = QLabel("")
        self._catalog_hint.setObjectName("hint")
        self._catalog_hint.setWordWrap(True)
        self._catalog_hint.setVisible(False)
        root.addWidget(self._catalog_hint)

        self._error_label = QLabel("")
        self._error_label.setObjectName("hint")
        self._error_label.setWordWrap(True)
        self._error_label.setVisible(False)
        root.addWidget(self._error_label)

        root.addWidget(_rule(soft=True))
        footer = QHBoxLayout()
        footer.setSpacing(8)
        self._btn_refresh = QPushButton("Обновить и проверить снова")
        self._btn_refresh.setObjectName("ghost")
        self._btn_refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_refresh.setToolTip(
            "Перечитать LedgerX и получить новый токен. Введённые количества сохранятся."
        )
        self._btn_refresh.clicked.connect(self._refresh_current_token)
        self._btn_refresh.setVisible(False)
        footer.addWidget(self._btn_refresh)
        footer.addStretch(1)
        self._btn_cancel = QPushButton("Отмена")
        self._btn_cancel.setObjectName("ghost")
        self._btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_cancel.clicked.connect(self.reject)
        footer.addWidget(self._btn_cancel)
        self._btn_apply = QPushButton("Применить")
        self._btn_apply.setObjectName("primary")
        self._btn_apply.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_apply.setDefault(True)
        self._btn_apply.clicked.connect(self._submit)
        footer.addWidget(self._btn_apply)
        root.addLayout(footer)

    # ------------------------------------------------------------------ open / refresh
    def _open(self) -> Any:
        fn = getattr(self._controller, "stack_reconcile_open", None)
        if not callable(fn):
            return {"ok": False, "error": "Сверка стеков недоступна в этом контроллере"}
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"Не удалось открыть сверку: {type(exc).__name__}"}

    def _load_initial(self) -> None:
        self._apply_payload(self._open(), keep_targets=None)

    def _apply_payload(self, payload: Any, keep_targets: Optional[dict[str, int]]) -> bool:
        if not isinstance(payload, Mapping) or not payload.get("ok"):
            error = ""
            if isinstance(payload, Mapping):
                error = str(payload.get("error") or "")
            self._token = None
            self._show_error(error or "Сверка стеков недоступна")
            self._btn_apply.setEnabled(False)
            self._btn_refresh.setVisible(True)
            self._update_counters()
            return False
        token = payload.get("token")
        if not isinstance(token, Mapping):
            self._token = None
            self._show_error("Повреждённый токен сверки")
            self._btn_apply.setEnabled(False)
            self._btn_refresh.setVisible(True)
            return False
        self._token = dict(token)
        token_rows = token.get("rows") if isinstance(token.get("rows"), Mapping) else {}
        new_base: dict[str, dict[str, Any]] = {}
        for row in payload.get("rows") or []:
            if not isinstance(row, Mapping):
                continue
            ref = str(row.get("ref") or "")
            if not ref:
                continue
            try:
                qty = int(row.get("qty") or 0)
            except (TypeError, ValueError):
                continue
            if qty <= 0:
                continue
            new_base[ref] = {
                "ref": ref,
                "name": str(row.get("name") or ref),
                "en_name": str(row.get("en_name") or ""),
                "category": str(row.get("category") or ""),
                "qty": qty,
            }
        # The token is authoritative for the book map: never hide a row it contains.
        for ref, qty in token_rows.items():
            try:
                qty_i = int(qty or 0)
            except (TypeError, ValueError):
                continue
            if qty_i <= 0 or str(ref) in new_base:
                continue
            base_name = str(ref).rsplit("/", 1)[-1].strip() or "Неизвестный предмет"
            new_base[str(ref)] = {
                "ref": str(ref),
                "name": base_name,
                "en_name": "",
                "category": "",
                "qty": qty_i,
            }
        self._rebuild_table(new_base, keep_targets or {})
        self._conflict = False
        self._show_error("")
        self._btn_refresh.setVisible(False)
        self._btn_apply.setEnabled(True)
        self._apply_filter()
        self._update_counters()
        return True

    def _rebuild_table(
        self, base: dict[str, dict[str, Any]], keep_targets: dict[str, int]
    ) -> None:
        old_meta = dict(self._base_meta)
        old_added = set(self._draft_added)
        self._table.setRowCount(0)
        self._row_info = {}
        for ref, info in base.items():
            try:
                target = int(keep_targets.get(ref, info.get("qty") or 0))
            except (TypeError, ValueError):
                target = int(info.get("qty") or 0)
            self._append_row(
                ref,
                info.get("name") or ref,
                info.get("en_name") or "",
                info.get("category") or "",
                int(info.get("qty") or 0),
                target,
                new=False,
            )
        new_meta = dict(base)
        new_added: set[str] = set()
        for ref, raw_target in keep_targets.items():
            if ref in self._row_info:
                continue
            try:
                target = int(raw_target)
            except (TypeError, ValueError):
                continue
            old = old_meta.get(ref)
            was_added = ref in old_added
            if old is not None and not was_added:
                try:
                    old_qty = int(old.get("qty") or 0)
                except (TypeError, ValueError):
                    old_qty = 0
                if target == old_qty:
                    continue  # unchanged row that disappeared from the book
            info = old if old is not None else {}
            name = str(info.get("name") or str(ref).rsplit("/", 1)[-1] or "Неизвестный предмет")
            en_name = str(info.get("en_name") or "")
            category = str(info.get("category") or "")
            self._append_row(ref, name, en_name, category, 0, target, new=True)
            new_meta[ref] = {
                "ref": ref,
                "name": name,
                "en_name": en_name,
                "category": category,
                "qty": 0,
            }
            if was_added:
                new_added.add(ref)
        self._base_meta = new_meta
        self._draft_added = new_added
        self._update_counters()

    # ------------------------------------------------------------------ rows
    def _append_row(
        self,
        ref: str,
        name: str,
        en_name: str,
        category: str,
        base: int,
        target: int,
        *,
        new: bool,
    ) -> None:
        row = self._table.rowCount()
        self._table.insertRow(row)
        name_item = QTableWidgetItem(str(name or ref or "Неизвестный предмет"))
        tip = ref
        if en_name and en_name != name:
            tip += f" · {en_name}"
        if category:
            tip += f" · {category}"
        name_item.setToolTip(tip)
        self._table.setItem(row, self._COL_NAME, name_item)
        cat_item = QTableWidgetItem(str(category or "—"))
        cat_item.setToolTip(str(category or "категория неизвестна"))
        self._table.setItem(row, self._COL_CAT, cat_item)
        before_item = QTableWidgetItem("0 (нет в книге)" if new else str(int(base)))
        before_item.setToolTip(
            "В книге LedgerX этого предмета ещё нет — он появится после «Применить»"
            if new
            else f"Текущее количество в LedgerX: {base}"
        )
        self._table.setItem(row, self._COL_BEFORE, before_item)
        base_i = int(base)
        # The row's own current quantity is always representable (the spin maximum
        # is raised to the base).  Only a value above QSpinBox's int maximum —
        # which the widget cannot show at all — becomes an explicit read-only row
        # that is excluded from the commit targets.  No silent clamping, ever.
        row_max = max(STACK_RECONCILE_MAX_QTY, base_i)
        read_only = row_max > STACK_RECONCILE_MAX_QTY
        spin: Optional[QSpinBox] = None
        target_i = base_i
        if read_only:
            ro_item = QTableWidgetItem(f"{base_i} (только чтение)")
            ro_item.setToolTip(
                "Количество больше максимума поля ввода — строка не изменяется и не "
                "отправляется при «Применить»"
            )
            ro_item.setForeground(QColor(theme.TEXT_DIM))
            self._table.setItem(row, self._COL_AFTER, ro_item)
            delta_item = QTableWidgetItem("—")
            delta_item.setTextAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            delta_item.setForeground(QColor(theme.TEXT_MUTED))
            self._table.setItem(row, self._COL_DELTA, delta_item)
        else:
            spin = QSpinBox(self._table)
            spin.setRange(0, row_max)
            spin.setValue(max(0, min(row_max, int(target))))
            spin.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            spin.setMinimumWidth(104)
            spin.setToolTip("Итоговое количество; 0 — удалить/обнулить строку стека")
            spin.valueChanged.connect(lambda value, r=ref: self._on_spin_changed(r, value))
            self._table.setCellWidget(row, self._COL_AFTER, spin)
            target_i = int(spin.value())
            delta_item = QTableWidgetItem("")
            delta_item.setTextAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            self._table.setItem(row, self._COL_DELTA, delta_item)
        self._table.setRowHeight(row, 32)
        self._row_info[ref] = {
            "ref": ref,
            "name": name,
            "en_name": en_name,
            "category": category,
            "row": row,
            "spin": spin,
            "base": base_i,
            "target": target_i,
            "new": bool(new),
            "readonly": read_only,
            "delta_item": delta_item,
        }
        self._update_row_delta(ref)

    def _update_row_delta(self, ref: str) -> None:
        info = self._row_info.get(ref)
        if info is None:
            return
        spin = info.get("spin")
        if spin is None:
            info["target"] = int(info["base"])
            info["delta_item"].setText("—")
            info["delta_item"].setForeground(QColor(theme.TEXT_MUTED))
            return
        target = int(spin.value())
        info["target"] = target
        delta = target - int(info["base"])
        item = info["delta_item"]
        if delta == 0:
            item.setText("—")
            item.setForeground(QColor(theme.TEXT_MUTED))
        else:
            item.setText(f"+{delta}" if delta > 0 else f"−{abs(delta)}")
            item.setForeground(QColor(theme.GOLD))

    def _on_spin_changed(self, ref: str, value: int) -> None:
        info = self._row_info.get(ref)
        if info is None:
            return
        self._update_row_delta(ref)
        self._update_counters()

    def _targets(self) -> dict[str, int]:
        # Read-only rows (current qty above the int maximum) are never sent: the
        # core leaves refs missing from targets untouched, so they cannot shrink.
        return {
            ref: int(info["spin"].value())
            for ref, info in self._row_info.items()
            if info.get("spin") is not None
        }

    def _update_counters(self) -> None:
        try:
            in_book = len((self._token or {}).get("rows") or {})
        except Exception:  # noqa: BLE001
            in_book = 0
        changed = sum(
            1
            for info in self._row_info.values()
            if info.get("spin") is not None
            and int(info["spin"].value()) != int(info["base"])
        )
        readonly = sum(1 for info in self._row_info.values() if info.get("spin") is None)
        conflict = "да — учёт изменился" if self._conflict else "нет"
        self._counters_label.setText(
            f"Проверено в книге: {in_book} · Изменено: {changed} · "
            f"Новых: {len(self._draft_added)} · Конфликт: {conflict}"
        )
        self._readonly_label.setText(
            f"Слишком большое количество (больше {STACK_RECONCILE_MAX_QTY}): "
            f"{readonly} строк показаны только для чтения и не изменяются при «Применить»."
            if readonly
            else ""
        )
        self._readonly_label.setVisible(bool(readonly))

    # ------------------------------------------------------------------ search / filter
    def _apply_filter(self, *_args: Any) -> None:
        q = str(self._filter_edit.text() or "").strip().casefold()
        for info in self._row_info.values():
            hay = " ".join(
                str(info.get(key) or "") for key in ("name", "en_name", "category", "ref")
            ).casefold()
            self._table.setRowHidden(int(info["row"]), bool(q) and q not in hay)

    def _on_catalog_search(self, text: str) -> None:
        query = str(text or "").strip()
        self._catalog_list.blockSignals(True)
        self._catalog_list.clear()
        self._catalog_list.blockSignals(False)
        self._btn_add.setEnabled(False)
        if len(query) < 2:
            self._catalog_list.setVisible(False)
            self._catalog_hint.setText(
                "Введите минимум 2 символа для поиска по каталогу (RU/EN)." if query else ""
            )
            self._catalog_hint.setVisible(bool(query))
            return
        fn = getattr(self._controller, "stack_reconcile_search", None)
        results: list[Any] = []
        if callable(fn):
            try:
                results = list(fn(query) or [])
            except Exception:  # noqa: BLE001
                results = []
        for r in results:
            if not isinstance(r, Mapping):
                continue
            ref = str(r.get("ref") or "")
            if not ref:
                continue
            name = str(r.get("name") or r.get("en_name") or ref)
            en = str(r.get("en_name") or "")
            cat = str(r.get("category") or "")
            label = name
            if en and en != name:
                label += f" / {en}"
            label += f" — {cat or '—'}"
            item = QListWidgetItem(label)
            item.setToolTip(ref)
            item.setData(
                Qt.ItemDataRole.UserRole,
                {"ref": ref, "name": name, "en_name": en, "category": cat},
            )
            self._catalog_list.addItem(item)
        self._catalog_list.setVisible(bool(results))
        self._catalog_hint.setText(
            "Выберите предмет и нажмите «Добавить в стеки»."
            if results
            else "Ничего не найдено."
        )
        self._catalog_hint.setVisible(True)
        if results:
            self._catalog_list.setCurrentRow(0)

    def _on_catalog_selection(self, *_args: Any) -> None:
        self._btn_add.setEnabled(self._catalog_list.currentItem() is not None)

    def _add_selected(self) -> None:
        item = self._catalog_list.currentItem()
        if item is None:
            return
        data = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(data, Mapping):
            return
        ref = str(data.get("ref") or "")
        if not ref:
            return
        existing = self._row_info.get(ref)
        if existing is not None:
            row = int(existing["row"])
            self._table.scrollToItem(self._table.item(row, self._COL_NAME))
            self._table.setCurrentCell(row, self._COL_AFTER)
            try:
                existing["spin"].setFocus()
                existing["spin"].selectAll()
            except Exception:  # noqa: BLE001
                pass
            return
        name = str(data.get("name") or ref)
        en_name = str(data.get("en_name") or "")
        category = str(data.get("category") or "")
        self._base_meta[ref] = {
            "ref": ref,
            "name": name,
            "en_name": en_name,
            "category": category,
            "qty": 0,
        }
        self._draft_added.add(ref)
        self._append_row(ref, name, en_name, category, 0, 0, new=True)
        self._apply_filter()
        self._update_counters()
        info = self._row_info.get(ref)
        if info is not None:
            try:
                info["spin"].setFocus()
                info["spin"].selectAll()
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------ commit / conflicts
    def _show_error(self, text: str) -> None:
        text = str(text or "")
        self._error_label.setText(text)
        self._error_label.setVisible(bool(text))
        if text:
            self._error_label.setStyleSheet(
                f"color: {theme.AMBER if self._conflict else theme.RED};"
                f" font-family: {theme.STACK_BODY}; font-size: 12px; background: transparent;"
            )

    def _submit(self) -> None:
        if self._applying or self._token is None:
            return
        fn = getattr(self._controller, "stack_reconcile_commit", None)
        if not callable(fn):
            self._conflict = False
            self._show_error("Сверка стеков недоступна в этом контроллере")
            return
        token = dict(self._token)
        targets = self._targets()
        self._applying = True
        try:
            result = fn(token, targets)
        except Exception as exc:  # noqa: BLE001
            result = {
                "ok": False,
                "conflict": False,
                "error": f"Не удалось применить сверку: {type(exc).__name__}",
            }
        finally:
            self._applying = False
        if isinstance(result, Mapping) and result.get("ok"):
            self._token = None  # consumed: closing must not touch the controller session
            self._result = dict(result)
            self._conflict = False
            self._show_error("")
            self.accept()
            return
        self._conflict = bool(result.get("conflict")) if isinstance(result, Mapping) else False
        error = str(result.get("error") or "") if isinstance(result, Mapping) else ""
        error = error or "Не удалось применить сверку"
        if "черновик" not in error.casefold():
            error += " Черновик сохранён — обновите данные и проверьте снова."
        self._show_error(error)
        self._btn_refresh.setVisible(True)
        self._btn_apply.setEnabled(False)
        self._update_counters()

    def _refresh_current_token(self) -> None:
        if self._applying:
            return
        keep = self._targets()
        payload = self._open()
        if not isinstance(payload, Mapping) or not payload.get("ok"):
            error = ""
            if isinstance(payload, Mapping):
                error = str(payload.get("error") or "")
            self._conflict = False
            self._show_error(error or "Не удалось обновить данные сверки")
            self._btn_apply.setEnabled(False)
            return
        ok = self._apply_payload(payload, keep_targets=keep)
        if ok and self._error_label.text():
            self._show_error("")
            self._btn_refresh.setVisible(False)

    # ------------------------------------------------------------------ lifecycle
    def _on_inventory_changed(self, *_args: Any) -> None:
        if self._applying or self._closed:
            return
        mode_fn = getattr(self._controller, "inventory_mode", None)
        try:
            mode = str(mode_fn() if callable(mode_fn) else "ledgerx")
        except Exception:  # noqa: BLE001
            mode = "ledgerx"
        if mode != "ledgerx":
            # Mode switch: the old token must never be applied.  The controller has
            # already invalidated the session; just close the dialog and drop the token.
            self._token = None
            self.reject()

    def _invalidate_token(self) -> None:
        tok = self._token
        self._token = None
        if tok is None:
            return
        fn = getattr(self._controller, "stack_reconcile_close", None)
        if callable(fn):
            try:
                fn(str(tok.get("session_id") or ""))
            except Exception:  # noqa: BLE001
                pass

    def _disconnect_controller(self) -> None:
        """Drop the controller.inventory_changed connection (closing must not leak)."""
        sig = self._inv_signal
        self._inv_signal = None
        if sig is None:
            return
        try:
            sig.disconnect(self._on_inventory_changed)
        except Exception:  # noqa: BLE001 - already disconnected / deleted
            pass

    def _cleanup(self) -> None:
        self._closed = True
        self._invalidate_token()
        self._disconnect_controller()

    def reject(self) -> None:  # noqa: D401 - QDialog API
        self._invalidate_token()
        super().reject()

    def done(self, result: int) -> None:  # noqa: D401 - QDialog API
        self._cleanup()
        super().done(result)

    def closeEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        self._cleanup()
        super().closeEvent(event)
