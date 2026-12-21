"""Dialogs for v0.1.1: readiness self-check and "About HavvFrame".

Both dialogs are pure presentation over plain data:

* :class:`SelfCheckDialog` listens to ``controller.selfcheck_done`` and renders
  the list of check dicts produced by :mod:`havvframe.core.selfcheck`;
* :class:`AboutDialog` shows the version, a short changelog and the safety
  statement (no network, no external links required).

``format_checks_html`` / ``format_summary`` are module-level helpers so they can
be unit-tested without instantiating a widget.  All check text is HTML-escaped
and the self-check results never contain user paths or other PII.
"""
from __future__ import annotations

import html
from typing import Any, Optional, Sequence

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from ..core.selfcheck import overall_level, summary_counts
from .icons import make_app_icon

__all__ = [
    "ABOUT_CHANGELOG",
    "ABOUT_SAFETY",
    "AboutDialog",
    "SelfCheckDialog",
    "format_checks_html",
    "format_level_mark",
    "format_summary",
]

_LEVEL_MARK = {"ok": "✓", "warn": "⚠", "fail": "✗"}
_LEVEL_COLOR = {"ok": "#9ad0a0", "warn": "#e0b060", "fail": "#e59a8a"}

_DIALOG_STYLE = """
QDialog { background: #0e121a; color: #e8e2d2; font-size: 13px; }
QLabel { color: #e8e2d2; }
QLabel#dialogTitle { font-size: 18px; font-weight: 700; color: #f0d79a; }
QLabel#subtitle { color: #9aa3b2; font-size: 12px; }
QLabel#summary { color: #d8d2c0; font-size: 13px; font-weight: 600; }
QLabel#safety { color: #8a94a6; font-size: 11px; }
QFrame#card { background: #151b26; border: 1px solid #2a3342; border-radius: 10px; }
QScrollArea { border: none; background: transparent; }
QScrollArea > QWidget > QWidget { background: transparent; }
QPushButton { background: #1d2635; color: #e8e2d2; border: 1px solid #3a465a; border-radius: 8px; padding: 8px 14px; }
QPushButton:hover { background: #263349; }
QPushButton#primary { background: #3a2f17; border-color: #c8aa69; color: #f6e3b4; font-weight: 700; }
QPushButton#primary:hover { background: #4a3b1c; }
QPushButton:disabled { color: #6b7382; background: #161c27; border-color: #242d3b; }
QSpinBox { background: #0e141e; color: #e8e2d2; border: 1px solid #3a465a; border-radius: 7px; padding: 4px 6px; min-width: 90px; }
QSpinBox:focus { border-color: #c8aa69; }
QSpinBox::up-button, QSpinBox::down-button { width: 0px; height: 0px; border: none; background: transparent; }
QSpinBox::up-arrow, QSpinBox::down-arrow { width: 0px; height: 0px; image: none; }
QCheckBox { color: #e8e2d2; spacing: 8px; }
"""

#: Short "what's new" list for the About dialog (v0.1.1, for friends).
ABOUT_CHANGELOG: tuple[str, ...] = (
    "Один экземпляр: повторный запуск показывает окно уже работающего HavvFrame — "
    "не появляется второй HUD и второй DBWIN-слушатель.",
    "«Проверить готовность»: пошаговая проверка (каталог, EE.log/DBWIN, OCR, "
    "AlecaFrame, Market, путь к игре, экран) с понятными подсказками.",
    "Настройки: папка Warframe (вручную / «Автоопределить»), сдвиг HUD по X и Y "
    "в эталонных пикселях 2560×1440 (масштабируется под твоё разрешение).",
    "Совместимость: 1080p / 1440p / 4K, 21:9 и увеличенный UI — в пределах "
    "проверенных раскладок; для остальных показывается предупреждение.",
    "«О программе», «Открыть папку логов» и понятные ошибки запуска "
    "(Warframe уже запущена / Steam не запущен / путь не найден).",
)

ABOUT_SAFETY = (
    "Безопасный режим: только EE.log, скриншот/OCR, HUD, публичный API Warframe.Market "
    "и локальный кэш AlecaFrame. Без перехвата трафика, чтения памяти и изменения файлов "
    "игры. Стороннее ПО в Warframe — «use at your own risk»."
)


# ---------------------------------------------------------------------------
# Pure formatting helpers
# ---------------------------------------------------------------------------
def format_level_mark(level: Any) -> str:
    """``ok`` → ✓, ``warn`` → ⚠, ``fail`` → ✗ (unknown → •)."""
    return _LEVEL_MARK.get(str(level or ""), "•")


def format_checks_html(checks: Sequence[dict[str, Any]]) -> str:
    """Render self-check results as QLabel-friendly rich text (HTML-escaped)."""
    if not checks:
        return "<span style='color:#9aa3b2'>Проверка ещё не выполнялась.</span>"
    rows: list[str] = []
    for check in checks:
        level = str(check.get("level") or "warn")
        color = _LEVEL_COLOR.get(level, "#d8d2c0")
        title = html.escape(str(check.get("title") or check.get("id") or ""))
        detail = html.escape(str(check.get("detail") or ""))
        hint = html.escape(str(check.get("hint") or ""))
        row = (
            "<div style='margin-bottom:10px'>"
            f"<span style='color:{color}; font-weight:700'>"
            f"{format_level_mark(level)} {title}</span>"
        )
        if detail:
            row += f"<br><span style='color:#d8d2c0'>{detail}</span>"
        if hint and level != "ok":
            row += f"<br><span style='color:#9aa3b2; font-size:11px'>→ {hint}</span>"
        row += "</div>"
        rows.append(row)
    return "".join(rows)


def format_summary(checks: Sequence[dict[str, Any]]) -> str:
    """One-line summary for the top of the self-check dialog."""
    if not checks:
        return "Проверка не выполнялась"
    counts = summary_counts(checks)
    if counts.get("fail"):
        return (
            f"Есть проблемы: {counts.get('fail', 0)} ✗ · {counts.get('warn', 0)} ⚠ · "
            f"{counts.get('ok', 0)} ✓ — исправь отмеченное и нажми «Повторить»"
        )
    if counts.get("warn"):
        return (
            f"Почти готово: {counts.get('ok', 0)} ✓ · {counts.get('warn', 0)} ⚠ — "
            "играть можно, но часть функций может быть недоступна"
        )
    return f"Всё готово: {counts.get('ok', 0)} из {counts.get('total', 0)} проверок пройдено ✓"


# ---------------------------------------------------------------------------
# Self-check dialog
# ---------------------------------------------------------------------------
class SelfCheckDialog(QDialog):
    """Non-blocking readiness dialog: results list, hints and "Повторить"."""

    def __init__(self, controller: Any, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._controller = controller
        self._checks: list[dict[str, Any]] = []
        self._running = False
        self.setWindowTitle("Проверка готовности — HavvFrame")
        self.setWindowIcon(make_app_icon(64))
        self.setModal(False)
        self.resize(640, 580)
        self.setStyleSheet(_DIALOG_STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(10)

        head = QHBoxLayout()
        icon = QLabel()
        icon.setPixmap(make_app_icon(40).pixmap(40, 40))
        head.addWidget(icon)
        titles = QVBoxLayout()
        title = QLabel("Проверка готовности")
        title.setObjectName("dialogTitle")
        subtitle = QLabel(
            "Что уже работает и что стоит поправить до игры. Проверка идёт в фоне и не мешает HUD."
        )
        subtitle.setObjectName("subtitle")
        subtitle.setWordWrap(True)
        titles.addWidget(title)
        titles.addWidget(subtitle)
        head.addLayout(titles, 1)
        root.addLayout(head)

        self._summary_label = QLabel("Проверяем готовность…")
        self._summary_label.setObjectName("summary")
        self._summary_label.setWordWrap(True)
        root.addWidget(self._summary_label)

        card = QFrame()
        card.setObjectName("card")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(14, 12, 14, 12)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._content_label = QLabel("")
        self._content_label.setObjectName("selfcheckContent")
        self._content_label.setTextFormat(Qt.TextFormat.RichText)
        self._content_label.setWordWrap(True)
        self._content_label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self._content_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._scroll.setWidget(self._content_label)
        card_layout.addWidget(self._scroll)
        root.addWidget(card, 1)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self._retry_button = QPushButton("↻ Повторить")
        self._retry_button.setObjectName("primary")
        self._retry_button.clicked.connect(self.start)
        buttons.addWidget(self._retry_button)
        self._close_button = QPushButton("Закрыть")
        self._close_button.clicked.connect(self.close)
        buttons.addWidget(self._close_button)
        root.addLayout(buttons)

        try:
            controller.selfcheck_done.connect(self._on_results)
        except Exception:  # noqa: BLE001 - fake controllers in tests may lack the signal
            pass

    # ------------------------------------------------------------------ API
    @property
    def checks(self) -> list[dict[str, Any]]:
        return list(self._checks)

    @property
    def is_running(self) -> bool:
        return self._running

    def start(self) -> None:
        """Ask the controller for a fresh check and show a waiting state."""
        self._running = True
        self._retry_button.setEnabled(False)
        self._summary_label.setText("Проверяем готовность…")
        self._content_label.setText(
            "<span style='color:#9aa3b2'>Опрашиваю каталог, EE.log, OCR, AlecaFrame, "
            "Market и экран…</span>"
        )
        try:
            self._controller.run_selfcheck()
        except Exception as exc:  # noqa: BLE001
            self._running = False
            self._retry_button.setEnabled(True)
            self._content_label.setText(
                f"<span style='color:#e59a8a'>✗ Не удалось запустить проверку "
                f"({html.escape(type(exc).__name__)})</span>"
            )
            self._summary_label.setText("Проверка не выполнена")

    # ------------------------------------------------------------------ slots
    def _on_results(self, checks: object) -> None:
        items = [c for c in (checks or []) if isinstance(c, dict)]  # type: ignore[union-attr]
        self._running = False
        self._checks = items
        self._retry_button.setEnabled(True)
        try:
            self._summary_label.setText(format_summary(items))
            self._content_label.setText(format_checks_html(items))
            self._scroll.verticalScrollBar().setValue(0)
        except RuntimeError:  # dialog was already deleted
            return
        # Keep a machine-readable level for the window title / tests.
        self.setProperty("overall_level", overall_level(items))


# ---------------------------------------------------------------------------
# About dialog
# ---------------------------------------------------------------------------
class AboutDialog(QDialog):
    """Version, short changelog and the safety statement."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("О программе — HavvFrame")
        self.setWindowIcon(make_app_icon(64))
        self.setModal(True)
        self.resize(600, 500)
        self.setStyleSheet(_DIALOG_STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(10)

        head = QHBoxLayout()
        icon = QLabel()
        icon.setPixmap(make_app_icon(48).pixmap(48, 48))
        head.addWidget(icon)
        titles = QVBoxLayout()
        title = QLabel("HavvFrame")
        title.setObjectName("dialogTitle")
        self._version_label = QLabel(
            f"версия {__version__} · цены реликвий Warframe поверх игры · безопасный режим"
        )
        self._version_label.setObjectName("subtitle")
        self._version_label.setWordWrap(True)
        titles.addWidget(title)
        titles.addWidget(self._version_label)
        head.addLayout(titles, 1)
        root.addLayout(head)

        card = QFrame()
        card.setObjectName("card")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(14, 12, 14, 12)
        card_layout.setSpacing(6)
        self._changelog_label = QLabel()
        self._changelog_label.setObjectName("changelog")
        self._changelog_label.setTextFormat(Qt.TextFormat.RichText)
        self._changelog_label.setWordWrap(True)
        bullets = (
            "<div style='margin-bottom:8px'><span style='color:#c8aa69; font-weight:700'>"
            "Что нового в v0.1.1</span></div>"
        ) + "".join(
            f"<div style='margin-bottom:6px'>• {html.escape(item)}</div>" for item in ABOUT_CHANGELOG
        )
        self._changelog_label.setText(bullets)
        card_layout.addWidget(self._changelog_label)
        root.addWidget(card)

        safety = QLabel(ABOUT_SAFETY)
        safety.setObjectName("safety")
        safety.setWordWrap(True)
        root.addWidget(safety)

        credits = QLabel(
            "Данные: Warframe.Market (публичный API), каталог Warframe, кэш AlecaFrame. "
            "HavvFrame не связан с Digital Extremes и Warframe.Market."
        )
        credits.setObjectName("subtitle")
        credits.setWordWrap(True)
        root.addWidget(credits)

        root.addStretch(1)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self._close_button = QPushButton("Закрыть")
        self._close_button.setObjectName("primary")
        self._close_button.clicked.connect(self.accept)
        buttons.addWidget(self._close_button)
        root.addLayout(buttons)

    @property
    def version_text(self) -> str:
        return self._version_label.text()

    @property
    def changelog_text(self) -> str:
        return self._changelog_label.text()
