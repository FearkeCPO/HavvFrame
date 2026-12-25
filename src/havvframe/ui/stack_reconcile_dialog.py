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

The optional «Сканировать экран (OCR)» action asks the controller for a background
screen capture + OCR scan of the visible stack grid.  It is only a suggestion
source: the result may prefill draft quantities for existing rows of the current
positive stack token, never adds/removes rows, and never commits.  Rows the user
edited manually in this dialog (before or during the scan) are skipped and
counted in the status label.  Late results for an old token, a closed dialog or
an explicit refresh are ignored; the scan itself runs outside the UI thread.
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
    QListView,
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
from ..inventory.ocr_observations import (
    UNKNOWN_QUEUE_LIMIT,
    collect_unknown_ocr_texts,
    is_meaningful_unknown_text,
    normalize_unknown_text,
)
from ..vision.inventory_scan import SCAN_GRID_ENV, StackCandidate
from . import theme
from .dialogs import _DIALOG_FULL_STYLE, _kicker, _rule

__all__ = [
    "StackReconcileDialog",
    "stack_reconcile_status_text",
    "STACK_RECONCILE_MAX_QTY",
]

_COVERAGE_TEXT = (
    "Ручная сверка только секции стеков LedgerX. Моды, снаряжение, кузница и валюты "
    "не проверяются. Надёжные новые известные OCR-позиции из Prime-каталога "
    "добавляются автоматически после двух разных сессий; остальные новые позиции "
    "подтверждаются здесь вручную."
)
#: Visible mark of an OCR-discovered new item draft row (still unconfirmed).
_OCR_NEW_NOTE = "OCR: новая позиция · предварительно"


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
        #: draft refs that came from a provisional OCR new-item observation
        self._ocr_new_refs: set[str] = set()
        #: bounded OCR texts that matched no owned/known item (manual hints only)
        self._ocr_unknowns: list[dict[str, Any]] = []
        #: unknown-text key → ref explicitly chosen from the catalog for it
        self._ocr_unknown_mapped: dict[str, str] = {}
        self._ocr_unknown_active_text = ""
        self._conflict = False
        self._applying = False
        self._closed = False
        self._result: Optional[dict[str, Any]] = None
        #: the current token is stale until an explicit refresh succeeds
        self._needs_refresh = False
        #: assisted OCR/icon scan (worker on the controller; latest-wins token)
        self._scan_supported = False
        self._scan_inflight = False
        self._scan_token: Optional[int] = None
        self._scan_early: dict[int, tuple[str, Any]] = {}
        self._scan_request_values: dict[str, int] = {}
        self._scan_prefilling = False
        #: controller scan signals we connected to (disconnected on close/done)
        self._scan_signal_done: Any = None
        self._scan_signal_failed: Any = None
        #: windows hidden for the screen capture: (widget, was_maximized,
        #: was_visible, was_minimized); restored on result/failure/cancel
        self._scan_hidden_windows: list[tuple[Any, bool, bool, bool]] = []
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
        self._connect_scan_signals()
        self._load_initial()
        self._update_scan_controls()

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

        scan_row = QHBoxLayout()
        scan_row.setSpacing(8)
        self._btn_scan = QPushButton("Сканировать экран (OCR)")
        self._btn_scan.setObjectName("ghost")
        self._btn_scan.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_scan.setEnabled(False)
        self._btn_scan.clicked.connect(self._on_scan_clicked)
        scan_row.addWidget(self._btn_scan)
        self._scan_label = QLabel("")
        self._scan_label.setObjectName("hint")
        self._scan_label.setWordWrap(True)
        scan_row.addWidget(self._scan_label, 1)
        root.addLayout(scan_row)

        root.addWidget(_rule(soft=True))

        self._ocr_unknown_title = QLabel("")
        self._ocr_unknown_title.setObjectName("hint")
        self._ocr_unknown_title.setWordWrap(True)
        self._ocr_unknown_title.setVisible(False)
        root.addWidget(self._ocr_unknown_title)
        self._ocr_unknown_list = QListWidget()
        self._ocr_unknown_list.setObjectName("ocrUnknownList")
        self._ocr_unknown_list.setFlow(QListView.Flow.LeftToRight)
        self._ocr_unknown_list.setWrapping(True)
        self._ocr_unknown_list.setResizeMode(QListView.ResizeMode.Adjust)
        self._ocr_unknown_list.setSelectionMode(
            QAbstractItemView.SelectionMode.NoSelection
        )
        self._ocr_unknown_list.setMaximumHeight(92)
        self._ocr_unknown_list.setVisible(False)
        self._ocr_unknown_list.setStyleSheet(
            f"QListWidget {{ background: transparent; border: 0; }}\n"
            f"QListWidget::item {{ background: {theme.BG_INPUT}; color: {theme.TEXT};"
            f" border: 1px solid {theme.BORDER}; padding: 4px 8px; margin: 2px; }}\n"
            f"QListWidget::item:hover {{ background: {theme.BG_HOVER};"
            f" border-color: {theme.BORDER_GOLD}; color: {theme.TEXT}; }}"
        )
        self._ocr_unknown_list.itemClicked.connect(self._on_unknown_clicked)
        root.addWidget(self._ocr_unknown_list)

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
        if self._scan_inflight or self._scan_token is not None:
            self._cancel_scan()
            self._scan_early.clear()
            self._set_scan_status("")
        if not isinstance(payload, Mapping) or not payload.get("ok"):
            error = ""
            if isinstance(payload, Mapping):
                error = str(payload.get("error") or "")
            self._token = None
            self._needs_refresh = True
            self._show_error(error or "Сверка стеков недоступна")
            self._btn_apply.setEnabled(False)
            self._btn_refresh.setVisible(True)
            self._update_counters()
            self._update_scan_controls()
            return False
        token = payload.get("token")
        if not isinstance(token, Mapping):
            self._token = None
            self._needs_refresh = True
            self._show_error("Повреждённый токен сверки")
            self._btn_apply.setEnabled(False)
            self._btn_refresh.setVisible(True)
            self._update_scan_controls()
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
        self._needs_refresh = False
        self._show_error("")
        self._btn_refresh.setVisible(False)
        self._btn_apply.setEnabled(True)
        self._apply_filter()
        self._update_counters()
        self._update_scan_controls()
        self._apply_ocr_prefill(payload)
        self._set_ocr_unknowns(payload.get("ocr_unknowns"))
        return True

    def _apply_ocr_prefill(self, payload: Mapping[str, Any]) -> None:
        """Apply safe automatic-monitor prefill (existing positive rows only).

        The store already excludes conflicts/unchanged/absent observations;
        the dialog additionally requires the ref to be in the current positive
        token rows, a writable spin box, a positive qty within its maximum and
        a row that was not manually edited (``dirty``).  Prefill is never
        marked dirty, never adds/zeros rows and never commits.
        """
        prefill = payload.get("ocr_prefill")
        summary = payload.get("ocr_summary")
        conflict_count = 0
        if isinstance(summary, Mapping):
            try:
                conflict_count = max(0, int(summary.get("conflict_count") or 0))
            except (TypeError, ValueError):
                conflict_count = 0
        conflict_refs: set[str] = set()
        raw_conflicts = payload.get("ocr_conflicts")
        if isinstance(raw_conflicts, Mapping):
            conflict_refs = {str(ref) for ref in raw_conflicts.keys() if str(ref)}
        elif isinstance(raw_conflicts, (list, tuple, set, frozenset)):
            conflict_refs = {str(ref) for ref in raw_conflicts if str(ref)}
        if conflict_refs:
            conflict_count = max(conflict_count, len(conflict_refs))
        applied = 0
        if isinstance(prefill, Mapping):
            token = self._token
            token_rows = token.get("rows") if isinstance(token, Mapping) else None
            if not isinstance(token_rows, Mapping):
                token_rows = {}
            for raw_ref, raw_qty in prefill.items():
                ref = str(raw_ref)
                if not ref or ref in conflict_refs:
                    continue
                if isinstance(raw_qty, bool):
                    continue
                try:
                    qty = int(raw_qty)
                except (TypeError, ValueError):
                    continue
                if qty <= 0:
                    continue
                if ref not in token_rows:
                    continue
                base_raw = token_rows.get(ref)
                if isinstance(base_raw, bool):
                    continue
                try:
                    if int(base_raw) <= 0:
                        continue
                except (TypeError, ValueError):
                    continue
                info = self._row_info.get(ref)
                if info is None:
                    continue
                spin = info.get("spin")
                if spin is None or info.get("dirty"):
                    continue
                if qty > int(spin.maximum()):
                    continue
                self._scan_prefilling = True
                try:
                    spin.setValue(qty)
                finally:
                    self._scan_prefilling = False
                applied += 1
        new_added = self._apply_ocr_new_items(payload)
        has_ocr_info = (
            isinstance(prefill, Mapping)
            or isinstance(summary, Mapping)
            or isinstance(payload.get("ocr_new_items"), (list, tuple))
        )
        if applied > 0 or conflict_count > 0 or new_added > 0:
            text = (
                f"OCR-наблюдения подставлены: {applied} "
                f"(спорных {conflict_count} — не подставлены)."
            )
            if new_added > 0:
                text += (
                    f" Новых позиций OCR: {new_added} — предварительные "
                    "количества, проверьте, при необходимости измените или обнулите."
                )
            text += " Проверьте и нажмите «Применить»."
            self._set_scan_status(text)
            self._scan_label.setToolTip(
                "Количества из автоматического OCR-монитора; спорные значения "
                "не подставляются. Новые позиции подставлены предварительно: "
                "надёжные известные OCR-позиции из Prime-каталога добавляются "
                "автоматически после двух разных сессий, остальные — только "
                "после «Применить» здесь."
            )
            self._update_counters()
        elif has_ocr_info:
            # Refresh may bring zero safe prefills/conflicts: never leave a stale
            # «OCR-наблюдения подставлены: N» note from the previous payload.
            self._set_scan_status("")
            self._scan_label.setToolTip("")

    def _apply_ocr_new_items(self, payload: Mapping[str, Any]) -> int:
        """Add observed-new refs as new draft rows (current qty 0, provisional).

        Only refs absent from the token rows are accepted; owned rows are
        handled exclusively by :meth:`_apply_ocr_prefill`.  The prefilled qty
        (1 for a presence-only observation) is only a proposal: the row is a
        normal editable draft row (base 0, ``new=True``), never marked dirty
        and never committed here.  A draft row that already exists keeps its
        value (e.g. a user edit or a kept refresh draft).
        """
        raw = payload.get("ocr_new_items")
        if isinstance(raw, (str, bytes, Mapping)):
            return 0
        try:
            items = list(raw) if raw is not None else []
        except TypeError:
            return 0
        token = self._token
        token_rows = token.get("rows") if isinstance(token, Mapping) else None
        if not isinstance(token_rows, Mapping):
            token_rows = {}
        added = 0
        for item in items:
            if not isinstance(item, Mapping):
                continue
            ref = str(item.get("ref") or "").strip()
            if not ref or ref in token_rows or ref in self._row_info:
                continue
            raw_qty = item.get("qty")
            if isinstance(raw_qty, bool):
                continue
            try:
                qty = int(raw_qty)
            except (TypeError, ValueError):
                continue
            if qty <= 0 or qty > int(STACK_RECONCILE_MAX_QTY):
                continue
            name = str(item.get("name") or ref)
            en_name = str(item.get("en_name") or "")
            category = str(item.get("category") or "")
            self._base_meta[ref] = {
                "ref": ref,
                "name": name,
                "en_name": en_name,
                "category": category,
                "qty": 0,
            }
            self._draft_added.add(ref)
            self._ocr_new_refs.add(ref)
            self._append_row(
                ref,
                name,
                en_name,
                category,
                0,
                qty,
                new=True,
                note=_OCR_NEW_NOTE,
            )
            added += 1
        if added:
            self._apply_filter()
            self._update_counters()
        return added

    # ------------------------------------------------------------------ OCR unknown texts
    @staticmethod
    def _normalize_unknown_entries(raw: Any) -> list[dict[str, Any]]:
        """Validate/bound the queue payload (never trusts the controller blindly)."""
        if isinstance(raw, (str, bytes, Mapping)):
            return []
        try:
            items = list(raw or ())
        except TypeError:
            return []
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in items:
            if isinstance(item, Mapping):
                text_raw = item.get("raw_text", item.get("text", ""))
                status_raw = item.get("status", "unknown")
                count_raw = item.get("seen_count", 1)
            else:
                text_raw = getattr(item, "raw_text", getattr(item, "text", ""))
                status_raw = getattr(item, "status", "unknown")
                count_raw = getattr(item, "seen_count", 1)
            status = str(status_raw or "").strip().lower()
            if status not in ("unknown", "ambiguous"):
                continue
            text = normalize_unknown_text(text_raw)
            if not is_meaningful_unknown_text(text):
                continue
            key = text.casefold()
            if key in seen:
                continue
            if len(out) >= UNKNOWN_QUEUE_LIMIT:
                break
            try:
                seen_count = max(1, int(count_raw or 1))
            except (TypeError, ValueError):
                seen_count = 1
            seen.add(key)
            out.append(
                {
                    "text": text,
                    "key": key,
                    "status": status,
                    "seen_count": seen_count,
                }
            )
        return out

    def _set_ocr_unknowns(self, raw: Any) -> None:
        self._ocr_unknowns = self._normalize_unknown_entries(raw)
        self._render_ocr_unknowns()

    def _render_ocr_unknowns(self) -> None:
        lst = getattr(self, "_ocr_unknown_list", None)
        if lst is None:
            return
        lst.blockSignals(True)
        try:
            lst.clear()
            for entry in self._ocr_unknowns:
                text = str(entry.get("text") or "")
                status = str(entry.get("status") or "unknown")
                marker = "неоднозначно" if status == "ambiguous" else "не распознано"
                label = f"{text} · {marker}"
                try:
                    count = int(entry.get("seen_count") or 0)
                except (TypeError, ValueError):
                    count = 0
                if count > 1:
                    label += f" ×{count}"
                item = QListWidgetItem(label)
                item.setToolTip(
                    f"OCR: {text}\nСтатус: {marker}\n"
                    "Известный каталог не дал уверенного совпадения. Нажмите, чтобы "
                    "подставить текст в поиск по каталогу и добавить предмет вручную."
                )
                item.setData(
                    Qt.ItemDataRole.UserRole,
                    {"text": text, "key": entry.get("key"), "status": status},
                )
                if str(entry.get("key") or "") in self._ocr_unknown_mapped:
                    item.setText(f"✓ {label}")
                    item.setForeground(QColor(theme.GOLD))
                lst.addItem(item)
        finally:
            lst.blockSignals(False)
        has = bool(self._ocr_unknowns)
        lst.setVisible(has)
        title = getattr(self, "_ocr_unknown_title", None)
        if title is not None:
            title.setVisible(has)
            title.setText(
                f"OCR не распознал / неоднозначно: {len(self._ocr_unknowns)} — "
                "нажмите текст, чтобы найти предмет в каталоге и добавить его вручную:"
                if has
                else ""
            )
        self._update_counters()

    def _on_unknown_clicked(self, item: Any) -> None:
        """Prefill the existing catalog search with the clicked OCR text."""
        if item is None:
            return
        data = item.data(Qt.ItemDataRole.UserRole)
        text = str(data.get("text") or "") if isinstance(data, Mapping) else ""
        if not text:
            text = str(item.text() or "").split(" · ", 1)[0].lstrip("✓ ").strip()
        text = normalize_unknown_text(text)
        if not is_meaningful_unknown_text(text):
            return
        self._ocr_unknown_active_text = text
        self._catalog_edit.setFocus()
        if self._catalog_edit.text() != text:
            self._catalog_edit.setText(text)  # triggers _on_catalog_search
        else:
            self._on_catalog_search(text)
        try:
            self._catalog_edit.setCursorPosition(len(self._catalog_edit.text()))
        except Exception:  # noqa: BLE001 - cosmetic only
            pass

    def _merge_scan_unknowns(self, cells: Any) -> int:
        """Add/refresh unknown hints from a manual scan (already persisted)."""
        incoming = collect_unknown_ocr_texts(cells, limit=UNKNOWN_QUEUE_LIMIT)
        if not incoming:
            return 0
        existing = {str(e.get("key") or ""): e for e in self._ocr_unknowns}
        fresh: list[dict[str, Any]] = []
        for item in incoming:
            text = str(item.get("text") or "")
            key = text.casefold()
            cur = existing.get(key)
            if cur is None:
                entry = {
                    "text": text,
                    "key": key,
                    "status": str(item.get("status") or "unknown"),
                    "seen_count": 1,
                }
                existing[key] = entry
                fresh.append(entry)
                continue
            if str(item.get("status") or "") == "ambiguous":
                cur["status"] = "ambiguous"
            try:
                cur["seen_count"] = int(cur.get("seen_count") or 1) + 1
            except (TypeError, ValueError):
                cur["seen_count"] = 2
        if fresh:
            fresh_keys = {str(e.get("key") or "") for e in fresh}
            rest = [
                e
                for e in self._ocr_unknowns
                if str(e.get("key") or "") not in fresh_keys
            ]
            self._ocr_unknowns = (fresh + rest)[:UNKNOWN_QUEUE_LIMIT]
        self._render_ocr_unknowns()
        return len(fresh)

    def _mark_ocr_unknown_mapped(self, ref: str) -> None:
        text = normalize_unknown_text(self._ocr_unknown_active_text)
        if not text:
            return
        key = text.casefold()
        if not any(str(e.get("key") or "") == key for e in self._ocr_unknowns):
            return
        self._ocr_unknown_mapped[key] = str(ref)
        self._render_ocr_unknowns()

    @staticmethod
    def _applied_target_refs(
        token: Mapping[str, Any], targets: Mapping[str, Any]
    ) -> set[str]:
        """Refs whose positive target really differs from the token snapshot."""
        expected = token.get("rows") if isinstance(token, Mapping) else None
        if not isinstance(expected, Mapping):
            expected = {}
        changed: set[str] = set()
        for raw_ref, raw_qty in targets.items():
            if not isinstance(raw_ref, str) or not raw_ref:
                continue
            if isinstance(raw_qty, bool):
                continue
            try:
                qty = int(raw_qty)
            except (TypeError, ValueError):
                continue
            if qty <= 0:
                continue
            old = expected.get(raw_ref)
            if isinstance(old, bool):
                old = None
            if old is None:
                changed.add(raw_ref)
                continue
            try:
                old_qty = int(old)
            except (TypeError, ValueError):
                old_qty = None
            if old_qty != qty:
                changed.add(raw_ref)
        return changed

    def _dismiss_mapped_ocr_unknowns(self, applied_refs: Any) -> bool:
        """Drop hints mapped to actually applied refs; keep them on failure.

        A hint mapped to a catalog row left at quantity 0, or to unchanged
        rows, is not dismissed.  Only a positive deletion result removes the
        local entries/mapping; a failed or unsupported dismissal keeps them so
        the persisted queue is shown again and a later commit can retry.
        """
        if not self._ocr_unknown_mapped:
            return True
        if isinstance(applied_refs, (str, bytes, Mapping)):
            applied: set[str] = set()
        else:
            try:
                applied = {str(ref) for ref in (applied_refs or ()) if str(ref)}
            except TypeError:
                applied = set()
        due_keys = {
            key for key, ref in self._ocr_unknown_mapped.items() if ref in applied
        }
        if not due_keys:
            return True
        texts = [
            str(e.get("text") or "")
            for e in self._ocr_unknowns
            if str(e.get("key") or "") in due_keys
        ]
        if not texts:
            for key in due_keys:
                self._ocr_unknown_mapped.pop(key, None)
            return True
        fn = getattr(self._controller, "dismiss_stack_ocr_unknowns", None)
        deleted = 0
        if callable(fn):
            try:
                raw = fn(texts)
                if isinstance(raw, int) and not isinstance(raw, bool):
                    deleted = raw
            except Exception:  # noqa: BLE001 - keep the hints for a later retry
                deleted = 0
        if deleted <= 0:
            return False
        for key in due_keys:
            self._ocr_unknown_mapped.pop(key, None)
        self._ocr_unknowns = [
            e
            for e in self._ocr_unknowns
            if str(e.get("key") or "") not in due_keys
        ]
        if not self._ocr_unknown_mapped:
            self._ocr_unknown_active_text = ""
        self._render_ocr_unknowns()
        return True

    def _rebuild_table(
        self, base: dict[str, dict[str, Any]], keep_targets: dict[str, int]
    ) -> None:
        old_meta = dict(self._base_meta)
        old_added = set(self._draft_added)
        old_ocr_new = set(self._ocr_new_refs)
        old_dirty = {
            ref: bool(info.get("dirty")) for ref, info in self._row_info.items()
        }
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
        new_ocr_new: set[str] = set()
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
            was_ocr_new = ref in old_ocr_new
            name = str(info.get("name") or str(ref).rsplit("/", 1)[-1] or "Неизвестный предмет")
            en_name = str(info.get("en_name") or "")
            category = str(info.get("category") or "")
            self._append_row(
                ref,
                name,
                en_name,
                category,
                0,
                target,
                new=True,
                note=_OCR_NEW_NOTE if was_ocr_new else "",
            )
            new_meta[ref] = {
                "ref": ref,
                "name": name,
                "en_name": en_name,
                "category": category,
                "qty": 0,
            }
            if was_added:
                new_added.add(ref)
            if was_ocr_new and was_added:
                new_ocr_new.add(ref)
        self._base_meta = new_meta
        self._draft_added = new_added
        self._ocr_new_refs = new_ocr_new
        # An explicit refresh rebases the numbers but keeps manual-edit marks:
        # a later OCR scan must not silently overwrite quantities the user typed.
        for ref, info in self._row_info.items():
            info["dirty"] = old_dirty.get(ref, False)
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
        note: str = "",
    ) -> None:
        row = self._table.rowCount()
        self._table.insertRow(row)
        name_item = QTableWidgetItem(str(name or ref or "Неизвестный предмет"))
        if note:
            name_item.setText(f"{name_item.text()} · {note}")
        tip = ref
        if en_name and en_name != name:
            tip += f" · {en_name}"
        if category:
            tip += f" · {category}"
        if note:
            tip += f"\n{note}"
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
            "name_item": name_item,
            "tooltip_base": tip,
            "dirty": False,
            "ocr_note": note,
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
        if not self._scan_prefilling:
            info["dirty"] = True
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
        text = (
            f"Проверено в книге: {in_book} · Изменено: {changed} · "
            f"Новых: {len(self._draft_added)} · Конфликт: {conflict}"
        )
        if self._ocr_unknowns:
            text += f" · OCR не распознал: {len(self._ocr_unknowns)}"
        self._counters_label.setText(text)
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
            self._mark_ocr_unknown_mapped(ref)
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
        self._mark_ocr_unknown_mapped(ref)
        self._apply_filter()
        self._update_counters()
        info = self._row_info.get(ref)
        if info is not None:
            try:
                info["spin"].setFocus()
                info["spin"].selectAll()
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------ assisted OCR scan
    def _connect_scan_signals(self) -> None:
        start = getattr(self._controller, "start_inventory_stack_scan", None)
        done = getattr(self._controller, "inventory_scan_done", None)
        failed = getattr(self._controller, "inventory_scan_failed", None)
        if not (callable(start) and done is not None and failed is not None):
            return
        try:
            done.connect(self._on_scan_done)
            self._scan_signal_done = done
            failed.connect(self._on_scan_failed)
            self._scan_signal_failed = failed
        except Exception:  # noqa: BLE001 - old/fake controllers may lack the signals
            self._disconnect_scan_signals()
            return
        self._scan_supported = True

    def _disconnect_scan_signals(self) -> None:
        for attr, handler in (
            ("_scan_signal_done", self._on_scan_done),
            ("_scan_signal_failed", self._on_scan_failed),
        ):
            sig = getattr(self, attr, None)
            setattr(self, attr, None)
            if sig is None:
                continue
            try:
                sig.disconnect(handler)
            except Exception:  # noqa: BLE001 - already disconnected / deleted
                pass
        self._scan_supported = False

    def _scan_candidates(self) -> list[StackCandidate]:
        """Only positive rows of the *current* session token may be proposed."""
        token = self._token
        if not isinstance(token, Mapping):
            return []
        rows = token.get("rows")
        if not isinstance(rows, Mapping):
            return []
        out: list[StackCandidate] = []
        for ref_raw, qty_raw in rows.items():
            if isinstance(qty_raw, bool):
                continue
            try:
                qty = int(qty_raw)
            except (TypeError, ValueError):
                continue
            if qty <= 0:
                continue
            ref = str(ref_raw or "").strip()
            if not ref:
                continue
            info = self._row_info.get(ref) or self._base_meta.get(ref) or {}
            name = str(info.get("name") or "").strip() or (
                ref.rsplit("/", 1)[-1] or "Неизвестный предмет"
            )
            en_name = str(info.get("en_name") or "").strip()
            aliases = (en_name,) if en_name and en_name != name else ()
            try:
                out.append(
                    StackCandidate(ref=ref, name=name, aliases=aliases, section="stack")
                )
            except ValueError:
                continue
        return out

    def _set_scan_status(self, text: str, *, error: bool = False) -> None:
        self._scan_label.setText(str(text or ""))
        if error:
            self._scan_label.setStyleSheet(
                f"color: {theme.RED}; font-family: {theme.STACK_BODY}; font-size: 12px;"
                " background: transparent;"
            )
        else:
            self._scan_label.setStyleSheet("")

    def _update_scan_controls(self) -> None:
        btn = getattr(self, "_btn_scan", None)
        if btn is None:
            return
        if not self._scan_supported:
            btn.setEnabled(False)
            btn.setToolTip("Сканирование экрана недоступно в этом контроллере.")
            if not self._scan_label.text():
                self._set_scan_status("Сканирование экрана недоступно.")
            return
        can = bool(
            not self._closed
            and not self._scan_inflight
            and not self._needs_refresh
            and self._token is not None
        )
        btn.setEnabled(can)
        btn.setToolTip(
            "Снять экран и распознать видимые стеки (OCR, необязательные иконки). "
            f"Геометрию сетки задаёт {SCAN_GRID_ENV}; по умолчанию — "
            "предварительная пропорциональная сетка. Значения только подставляются "
            "в черновик; проверьте их и нажмите «Применить»."
        )

    def _on_scan_clicked(self) -> None:
        if (
            self._closed
            or self._applying
            or self._scan_inflight
            or not self._scan_supported
        ):
            return
        if self._token is None or self._needs_refresh:
            self._set_scan_status(
                "Сканирование недоступно: сначала обновите данные сверки.", error=True
            )
            return
        fn = getattr(self._controller, "start_inventory_stack_scan", None)
        if not callable(fn):
            return
        candidates = self._scan_candidates()
        if not candidates:
            self._set_scan_status(
                "Нет положительных строк стеков для сканирования.", error=True
            )
            return
        self._scan_early.clear()
        self._scan_inflight = True
        self._scan_token = None
        self._scan_request_values = {
            ref: int(info["spin"].value())
            for ref, info in self._row_info.items()
            if info.get("spin") is not None
        }
        self._set_scan_status("Сканирую экран…")
        self._update_scan_controls()
        # The screen grab would otherwise OCR our own dialog/main window, which
        # is necessarily in front of the game.  Hide them before the controller
        # starts its worker; every exit path below restores them again.
        self._hide_scan_windows()
        start_error = ""
        try:
            raw_token = fn(candidates)
        except Exception as exc:  # noqa: BLE001
            raw_token = 0
            start_error = (
                f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
            )
        try:
            token = int(raw_token)
        except (TypeError, ValueError):
            token = 0
        if self._closed:
            self._restore_scan_windows(show_dialog=False)
            self._scan_inflight = False
            self._scan_token = None
            self._scan_early.clear()
            self._scan_request_values = {}
            if token > 0:
                self._cancel_scan_at_controller(token)
            return
        if token <= 0:
            self._restore_scan_windows()
            self._scan_inflight = False
            self._scan_token = None
            self._scan_early.clear()
            self._scan_request_values = {}
            self._set_scan_status(
                "Не удалось запустить сканирование экрана"
                + (f": {start_error}" if start_error else "."),
                error=True,
            )
            self._update_scan_controls()
            return
        self._scan_token = token
        early = self._scan_early.pop(token, None)
        self._scan_early.clear()
        if early is not None:
            self._accept_scan_signal(early[0], token, early[1])

    def _hide_scan_windows(self) -> None:
        """Temporarily hide this dialog and its main window before a screen grab."""
        self._restore_scan_windows(show_dialog=True)  # defensive: nothing stays hidden
        windows: list[Any] = [self]
        try:
            parent = self.parentWidget()
            main = parent.window() if parent is not None else None
        except Exception:  # noqa: BLE001 - no parent/main window is fine
            main = None
        if main is not None and main is not self and main not in windows:
            windows.append(main)
        hidden: list[tuple[Any, bool, bool, bool]] = []
        for widget in windows:
            try:
                if not widget.isVisible():
                    continue
                was_maximized = bool(widget.isMaximized())
                was_minimized = bool(widget.isMinimized())
                widget.hide()
                hidden.append((widget, was_maximized, True, was_minimized))
            except Exception:  # noqa: BLE001 - hiding is best effort; never crash
                continue
        self._scan_hidden_windows = hidden

    def _restore_scan_windows(self, *, show_dialog: bool = True) -> None:
        """Undo :meth:`_hide_scan_windows`; the main window is restored first.

        ``show_dialog=False`` is used when the dialog is being rejected/closed
        (the main window still comes back).  The stored list is always cleared.
        """
        hidden = self._scan_hidden_windows
        self._scan_hidden_windows = []
        # Restore in reverse hide order: main window before its dialog child.
        for widget, was_maximized, was_visible, was_minimized in reversed(hidden):
            if not was_visible:
                continue
            try:
                if widget is self:
                    if not show_dialog or self._closed:
                        continue
                    self.show()
                    self.raise_()
                    self.activateWindow()
                    continue
                if was_minimized:
                    widget.showMinimized()
                    continue
                if was_maximized:
                    widget.showMaximized()
                else:
                    widget.show()
                widget.raise_()
                widget.activateWindow()
            except Exception:  # noqa: BLE001 - keep restoring the other windows
                continue

    def _cancel_scan_at_controller(self, token: int) -> None:
        fn = getattr(self._controller, "cancel_inventory_stack_scan", None)
        if callable(fn):
            try:
                fn(int(token))
            except Exception:  # noqa: BLE001
                pass

    def _cancel_scan(self, *, restore_dialog: bool = True) -> None:
        token = self._scan_token
        had_work = self._scan_inflight or token is not None
        self._scan_token = None
        self._scan_inflight = False
        self._scan_early.clear()
        self._scan_request_values = {}
        self._restore_scan_windows(show_dialog=restore_dialog)
        if token is not None:
            self._cancel_scan_at_controller(token)
        elif had_work:
            fn = getattr(self._controller, "cancel_inventory_stack_scan", None)
            if callable(fn):
                try:
                    fn()
                except Exception:  # noqa: BLE001
                    pass

    def _on_scan_done(self, token: Any, result: Any) -> None:
        if self._closed:
            return
        try:
            tok = int(token)
        except (TypeError, ValueError):
            return
        self._accept_scan_signal("done", tok, result)

    def _on_scan_failed(self, token: Any, message: Any) -> None:
        if self._closed:
            return
        try:
            tok = int(token)
        except (TypeError, ValueError):
            return
        self._accept_scan_signal("failed", tok, str(message or ""))

    def _accept_scan_signal(self, kind: str, token: int, payload: Any) -> None:
        if self._closed:
            return
        if self._scan_token is None:
            if self._scan_inflight:
                # A fake/in-process controller may emit before start() returns
                # its token; remember it and consume it after the token is known.
                self._scan_early[token] = (kind, payload)
            return
        if token != self._scan_token:
            return
        self._scan_token = None
        self._scan_inflight = False
        self._scan_early.clear()
        self._restore_scan_windows()
        try:
            try:
                if kind == "done":
                    self._apply_scan_result(payload)
                else:
                    self._set_scan_status(
                        "Не удалось просканировать экран: "
                        + (str(payload) or "неизвестная ошибка"),
                        error=True,
                    )
            except Exception:  # noqa: BLE001 - a malformed result must not crash the dialog
                self._set_scan_status(
                    "Не удалось обработать результат сканирования — "
                    "проверьте черновик вручную.",
                    error=True,
                )
        finally:
            self._scan_request_values = {}
            self._update_scan_controls()

    @staticmethod
    def _suggestion_field(suggestion: Any, name: str, default: Any = None) -> Any:
        if isinstance(suggestion, Mapping):
            return suggestion.get(name, default)
        return getattr(suggestion, name, default)

    def _apply_scan_result(self, result: Any) -> None:
        if self._closed or self._needs_refresh or self._token is None:
            if self._needs_refresh:
                self._set_scan_status(
                    "Данные сверки устарели — обновите и повторите сканирование.",
                    error=True,
                )
            return
        summary = getattr(result, "summary", None)
        suggestions = getattr(result, "suggestions", None)
        if not isinstance(summary, Mapping) or suggestions is None:
            self._set_scan_status(
                "Сканер вернул некорректный результат — черновик не изменён.", error=True
            )
            return
        try:
            suggestion_list = list(suggestions)
        except TypeError:
            suggestion_list = []
        token = self._token
        token_rows = token.get("rows") if isinstance(token, Mapping) else None
        if not isinstance(token_rows, Mapping):
            token_rows = {}
        applied = 0
        skipped_dirty = 0
        seen: set[str] = set()
        for suggestion in suggestion_list:
            ref = self._suggestion_field(suggestion, "ref")
            raw_qty = self._suggestion_field(suggestion, "qty")
            if not isinstance(ref, str) or not ref or ref in seen:
                continue
            if isinstance(raw_qty, bool):
                continue
            try:
                qty = int(raw_qty)
            except (TypeError, ValueError):
                continue
            if qty <= 0:
                continue
            # Only rows of the positive stack book map may ever be prefilled:
            # unmatched/ambiguous/unseen refs never add or zero anything.
            if ref not in token_rows:
                continue
            base_raw = token_rows.get(ref)
            if isinstance(base_raw, bool):
                continue
            try:
                base_qty = int(base_raw)
            except (TypeError, ValueError):
                continue
            if base_qty <= 0:
                continue
            info = self._row_info.get(ref)
            if info is None:
                continue
            spin = info.get("spin")
            if spin is None:
                continue
            seen.add(ref)
            current = int(spin.value())
            if info.get("dirty") or current != int(
                self._scan_request_values.get(ref, current)
            ):
                skipped_dirty += 1
                continue
            if qty > int(spin.maximum()):
                continue
            self._scan_prefilling = True
            try:
                spin.setValue(qty)
            finally:
                self._scan_prefilling = False
            applied += 1
            self._mark_row_scanned(info, suggestion)
        conflicts = getattr(result, "conflicts", ()) or ()
        try:
            conflict_count = len(conflicts)
        except TypeError:
            conflict_count = 0

        def count(key: str) -> int:
            try:
                return int(summary.get(key) or 0)
            except (TypeError, ValueError):
                return 0

        text = (
            f"OCR: распознано ячеек {count('scanned')}, пусто {count('empty')}, "
            f"совпало {count('matched')}, неоднозначно {count('ambiguous')}, "
            f"неизвестно {count('unknown')}, без количества {count('no_qty')}, "
            f"ошибок {count('error')}. Подставлено строк: {applied}; "
            f"пропущено (изменены вручную): {skipped_dirty}."
        )
        if conflict_count:
            text += f" Противоречивые дубли: {conflict_count} — эти строки не изменены."
        text += " Значения — предложение OCR, проверьте и нажмите «Применить»."
        self._set_scan_status(text)
        try:
            self._merge_scan_unknowns(getattr(result, "cells", ()) or ())
        except Exception:  # noqa: BLE001 - unknown hints are cosmetic after a scan
            pass
        else:
            unknown_total = len(self._ocr_unknowns)
            if unknown_total:
                self._set_scan_status(
                    text
                    + f" Нераспознанных OCR-текстов: {unknown_total} — они добавлены "
                    "в список у поиска по каталогу; выберите текст и подберите "
                    "предмет вручную."
                )

    def _mark_row_scanned(self, info: dict[str, Any], suggestion: Any) -> None:
        """Append the OCR evidence to the row tooltip (optional, display only)."""
        item = info.get("name_item")
        if item is None:
            return
        try:
            raw_name = str(
                self._suggestion_field(suggestion, "ocr_name", "") or ""
            ).strip()
            via = str(self._suggestion_field(suggestion, "match_via", "") or "")
            score = self._suggestion_field(suggestion, "score", None)
            base_tip = str(info.get("tooltip_base") or "")
            label = "OCR (иконка)" if via == "icon" else "OCR"
            tip = f"{base_tip}\n{label}: {raw_name or '—'}"
            if isinstance(score, (int, float)) and not isinstance(score, bool):
                tip += f" · {float(score):.0f}%"
            item.setToolTip(tip)
        except Exception:  # noqa: BLE001 - tooltip is cosmetic only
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
        if self._scan_inflight:
            # The commit consumes the token: a scan that would prefill this
            # draft afterwards is no longer relevant.
            self._cancel_scan()
            self._set_scan_status("")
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
            applied_refs = self._applied_target_refs(token, targets)
            self._token = None  # consumed: closing must not touch the controller session
            self._result = dict(result)
            self._conflict = False
            self._show_error("")
            self._dismiss_mapped_ocr_unknowns(applied_refs)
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
        self._needs_refresh = True
        self._update_counters()
        self._update_scan_controls()

    def _refresh_current_token(self) -> None:
        if self._applying:
            return
        if self._scan_inflight or self._scan_token is not None:
            # Refresh can fail before _apply_payload; cancel the in-flight scan
            # here too so its late result can never fill a stale draft.
            self._cancel_scan()
            self._set_scan_status("")
        keep = self._targets()
        payload = self._open()
        if not isinstance(payload, Mapping) or not payload.get("ok"):
            error = ""
            if isinstance(payload, Mapping):
                error = str(payload.get("error") or "")
            self._conflict = False
            self._show_error(error or "Не удалось обновить данные сверки")
            self._btn_apply.setEnabled(False)
            self._needs_refresh = True
            self._update_scan_controls()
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
        self._disconnect_scan_signals()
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
        self._cancel_scan(restore_dialog=False)
        self._invalidate_token()
        self._disconnect_controller()

    def reject(self) -> None:  # noqa: D401 - QDialog API
        self._cancel_scan(restore_dialog=False)
        self._invalidate_token()
        super().reject()

    def done(self, result: int) -> None:  # noqa: D401 - QDialog API
        self._cleanup()
        super().done(result)

    def closeEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        self._cleanup()
        super().closeEvent(event)
