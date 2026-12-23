"""Stage 10: «Сверить оборудование» — ручная сверка секции ``equip`` LedgerX.

An explicit *manual baseline* for the aggregate counts of built equipment
instances only: LedgerX stores no instance ids, XP or mods, so those (and stacks,
upgrade ranks, foundry jobs and currencies) are NOT checked here.  The dialog
lists every positive ``equip`` row of the LedgerX book with its catalog
name/category and current count, plus one editor for the selected row (a single
``QSpinBox`` 0..MAX, not a spin box per row).  A count of 0 removes the row.
Missing equipment can ONLY be added through the narrow exact-match panel (exact
``game_ref`` or exact RU/EN name) with an explicit warning that the catalog does
not confirm the item is built — market ``category`` / ``recipe_products`` are
never used as a «built» signal.

Applying calls the controller → ``InventoryLedger.reconcile_equipment`` (one short
SQLite transaction); no networking or heavy work happens in the UI thread.
Optimistic concurrency: the token read at open becomes stale as soon as the book
changes (any section/event/snapshot/clear).  On a conflict/DB error the draft is
kept, a message is shown and the user can refresh the token explicitly («Обновить
и проверить снова»); there is no automatic retry.  Closing the dialog or switching
away from LedgerX invalidates it.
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

from ..inventory.ledger import EQUIP_RECONCILE_MAX_QTY
from . import theme
from .dialogs import _DIALOG_FULL_STYLE, _kicker, _rule

__all__ = [
    "EquipReconcileDialog",
    "equip_reconcile_status_text",
    "EQUIP_RECONCILE_MAX_QTY",
]

_COVERAGE_TEXT = (
    "Ручная сверка только количества собранных экземпляров (секция equip LedgerX). "
    "XP, instance id, моды, ранги, стеки, кузница и валюты не проверяются данной "
    "сверкой оборудования. Рыночная категория (set/other/blueprint/prime_part) и рецепты НЕ "
    "подтверждают, что предмет собран."
)

_EXACT_ADD_WARNING = (
    "Каталог не подтверждает built: добавляйте отсутствующую строку, только если "
    "предмет действительно собран. Blueprint/prime part/детали не являются собранным "
    "снаряжением. Новый предмет получает количество 1 (измените его в списке)."
)


def equip_reconcile_status_text(status: Any) -> str:
    """Honest one-line coverage label for the last manual equipment confirmation."""
    if not isinstance(status, Mapping):
        return "Оборудование вручную не сверялось."
    if status.get("scope") != "equip" or status.get("source") != "manual_reconcile":
        return "Оборудование вручную не сверялось."
    try:
        ts = float(status.get("confirmed_at"))
        when = time.strftime("%d.%m.%Y %H:%M", time.localtime(ts))
    except (TypeError, ValueError, OverflowError, OSError):
        return "Оборудование вручную не сверялось."
    try:
        checked = int(status.get("checked_count") or 0)
        changed = int(status.get("changed_count") or 0)
    except (TypeError, ValueError):
        checked, changed = 0, 0
    return (
        f"Оборудование сверено вручную: {when}; только количество собранных экземпляров "
        f"(без XP/инстансов/модов/кузницы); стеки/моды/ранги/кузница/валюты не "
        f"проверялись. Проверено: {checked}, изменено: {changed}."
    )


class EquipReconcileDialog(QDialog):
    """«Сверить оборудование» — editable draft over equip aggregate counts."""

    _COL_NAME = 0
    _COL_CAT = 1
    _COL_BEFORE = 2
    _COL_AFTER = 3

    def __init__(self, controller: Any, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._controller = controller
        #: the single-use token from ``controller.equip_reconcile_open()``
        self._token: Optional[dict[str, Any]] = None
        #: ref → catalog meta (name, en_name, category)
        self._base_meta: dict[str, dict[str, Any]] = {}
        #: ref → draft row (name, category, base, target, new, editable, row…)
        self._row_info: dict[str, dict[str, Any]] = {}
        #: refs explicitly added through the exact-match panel in this draft
        self._draft_added: set[str] = set()
        self._selected_ref: Optional[str] = None
        self._conflict = False
        self._applying = False
        self._closed = False
        self._result: Optional[dict[str, Any]] = None
        self._inv_signal: Any = None
        self.setWindowTitle("Сверить оборудование")
        self.setModal(True)
        self.resize(900, 680)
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
        title = QLabel(theme.caps("Сверить оборудование"))
        title.setObjectName("dialogTitle")
        root.addWidget(title)
        coverage = QLabel(_COVERAGE_TEXT)
        coverage.setObjectName("hint")
        coverage.setWordWrap(True)
        root.addWidget(coverage)

        self._filter_edit = QLineEdit()
        self._filter_edit.setObjectName("search")
        self._filter_edit.setPlaceholderText(
            "Поиск по строкам: название, ref, категория…"
        )
        self._filter_edit.setClearButtonEnabled(True)
        self._filter_edit.textChanged.connect(self._apply_filter)
        root.addWidget(self._filter_edit)

        self._table = QTableWidget(0, 4, self)
        self._table.setObjectName("reconcileTable")
        self._table.setHorizontalHeaderLabels(
            ["Предмет", "Категория", "Сейчас в книге", "Станет"]
        )
        self._table.verticalHeader().setVisible(False)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setShowGrid(False)
        self._table.setAlternatingRowColors(False)
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(self._COL_NAME, QHeaderView.ResizeMode.Stretch)
        for col in (self._COL_CAT, self._COL_BEFORE, self._COL_AFTER):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self._table.setMaximumHeight(280)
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
        self._table.itemSelectionChanged.connect(self._on_selection_changed)
        root.addWidget(self._table, 1)

        # ---------------------------------------------------------- selected-row editor
        self._editor_title = QLabel("Выберите строку в списке.")
        self._editor_title.setObjectName("hint")
        self._editor_title.setWordWrap(True)
        root.addWidget(self._editor_title)

        self._editor_row = QWidget(self)
        editor_layout = QHBoxLayout(self._editor_row)
        editor_layout.setContentsMargins(0, 0, 0, 0)
        editor_layout.setSpacing(8)
        qty_label = QLabel("Собрано экземпляров:")
        qty_label.setObjectName("hint")
        editor_layout.addWidget(qty_label)
        self._qty_spin = QSpinBox(self._editor_row)
        self._qty_spin.setRange(0, EQUIP_RECONCILE_MAX_QTY)
        self._qty_spin.setMinimumWidth(140)
        self._qty_spin.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._qty_spin.setToolTip(
            "Итоговое количество собранных экземпляров; 0 — удалить строку из книги."
        )
        self._qty_spin.valueChanged.connect(self._on_qty_changed)
        editor_layout.addWidget(self._qty_spin)
        editor_layout.addStretch(1)
        root.addWidget(self._editor_row)

        self._editor_note = QLabel("")
        self._editor_note.setObjectName("hint")
        self._editor_note.setWordWrap(True)
        root.addWidget(self._editor_note)

        self._counters_label = QLabel("")
        self._counters_label.setObjectName("hint")
        self._counters_label.setWordWrap(True)
        root.addWidget(self._counters_label)

        root.addWidget(_rule(soft=True))

        self._catalog_edit = QLineEdit()
        self._catalog_edit.setObjectName("search")
        self._catalog_edit.setPlaceholderText(
            "Добавить отсутствующее: точный game_ref или точное RU/EN имя…"
        )
        self._catalog_edit.setClearButtonEnabled(True)
        self._catalog_edit.textChanged.connect(self._on_catalog_search)
        root.addWidget(self._catalog_edit)

        self._exact_warning = QLabel(_EXACT_ADD_WARNING)
        self._exact_warning.setObjectName("hint")
        self._exact_warning.setWordWrap(True)
        root.addWidget(self._exact_warning)

        cat_row = QHBoxLayout()
        cat_row.setSpacing(8)
        self._catalog_list = QListWidget()
        self._catalog_list.setMaximumHeight(110)
        self._catalog_list.setVisible(False)
        self._catalog_list.currentItemChanged.connect(self._on_catalog_selection)
        self._catalog_list.itemDoubleClicked.connect(lambda _item: self._add_selected())
        cat_row.addWidget(self._catalog_list, 1)
        self._btn_add = QPushButton("Добавить в сверку")
        self._btn_add.setObjectName("ghost")
        self._btn_add.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_add.setEnabled(False)
        self._btn_add.setToolTip(
            "Явно добавить выбранный предмет в черновик как новую строку equip (количество 1). "
            "Каталог не подтверждает, что предмет собран."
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
        fn = getattr(self._controller, "equip_reconcile_open", None)
        if not callable(fn):
            return {"ok": False, "error": "Сверка оборудования недоступна в этом контроллере"}
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"Не удалось открыть сверку: {type(exc).__name__}"}

    def _load_initial(self) -> None:
        self._apply_payload(self._open(), keep_draft=None)

    @staticmethod
    def _fallback_meta(ref: str) -> dict[str, Any]:
        return {
            "name": str(ref).rsplit("/", 1)[-1].strip() or "Неизвестный предмет",
            "en_name": "",
            "category": "",
        }

    def _apply_payload(self, payload: Any, keep_draft: Optional[dict[str, int]]) -> bool:
        if not isinstance(payload, Mapping) or not payload.get("ok"):
            error = ""
            if isinstance(payload, Mapping):
                error = str(payload.get("error") or "")
            self._token = None
            self._show_error(error or "Сверка оборудования недоступна")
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
        for row in payload.get("rows") or []:
            if not isinstance(row, Mapping):
                continue
            ref = str(row.get("ref") or "")
            if not ref:
                continue
            self._base_meta[ref] = {
                "name": str(row.get("name") or ref),
                "en_name": str(row.get("en_name") or ""),
                "category": str(row.get("category") or ""),
            }
        state: dict[str, int] = {}
        for ref, raw in token_rows.items():
            ref = str(ref)
            try:
                qty = int(raw or 0)
            except (TypeError, ValueError):
                continue
            if qty > 0:
                state[ref] = qty
        for ref in state:
            if ref not in self._base_meta:
                self._base_meta[ref] = self._fallback_meta(ref)
        old_added = set(self._draft_added)
        keep = dict(keep_draft or {})
        # Rows the user explicitly added (or changed) survive a refresh even if the
        # new token no longer contains them: they become new rows with base 0.
        for ref, target in keep.items():
            if ref in state:
                continue
            old_info = self._row_info.get(ref)
            was_added = ref in old_added
            changed = old_info is not None and int(target) != int(old_info.get("base") or 0)
            if not was_added and not changed:
                continue
            state[ref] = 0
            if ref not in self._base_meta:
                if old_info is not None:
                    self._base_meta[ref] = {
                        "name": old_info.get("name") or ref,
                        "en_name": old_info.get("en_name") or "",
                        "category": old_info.get("category") or "",
                    }
                else:
                    self._base_meta[ref] = self._fallback_meta(ref)
        # The token is authoritative for the book map: never hide a row it contains.
        added: set[str] = set()
        row_info: dict[str, dict[str, Any]] = {}
        for ref, qty in state.items():
            meta = self._base_meta.get(ref) or self._fallback_meta(ref)
            base = int(qty)
            editable = base <= EQUIP_RECONCILE_MAX_QTY
            new = ref not in token_rows
            row_info[ref] = {
                "ref": ref,
                "name": meta.get("name") or ref,
                "en_name": meta.get("en_name") or "",
                "category": meta.get("category") or "",
                "base": base,
                "target": base,
                "new": new,
                "editable": editable,
                "readonly_reason": (
                    ""
                    if editable
                    else "Слишком большое количество — только чтение (значение не клампится)"
                ),
                "row": -1,
            }
            if new:
                added.add(ref)
        # Re-apply kept draft values for still-editable rows (never clamp a base > MAX).
        for ref, raw_target in keep.items():
            info = row_info.get(ref)
            if info is None or not info.get("editable"):
                continue
            try:
                target = int(raw_target)
            except (TypeError, ValueError):
                continue
            if target < 0:
                target = 0
            if target > EQUIP_RECONCILE_MAX_QTY:
                target = EQUIP_RECONCILE_MAX_QTY
            info["target"] = target
        self._draft_added = added
        self._row_info = row_info
        keep_selected = self._selected_ref
        self._rebuild_table(select_ref=keep_selected)
        self._conflict = False
        self._show_error("")
        self._btn_refresh.setVisible(False)
        self._btn_apply.setEnabled(True)
        self._apply_filter()
        self._update_counters()
        return True

    def _rebuild_table(self, select_ref: Optional[str] = None) -> None:
        self._table.blockSignals(True)
        try:
            self._table.setRowCount(0)
            ordered = sorted(
                self._row_info.values(),
                key=lambda i: (str(i.get("name") or "").casefold(), str(i.get("ref") or "")),
            )
            for info in ordered:
                self._append_table_row(str(info["ref"]))
            target = select_ref if (select_ref in self._row_info) else None
            if target is None and ordered:
                editable = [i for i in ordered if i.get("editable")]
                target = str((editable or ordered)[0]["ref"])
            self._selected_ref = None
            self._select_ref(target)
        finally:
            self._table.blockSignals(False)

    def _append_table_row(self, ref: str) -> None:
        info = self._row_info.get(ref)
        if info is None:
            return
        row = self._table.rowCount()
        self._table.insertRow(row)
        info["row"] = row
        name_item = QTableWidgetItem(str(info.get("name") or ref))
        tip = f"{info.get('name') or ref}\n{ref}"
        if info.get("en_name") and info.get("en_name") != info.get("name"):
            tip += f"\n{info['en_name']}"
        if info.get("category"):
            tip += f"\nкатегория: {info['category']}"
        tip += f"\nв книге: {int(info.get('base') or 0)}"
        if info.get("new"):
            tip += " (новая строка сверки)"
        name_item.setToolTip(tip)
        self._table.setItem(row, self._COL_NAME, name_item)
        cat_item = QTableWidgetItem(str(info.get("category") or "—"))
        cat_item.setToolTip(str(info.get("category") or "категория неизвестна"))
        self._table.setItem(row, self._COL_CAT, cat_item)
        before_item = QTableWidgetItem(
            "0 (нет в книге)" if info.get("new") and not info.get("base") else str(int(info.get("base") or 0))
        )
        self._table.setItem(row, self._COL_BEFORE, before_item)
        self._table.setItem(row, self._COL_AFTER, QTableWidgetItem(""))
        self._table.setRowHeight(row, 28)
        self._refresh_table_row(ref)

    def _refresh_table_row(self, ref: str) -> None:
        info = self._row_info.get(ref)
        if info is None or int(info.get("row", -1)) < 0:
            return
        row = int(info["row"])
        item = self._table.item(row, self._COL_AFTER)
        if item is None:
            return
        if not info.get("editable"):
            item.setText(f"{int(info.get('base') or 0)} (только чтение)")
            item.setForeground(QColor(theme.TEXT_DIM))
            return
        target = int(info.get("target") or 0)
        base = int(info.get("base") or 0)
        item.setText(str(target))
        if target == base:
            item.setForeground(QColor(theme.TEXT))
        elif target == 0:
            item.setForeground(QColor(theme.RED))
        else:
            item.setForeground(QColor(theme.GOLD))

    # ------------------------------------------------------------------ selection / editor
    def _on_selection_changed(self) -> None:
        items = self._table.selectedItems()
        if not items:
            return
        row = items[0].row()
        ref = None
        for r, info in self._row_info.items():
            if int(info.get("row", -1)) == row:
                ref = r
                break
        if ref is not None and ref != self._selected_ref:
            self._select_ref(ref)

    def _select_ref(self, ref: Optional[str]) -> None:
        self._selected_ref = ref
        if ref is None or ref not in self._row_info:
            self._editor_title.setText("Выберите строку в списке.")
            self._editor_note.setText("")
            self._editor_row.setVisible(False)
            return
        info = self._row_info[ref]
        row = int(info.get("row", -1))
        if row >= 0:
            self._table.blockSignals(True)
            self._table.selectRow(row)
            self._table.blockSignals(False)
        title = f"{info.get('name') or ref} · {info.get('category') or '—'}"
        if info.get("en_name") and info.get("en_name") != info.get("name"):
            title += f" · {info['en_name']}"
        self._editor_title.setText(title + f"\n{ref}")
        editable = bool(info.get("editable"))
        self._editor_row.setVisible(editable)
        if not editable:
            self._editor_note.setText(str(info.get("readonly_reason") or "Только чтение"))
            return
        self._qty_spin.blockSignals(True)
        self._qty_spin.setValue(max(0, min(EQUIP_RECONCILE_MAX_QTY, int(info.get("target") or 0))))
        self._qty_spin.blockSignals(False)
        self._editor_note.setText(
            "Измените количество собранных экземпляров; 0 — удалить строку из книги. "
            "Строка «новая» появляется только после «Применить»."
            if info.get("new")
            else "Измените количество собранных экземпляров; 0 — удалить строку из книги."
        )

    def _on_qty_changed(self, value: int) -> None:
        ref = self._selected_ref
        info = self._row_info.get(ref or "")
        if info is None or not info.get("editable"):
            return
        info["target"] = int(value)
        self._refresh_table_row(str(ref))
        self._clear_validation_banner()
        self._update_counters()

    def _clear_validation_banner(self) -> None:
        """A controller error stays until the explicit refresh; nothing local to clear."""
        if self._conflict or self._token is None or self._error_label.isHidden():
            return
        self._show_error("")

    # ------------------------------------------------------------------ targets / counters
    def _row_target(self, info: Mapping[str, Any]) -> Optional[int]:
        if not info.get("editable"):
            return None
        target = int(info.get("target") or 0)
        if target == int(info.get("base") or 0):
            return None
        return target

    def _targets(self) -> dict[str, int]:
        targets: dict[str, int] = {}
        for ref, info in self._row_info.items():
            target = self._row_target(info)
            if target is not None:
                targets[str(ref)] = int(target)
        return targets

    def _draft_snapshot(self) -> dict[str, int]:
        return {
            str(ref): int(info.get("target") or 0)
            for ref, info in self._row_info.items()
            if info.get("editable")
        }

    def _update_counters(self) -> None:
        try:
            in_book = len((self._token or {}).get("rows") or {})
        except Exception:  # noqa: BLE001
            in_book = 0
        changed = len(self._targets())
        new_count = sum(
            1
            for ref, info in self._row_info.items()
            if ref in self._draft_added and int(info.get("target") or 0) > 0
        )
        conflict = "да — учёт изменился" if self._conflict else "нет"
        self._counters_label.setText(
            f"Проверено в книге: {in_book} · Изменено: {changed} · "
            f"Новых к добавлению: {new_count} · Конфликт: {conflict}"
        )

    # ------------------------------------------------------------------ filter / exact search
    def _apply_filter(self, *_args: Any) -> None:
        q = str(self._filter_edit.text() or "").strip().casefold()
        for info in self._row_info.values():
            hay = " ".join(
                str(info.get(key) or "") for key in ("name", "en_name", "category", "ref")
            ).casefold()
            self._table.setRowHidden(int(info.get("row", -1)), bool(q) and q not in hay)

    def _on_catalog_search(self, text: str) -> None:
        query = str(text or "").strip()
        self._catalog_list.blockSignals(True)
        self._catalog_list.clear()
        self._catalog_list.blockSignals(False)
        self._btn_add.setEnabled(False)
        if not query:
            self._catalog_list.setVisible(False)
            self._catalog_hint.setText("")
            self._catalog_hint.setVisible(False)
            return
        fn = getattr(self._controller, "equip_reconcile_search", None)
        results: list[Any] = []
        if callable(fn):
            try:
                results = list(fn(query) or [])
            except Exception:  # noqa: BLE001
                results = []
        shown = 0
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
            label += f" — {cat or '—'} · {ref}"
            item = QListWidgetItem(label)
            item.setToolTip(ref)
            item.setData(
                Qt.ItemDataRole.UserRole,
                {"ref": ref, "name": name, "en_name": en, "category": cat},
            )
            self._catalog_list.addItem(item)
            shown += 1
        self._catalog_list.setVisible(bool(shown))
        self._catalog_hint.setText(
            "Точное совпадение найдено. Проверьте предмет и нажмите «Добавить в сверку» "
            "(только если он действительно собран)."
            if shown
            else "Точного совпадения нет. Введите полный game_ref или точное RU/EN имя."
        )
        self._catalog_hint.setVisible(True)
        if shown:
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
            row = int(existing.get("row", -1))
            if row >= 0:
                self._table.selectRow(row)
                self._table.scrollToItem(self._table.item(row, self._COL_NAME))
            return
        meta = {
            "name": str(data.get("name") or ref),
            "en_name": str(data.get("en_name") or ""),
            "category": str(data.get("category") or ""),
        }
        self._base_meta[ref] = meta
        self._draft_added.add(ref)
        self._row_info[ref] = {
            "ref": ref,
            "name": meta["name"],
            "en_name": meta["en_name"],
            "category": meta["category"],
            "base": 0,
            "target": 1,
            "new": True,
            "editable": True,
            "readonly_reason": "",
            "row": -1,
        }
        self._append_table_row(ref)
        self._apply_filter()
        self._select_ref(ref)
        self._update_counters()
        try:
            self._qty_spin.setFocus()
            self._qty_spin.selectAll()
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
        fn = getattr(self._controller, "equip_reconcile_commit", None)
        if not callable(fn):
            self._conflict = False
            self._show_error("Сверка оборудования недоступна в этом контроллере")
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
        keep = self._draft_snapshot()
        payload = self._open()
        if not isinstance(payload, Mapping) or not payload.get("ok"):
            error = ""
            if isinstance(payload, Mapping):
                error = str(payload.get("error") or "")
            self._conflict = False
            self._show_error(error or "Не удалось обновить данные сверки")
            self._btn_apply.setEnabled(False)
            return
        ok = self._apply_payload(payload, keep_draft=keep)
        if ok:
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
            # Mode switch: the controller already invalidated the session; never apply.
            self._token = None
            self.reject()

    def _invalidate_token(self) -> None:
        tok = self._token
        self._token = None
        if tok is None:
            return
        fn = getattr(self._controller, "equip_reconcile_close", None)
        if callable(fn):
            try:
                fn(str(tok.get("session_id") or ""))
            except Exception:  # noqa: BLE001
                pass

    def _disconnect_controller(self) -> None:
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
