"""Stage 13: manual LedgerX history retention — confirmation dialog.

Nothing here deletes anything: the dialog only chooses the period, warns about
the automatic backup and requires a second confirmation click.  The Settings
page starts the controller worker only after the dialog is accepted;
Cancel/close changes nothing.

The volume preview is ASYNCHRONOUS: the dialog debounces ``preview_requested``
signals and the controller runs the read-only retention scan in a worker thread
(private read-only SQLite connection, latest-wins token).  ``set_preview``
ignores results after the dialog is closed or for a different number of days,
so the UI thread never scans the ledger itself.
"""
from __future__ import annotations

import time
from typing import Any, Mapping, Optional

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..core.paths import app_data_dir
from ..inventory.ledger import (
    RETENTION_DEFAULT_DAYS,
    RETENTION_MAX_DAYS,
)
from . import theme
from .dialogs import _DIALOG_FULL_STYLE, _kicker, _rule

__all__ = ["LedgerRetentionDialog", "history_retention_status_text"]

WARNING_TEXT = (
    "Будут удалены только старые подтверждённые данные LedgerX: resolved-события "
    "журнала старше выбранного срока (кроме строк с dedupe-ключом идемпотентности), "
    "старые платиновые операции, не входящие в ожидающие/неподтверждённые, и старые "
    "снимки баланса — кроме последнего якоря до отсечки. В WFM (wf_*) из "
    "wf_sale_observations удаляются только старые терминальные наблюдения продаж "
    "(applied/rejected по confirmed_at, obsolete по last_checked), а из wf_orders_seen — "
    "старые пустые gone-ордера без pending-наблюдения. "
    "НЕ удаляются: "
    "unresolved-расхождения любого возраста, ожидающие и неподтверждённые платиновые "
    "операции (wallet_v1, конфликты, подтверждения), строки с dedupe-ключами, свежие "
    "записи, инвентарь, кузница, ранги, состояние, настройки, pending-наблюдения WFM, "
    "ордера WFM с положительным baseline, active-ордера, tombstone-надгробия "
    "(own_delete, own_sold, confirmed_sale), журнал идемпотентности wf_sale_applied и "
    "маркеры аккаунтов wf_order_accounts. "
    "Действие необратимо."
)

_CONFIRM_TEXT = "Очистить старую историю…"
_CONFIRMED_TEXT = "Точно удалить? Будет создан backup"
_PREVIEW_DEBOUNCE_MS = 200


def _fmt_ts(ts: Any) -> str:
    try:
        return time.strftime("%d.%m.%Y %H:%M", time.localtime(float(ts)))
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def _count(data: Mapping[str, Any], key: str) -> int:
    try:
        value = data.get(key)
        if isinstance(value, bool):
            return 0
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


_WF_COUNT_KEYS = (
    "wf_observations_deleted",
    "wf_orders_seen_deleted",
    "wf_observations_kept_pending",
    "wf_orders_seen_kept_protected",
    "wf_sale_applied_kept",
    "wf_order_accounts_kept",
)


def _has_wf_counts(data: Mapping[str, Any]) -> bool:
    """Old ``last_retention_v1`` payloads (before WFM retention) have no wf keys."""
    return any(key in data for key in _WF_COUNT_KEYS)


def history_retention_status_text(last: Any) -> str:
    """One-line status of the last manual retention from ``ledger_status``."""
    if not isinstance(last, Mapping):
        return "Старая история LedgerX вручную не очищалась."
    when = _fmt_ts(last.get("at"))
    backup = str(last.get("backup") or "") or "—"
    if not last.get("changed"):
        return (
            f"Старая история LedgerX: удалять было нечего ({when or 'дата неизвестна'}); "
            f"backup: {backup}"
        )
    text = (
        f"Старая история LedgerX очищена {when or '(дата неизвестна)'}: удалено событий "
        f"{_count(last, 'events_deleted')}, платиновых операций "
        f"{_count(last, 'plat_deleted')}, снимков баланса "
        f"{_count(last, 'balance_deleted')}"
    )
    if _has_wf_counts(last):
        text += (
            f"; удалено наблюдений WFM {_count(last, 'wf_observations_deleted')}, "
            f"пустых gone-ордеров WFM {_count(last, 'wf_orders_seen_deleted')}"
        )
    return (
        text
        + f"; сохранено unresolved "
        f"{_count(last, 'kept_unresolved')}, ожидающих plat "
        f"{_count(last, 'kept_pending_plat')}; backup: {backup}"
    )


class LedgerRetentionDialog(QDialog):
    """Two-step confirmation with a period selector, async preview and backup warning."""

    #: request a fresh async preview for the selected number of days (debounced)
    preview_requested = Signal(int)

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        *,
        days: int = RETENTION_DEFAULT_DAYS,
    ) -> None:
        super().__init__(parent)
        self._confirm_step = 0
        self._has_work = False
        self._closed = False
        try:
            initial = int(days)
        except (TypeError, ValueError):
            initial = RETENTION_DEFAULT_DAYS
        initial = max(1, min(RETENTION_MAX_DAYS, initial))
        self.setWindowTitle("Очистить старую историю LedgerX")
        self.setModal(True)
        self.setMinimumWidth(560)
        self.setStyleSheet(_DIALOG_FULL_STYLE)
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(_PREVIEW_DEBOUNCE_MS)
        self._preview_timer.timeout.connect(self._emit_preview_request)
        self._build(initial)
        self._update_cutoff()
        self._preview_label.setText("Оцениваю объём…")
        self._btn_confirm.setEnabled(False)
        self._schedule_preview()

    # ------------------------------------------------------------------ build
    def _build(self, initial_days: int) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(8)

        root.addWidget(_kicker("LedgerX"))
        title = QLabel(theme.caps("Очистить старую историю"))
        title.setObjectName("dialogTitle")
        root.addWidget(title)
        root.addWidget(_rule(soft=True))

        warning = QLabel(WARNING_TEXT)
        warning.setObjectName("hint")
        warning.setWordWrap(True)
        warning.setStyleSheet(
            f"color: {theme.AMBER}; font-family: {theme.STACK_BODY}; font-size: 12px;"
            " background: transparent;"
        )
        self._warning_label = warning
        root.addWidget(warning)

        backup_text = (
            "Перед удалением автоматически создаётся полная резервная копия базы SQLite "
            "(backup) в папке:\n"
            f"{app_data_dir() / 'backups'}\n"
            "Путь к созданному файлу будет показан после операции. Отмена или закрытие "
            "окна ничего не меняет и backup не создаёт."
        )
        backup_label = QLabel(backup_text)
        backup_label.setObjectName("hint")
        backup_label.setWordWrap(True)
        backup_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._backup_label = backup_label
        root.addWidget(backup_label)

        row = QHBoxLayout()
        row.setSpacing(8)
        cap = QLabel("Удалять записи старше:")
        cap.setObjectName("field")
        row.addWidget(cap)
        self._days_spin = QSpinBox()
        self._days_spin.setRange(1, RETENTION_MAX_DAYS)
        self._days_spin.setValue(initial_days)
        self._days_spin.setSuffix(" дн.")
        self._days_spin.setMinimumWidth(140)
        self._days_spin.setToolTip(
            "Минимум 1 день; отсечка = сейчас минус выбранное число дней. "
            "Данные моложе отсечки не удаляются."
        )
        self._days_spin.valueChanged.connect(self._on_days_changed)
        row.addWidget(self._days_spin)
        row.addStretch(1)
        root.addLayout(row)

        self._cutoff_label = QLabel("")
        self._cutoff_label.setObjectName("hint")
        self._cutoff_label.setWordWrap(True)
        root.addWidget(self._cutoff_label)

        self._preview_label = QLabel("")
        self._preview_label.setObjectName("hint")
        self._preview_label.setWordWrap(True)
        self._preview_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        root.addWidget(self._preview_label)

        self._confirm_hint = QLabel("")
        self._confirm_hint.setObjectName("hint")
        self._confirm_hint.setWordWrap(True)
        root.addWidget(self._confirm_hint)

        self._btn_confirm = QPushButton(_CONFIRM_TEXT)
        self._btn_confirm.setObjectName("danger")
        self._btn_confirm.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_confirm.clicked.connect(self._on_confirm_clicked)
        self._btn_cancel = QPushButton("Отмена")
        self._btn_cancel.setObjectName("secondary")
        self._btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_cancel.clicked.connect(self.reject)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch(1)
        buttons.addWidget(self._btn_cancel)
        buttons.addWidget(self._btn_confirm)
        root.addLayout(buttons)

    # ------------------------------------------------------------------ lifecycle
    def done(self, result: int) -> None:  # noqa: N802
        self._closed = True
        try:
            self._preview_timer.stop()
        except Exception:  # noqa: BLE001
            pass
        super().done(result)

    # ------------------------------------------------------------------ logic
    def days(self) -> int:
        return int(self._days_spin.value())

    def _reset_confirm(self) -> None:
        self._confirm_step = 0
        try:
            self._btn_confirm.setText(_CONFIRM_TEXT)
        except Exception:  # noqa: BLE001
            pass

    def _update_cutoff(self) -> None:
        days = self.days()
        cutoff = time.time() - float(days) * 86400.0
        self._cutoff_label.setText(
            f"Отсечка: {_fmt_ts(cutoff)} ({days} дн. назад). Записи новее отсечки и "
            "unresolved-расхождения сохраняются."
        )

    def _schedule_preview(self) -> None:
        if self._closed:
            return
        self._preview_timer.start()

    def _emit_preview_request(self) -> None:
        if self._closed:
            return
        self.preview_requested.emit(self.days())

    def _on_days_changed(self, _value: int) -> None:
        self._reset_confirm()
        self._has_work = False
        self._btn_confirm.setEnabled(False)
        self._preview_label.setText("Оцениваю объём…")
        self._update_cutoff()
        self._schedule_preview()

    def set_preview(self, payload: Any) -> None:
        """Apply a worker preview result for the currently selected period.

        Ignored after the dialog was closed or when the result belongs to a
        different number of days (late answer from an earlier request).
        """
        if self._closed:
            return
        stats = payload if isinstance(payload, Mapping) else {}
        days = stats.get("days")
        if days is not None:
            if isinstance(days, bool) or not isinstance(days, int) or int(days) != self.days():
                return
        if not stats.get("ok", True):
            self._has_work = True
            self._preview_label.setText(
                "Не удалось оценить объём: "
                + str(stats.get("error") or "неизвестная ошибка")
            )
            self._btn_confirm.setEnabled(True)
            return
        if not bool(stats.get("changed")):
            self._has_work = False
            self._preview_label.setText(
                "Удалять нечего: записей старше выбранного срока нет."
            )
            self._btn_confirm.setEnabled(False)
            self._reset_confirm()
            return
        self._has_work = True
        dedupe = _count(stats, "kept_dedupe_events") + _count(stats, "kept_dedupe_plat")
        text = (
            "Будет удалено: событий "
            f"{_count(stats, 'events_deleted')}, платиновых операций "
            f"{_count(stats, 'plat_deleted')}, снимков баланса "
            f"{_count(stats, 'balance_deleted')}. Останутся: unresolved "
            f"{_count(stats, 'kept_unresolved')}, ожидающих/неподтверждённых plat "
            f"{_count(stats, 'kept_pending_plat')}, строк с dedupe-ключами {dedupe}."
        )
        if _has_wf_counts(stats):
            text += (
                " WFM: будет удалено наблюдений "
                f"{_count(stats, 'wf_observations_deleted')} и пустых gone-ордеров "
                f"{_count(stats, 'wf_orders_seen_deleted')}; сохранятся "
                "pending-наблюдений "
                f"{_count(stats, 'wf_observations_kept_pending')}, защищённых ордеров "
                f"{_count(stats, 'wf_orders_seen_kept_protected')}, журнал продаж "
                f"wf_sale_applied {_count(stats, 'wf_sale_applied_kept')}, маркеры "
                f"аккаунтов {_count(stats, 'wf_order_accounts_kept')}."
            )
        self._preview_label.setText(text)
        self._btn_confirm.setEnabled(True)

    def _on_confirm_clicked(self) -> None:
        if not self._btn_confirm.isEnabled() or not self._has_work:
            return
        if self._confirm_step == 0:
            self._confirm_step = 1
            self._btn_confirm.setText(_CONFIRMED_TEXT)
            self._confirm_hint.setText(
                "Нажмите кнопку ещё раз для окончательного подтверждения. Отмена или "
                "закрытие окна — ничего не будет удалено."
            )
            return
        self._confirm_step = 0
        self.accept()
