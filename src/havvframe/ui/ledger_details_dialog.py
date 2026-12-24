"""Stage 14: read-only LedgerX data dialog (operations, foundry jobs, instances).

The dialog only reads ``controller.ledger_details()``: typed operations (newest
first, at most 200), per-order foundry jobs and per-instance equipment rows.
Nothing here edits the ledger: every cell is read-only and no record/claim/set
method is called.  Data is loaded on open, by «Обновить» and (coalesced through
``QTimer.singleShot``) by ``inventory_changed`` while the dialog is visible.
Switching the inventory source away from LedgerX closes it immediately.
"""
from __future__ import annotations

import math
import time
import weakref
from typing import Any, Mapping, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .dialogs import _DIALOG_FULL_STYLE, _kicker, _rule

__all__ = ["LedgerDetailsDialog"]

_HINT_TEXT = (
    "Только чтение: операции (до 200 последних), заказы кузницы и экземпляры "
    "оборудования LedgerX. completion_ms = 0 — время неизвестно, ready — справочно."
)
_OPERATIONS_HEADERS = ["ID", "Время", "Тип", "Вход", "Выход", "Валюты", "Заметка"]
_JOBS_HEADERS = [
    "Заказ", "Чертеж", "item_id", "item_id известен", "Статус",
    "completion_ms", "Готов (справочно)",
]
_INSTANCES_HEADERS = [
    "game_ref", "instance_id", "Секция", "XP", "Источник",
    "Первое появление", "Последнее появление",
]
_OPERATIONS_EMPTY = "Типизированных операций LedgerX пока нет."
_JOBS_EMPTY = "Заказов кузницы LedgerX пока нет."
_INSTANCES_EMPTY = "Экземпляров оборудования LedgerX пока нет."

_TABLE_STYLE = (
    f"QTableWidget {{ background: {theme.BG_INPUT}; color: {theme.TEXT};"
    f" border: 1px solid {theme.BORDER}; gridline-color: {theme.BORDER_SOFT};"
    f" font-family: {theme.STACK_BODY}; font-size: 12px; }}"
    f"QHeaderView::section {{ background: {theme.BG_INPUT}; color: {theme.TEXT_DIM};"
    f" border: 0; border-bottom: 1px solid {theme.BORDER}; padding: 4px 6px;"
    f" font-family: {theme.STACK_CAPS}; font-size: 10px; letter-spacing: 1px; }}"
    f"QTableWidget::item {{ padding: 2px 6px; }}"
)
_TABS_STYLE = (
    f"QTabWidget::pane {{ border: 1px solid {theme.BORDER};"
    f" background: {theme.BG_PANEL}; top: -1px; }}"
    f"QTabBar::tab {{ background: transparent; color: {theme.TEXT_DIM};"
    f" padding: 6px 14px; border: 0; border-bottom: 2px solid transparent;"
    f" font-family: {theme.STACK_CAPS}; font-size: 11px; letter-spacing: 1px; }}"
    f"QTabBar::tab:selected {{ color: {theme.TEXT}; border-bottom: 2px solid {theme.GOLD}; }}"
    f"QTabBar::tab:hover {{ color: {theme.TEXT}; }}"
)


def _as_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _fmt_ts(ts: Any) -> str:
    try:
        value = float(ts)
    except (TypeError, ValueError, OverflowError):
        return "—"
    if not math.isfinite(value) or value <= 0:
        return "—"
    try:
        return time.strftime("%d.%m.%Y %H:%M:%S", time.localtime(value))
    except (OverflowError, OSError, ValueError):
        return "—"


def _signed_number(value: Any) -> str:
    number = _as_int(value)
    if number > 0:
        return "+" + theme.fmt_int(number)
    if number < 0:
        return "−" + theme.fmt_int(-number)
    return "0"


def _currencies_text(operation: Mapping[str, Any]) -> str:
    parts: list[str] = []
    for key, label in (
        ("platinum", "платина"),
        ("credits", "кредиты"),
        ("ducats", "дукаты"),
        ("endo", "эндо"),
    ):
        if _as_int(operation.get(key)) != 0:
            parts.append(f"{label} {_signed_number(operation.get(key))}")
    return "; ".join(parts) if parts else "—"


def _lines_text(lines: Any) -> str:
    if not isinstance(lines, (list, tuple)) or not lines:
        return "—"
    parts: list[str] = []
    for line in lines:
        if isinstance(line, Mapping):
            section = str(line.get("section") or "")
            ref = str(line.get("ref") or "")
            qty = _as_int(line.get("qty"))
            text = f"{section}: {ref} ×{qty}" if section else f"{ref} ×{qty}"
            rank = line.get("rank")
            if rank is not None:
                text += f" r{_as_int(rank)}"
            parts.append(text)
        else:
            parts.append(str(line))
    return "; ".join(parts) if parts else "—"


def _completion_text(completion_ms: Any) -> str:
    value = _as_int(completion_ms)
    if value <= 0:
        return "неизвестно"
    when = _fmt_ts(value / 1000.0)
    return f"{when} ({value} мс)" if when != "—" else f"{value} мс"


def _read_only_item(text: Any, tooltip: Any = None) -> QTableWidgetItem:
    item = QTableWidgetItem(str(text))
    item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
    if tooltip:
        item.setToolTip(str(tooltip))
    return item


class LedgerDetailsDialog(QDialog):
    """Three read-only tables over ``controller.ledger_details()``."""

    def __init__(self, controller: Any, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._controller = controller
        self._closed = False
        self._refresh_scheduled = False
        self._inv_signal: Any = None
        self.setWindowTitle("Данные LedgerX")
        self.setModal(True)
        self.resize(1060, 700)
        self.setMinimumSize(760, 480)
        self.setStyleSheet(_DIALOG_FULL_STYLE + _TABS_STYLE)
        self._build()
        try:
            sig = getattr(controller, "inventory_changed", None)
            if sig is not None:
                sig.connect(self._on_inventory_changed)
                self._inv_signal = sig
        except Exception:  # noqa: BLE001 - fake controllers may lack the signal
            self._inv_signal = None
        self.refresh()

    # ------------------------------------------------------------------ build
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(8)

        root.addWidget(_kicker("LedgerX"))
        title = QLabel(theme.caps("Данные LedgerX"))
        title.setObjectName("dialogTitle")
        root.addWidget(title)
        hint = QLabel(_HINT_TEXT)
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        root.addWidget(hint)
        root.addWidget(_rule(soft=True))

        self._tabs = QTabWidget(self)
        self._tabs.setObjectName("ledgerDetailsTabs")
        self._operations_table, self._operations_empty = self._add_table_tab(
            "Операции", _OPERATIONS_HEADERS, _OPERATIONS_EMPTY, stretch_column=6
        )
        self._jobs_table, self._jobs_empty = self._add_table_tab(
            "Кузница", _JOBS_HEADERS, _JOBS_EMPTY, stretch_column=1
        )
        self._instances_table, self._instances_empty = self._add_table_tab(
            "Оборудование", _INSTANCES_HEADERS, _INSTANCES_EMPTY, stretch_column=0
        )
        root.addWidget(self._tabs, 1)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch(1)
        self._btn_refresh = QPushButton("Обновить")
        self._btn_refresh.setObjectName("secondary")
        self._btn_refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_refresh.clicked.connect(self.refresh)
        buttons.addWidget(self._btn_refresh)
        self._btn_close = QPushButton("Закрыть")
        self._btn_close.setObjectName("ghost")
        self._btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_close.clicked.connect(self.reject)
        buttons.addWidget(self._btn_close)
        root.addLayout(buttons)

    def _add_table_tab(
        self,
        title: str,
        headers: list[str],
        empty_text: str,
        *,
        stretch_column: int,
    ) -> tuple[QTableWidget, QLabel]:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        table = QTableWidget(0, len(headers), page)
        table.setObjectName("ledgerDetailsTable")
        table.setHorizontalHeaderLabels(headers)
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setShowGrid(False)
        table.setAlternatingRowColors(False)
        table.setSortingEnabled(False)
        table.setWordWrap(False)
        table.setStyleSheet(_TABLE_STYLE)
        header = table.horizontalHeader()
        header.setHighlightSections(False)
        for column in range(len(headers)):
            mode = (
                QHeaderView.ResizeMode.Stretch
                if column == stretch_column
                else QHeaderView.ResizeMode.ResizeToContents
            )
            header.setSectionResizeMode(column, mode)

        empty = QLabel(empty_text, page)
        empty.setObjectName("hint")
        empty.setWordWrap(True)
        empty.setAlignment(Qt.AlignmentFlag.AlignCenter)

        layout.addWidget(table, 1)
        layout.addWidget(empty)
        self._tabs.addTab(page, title)
        return table, empty

    # ------------------------------------------------------------------ data / fill
    def _read_details(self) -> Mapping[str, Any]:
        fn = getattr(self._controller, "ledger_details", None)
        if not callable(fn):
            return {}
        try:
            data = fn()
        except Exception:  # noqa: BLE001
            return {}
        return data if isinstance(data, Mapping) else {}

    @staticmethod
    def _rows(data: Mapping[str, Any], key: str) -> list[Mapping[str, Any]]:
        raw = data.get(key)
        if not isinstance(raw, (list, tuple)):
            return []
        return [row for row in raw if isinstance(row, Mapping)]

    def refresh(self) -> None:
        """Re-read all three ledger blocks (only ever called from UI events)."""
        if self._closed:
            return
        data = self._read_details()
        self._fill_operations(self._rows(data, "operations"))
        self._fill_jobs(self._rows(data, "jobs"))
        self._fill_instances(self._rows(data, "instances"))

    @staticmethod
    def _set_row(table: QTableWidget, row: int, cells: list[Any]) -> None:
        table.insertRow(row)
        for column, cell in enumerate(cells):
            if isinstance(cell, tuple):
                text, tooltip = cell
            else:
                text, tooltip = cell, None
            table.setItem(row, column, _read_only_item(text, tooltip))

    def _fill_operations(self, operations: list[Mapping[str, Any]]) -> None:
        table = self._operations_table
        table.setRowCount(0)
        for operation in operations:
            op_id = operation.get("id")
            self._set_row(table, table.rowCount(), [
                "—" if op_id is None else op_id,
                _fmt_ts(operation.get("ts")),
                str(operation.get("kind") or ""),
                _lines_text(operation.get("inputs")),
                _lines_text(operation.get("outputs")),
                _currencies_text(operation),
                str(operation.get("note") or ""),
            ])
        table.setVisible(bool(operations))
        self._operations_empty.setVisible(not operations)

    def _fill_jobs(self, jobs: list[Mapping[str, Any]]) -> None:
        table = self._jobs_table
        table.setRowCount(0)
        for job in jobs:
            completion = job.get("completion_ms")
            self._set_row(table, table.rowCount(), [
                str(job.get("job_id") or ""),
                str(job.get("blueprint_ref") or ""),
                str(job.get("item_id") or "") or "—",
                "да" if bool(job.get("item_id_known")) else "нет",
                str(job.get("status") or ""),
                _completion_text(completion),
                "да" if bool(job.get("ready")) else "нет",
            ])
        table.setVisible(bool(jobs))
        self._jobs_empty.setVisible(not jobs)

    def _fill_instances(self, instances: list[Mapping[str, Any]]) -> None:
        table = self._instances_table
        table.setRowCount(0)
        for instance in instances:
            self._set_row(table, table.rowCount(), [
                str(instance.get("game_ref") or ""),
                str(instance.get("instance_id") or ""),
                str(instance.get("section") or ""),
                theme.fmt_int(instance.get("xp")),
                str(instance.get("source") or ""),
                _fmt_ts(instance.get("first_seen")),
                _fmt_ts(instance.get("last_seen")),
            ])
        table.setVisible(bool(instances))
        self._instances_empty.setVisible(not instances)

    # ------------------------------------------------------------------ lifecycle
    def _on_inventory_changed(self, *_args: Any) -> None:
        if self._closed:
            return
        mode_fn = getattr(self._controller, "inventory_mode", None)
        try:
            mode = str(mode_fn() if callable(mode_fn) else "ledgerx")
        except Exception:  # noqa: BLE001
            mode = "ledgerx"
        if mode != "ledgerx":
            self.reject()
            return
        try:
            visible = self.isVisible()
        except RuntimeError:
            return
        if not visible:
            return
        self._schedule_refresh()

    def _schedule_refresh(self) -> None:
        """Coalesce bursts of ``inventory_changed`` into one zero-delay refresh."""
        if self._closed or self._refresh_scheduled:
            return
        self._refresh_scheduled = True
        ref = weakref.ref(self)

        def _run() -> None:
            dialog = ref()
            if dialog is not None:
                dialog._run_scheduled_refresh()

        QTimer.singleShot(0, _run)

    def _run_scheduled_refresh(self) -> None:
        self._refresh_scheduled = False
        if self._closed:
            return
        self.refresh()

    def _cleanup(self) -> None:
        if self._closed:
            return
        self._closed = True
        sig = self._inv_signal
        self._inv_signal = None
        if sig is not None:
            try:
                sig.disconnect(self._on_inventory_changed)
            except Exception:  # noqa: BLE001 - already disconnected / deleted
                pass

    def done(self, result: int) -> None:  # noqa: N802 - Qt API
        self._cleanup()
        super().done(result)

    def closeEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        self._cleanup()
        super().closeEvent(event)
