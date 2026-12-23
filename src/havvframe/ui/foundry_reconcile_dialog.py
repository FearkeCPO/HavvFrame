"""Stage 12: «Сверить кузницу» — ручная сверка секции ``pending`` LedgerX.

A manual baseline for the aggregated foundry orders per blueprint reference only.
LedgerX stores a count (``pending_count``) and one optional completion timestamp
(``pending``, epoch milliseconds, 0 = unknown); there are NO job ids / ItemIds and
no ingredients/results, so this dialog can only mark which blueprints are busy in
the foundry — it never starts or finishes a craft.  For more than one order on a
blueprint the completion is always shown as unknown (one timestamp cannot describe
several independent jobs).

The master list shows every row of the token (name/category from ``items`` with a
basename fallback, order count and completion).  A single editor edits the selected
row: a ``QSpinBox`` for the count (0 removes the row) and — only for a single order
— an optional «осталось минут» field (0/empty = unknown; converted to
``now + minutes * 60_000`` at commit, and only sent when the user actually edited
it, so an untouched known completion is preserved verbatim).  Missing blueprints
are found through a narrow RU/EN blueprint search limited to ``recipe_products``
and added explicitly with «Добавить в сверку» (count 1, completion unknown).

Optimistic concurrency: the token read at open becomes stale as soon as the book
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

from ..inventory.ledger import (
    FOUNDRY_RECONCILE_MAX_COMPLETION_MS,
    FOUNDRY_RECONCILE_MAX_COUNT,
)
from . import theme
from .dialogs import _DIALOG_FULL_STYLE, _kicker, _rule

__all__ = [
    "FoundryReconcileDialog",
    "foundry_reconcile_status_text",
    "FOUNDRY_RECONCILE_MAX_COUNT",
    "FOUNDRY_RECONCILE_MAX_COMPLETION_MS",
]

_COVERAGE_TEXT = (
    "Ручная сверка только секции кузницы LedgerX: агрегированные заказы по чертежам — "
    "число заказов и (только для одного заказа) необязательное время готовности. Для "
    "нескольких заказов время неизвестно. Без job-id/ItemId: состав, ингредиенты и "
    "результаты, снаряжение, ранги и валюты не проверяются. Снимок AlecaFrame/seed "
    "полностью заменяет pending и может перекрыть ручную сверку."
)

_WARNING_TEXT = (
    "Сверка не запускает и не завершает крафт; она только отмечает занятые чертежи "
    "в кузнице. Ингредиенты/результаты и job-id не проверяются"
)

_MINUTES_MAX = 2_147_483_647


def _now_ms() -> int:
    return int(time.time() * 1000)


def _fmt_ms(value: Any) -> str:
    try:
        ts = float(value) / 1000.0
    except (TypeError, ValueError):
        return ""
    if ts <= 0:
        return ""
    try:
        return time.strftime("%d.%m.%Y %H:%M", time.localtime(ts))
    except (OverflowError, OSError, ValueError):
        return ""


def _completion_display(count: int, completion_ms: int, now_ms: int) -> str:
    """Honest completion label for one row (count > 1 is always unknown).

    A broken pair with a non-positive count but a stored completion is shown as
    stored (never «—»): hiding it made the dialog silently delete real data.
    """
    if count > 1:
        return "неизвестно — несколько заказов"
    try:
        completion = int(completion_ms or 0)
    except (TypeError, ValueError, OverflowError):
        return "неизвестно"
    if count <= 0:
        if completion > 0:
            when = _fmt_ms(completion)
            return f"сохранено при 0 заказов: {when or completion}"
        if completion < 0:
            return f"некорректное значение ({completion})"
        return "—"
    if completion < 0:
        return f"некорректное значение ({completion})"
    if completion <= 0:
        return "неизвестно"
    when = _fmt_ms(completion)
    if completion <= now_ms:
        return f"готов · {when}" if when else "готов"
    return f"{when} (осталось ~{max(1, (completion - now_ms + 59_999) // 60_000)} мин)"


def foundry_reconcile_status_text(status: Any) -> str:
    """Honest one-line coverage label for the last manual foundry confirmation."""
    if not isinstance(status, Mapping):
        return "Кузница вручную не сверялась."
    if status.get("scope") != "foundry_pending" or status.get("source") != "manual_reconcile":
        return "Кузница вручную не сверялась."
    try:
        ts = float(status.get("confirmed_at"))
        when = time.strftime("%d.%m.%Y %H:%M", time.localtime(ts))
    except (TypeError, ValueError, OverflowError, OSError):
        return "Кузница вручную не сверялась."
    try:
        checked = int(status.get("checked_count") or 0)
        changed = int(status.get("changed_count") or 0)
    except (TypeError, ValueError):
        checked, changed = 0, 0
    return (
        f"Кузница сверена вручную: {when}; только заказы по чертежам (число заказов и "
        f"необязательное время готовности только для одного заказа; без job-id/ItemId); "
        f"состав/ингредиенты/результаты, снаряжение, ранги и валюты не проверялись; "
        f"снимок может заменить. Проверено: {checked}, изменено: {changed}."
    )


class FoundryReconcileDialog(QDialog):
    """«Сверить кузницу» — editable draft over the foundry pending sections."""

    _COL_NAME = 0
    _COL_CAT = 1
    _COL_COUNT = 2
    _COL_WHEN = 3
    _COL_AFTER = 4

    def __init__(self, controller: Any, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._controller = controller
        #: the single-use token from ``controller.foundry_reconcile_open()``
        self._token: Optional[dict[str, Any]] = None
        #: ref → catalog meta (name, en_name, category), kept across refreshes
        self._base_meta: dict[str, dict[str, Any]] = {}
        #: ref → draft row (base/target counts, base completion, time edit state…)
        self._row_info: dict[str, dict[str, Any]] = {}
        #: refs explicitly added through the blueprint search in this draft
        self._draft_added: set[str] = set()
        self._selected_ref: Optional[str] = None
        self._conflict = False
        self._applying = False
        self._closed = False
        self._result: Optional[dict[str, Any]] = None
        self._inv_signal: Any = None
        self.setWindowTitle("Сверить кузницу")
        self.setModal(True)
        self.resize(960, 720)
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
        title = QLabel(theme.caps("Сверить кузницу"))
        title.setObjectName("dialogTitle")
        root.addWidget(title)
        coverage = QLabel(_COVERAGE_TEXT)
        coverage.setObjectName("hint")
        coverage.setWordWrap(True)
        root.addWidget(coverage)
        warning = QLabel(_WARNING_TEXT)
        warning.setObjectName("hint")
        warning.setWordWrap(True)
        warning.setStyleSheet(
            f"color: {theme.AMBER}; font-family: {theme.STACK_BODY}; font-size: 12px;"
            " background: transparent;"
        )
        self._warning_label = warning
        root.addWidget(warning)

        self._filter_edit = QLineEdit()
        self._filter_edit.setObjectName("search")
        self._filter_edit.setPlaceholderText(
            "Поиск по строкам кузницы: название, чертёж, категория…"
        )
        self._filter_edit.setClearButtonEnabled(True)
        self._filter_edit.textChanged.connect(self._apply_filter)
        root.addWidget(self._filter_edit)

        self._table = QTableWidget(0, 5, self)
        self._table.setObjectName("reconcileTable")
        self._table.setHorizontalHeaderLabels(
            ["Чертёж", "Категория", "Заказов", "Готовность", "Станет"]
        )
        self._table.verticalHeader().setVisible(False)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setShowGrid(False)
        self._table.setAlternatingRowColors(False)
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(self._COL_NAME, QHeaderView.ResizeMode.Stretch)
        for col in (self._COL_CAT, self._COL_COUNT, self._COL_WHEN, self._COL_AFTER):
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
        count_label = QLabel("Заказов по чертежу:")
        count_label.setObjectName("hint")
        editor_layout.addWidget(count_label)
        self._count_spin = QSpinBox(self._editor_row)
        self._count_spin.setRange(0, FOUNDRY_RECONCILE_MAX_COUNT)
        self._count_spin.setMinimumWidth(120)
        self._count_spin.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._count_spin.setToolTip(
            "Итоговое число заказов по чертежу; 0 — удалить строку из кузницы."
        )
        self._count_spin.valueChanged.connect(self._on_count_changed)
        editor_layout.addWidget(self._count_spin)
        editor_layout.addSpacing(12)
        time_label = QLabel("Осталось минут:")
        time_label.setObjectName("hint")
        editor_layout.addWidget(time_label)
        self._time_spin = QSpinBox(self._editor_row)
        self._time_spin.setRange(0, _MINUTES_MAX)
        self._time_spin.setMinimumWidth(140)
        self._time_spin.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._time_spin.setSpecialValueText("неизвестно")
        self._time_spin.setToolTip(
            "Только для одного заказа. 0/пусто = время неизвестно. При изменении поля "
            "абсолютное время = «сейчас» + минуты на момент «Применить»; прошедшее "
            "время допустимо (готов, но не забран). Для нескольких заказов недоступно."
        )
        self._time_spin.valueChanged.connect(self._on_time_changed)
        editor_layout.addWidget(self._time_spin)
        self._btn_delete_row = QPushButton("Удалить строку")
        self._btn_delete_row.setObjectName("ghost")
        self._btn_delete_row.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_delete_row.setToolTip(
            "Явно удалить строку кузницы из книги (0 заказов). Для строки с 0 заказов "
            "это единственный способ удалить её: само по себе 0 в поле числа — no-op."
        )
        self._btn_delete_row.clicked.connect(self._request_delete_row)
        editor_layout.addWidget(self._btn_delete_row)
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
            "Добавить отсутствующий заказ: поиск чертежей по каталогу RU/EN (от 2 символов)…"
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
            "Явно добавить выбранный чертёж в черновик как новую строку (1 заказ, время "
            "неизвестно). Только чертежи из recipe_products."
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
            "Перечитать LedgerX и получить новый токен. Введённые заказы сохранятся."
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
        fn = getattr(self._controller, "foundry_reconcile_open", None)
        if not callable(fn):
            return {"ok": False, "error": "Сверка кузницы недоступна в этом контроллере"}
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"Не удалось открыть сверку: {type(exc).__name__}"}

    def _load_initial(self) -> None:
        self._apply_payload(self._open(), keep_draft=None)

    @staticmethod
    def _fallback_meta(ref: str) -> dict[str, Any]:
        return {
            "name": str(ref).rsplit("/", 1)[-1].strip() or "Неизвестный чертёж",
            "en_name": "",
            "category": "",
        }

    @staticmethod
    def _prefill_minutes(completion_ms: int, now_ms: int) -> int:
        """Remaining whole minutes for the «осталось минут» field (0 = unknown/ready)."""
        try:
            completion = int(completion_ms or 0)
        except (TypeError, ValueError):
            return 0
        if completion <= now_ms:
            return 0
        minutes = (completion - now_ms + 59_999) // 60_000
        return max(0, min(_MINUTES_MAX, int(minutes)))

    def _draft_snapshot(self) -> dict[str, dict[str, Any]]:
        return {
            str(ref): {
                "count": int(info.get("target") or 0),
                "minutes": int(info.get("minutes") or 0),
                "time_dirty": bool(info.get("time_dirty")),
                "delete_requested": bool(info.get("delete_requested")),
                "editable": bool(info.get("editable")),
            }
            for ref, info in self._row_info.items()
        }

    def _apply_payload(
        self, payload: Any, keep_draft: Optional[dict[str, dict[str, Any]]]
    ) -> bool:
        if not isinstance(payload, Mapping) or not payload.get("ok"):
            error = ""
            if isinstance(payload, Mapping):
                error = str(payload.get("error") or "")
            self._token = None
            self._show_error(error or "Сверка кузницы недоступна")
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
        rows_meta: dict[str, Mapping[str, Any]] = {}
        for row in payload.get("rows") or []:
            if not isinstance(row, Mapping):
                continue
            ref = str(row.get("ref") or "")
            if not ref:
                continue
            rows_meta[ref] = row
            self._base_meta[ref] = {
                "name": str(row.get("name") or ref),
                "en_name": str(row.get("en_name") or ""),
                "category": str(row.get("category") or ""),
            }
        # Draft additions / edits from the previous token (conflict refresh).
        old_added = set(self._draft_added)
        old_info = dict(self._row_info)
        keep = dict(keep_draft or {})
        now_ms = int(payload.get("now_ms") or _now_ms())
        state: dict[str, dict[str, Any]] = {}
        for raw_ref, raw in token_rows.items():
            ref = str(raw_ref)
            if not isinstance(raw, Mapping):
                continue
            try:
                count = int(raw.get("count") or 0)
            except (TypeError, ValueError):
                count = 0
            try:
                completion = int(raw.get("completion_ms") or 0)
            except (TypeError, ValueError):
                completion = 0
            meta_row = rows_meta.get(ref)
            state[ref] = {
                "count": count,
                "completion_ms": completion,
                "pending_present": bool(
                    meta_row.get("pending_present", True) if isinstance(meta_row, Mapping) else True
                ),
                "broken": bool(
                    meta_row.get("broken", False) if isinstance(meta_row, Mapping) else False
                ),
                "exists": True,
            }
        # Explicitly added (or changed) draft rows survive a refresh even when the
        # new token no longer contains them: they become new rows with base 0.
        for ref, draft in keep.items():
            if ref in state:
                continue
            previous = old_info.get(ref)
            if previous is None:
                continue
            was_added = ref in old_added
            try:
                target = int(draft.get("count") or 0)
            except (TypeError, ValueError):
                continue
            changed = target != int(previous.get("base") or 0)
            if not was_added and not changed:
                continue
            if target < 0 or target > FOUNDRY_RECONCILE_MAX_COUNT:
                continue
            state[ref] = {
                "count": 0,
                "completion_ms": 0,
                "pending_present": False,
                "broken": False,
                "exists": False,
            }
            if ref not in self._base_meta:
                self._base_meta[ref] = {
                    "name": str(previous.get("name") or ref),
                    "en_name": str(previous.get("en_name") or ""),
                    "category": str(previous.get("category") or ""),
                }
        added: set[str] = set()
        row_info: dict[str, dict[str, Any]] = {}
        for ref, base in state.items():
            meta = self._base_meta.get(ref) or self._fallback_meta(ref)
            base_count = int(base["count"])
            base_completion = int(base["completion_ms"])
            editable = 0 <= base_count <= FOUNDRY_RECONCILE_MAX_COUNT
            # Decided by the TARGET count later (0→1 must keep a valid stored
            # completion editable), not only by the stored count.  A huge positive
            # value stays read-only; a negative one is repairable by entering time.
            completion_editable = (
                editable and base_completion <= FOUNDRY_RECONCILE_MAX_COMPLETION_MS
            )
            new = not bool(base.get("exists"))
            reason = ""
            if not editable:
                reason = (
                    "Число заказов вне допустимого диапазона — только чтение "
                    "(значение не клампится)"
                )
            row_info[ref] = {
                "ref": ref,
                "name": meta.get("name") or ref,
                "en_name": meta.get("en_name") or "",
                "category": meta.get("category") or "",
                "base": base_count,
                "base_completion": base_completion,
                "pending_present": bool(base.get("pending_present")),
                "broken": bool(base.get("broken")),
                "target": base_count,
                "minutes": self._prefill_minutes(base_completion, now_ms),
                "time_dirty": False,
                "delete_requested": False,
                "new": new,
                "editable": editable,
                "completion_editable": completion_editable,
                "readonly_reason": reason,
                "row": -1,
            }
            if new:
                added.add(ref)
        # Re-apply kept draft values for still-editable rows (never clamp large bases).
        for ref, draft in keep.items():
            info = row_info.get(ref)
            if info is None or not info.get("editable"):
                continue
            try:
                target = int(draft.get("count") or 0)
                minutes = int(draft.get("minutes") or 0)
            except (TypeError, ValueError):
                continue
            if target < 0 or target > FOUNDRY_RECONCILE_MAX_COUNT:
                continue
            info["target"] = target
            info["minutes"] = max(0, min(_MINUTES_MAX, minutes))
            info["time_dirty"] = bool(draft.get("time_dirty"))
            info["delete_requested"] = bool(draft.get("delete_requested"))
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
        tip += f"\nзаказов: {int(info.get('base') or 0)}"
        if info.get("new"):
            tip += " (новая строка сверки)"
        name_item.setToolTip(tip)
        self._table.setItem(row, self._COL_NAME, name_item)
        cat_item = QTableWidgetItem(str(info.get("category") or "—"))
        cat_item.setToolTip(str(info.get("category") or "категория неизвестна"))
        self._table.setItem(row, self._COL_CAT, cat_item)
        count_item = QTableWidgetItem(
            "0 (нет в книге)" if info.get("new") and not info.get("base") else str(int(info.get("base") or 0))
        )
        count_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._table.setItem(row, self._COL_COUNT, count_item)
        when_item = QTableWidgetItem(
            _completion_display(int(info.get("base") or 0), int(info.get("base_completion") or 0), _now_ms())
        )
        self._table.setItem(row, self._COL_WHEN, when_item)
        self._table.setItem(row, self._COL_AFTER, QTableWidgetItem(""))
        self._table.setRowHeight(row, 28)
        self._refresh_table_row(ref)

    def _row_target(self, ref: str, info: Mapping[str, Any]) -> Optional[dict[str, Any]]:
        """Target spec for one editable row, or None when nothing changes."""
        if not info.get("editable"):
            return None
        base = int(info.get("base") or 0)
        base_completion = int(info.get("base_completion") or 0)
        target = int(info.get("target") or 0)
        exists = ref in ((self._token or {}).get("rows") or {}) or ref in self._draft_added
        if target == 0:
            # A row whose stored count is already 0 (a broken pair) is NOT deleted
            # by an untouched draft: only an explicit «Удалить строку» (or lowering
            # a positive count to 0) expresses the delete intent.  New draft rows
            # at 0 are simply not sent.
            if exists and (base != 0 or info.get("delete_requested")):
                return {"count": 0}
            return None
        changed = target != base
        if target == 1 and info.get("time_dirty"):
            minutes = int(info.get("minutes") or 0)
            completion = 0 if minutes <= 0 else _now_ms() + minutes * 60_000
            if completion:
                completion = max(0, min(FOUNDRY_RECONCILE_MAX_COMPLETION_MS, completion))
            if not changed and completion == base_completion:
                return None
            return {"count": 1, "completion_ms": int(completion)}
        if changed:
            if (
                target == 1
                and not info.get("time_dirty")
                and 0 < base_completion <= FOUNDRY_RECONCILE_MAX_COMPLETION_MS
            ):
                # 0→1 (a broken zero-count pair with a valid stored completion):
                # keep the known time explicitly — the core would otherwise reset
                # it to unknown because the stored multiplicity changed.
                return {"count": 1, "completion_ms": int(base_completion)}
            return {"count": target}
        if target > 0 and not info.get("pending_present"):
            # Positive count without a pending key: materialize membership with
            # completion 0 (unknown) instead of hiding the broken pair forever.
            return {"count": target, "completion_ms": 0}
        return None

    def _targets(self) -> dict[str, dict[str, Any]]:
        targets: dict[str, dict[str, Any]] = {}
        for ref, info in self._row_info.items():
            spec = self._row_target(str(ref), info)
            if spec is not None:
                targets[str(ref)] = spec
        return targets

    def _refresh_table_row(self, ref: str) -> None:
        info = self._row_info.get(ref)
        if info is None or int(info.get("row", -1)) < 0:
            return
        row = int(info["row"])
        item = self._table.item(row, self._COL_AFTER)
        if item is None:
            return
        count_item = self._table.item(row, self._COL_COUNT)
        if count_item is not None:
            count_item.setText(
                "0 (нет в книге)"
                if info.get("new")
                else str(int(info.get("base") or 0))
            )
        if not info.get("editable"):
            item.setText("только чтение")
            item.setForeground(QColor(theme.TEXT_DIM))
            return
        target = int(info.get("target") or 0)
        base = int(info.get("base") or 0)
        exists = ref in ((self._token or {}).get("rows") or {}) or ref in self._draft_added
        intent = (
            target != base
            or bool(info.get("time_dirty"))
            or bool(info.get("delete_requested"))
            or (target > 0 and not info.get("pending_present") and exists)
        )
        if not intent:
            item.setText("—")
            item.setForeground(QColor(theme.TEXT_MUTED))
            return
        if target == 0:
            item.setText("удалить" if exists else "не добавлять")
            item.setForeground(QColor(theme.RED))
            return
        text = f"{target} заказ(ов)"
        if target == 1 and info.get("time_dirty"):
            minutes = int(info.get("minutes") or 0)
            if minutes <= 0:
                text += " · неизвестно"
            else:
                completion = _now_ms() + minutes * 60_000
                text += f" · {_fmt_ms(completion) or 'неизвестно'}"
        elif target == 1:
            stored_completion = int(info.get("base_completion") or 0)
            if 0 < stored_completion <= FOUNDRY_RECONCILE_MAX_COMPLETION_MS:
                text += f" · {_fmt_ms(stored_completion) or 'неизвестно'}"
            else:
                text += " · время неизвестно"
        elif target > 1:
            text += " · время неизвестно"
        if target > 0 and not info.get("pending_present"):
            text += " · отметить в кузнице"
        item.setText(text)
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

    @staticmethod
    def _time_field_allowed(info: Mapping[str, Any]) -> bool:
        """The minutes field is active only for an editable single-order target."""
        if not info.get("editable") or int(info.get("target") or 0) != 1:
            return False
        # completion_editable is value-based (a huge positive value stays
        # read-only; a negative/0→1 stored value is repairable for target==1).
        return bool(info.get("completion_editable"))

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
            self._btn_delete_row.setEnabled(False)
            self._editor_note.setText(str(info.get("readonly_reason") or "Только чтение"))
            return
        exists_in_book = ref in ((self._token or {}).get("rows") or {})
        self._btn_delete_row.setEnabled(exists_in_book)
        self._count_spin.blockSignals(True)
        self._count_spin.setValue(max(0, min(FOUNDRY_RECONCILE_MAX_COUNT, int(info.get("target") or 0))))
        self._count_spin.blockSignals(False)
        self._time_spin.blockSignals(True)
        self._time_spin.setValue(max(0, min(_MINUTES_MAX, int(info.get("minutes") or 0))))
        self._time_spin.blockSignals(False)
        self._time_spin.setEnabled(self._time_field_allowed(info))
        self._editor_note.setText(self._editor_note_text(ref, info))

    def _editor_note_text(self, ref: str, info: Mapping[str, Any]) -> str:
        count = int(info.get("target") or 0)
        base = int(info.get("base") or 0)
        completion = int(info.get("base_completion") or 0)
        now_ms = _now_ms()
        if count != 1:
            if count > 1:
                time_note = "Время готовности для нескольких заказов неизвестно (поле минут выключено)."
            elif count == 0:
                if info.get("new"):
                    time_note = "0 заказов — новая строка не будет добавлена."
                elif base == 0 and not info.get("delete_requested"):
                    if completion > 0:
                        when = _fmt_ms(completion)
                        time_note = (
                            f"В книге 0 заказов, но сохранено время готовности: "
                            f"{when or completion}. Несогласованная строка: измените число "
                            "заказов или нажмите «Удалить строку»."
                        )
                    else:
                        time_note = (
                            "В книге 0 заказов (несогласованная строка). 0 в поле — no-op; "
                            "для удаления нажмите «Удалить строку»."
                        )
                elif info.get("delete_requested"):
                    time_note = "Строка будет удалена из книги после «Применить»."
                else:
                    time_note = "0 заказов — строка будет удалена из кузницы."
            else:
                time_note = ""
        elif completion < 0:
            time_note = (
                f"В книге некорректное время готовности ({completion}): поле минут активно — "
                "введите минуты (0 = неизвестно), чтобы исправить; без правки времени "
                "значение не изменится."
            )
        elif completion > 0:
            when = _fmt_ms(completion)
            if completion <= now_ms:
                time_note = f"Срок прошёл — готов, но не забран ({when})."
            else:
                time_note = f"Готовность по книге: {when}."
            if not info.get("completion_editable"):
                time_note += " Значение времени вне допустимого диапазона — только чтение."
                if base != 1:
                    time_note += (
                        " При переходе к одному заказу время станет неизвестно (значение вне "
                        "диапазона не переносится)."
                    )
            elif base != 1 and not info.get("time_dirty"):
                time_note += (
                    " Сохранённое время готовности останется прежним при переходе к одному заказу."
                )
        else:
            time_note = "Время готовности неизвестно."
        if info.get("broken"):
            time_note = (
                "В книге повреждённое/некорректное числовое значение; строка доступна для "
                "исправления. Задайте верное число заказов (и время) или удалите строку. "
            ) + time_note
        new_note = " Строка «новая» появляется только после «Применить»." if info.get("new") else ""
        return (
            f"Заказов: {base}. Измените число (0 — удалить); поле минут доступно только "
            f"для одного заказа и только если оно было изменено.\n{time_note}{new_note}"
        )

    def _on_count_changed(self, value: int) -> None:
        ref = self._selected_ref
        info = self._row_info.get(ref or "")
        if info is None or not info.get("editable"):
            return
        if int(value) != 0:
            info["delete_requested"] = False
        info["target"] = int(value)
        self._time_spin.setEnabled(self._time_field_allowed(info))
        self._editor_note.setText(self._editor_note_text(str(ref), info))
        self._refresh_table_row(str(ref))
        self._clear_validation_banner()
        self._update_counters()

    def _request_delete_row(self) -> None:
        """Explicit delete intent for the selected existing row (incl. a 0-count pair)."""
        ref = self._selected_ref
        info = self._row_info.get(ref or "")
        if info is None or not info.get("editable"):
            return
        if ref not in ((self._token or {}).get("rows") or {}):
            return  # a new draft row is simply not added when its count is 0
        info["target"] = 0
        info["delete_requested"] = True
        self._count_spin.blockSignals(True)
        self._count_spin.setValue(0)
        self._count_spin.blockSignals(False)
        self._time_spin.setEnabled(False)
        self._editor_note.setText(self._editor_note_text(str(ref), info))
        self._refresh_table_row(str(ref))
        self._clear_validation_banner()
        self._update_counters()

    def _on_time_changed(self, value: int) -> None:
        ref = self._selected_ref
        info = self._row_info.get(ref or "")
        if info is None or not self._time_field_allowed(info):
            return
        info["minutes"] = int(value)
        info["time_dirty"] = True
        self._editor_note.setText(self._editor_note_text(str(ref), info))
        self._refresh_table_row(str(ref))
        self._clear_validation_banner()
        self._update_counters()

    def _clear_validation_banner(self) -> None:
        """A controller error stays until the explicit refresh; nothing local to clear."""
        if self._conflict or self._token is None or self._error_label.isHidden():
            return
        self._show_error("")

    # ------------------------------------------------------------------ counters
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

    # ------------------------------------------------------------------ filter / blueprint search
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
                "Введите минимум 2 символа для поиска чертежей по каталогу (RU/EN)."
                if query
                else ""
            )
            self._catalog_hint.setVisible(bool(query))
            return
        fn = getattr(self._controller, "foundry_reconcile_search", None)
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
            "Выберите чертёж и нажмите «Добавить в сверку» (новый заказ: 1, время неизвестно)."
            if shown
            else "Чертежи не найдены. Поиск работает только по чертежам из recipe_products."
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
                self._filter_edit.setText("")
                row = int(self._row_info[ref].get("row", -1))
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
            "base_completion": 0,
            "pending_present": False,
            "broken": False,
            "target": 1,
            "minutes": 0,
            "time_dirty": False,
            "delete_requested": False,
            "new": True,
            "editable": True,
            "completion_editable": True,
            "readonly_reason": "",
            "row": -1,
        }
        self._append_table_row(ref)
        self._apply_filter()
        self._select_ref(ref)
        self._update_counters()
        try:
            self._count_spin.setFocus()
            self._count_spin.selectAll()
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
        fn = getattr(self._controller, "foundry_reconcile_commit", None)
        if not callable(fn):
            self._conflict = False
            self._show_error("Сверка кузницы недоступна в этом контроллере")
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
        fn = getattr(self._controller, "foundry_reconcile_close", None)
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
