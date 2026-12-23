"""Stage 9: «Сверить моды и ранги» — ручная сверка upgrade-рангов LedgerX.

An explicit *manual baseline* for the rank breakdown of mods and arcanes only:
rivens (unknown ``max_rank``), stacks, equipment, foundry jobs and currencies are
NOT checked here.  The dialog lists every positive ``upgrade`` ref of the LedgerX
book with its total and known/unknown rank distribution.  A selected row gets a
``max_rank+1``-spin editor (cap from the catalog ``items.max_rank``); an unknown
distribution is never prefilled with zeros — the user must explicitly choose
«Задать по рангам» or edit only the total.  The sum of the buckets must equal the
stated total; a validation error blocks applying.  Missing rankable items can be
added through the bounded RU/EN catalog search.

Applying calls the controller → ``InventoryLedger.reconcile_upgrades`` (one short
SQLite transaction); no networking or heavy work happens in the UI thread.
Optimistic concurrency: the token read at open becomes stale as soon as the book
changes.  On a conflict/DB error the draft is kept, a message is shown and the
user can refresh the token explicitly; closing or switching away from LedgerX
invalidates it.
"""
from __future__ import annotations

import time
from typing import Any, Mapping, Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QGridLayout,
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

from ..inventory.ledger import UPGRADE_RECONCILE_MAX_QTY
from . import theme
from .dialogs import _DIALOG_FULL_STYLE, _kicker, _rule

__all__ = [
    "UpgradeReconcileDialog",
    "upgrade_reconcile_status_text",
    "UPGRADE_RECONCILE_MAX_QTY",
]

_COVERAGE_TEXT = (
    "Ручная сверка только рангов модов и аркан (секция upgrade LedgerX). Ривены без "
    "известного максимального ранга, стеки, снаряжение, кузница и валюты не проверяются."
)


def upgrade_reconcile_status_text(status: Any) -> str:
    """Honest one-line coverage label for the last manual upgrade/ranks confirmation."""
    if not isinstance(status, Mapping):
        return "Моды и ранги вручную не сверялись."
    if status.get("scope") != "upgrade_ranks" or status.get("source") != "manual_reconcile":
        return "Моды и ранги вручную не сверялись."
    try:
        ts = float(status.get("confirmed_at"))
        when = time.strftime("%d.%m.%Y %H:%M", time.localtime(ts))
    except (TypeError, ValueError, OverflowError, OSError):
        return "Моды и ранги вручную не сверялись."
    try:
        checked = int(status.get("checked_count") or 0)
        changed = int(status.get("changed_count") or 0)
    except (TypeError, ValueError):
        checked, changed = 0, 0
    return (
        f"Моды и ранги сверены вручную: {when}; только upgrade-ранги (без ривенов); "
        f"стеки/оборудование/кузница/валюты не проверялись. "
        f"Проверено: {checked}, изменено: {changed}."
    )


class UpgradeReconcileDialog(QDialog):
    """«Сверить моды и ранги» — editable draft over upgrade totals and ranks."""

    _COL_NAME = 0
    _COL_CAT = 1
    _COL_MAX = 2
    _COL_TOTAL = 3
    _COL_RANKS = 4

    def __init__(self, controller: Any, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._controller = controller
        #: the single-use token from ``controller.upgrade_reconcile_open()``
        self._token: Optional[dict[str, Any]] = None
        #: ref → catalog/meta info (name, en_name, category, max_rank, rankable, …)
        self._base_meta: dict[str, dict[str, Any]] = {}
        #: ref → base state of the currently loaded token (total + ranks|None)
        self._base_state: dict[str, dict[str, Any]] = {}
        #: ref → draft row (mode, total, ranks, base_total, base_ranks, table row…)
        self._row_info: dict[str, dict[str, Any]] = {}
        #: refs explicitly added from the catalog in this draft
        self._draft_added: set[str] = set()
        self._selected_ref: Optional[str] = None
        self._rank_spins: dict[int, QSpinBox] = {}
        self._conflict = False
        self._applying = False
        self._closed = False
        self._result: Optional[dict[str, Any]] = None
        self._inv_signal: Any = None
        self.setWindowTitle("Сверить моды и ранги")
        self.setModal(True)
        self.resize(980, 760)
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
        title = QLabel(theme.caps("Сверить моды и ранги"))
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

        self._table = QTableWidget(0, 5, self)
        self._table.setObjectName("reconcileTable")
        self._table.setHorizontalHeaderLabels(
            ["Предмет", "Категория", "Макс. ранг", "Итог", "Распределение"]
        )
        self._table.verticalHeader().setVisible(False)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setShowGrid(False)
        self._table.setAlternatingRowColors(False)
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(self._COL_NAME, QHeaderView.ResizeMode.Stretch)
        for col in (self._COL_CAT, self._COL_MAX, self._COL_TOTAL, self._COL_RANKS):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self._table.setMaximumHeight(260)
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
        root.addWidget(self._table, 0)

        # ---------------------------------------------------------- selected-row editor
        self._editor_title = QLabel("Выберите строку в списке.")
        self._editor_title.setObjectName("hint")
        self._editor_title.setWordWrap(True)
        root.addWidget(self._editor_title)

        self._editor_note = QLabel("")
        self._editor_note.setObjectName("hint")
        self._editor_note.setWordWrap(True)
        root.addWidget(self._editor_note)

        self._mode_row = QWidget(self)
        mode_layout = QHBoxLayout(self._mode_row)
        mode_layout.setContentsMargins(0, 0, 0, 0)
        mode_layout.setSpacing(8)
        self._btn_mode_ranks = QPushButton("Задать по рангам")
        self._btn_mode_ranks.setObjectName("ghost")
        self._btn_mode_ranks.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_mode_ranks.clicked.connect(lambda: self._set_selected_mode("ranks"))
        mode_layout.addWidget(self._btn_mode_ranks)
        self._btn_mode_unknown = QPushButton("Распределение неизвестно")
        self._btn_mode_unknown.setObjectName("ghost")
        self._btn_mode_unknown.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_mode_unknown.clicked.connect(lambda: self._set_selected_mode("unknown"))
        mode_layout.addWidget(self._btn_mode_unknown)
        mode_layout.addStretch(1)
        root.addWidget(self._mode_row)

        self._rank_container = QWidget(self)
        self._rank_grid = QGridLayout(self._rank_container)
        self._rank_grid.setContentsMargins(0, 0, 0, 0)
        self._rank_grid.setHorizontalSpacing(8)
        self._rank_grid.setVerticalSpacing(4)
        root.addWidget(self._rank_container)

        self._total_row = QWidget(self)
        total_layout = QHBoxLayout(self._total_row)
        total_layout.setContentsMargins(0, 0, 0, 0)
        total_layout.setSpacing(8)
        total_label = QLabel("Итог (всего копий):")
        total_label.setObjectName("hint")
        total_layout.addWidget(total_label)
        self._total_spin = QSpinBox(self._total_row)
        self._total_spin.setRange(0, UPGRADE_RECONCILE_MAX_QTY)
        self._total_spin.setMinimumWidth(140)
        self._total_spin.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._total_spin.setToolTip(
            "Итог по предмету. Для известного распределения он обязан совпадать с суммой рангов; "
            "0 — удалить предмет из книги."
        )
        self._total_spin.valueChanged.connect(self._on_total_spin_changed)
        total_layout.addWidget(self._total_spin)
        total_layout.addStretch(1)
        root.addWidget(self._total_row)

        self._sum_label = QLabel("")
        self._sum_label.setObjectName("hint")
        self._sum_label.setWordWrap(True)
        root.addWidget(self._sum_label)

        self._validation_label = QLabel("")
        self._validation_label.setObjectName("hint")
        self._validation_label.setWordWrap(True)
        self._validation_label.setVisible(False)
        root.addWidget(self._validation_label)

        self._counters_label = QLabel("")
        self._counters_label.setObjectName("hint")
        self._counters_label.setWordWrap(True)
        root.addWidget(self._counters_label)

        root.addWidget(_rule(soft=True))

        self._catalog_edit = QLineEdit()
        self._catalog_edit.setObjectName("search")
        self._catalog_edit.setPlaceholderText(
            "Добавить мод или аркану: поиск по каталогу RU/EN (от 2 символов)…"
        )
        self._catalog_edit.setClearButtonEnabled(True)
        self._catalog_edit.textChanged.connect(self._on_catalog_search)
        root.addWidget(self._catalog_edit)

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
            "Явно добавить выбранный ранжируемый предмет в черновик сверки. Старое количество 0, "
            "распределение рангов неизвестно до ввода."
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
            "Перечитать LedgerX и получить новый токен. Введённые итоги и ранги сохранятся."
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
        fn = getattr(self._controller, "upgrade_reconcile_open", None)
        if not callable(fn):
            return {"ok": False, "error": "Сверка модов и рангов недоступна в этом контроллере"}
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"Не удалось открыть сверку: {type(exc).__name__}"}

    def _load_initial(self) -> None:
        self._apply_payload(self._open(), keep_draft=None)

    # ------------------------------------------------------------------ meta / rows
    @staticmethod
    def _meta_from_payload_row(row: Mapping[str, Any]) -> dict[str, Any]:
        reason = str(row.get("readonly_reason") or "")
        return {
            "name": str(row.get("name") or row.get("ref") or "Неизвестный предмет"),
            "en_name": str(row.get("en_name") or ""),
            "category": str(row.get("category") or ""),
            "max_rank": row.get("max_rank"),
            "rankable": bool(row.get("rankable")),
            "in_catalog": "Нет в каталоге" not in reason,
            "reason": reason,
        }

    @staticmethod
    def _fallback_meta(ref: str) -> dict[str, Any]:
        return {
            "name": str(ref).rsplit("/", 1)[-1].strip() or "Неизвестный предмет",
            "en_name": "",
            "category": "",
            "max_rank": None,
            "rankable": False,
            "in_catalog": False,
            "reason": "Нет в каталоге — только чтение",
        }

    @staticmethod
    def _meta_reason(meta: Mapping[str, Any], total: int) -> str:
        reason = str(meta.get("reason") or "")
        if "Слишком большое" in reason:
            reason = ""
        if reason:
            return reason
        if not meta.get("in_catalog"):
            return "Нет в каталоге — только чтение"
        if not meta.get("rankable"):
            return "Не мод/аркан — ранги вне сверки (только чтение)"
        max_rank = meta.get("max_rank")
        if isinstance(max_rank, bool) or not isinstance(max_rank, int) or max_rank <= 0:
            return "Максимальный ранг неизвестен (max_rank не задан) — вне MVP"
        if int(total) > UPGRADE_RECONCILE_MAX_QTY:
            return "Слишком большое количество — только чтение"
        return ""

    def _new_row_info(self, ref: str, base: Mapping[str, Any], *, new: bool) -> dict[str, Any]:
        meta = self._base_meta.get(ref) or self._fallback_meta(ref)
        base_total = int(base.get("total") or 0)
        base_ranks_raw = base.get("ranks")
        base_ranks: Optional[dict[int, int]] = None
        if isinstance(base_ranks_raw, Mapping):
            base_ranks = {int(rk): int(qty) for rk, qty in base_ranks_raw.items() if int(qty) > 0}
        reason = self._meta_reason(meta, base_total)
        if not reason and base_ranks:
            cap = meta.get("max_rank")
            if isinstance(cap, int) and any(rk < 0 or rk > cap for rk in base_ranks):
                # A stored bucket outside the catalog cap cannot be edited safely
                # through a 0..cap editor: keep the row read-only, never clamp it.
                reason = "Есть ранг вне диапазона 0..max_rank — только чтение"
        info: dict[str, Any] = {
            "ref": ref,
            "name": meta.get("name") or ref,
            "en_name": meta.get("en_name") or "",
            "category": meta.get("category") or "",
            "max_rank": meta.get("max_rank"),
            "editable": not reason,
            "readonly_reason": reason,
            "base_total": base_total,
            "base_ranks": None if base_ranks is None else dict(base_ranks),
            "mode": "ranks" if base_ranks is not None else "unknown",
            "total": base_total if base_ranks is None else sum(base_ranks.values()),
            "ranks": dict(base_ranks or {}),
            "new": bool(new),
            "row": -1,
        }
        return info

    def _apply_payload(self, payload: Any, keep_draft: Optional[dict[str, dict[str, Any]]]) -> bool:
        if not isinstance(payload, Mapping) or not payload.get("ok"):
            error = ""
            if isinstance(payload, Mapping):
                error = str(payload.get("error") or "")
            self._token = None
            self._show_error(error or "Сверка модов и рангов недоступна")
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
            self._base_meta[ref] = self._meta_from_payload_row(row)
        new_state: dict[str, dict[str, Any]] = {}
        for ref, raw in token_rows.items():
            ref = str(ref)
            if not isinstance(raw, Mapping):
                continue
            try:
                total = int(raw.get("total") or 0)
            except (TypeError, ValueError):
                continue
            if total <= 0:
                continue
            ranks_raw = raw.get("ranks")
            ranks: Optional[dict[int, int]] = None
            if isinstance(ranks_raw, Mapping):
                ranks = {}
                for rk, qty in ranks_raw.items():
                    try:
                        rk_i, qty_i = int(rk), int(qty)
                    except (TypeError, ValueError):
                        continue
                    if rk_i >= 0 and qty_i > 0:
                        ranks[rk_i] = qty_i
            new_state[ref] = {"total": total, "ranks": ranks}
        for ref in new_state:
            if ref not in self._base_meta:
                self._base_meta[ref] = self._fallback_meta(ref)

        old_state = self._base_state
        old_added = set(self._draft_added)
        keep = dict(keep_draft or {})
        state: dict[str, dict[str, Any]] = {k: dict(v) for k, v in new_state.items()}
        added: set[str] = set()
        # Draft rows whose ref disappeared from the new token: keep them only when
        # the user actually changed them (or explicitly added them) — as a new row.
        for ref, draft in keep.items():
            if ref in state:
                continue
            old_info = self._row_info.get(ref)
            was_added = ref in old_added
            changed = old_info is not None and self._row_target(old_info) is not None
            if not was_added and not changed:
                continue
            state[ref] = {"total": 0, "ranks": None}
            added.add(ref)
            if ref not in self._base_meta:
                if old_info is not None:
                    self._base_meta[ref] = {
                        "name": old_info.get("name") or ref,
                        "en_name": old_info.get("en_name") or "",
                        "category": old_info.get("category") or "",
                        "max_rank": old_info.get("max_rank"),
                        "rankable": bool(old_info.get("editable")) or old_info.get("max_rank") is not None,
                        "in_catalog": True,
                        "reason": "",
                    }
                else:
                    self._base_meta[ref] = self._fallback_meta(ref)
        self._base_state = state
        self._draft_added = added
        self._row_info = {}
        for ref, base in state.items():
            self._row_info[ref] = self._new_row_info(ref, base, new=ref in added)
        # Re-apply every editable draft (mode, total, rank bucket values).
        for ref, draft in keep.items():
            info = self._row_info.get(ref)
            if info is None or not info.get("editable") or not isinstance(draft, Mapping):
                continue
            mode = str(draft.get("mode") or "unknown")
            if mode not in ("unknown", "ranks"):
                mode = "unknown"
            info["mode"] = mode
            try:
                total = int(draft.get("total") or 0)
            except (TypeError, ValueError):
                total = info["total"]
            info["total"] = max(0, min(UPGRADE_RECONCILE_MAX_QTY, total))
            ranks_raw = draft.get("ranks")
            if isinstance(ranks_raw, Mapping):
                max_rank = info.get("max_rank")
                cap = int(max_rank) if isinstance(max_rank, int) and max_rank > 0 else 0
                clean: dict[int, int] = {}
                for rk, qty in ranks_raw.items():
                    try:
                        rk_i, qty_i = int(rk), int(qty)
                    except (TypeError, ValueError):
                        continue
                    if 0 <= rk_i <= cap and qty_i > 0:
                        clean[rk_i] = qty_i
                info["ranks"] = clean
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
        tip = ref
        if info.get("en_name") and info.get("en_name") != info.get("name"):
            tip += f" · {info['en_name']}"
        name_item.setToolTip(tip)
        self._table.setItem(row, self._COL_NAME, name_item)
        cat_item = QTableWidgetItem(str(info.get("category") or "—"))
        self._table.setItem(row, self._COL_CAT, cat_item)
        mr = info.get("max_rank")
        max_text = str(mr) if isinstance(mr, int) and not isinstance(mr, bool) else "неизвестен"
        self._table.setItem(row, self._COL_MAX, QTableWidgetItem(max_text))
        self._table.setItem(row, self._COL_TOTAL, QTableWidgetItem(""))
        self._table.setItem(row, self._COL_RANKS, QTableWidgetItem(""))
        self._table.setRowHeight(row, 28)
        self._refresh_table_row(ref)

    def _refresh_table_row(self, ref: str) -> None:
        info = self._row_info.get(ref)
        if info is None or int(info.get("row", -1)) < 0:
            return
        row = int(info["row"])
        total_item = self._table.item(row, self._COL_TOTAL)
        if total_item is not None:
            total_item.setText(str(info.get("total") if info.get("editable") else info.get("base_total")))
        ranks_item = self._table.item(row, self._COL_RANKS)
        if ranks_item is None:
            return
        if info.get("editable") and info.get("mode") == "ranks":
            ranks = info.get("ranks") or {}
            positive = {int(k): int(v) for k, v in ranks.items() if int(v) > 0}
            if positive:
                ranks_item.setText(", ".join(f"{rk}×{q}" for rk, q in sorted(positive.items())))
            else:
                ranks_item.setText("все ранги 0")
            ranks_item.setForeground(QColor(theme.TEXT))
            return
        base_ranks = info.get("base_ranks")
        if info.get("editable") and info.get("mode") == "unknown":
            ranks_item.setText("неизвестно")
            ranks_item.setForeground(QColor(theme.TEXT_DIM))
        elif isinstance(base_ranks, Mapping) and base_ranks:
            ranks_item.setText(
                ", ".join(f"{int(rk)}×{int(q)}" for rk, q in sorted(base_ranks.items()))
            )
            ranks_item.setForeground(QColor(theme.TEXT))
        else:
            ranks_item.setText("неизвестно")
            ranks_item.setForeground(QColor(theme.TEXT_DIM))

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
            self._mode_row.setVisible(False)
            self._rank_container.setVisible(False)
            self._total_row.setVisible(False)
            self._sum_label.setVisible(False)
            self._validation_label.setVisible(False)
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
        self._mode_row.setVisible(editable)
        self._btn_mode_ranks.setEnabled(editable and info.get("mode") != "ranks")
        self._btn_mode_unknown.setEnabled(editable and info.get("mode") != "unknown")
        self._clear_rank_spins()
        if not editable:
            self._editor_note.setText(str(info.get("readonly_reason") or "Только чтение"))
            self._rank_container.setVisible(False)
            self._total_row.setVisible(False)
            self._sum_label.setVisible(False)
            self._validation_label.setVisible(False)
            return
        if info.get("mode") == "ranks":
            cap = int(info.get("max_rank") or 0)
            ranks = info.get("ranks") or {}
            for rank in range(cap + 1):
                # The catalog cap limits the RANK index (0..max_rank), not the number
                # of copies: several copies of the same rank are normal (0..MAX).
                spin = QSpinBox(self._rank_container)
                spin.setRange(0, UPGRADE_RECONCILE_MAX_QTY)
                spin.blockSignals(True)
                spin.setValue(
                    max(0, min(UPGRADE_RECONCILE_MAX_QTY, int(ranks.get(rank, 0) or 0)))
                )
                spin.blockSignals(False)
                spin.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                spin.setMinimumWidth(96)
                spin.setToolTip(f"Количество копий ранга {rank} (0..{UPGRADE_RECONCILE_MAX_QTY})")
                spin.valueChanged.connect(lambda value, r=rank, rf=ref: self._on_rank_spin_changed(rf, r, value))
                label = QLabel(f"Ранг {rank}")
                label.setObjectName("hint")
                col = rank % 4
                line = rank // 4
                self._rank_grid.addWidget(label, line, col * 2)
                self._rank_grid.addWidget(spin, line, col * 2 + 1)
                self._rank_spins[rank] = spin
            self._editor_note.setText(
                "Распределение известно. Сумма количеств по рангам должна совпадать с итогом; "
                "все нули — удалить предмет."
            )
            self._rank_container.setVisible(True)
            self._sum_label.setVisible(True)
        else:
            self._editor_note.setText(
                "Распределение неизвестно — ранги НЕ заданы (не ноль). Измените только итог "
                "или нажмите «Задать по рангам», чтобы ввести копии по рангам."
            )
            self._rank_container.setVisible(False)
            self._sum_label.setVisible(False)
        self._total_row.setVisible(True)
        self._total_spin.blockSignals(True)
        self._total_spin.setValue(max(0, min(UPGRADE_RECONCILE_MAX_QTY, int(info.get("total") or 0))))
        self._total_spin.blockSignals(False)
        self._update_editor_validation()

    def _clear_rank_spins(self) -> None:
        self._rank_spins = {}
        layout = self._rank_grid
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

    def _set_selected_mode(self, mode: str) -> None:
        ref = self._selected_ref
        info = self._row_info.get(ref or "")
        if info is None or not info.get("editable"):
            return
        if mode not in ("ranks", "unknown") or info.get("mode") == mode:
            return
        if mode == "ranks" and not info.get("ranks"):
            info["ranks"] = {}
        info["mode"] = mode
        self._select_ref(ref)
        self._refresh_table_row(str(ref))
        self._update_counters()

    def _on_rank_spin_changed(self, ref: str, rank: int, value: int) -> None:
        info = self._row_info.get(ref)
        if info is None or not info.get("editable") or info.get("mode") != "ranks":
            return
        info["ranks"][rank] = int(value)
        self._refresh_table_row(ref)
        self._update_editor_validation()
        self._clear_validation_banner()
        self._update_counters()

    def _on_total_spin_changed(self, value: int) -> None:
        ref = self._selected_ref
        info = self._row_info.get(ref or "")
        if info is None or not info.get("editable"):
            return
        info["total"] = int(value)
        self._refresh_table_row(str(ref))
        self._update_editor_validation()
        self._clear_validation_banner()
        self._update_counters()

    def _row_error(self, info: Mapping[str, Any]) -> str:
        if not info.get("editable"):
            return ""
        if info.get("mode") != "ranks":
            return ""
        total = int(info.get("total") or 0)
        ranks = info.get("ranks") or {}
        cap = int(info.get("max_rank") or 0)
        unexpected = [rk for rk in ranks if not (0 <= int(rk) <= cap)]
        if unexpected:
            return f"Ранг {unexpected[0]} вне диапазона 0..{cap}."
        rank_sum = sum(int(v) for v in ranks.values())
        if rank_sum != total:
            return (
                f"Сумма по рангам {rank_sum} не равна итогу {total}. "
                "Исправьте итог или количества по рангам."
            )
        return ""

    def _clear_validation_banner(self) -> None:
        """A local validation message disappears once the user edits a value.

        Controller errors (conflict/DB) stay visible until the explicit refresh.
        """
        if self._conflict or self._token is None or self._error_label.isHidden():
            return
        self._show_error("")

    def _all_errors(self) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        for ref, info in self._row_info.items():
            error = self._row_error(info)
            if error:
                out.append((ref, error))
        return out

    def _update_editor_validation(self) -> None:
        ref = self._selected_ref
        info = self._row_info.get(ref or "")
        error = self._row_error(info) if info is not None else ""
        self._validation_label.setText(error)
        self._validation_label.setVisible(bool(error))
        if error:
            self._validation_label.setStyleSheet(
                f"color: {theme.RED}; font-family: {theme.STACK_BODY}; font-size: 12px;"
                " background: transparent;"
            )
        if info is not None and info.get("editable") and info.get("mode") == "ranks":
            rank_sum = sum(int(v) for v in (info.get("ranks") or {}).values())
            total = int(info.get("total") or 0)
            mark = "совпадает с итогом" if rank_sum == total else "НЕ совпадает с итогом"
            self._sum_label.setText(
                f"Сумма по рангам: {rank_sum} · Итог: {total} — {mark}."
            )

    # ------------------------------------------------------------------ targets / counters
    def _row_target(self, info: Mapping[str, Any]) -> Optional[dict[str, Any]]:
        """Target for one draft row, or None when it does not change the book."""
        if not info.get("editable"):
            return None
        base_total = int(info.get("base_total") or 0)
        base_ranks = info.get("base_ranks")
        total = int(info.get("total") or 0)
        if info.get("mode") == "unknown":
            if base_ranks is None and total == base_total:
                return None
            return {"total": total, "ranks": None}
        ranks = {
            int(rk): int(qty)
            for rk, qty in (info.get("ranks") or {}).items()
            if int(qty) > 0
        }
        if base_ranks is not None and total == base_total:
            base_positive = {int(rk): int(q) for rk, q in base_ranks.items() if int(q) > 0}
            if base_positive == ranks:
                return None
        if base_ranks is None and base_total == 0 and total == 0 and not ranks:
            return None
        return {"total": total, "ranks": ranks}

    def _targets(self) -> dict[str, dict[str, Any]]:
        targets: dict[str, dict[str, Any]] = {}
        for ref, info in self._row_info.items():
            target = self._row_target(info)
            if target is not None:
                targets[str(ref)] = target
        return targets

    def _draft_snapshot(self) -> dict[str, dict[str, Any]]:
        keep: dict[str, dict[str, Any]] = {}
        for ref, info in self._row_info.items():
            keep[str(ref)] = {
                "mode": info.get("mode") or "unknown",
                "total": int(info.get("total") or 0),
                "ranks": dict(info.get("ranks") or {}),
            }
        return keep

    def _update_counters(self) -> None:
        try:
            in_book = len((self._token or {}).get("rows") or {})
        except Exception:  # noqa: BLE001
            in_book = 0
        changed = len(self._targets())
        conflict = "да — учёт изменился" if self._conflict else "нет"
        self._counters_label.setText(
            f"Проверено в книге: {in_book} · Изменено: {changed} · "
            f"Новых: {len(self._draft_added)} · Конфликт: {conflict}"
        )

    # ------------------------------------------------------------------ filter / catalog search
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
        if len(query) < 2:
            self._catalog_list.setVisible(False)
            self._catalog_hint.setText(
                "Введите минимум 2 символа для поиска по каталогу (RU/EN)." if query else ""
            )
            self._catalog_hint.setVisible(bool(query))
            return
        fn = getattr(self._controller, "upgrade_reconcile_search", None)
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
            mr = r.get("max_rank")
            if not ref or isinstance(mr, bool) or not isinstance(mr, int) or mr <= 0:
                continue  # never offer an item without a real rank cap
            name = str(r.get("name") or r.get("en_name") or ref)
            en = str(r.get("en_name") or "")
            cat = str(r.get("category") or "")
            label = name
            if en and en != name:
                label += f" / {en}"
            label += f" — {cat or '—'} · макс. ранг {mr}"
            item = QListWidgetItem(label)
            item.setToolTip(ref)
            item.setData(
                Qt.ItemDataRole.UserRole,
                {"ref": ref, "name": name, "en_name": en, "category": cat, "max_rank": mr},
            )
            self._catalog_list.addItem(item)
        self._catalog_list.setVisible(bool(results))
        self._catalog_hint.setText(
            "Выберите мод или аркану и нажмите «Добавить в сверку»."
            if results
            else "Ничего не найдено (только моды и арканы с известным макс. рангом)."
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
            row = int(existing.get("row", -1))
            if row >= 0:
                self._table.selectRow(row)
                self._table.scrollToItem(self._table.item(row, self._COL_NAME))
            return
        mr = data.get("max_rank")
        if isinstance(mr, bool) or not isinstance(mr, int) or mr <= 0:
            return
        self._base_meta[ref] = {
            "name": str(data.get("name") or ref),
            "en_name": str(data.get("en_name") or ""),
            "category": str(data.get("category") or ""),
            "max_rank": int(mr),
            "rankable": True,
            "in_catalog": True,
            "reason": "",
        }
        self._draft_added.add(ref)
        self._row_info[ref] = self._new_row_info(ref, {"total": 0, "ranks": None}, new=True)
        self._append_table_row(ref)
        self._apply_filter()
        self._select_ref(ref)
        self._update_counters()
        info = self._row_info.get(ref)
        if info is not None:
            try:
                self._total_spin.setFocus()
                self._total_spin.selectAll()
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
        fn = getattr(self._controller, "upgrade_reconcile_commit", None)
        if not callable(fn):
            self._conflict = False
            self._show_error("Сверка модов и рангов недоступна в этом контроллере")
            return
        errors = self._all_errors()
        if errors:
            ref, error = errors[0]
            self._show_error(f"Проверьте строки перед применением: {error}")
            self._validation_label.setText(error)
            self._validation_label.setVisible(True)
            self._update_counters()
            return  # nothing is sent: the token stays valid for corrections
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
            self._validation_label.setVisible(False)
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
        fn = getattr(self._controller, "upgrade_reconcile_close", None)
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
