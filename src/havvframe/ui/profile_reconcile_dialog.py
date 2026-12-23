"""Stage 11: «Сверить валюты и профиль» — ручная сверка пяти полей LedgerX.

The dialog has exactly five lines: platinum, credits, ducats, endo and
profile rank (``player_level``).  Known values are prefilled; an unknown value
is an empty line with an explicit «неизвестно» label (never 0) and an empty
line always means «не подтверждаю / не меняю».  Input uses ``QLineEdit`` with a
decimal-only validator and ``int()`` (not a 32-bit ``QSpinBox``/``QIntValidator``):
credits may exceed 2**31 and the accepted range ends at 2**63-1.

Before applying, the dialog shows the old→new diff and the consequences:
platinum becomes a fresh anchor at «now», the pending tail/conflict becomes
unconfirmed (not replayed into the live balance), manual values override the
snapshot fields, and ONLY these five fields are in scope — mastery_xp, avatar,
loadout, foundry and inventory are not checked.  A failed commit keeps the
draft, shows «Обновить и проверить снова» and never retries automatically.
"""
from __future__ import annotations

import time
from typing import Any, Mapping, Optional

from PySide6.QtCore import QRegularExpression, Qt
from PySide6.QtGui import QRegularExpressionValidator
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..inventory.ledger import PROFILE_RECONCILE_FIELDS, PROFILE_RECONCILE_MAX
from . import theme
from .dialogs import _DIALOG_FULL_STYLE, _kicker, _rule

__all__ = [
    "ProfileReconcileDialog",
    "profile_reconcile_status_text",
    "PROFILE_RECONCILE_MAX",
]

_FIELD_LABELS: dict[str, str] = {
    "platinum": "Платина",
    "credits": "Кредиты",
    "ducats": "Дукаты",
    "endo": "Эндо",
    "player_level": "Ранг профиля (player_level)",
}

_CONSEQUENCES_TEXT = (
    "Последствия: платина станет новым якорем на момент сверки; хвост pending и "
    "активный конфликт кошелька будут сняты и сохранены в подтверждении как "
    "unconfirmed (не вернутся в живой баланс). Ручные значения credits/ducats/endo/"
    "player_level перекроют snapshot-поля и получат source=manual_reconcile. "
    "Сверка только этих 5 полей: mastery_xp, аватар, лоадаут, кузница и инвентарь "
    "не проверяются. Новых событий журнала не будет; ledger_plat не меняется."
)

_INVALID_WALLET_WARNING = (
    "Запись кошелька wallet_v1 повреждена и будет заменена новым ручным якорем. "
    "Старые pending-операции могут быть нечитаемы — их невозможно сохранить как "
    "unconfirmed."
)


def _fmt_as_of(value: Any) -> str:
    try:
        ts = float(value)
    except (TypeError, ValueError):
        return ""
    if ts <= 0:
        return ""
    try:
        return time.strftime("%d.%m.%Y %H:%M", time.localtime(ts))
    except (OverflowError, OSError, ValueError):
        return ""


def _provenance_text(prov: Any, value: Any) -> str:
    """Short honest source/as_of line (never claims «сейчас» for snapshot values)."""
    if value is None:
        return "неизвестно"
    entry = prov if isinstance(prov, Mapping) else {}
    source = str(entry.get("source") or "")
    when = _fmt_as_of(entry.get("as_of"))
    if source == "manual_reconcile":
        base = "сверено вручную"
    elif source == "snapshot+pending":
        base = "снимок + операции"
    elif source or when:
        base = f"из снимка/источник: {source or '—'}"
    else:
        base = "источник неизвестен"
    return f"{base} · на {when}" if when else base


def profile_reconcile_status_text(status: Any) -> str:
    """Honest one-line coverage label for the last manual profile confirmation."""
    if not isinstance(status, Mapping):
        return "Валюты и профиль вручную не сверялись."
    if status.get("scope") != "profile_numeric" or status.get("source") != "manual_reconcile":
        return "Валюты и профиль вручную не сверялись."
    try:
        ts = float(status.get("confirmed_at"))
        when = time.strftime("%d.%m.%Y %H:%M", time.localtime(ts))
    except (TypeError, ValueError, OverflowError, OSError):
        return "Валюты и профиль вручную не сверялись."
    checked = status.get("checked_fields")
    names = [
        _FIELD_LABELS.get(str(f), str(f))
        for f in checked if isinstance(f, str) and str(f) in _FIELD_LABELS
    ] if isinstance(checked, (list, tuple)) else []
    confirmed = f" Подтверждено: {', '.join(names)}." if names else ""
    return (
        f"Валюты и профиль сверены вручную: {when}; platinum/credits/ducats/endo/"
        f"player_level только на момент; mastery_xp/аватар/лоадаут и инвентарь не "
        f"проверялись.{confirmed}"
    )


class ProfileReconcileDialog(QDialog):
    """«Сверить валюты и профиль» — five editable numeric draft lines."""

    def __init__(self, controller: Any, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._controller = controller
        self._token: Optional[dict[str, Any]] = None
        self._values: dict[str, Any] = {f: None for f in PROFILE_RECONCILE_FIELDS}
        self._provenance: dict[str, Any] = {}
        self._wallet_state: dict[str, Any] = {}
        self._edits: dict[str, QLineEdit] = {}
        self._prov_labels: dict[str, QLabel] = {}
        self._conflict = False
        self._applying = False
        self._closed = False
        self._result: Optional[dict[str, Any]] = None
        self._inv_signal: Any = None
        self.setWindowTitle("Сверить валюты и профиль")
        self.setModal(True)
        self.resize(760, 620)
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
        title = QLabel(theme.caps("Сверить валюты и профиль"))
        title.setObjectName("dialogTitle")
        root.addWidget(title)
        coverage = QLabel(
            "Ручной baseline только для пяти числовых полей профиля: платина, кредиты, "
            "дукаты, эндо, ранг профиля. Известные значения предзаполнены; пустое поле — "
            "«не подтверждаю / не меняю», неизвестное поле остаётся пустым (не 0). "
            "mastery_xp не вводится (это оценка, а не отображаемое в игре число); "
            "аватар, опыт, лоадаут, кузница и инвентарь не затрагиваются."
        )
        coverage.setObjectName("hint")
        coverage.setWordWrap(True)
        root.addWidget(coverage)

        validator = QRegularExpressionValidator(QRegularExpression(r"[0-9]{0,19}"), self)
        for field in PROFILE_RECONCILE_FIELDS:
            row = QHBoxLayout()
            row.setSpacing(8)
            label = QLabel(_FIELD_LABELS[field])
            label.setMinimumWidth(210)
            row.addWidget(label)
            edit = QLineEdit(self)
            edit.setObjectName("profileReconcileInput")
            edit.setValidator(validator)
            edit.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            edit.setPlaceholderText("неизвестно")
            edit.setToolTip(
                "Только цифры, 0…2^63-1. Пустое поле = не подтверждаю и не меняю это поле."
            )
            edit.textChanged.connect(self._on_text_changed)
            self._edits[field] = edit
            row.addWidget(edit, 1)
            prov = QLabel("")
            prov.setObjectName("hint")
            prov.setMinimumWidth(230)
            prov.setWordWrap(True)
            self._prov_labels[field] = prov
            row.addWidget(prov, 1)
            root.addLayout(row)

        self._preview = QLabel("")
        self._preview.setObjectName("hint")
        self._preview.setWordWrap(True)
        root.addWidget(self._preview)

        consequences = QLabel(_CONSEQUENCES_TEXT)
        consequences.setObjectName("hint")
        consequences.setWordWrap(True)
        self._consequences = consequences
        root.addWidget(consequences)

        self._wallet_warning = QLabel("")
        self._wallet_warning.setObjectName("hint")
        self._wallet_warning.setWordWrap(True)
        self._wallet_warning.setStyleSheet(
            f"color: {theme.AMBER}; font-family: {theme.STACK_BODY}; font-size: 12px;"
            " background: transparent;"
        )
        self._wallet_warning.setVisible(False)
        root.addWidget(self._wallet_warning)

        root.addWidget(_rule(soft=True))

        self._error_label = QLabel("")
        self._error_label.setObjectName("hint")
        self._error_label.setWordWrap(True)
        self._error_label.setVisible(False)
        root.addWidget(self._error_label)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        self._btn_refresh = QPushButton("Обновить и проверить снова")
        self._btn_refresh.setObjectName("ghost")
        self._btn_refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_refresh.setToolTip(
            "Перечитать LedgerX и получить новый токен. Введённые значения сохранятся."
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
        self._btn_apply = QPushButton("Подтвердить и применить")
        self._btn_apply.setObjectName("primary")
        self._btn_apply.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_apply.setDefault(True)
        self._btn_apply.clicked.connect(self._submit)
        footer.addWidget(self._btn_apply)
        root.addLayout(footer)

    # ------------------------------------------------------------------ open / refresh
    def _open(self) -> Any:
        fn = getattr(self._controller, "profile_reconcile_open", None)
        if not callable(fn):
            return {"ok": False, "error": "Сверка валют и профиля недоступна в этом контроллере"}
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"Не удалось открыть сверку: {type(exc).__name__}"}

    def _load_initial(self) -> None:
        self._apply_payload(self._open(), keep_draft=None)

    def _draft_snapshot(self) -> dict[str, str]:
        return {field: edit.text() for field, edit in self._edits.items()}

    def _apply_payload(self, payload: Any, keep_draft: Optional[dict[str, str]]) -> bool:
        if not isinstance(payload, Mapping) or not payload.get("ok"):
            error = ""
            if isinstance(payload, Mapping):
                error = str(payload.get("error") or "")
            self._token = None
            self._show_error(error or "Сверка валют и профиля недоступна")
            self._btn_apply.setEnabled(False)
            self._btn_refresh.setVisible(True)
            self._update_preview()
            return False
        token = payload.get("token")
        if not isinstance(token, Mapping):
            self._token = None
            self._show_error("Повреждённый токен сверки")
            self._btn_apply.setEnabled(False)
            self._btn_refresh.setVisible(True)
            return False
        values = token.get("values")
        provenance = token.get("provenance")
        wallet_state = token.get("wallet_state")
        self._token = dict(token)
        self._values = {
            field: (values or {}).get(field) if isinstance(values, Mapping) else None
            for field in PROFILE_RECONCILE_FIELDS
        }
        self._provenance = dict(provenance) if isinstance(provenance, Mapping) else {}
        self._wallet_state = dict(wallet_state) if isinstance(wallet_state, Mapping) else {}
        self._conflict = False
        for field in PROFILE_RECONCILE_FIELDS:
            edit = self._edits[field]
            value = self._values.get(field)
            if keep_draft is not None and field in keep_draft:
                text = str(keep_draft.get(field) or "")
            else:
                text = "" if value is None else str(int(value))
            edit.blockSignals(True)
            try:
                edit.setText(text)
            finally:
                edit.blockSignals(False)
            edit.setPlaceholderText("неизвестно")
            current = "неизвестно" if value is None else str(value)
            prov_entry = self._provenance.get(field)
            self._prov_labels[field].setText(_provenance_text(prov_entry, value))
            self._prov_labels[field].setToolTip(
                f"{_FIELD_LABELS[field]}: сейчас в книге — {current}; "
                f"source={str((prov_entry or {}).get('source') or '—') if isinstance(prov_entry, Mapping) else '—'}"
            )
        self._btn_apply.setEnabled(True)
        self._update_wallet_warning()
        self._update_preview()
        return True

    def _update_wallet_warning(self) -> None:
        conflict = self._wallet_state.get("conflict")
        reason = str(conflict.get("reason") or "") if isinstance(conflict, Mapping) else ""
        pending = self._wallet_state.get("pending") or []
        # Pending deltas parked in the conflict (mismatch/ambiguous/no_anchor or
        # readable entries of an invalid_wallet record) live in conflict["pending"]
        # — not only in wallet["pending"].  Count the whole chain for the warning.
        conflict_pending: list[Mapping[str, Any]] = []
        cur: Any = conflict
        while isinstance(cur, Mapping):
            for entry in cur.get("pending") or []:
                if isinstance(entry, Mapping):
                    conflict_pending.append(entry)
            cur = cur.get("previous")
        readable = len(pending) + len(conflict_pending)
        if reason == "invalid_wallet":
            if readable:
                self._wallet_warning.setText(
                    _INVALID_WALLET_WARNING
                    + f" Читаемых pending найдено: {readable} — их id/delta будут сохранены "
                    "в подтверждении как unconfirmed; нечитаемые записи восстановить нельзя."
                )
            else:
                self._wallet_warning.setText(_INVALID_WALLET_WARNING)
            self._wallet_warning.setVisible(True)
        elif reason:
            self._wallet_warning.setText(
                f"Активный конфликт кошелька ({reason}) будет снят ручной платиной; "
                f"неподтверждённые pending ({readable}) сохранятся как unconfirmed."
            )
            self._wallet_warning.setVisible(True)
        elif pending and isinstance(self._values.get("platinum"), int):
            self._wallet_warning.setText(
                f"В кошельке {len(pending)} неподтверждённых операции: вошедший в введённую "
                "платину префикс считается подтверждённым, хвост станет unconfirmed."
            )
            self._wallet_warning.setVisible(True)
        else:
            self._wallet_warning.setVisible(False)

    # ------------------------------------------------------------------ draft / validation
    def _targets(self) -> tuple[dict[str, int], str]:
        targets: dict[str, int] = {}
        for field in PROFILE_RECONCILE_FIELDS:
            # No silent normalization: ``" 123"``/``"123 "`` are invalid input, not 123.
            raw = self._edits[field].text()
            if raw == "":
                continue  # пустое поле = не подтверждаю / не меняю
            label = _FIELD_LABELS[field]
            if not (raw.isascii() and raw.isdigit()):
                return {}, (
                    f"{label}: нужно целое неотрицательное число (только цифры, без пробелов)"
                )
            value = int(raw)
            if value > PROFILE_RECONCILE_MAX:
                return {}, (
                    f"{label}: число больше допустимого максимума {PROFILE_RECONCILE_MAX}"
                )
            targets[field] = value
        return targets, ""

    def _update_preview(self) -> None:
        targets, error = self._targets()
        lines: list[str] = []
        for field in PROFILE_RECONCILE_FIELDS:
            if field not in targets:
                continue
            old = self._values.get(field)
            new = targets[field]
            label = _FIELD_LABELS[field]
            old_text = "неизвестно" if old is None else str(old)
            if old == new:
                lines.append(f"{label}: {old_text} (без изменений — будет подтверждено вручную)")
            else:
                suffix = ""
                if field == "platinum":
                    suffix = " (новый якорь; pending-хвост/конфликт → unconfirmed)"
                lines.append(f"{label}: {old_text} → {new}{suffix}")
        if error:
            self._preview.setText("Проверьте ввод: " + error)
        elif not lines:
            self._preview.setText(
                "Черновик пуст: укажите хотя бы одно значение — пустые поля не подтверждаются."
            )
        else:
            self._preview.setText("Будет применено:\n" + "\n".join(lines))

    def _on_text_changed(self, *_args: Any) -> None:
        self._update_preview()

    def _show_error(self, text: str) -> None:
        text = str(text or "")
        self._error_label.setText(text)
        self._error_label.setVisible(bool(text))
        if text:
            self._error_label.setStyleSheet(
                f"color: {theme.AMBER if self._conflict else theme.RED};"
                f" font-family: {theme.STACK_BODY}; font-size: 12px; background: transparent;"
            )

    # ------------------------------------------------------------------ commit / conflicts
    def _submit(self) -> None:
        if self._applying or self._token is None:
            return
        targets, error = self._targets()
        if error:
            self._conflict = False
            self._show_error(error)
            return
        if not targets:
            self._conflict = False
            self._show_error(
                "Не выбрано ни одного поля: пустое поле — «не подтверждаю / не меняю». "
                "Укажите хотя бы одно значение."
            )
            return
        fn = getattr(self._controller, "profile_reconcile_commit", None)
        if not callable(fn):
            self._conflict = False
            self._show_error("Сверка валют и профиля недоступна в этом контроллере")
            return
        token = dict(self._token)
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
        # The controller consumed the session even on failure: keep the draft,
        # never retry automatically, only offer an explicit token refresh.
        self._token = None
        self._conflict = bool(result.get("conflict")) if isinstance(result, Mapping) else False
        error = str(result.get("error") or "") if isinstance(result, Mapping) else ""
        error = error or "Не удалось применить сверку"
        if "черновик" not in error.casefold():
            error += " Черновик сохранён — обновите данные и проверьте снова."
        self._show_error(error)
        self._btn_refresh.setVisible(True)
        self._btn_apply.setEnabled(False)
        self._update_preview()

    def _refresh_current_token(self) -> None:
        if self._applying:
            return
        draft = self._draft_snapshot()
        # A failed initial open leaves every line empty: there is no draft worth
        # preserving, so the fresh token prefills the known values again.  After a
        # failed commit the entered draft is kept verbatim.
        keep = draft if any(str(v or "").strip() for v in draft.values()) else None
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
        fn = getattr(self._controller, "profile_reconcile_close", None)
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
