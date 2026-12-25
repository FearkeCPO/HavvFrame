"""Dialogs for v0.1.1: readiness self-check and "About HavvFrame".

Both dialogs are pure presentation over plain data:

* :class:`SelfCheckDialog` listens to ``controller.selfcheck_done`` and renders
  the list of check dicts produced by :mod:`havvframe.core.selfcheck`;
* :class:`AboutDialog` shows the version, a short changelog, the safety
  statement and a clickable link to GitHub Releases.

``format_checks_html`` / ``format_summary`` are module-level helpers so they can
be unit-tested without instantiating a widget.  All check text is HTML-escaped
and the self-check results never contain user paths or other PII.

0.8.0 «Warframe UI»: заголовки — Forum CAPS, над ними маленький GOLD-CAPS kicker,
под шапкой 1 px ``BORDER_GOLD`` hairline, футер отделён ``BORDER_SOFT``; rich-text
цвета — только токены ``theme`` (никаких старых hex).

0.8.0, раунд 2: (B7/S12) ``ABOUT_CHANGELOG`` — канон 0.8.0 (один и тот же список для
диалога и страницы «О программе»), заголовок «ЧТО НОВОГО В v{__version__}»; (W6) в
SelfCheck вместо юникод-глифов ✓/⚠/✗ — текстовые метки ОК/ВНИМАНИЕ/ОШИБКА (Exo 2
CAPS, цвет уровня) и «Совет: …» вместо «→»; (W10) диалог сжимается по числу проверок
и получает строку «Что чинить первым».  ``_DIALOG_STYLE`` остаётся ровно
``theme.DIALOG_QSS``; локальные роли подмешаны в ``_DIALOG_FULL_STYLE``.
"""
from __future__ import annotations

import html
from string import Template
from typing import Any, Optional, Sequence

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices, QFont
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
from ..core.links import RELEASES_URL
from ..core.selfcheck import overall_level, summary_counts
from . import theme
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
_LEVEL_COLOR = {"ok": theme.GREEN, "warn": theme.AMBER, "fail": theme.RED}
#: 0.8.0 (W6): текстовые метки статуса вместо юникод-глифов (см. format_checks_html).
_LEVEL_LABEL = {"ok": "ОК", "warn": "ВНИМАНИЕ", "fail": "ОШИБКА"}
_CAPS_FONT_CSS = "font-family:'Exo 2'"

#: 0.8.0: единый стиль диалогов — те же токены, что у окна (тест проверяет QSpinBox-селекторы).
_DIALOG_STYLE = theme.DIALOG_QSS

#: 0.8.0 — локальные роли диалогов, которых пока нет в ``theme.DIALOG_QSS``.
#: Подмешиваются к DIALOG_QSS в каждом диалоге (``_DIALOG_FULL_STYLE``); сам
#: ``_DIALOG_STYLE`` остаётся ровно ``theme.DIALOG_QSS`` (на него смотрит тест).
_LOCAL_QSS_TEMPLATE = r"""
/* ---------- 0.8.0 local dialog roles (welcome / sell / sold / batch / selfcheck / about) ---------- */
QLabel#dialogKicker {
    font-family: $STACK_CAPS; color: $GOLD; font-size: 11px; font-weight: 600;
    letter-spacing: 1.9px;
}
QLabel#dialogName { color: $TEXT; font-size: 14px; font-weight: 600; }
QLabel#dialogLead { color: $TEXT; font-size: 13px; font-weight: 400; }
QLabel#stepTitle { color: $TEXT; font-size: 13.5px; font-weight: 600; }
QLabel#stepNum {
    font-family: $STACK_CAPS; color: $GOLD; font-size: 13px; font-weight: 600;
    letter-spacing: 1.2px;
}
QLabel#rowTitle { color: $TEXT; font-size: 13px; font-weight: 600; }
QLabel#rowHint { color: $TEXT_MUTED; font-size: 11.5px; font-weight: 400; }
QLabel#colHead {
    font-family: $STACK_CAPS; color: $TEXT_DIM; font-size: 11px; font-weight: 600;
    letter-spacing: 1.2px;
}
QFrame#colHeadRow {
    background: transparent; border: none; border-bottom: 1px solid $BORDER_SOFT;
}
QLabel#advice { color: $TEXT_DIM; font-size: 12px; font-weight: 400; }
QLabel#iconSlot {
    background: $BG_INPUT; border: 1px solid $BORDER_SOFT; color: $GOLD_DIM;
    font-size: 7px;
}
/* compact row spinboxes in the batch dialog (theme QSpinBox min-width 90px is too wide there) */
QSpinBox#rowSpin { min-width: 0px; padding: 0 6px 0 8px; }

QFrame#rule { background: $BORDER_GOLD; border: none; min-height: 1px; max-height: 1px; }
QFrame#ruleSoft { background: $BORDER_SOFT; border: none; min-height: 1px; max-height: 1px; }

/* inset panels: theme's #card/#statTile use BG_PANEL (same as the dialog) — lift them one step */
QDialog QFrame#card, QDialog QFrame#statTile { background: $BG_CARD; border: 1px solid $BORDER; }
"""
_DIALOG_LOCAL_QSS = Template(_LOCAL_QSS_TEMPLATE).substitute(theme._tokens())

#: DIALOG_QSS + локальные роли 0.8.0; этим стилем пользуются все диалоги пакета.
_DIALOG_FULL_STYLE = _DIALOG_STYLE + _DIALOG_LOCAL_QSS


# ---------------------------------------------------------------------------
# Small shared helpers (0.8.0)
# ---------------------------------------------------------------------------
def _caps_display(widget: QWidget) -> None:
    """Показать текст виджета CAPS, не меняя ``widget.text()`` (QSS не умеет text-transform).

    Нужно для кнопок/подписей, чьи строки зафиксированы тестами в обычном регистре
    («Демо HUD», «Обновить цену», «Продать», «предмета к продаже»): визуально они
    становятся CAPS, а ``text()`` остаётся прежним.
    """
    try:
        font = widget.font()
        font.setCapitalization(QFont.Capitalization.AllUppercase)
        widget.setFont(font)
    except Exception:  # noqa: BLE001
        pass


def _kicker(text: str) -> QLabel:
    """Маленькая GOLD CAPS-надпись над заголовком диалога (Exo 2 11/600/+1.9)."""
    lab = QLabel(theme.caps(text))
    lab.setObjectName("dialogKicker")
    return lab


def _rule(soft: bool = False) -> QFrame:
    """1 px hairline-разделитель: ``BORDER_GOLD`` под шапкой, ``BORDER_SOFT`` над футером."""
    line = QFrame()
    line.setObjectName("ruleSoft" if soft else "rule")
    line.setFixedHeight(1)
    return line


#: 0.9.0: канон «Что нового» — один список для AboutDialog и страницы «О программе».
#: Пользовательские формулировки (что изменилось в работе), без отчёта дизайнера/QA.
#: Дословно повторяется в ``ui/pages_misc.py`` (AboutPage) — при правке обновить обе копии.
ABOUT_CHANGELOG: tuple[str, ...] = (
    "LedgerX — самостоятельный учёт: целостные транзакции, ручные сверки стеков, рангов, оборудования, валют, профиля и кузницы, живая платина, подтверждаемые WFM-продажи, резервные копии и очистка истории.",
    "LedgerX: типизированные операции, кузница по заказам и XP экземпляров.",
    "OCR: сканер инвентаря и реликвий, калибровка, фоновый монитор, накопление наблюдений и авто-применение надёжных изменений.",
    "Полный реестр предметов: известные новые предметы добавляются после двух чистых OCR-сессий, нераспознанные — в очередь «Сверить стеки».",
    "Интерфейс: вкладка «Моды», «Обновить цены» в режиме AlecaFrame, просмотр операций, кузницы и экземпляров LedgerX.",
    "Надёжность: OCR-монитор возобновляется для уже открытого экрана, выбирает монитор Warframe и убирает временные файлы OCR.",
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


def _ru_plural(n: int, one: str, few: str, many: str) -> str:
    """Русская форма числительного: 1 ошибка / 2 ошибки / 5 ошибок."""
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not (12 <= n % 100 <= 14):
        return few
    return many


def format_checks_html(checks: Sequence[dict[str, Any]]) -> str:
    """Render self-check results as QLabel-friendly rich text (HTML-escaped, theme tokens only).

    0.8.0 (W6): вместо юникод-глифов ✓/⚠/✗ — текстовые метки ОК / ВНИМАНИЕ / ОШИБКА
    (Exo 2, CAPS, цвет уровня), заголовок — off-white 12/600, детали — TEXT 12,
    подсказка — «Совет: …» 11.5 TEXT_MUTED (без «→»).
    """
    if not checks:
        return (
            f"<span style='color:{theme.TEXT_MUTED}; font-size:12px'>"
            "Проверка ещё не выполнялась.</span>"
        )
    rows: list[str] = []
    for check in checks:
        level = str(check.get("level") or "warn")
        color = _LEVEL_COLOR.get(level, theme.TEXT_DIM)
        label = _LEVEL_LABEL.get(level, "ПРОВЕРКА")
        title = html.escape(str(check.get("title") or check.get("id") or ""))
        detail = html.escape(str(check.get("detail") or ""))
        hint = html.escape(str(check.get("hint") or ""))
        row = (
            "<div style='margin-bottom:12px'>"
            f"<span style=\"{_CAPS_FONT_CSS}; color:{color}; font-size:10.5px; "
            f"font-weight:600\">{label}</span>"
            f"&nbsp;&nbsp;<span style='color:{theme.TEXT}; font-size:12px; "
            f"font-weight:600'>{title}</span>"
        )
        if detail:
            row += (
                f"<br><span style='color:{theme.TEXT}; font-size:12px'>"
                f"{detail}</span>"
            )
        if hint and level != "ok":
            row += (
                f"<br><span style='color:{theme.TEXT_MUTED}; font-size:11.5px'>"
                f"Совет: {hint}</span>"
            )
        row += "</div>"
        rows.append(row)
    return "".join(rows)


def format_summary(checks: Sequence[dict[str, Any]]) -> str:
    """One-line summary for the top of the self-check dialog (0.8.0: словами, без глифов)."""
    if not checks:
        return "Проверка не выполнялась"
    counts = summary_counts(checks)
    fail = int(counts.get("fail", 0) or 0)
    warn = int(counts.get("warn", 0) or 0)
    ok = int(counts.get("ok", 0) or 0)
    if fail:
        return (
            f"Есть проблемы: {fail} {_ru_plural(fail, 'ошибка', 'ошибки', 'ошибок')} · "
            f"{warn} {_ru_plural(warn, 'предупреждение', 'предупреждения', 'предупреждений')} · "
            f"{ok} ОК"
        )
    if warn:
        return (
            f"Почти готово: {ok} ОК · "
            f"{warn} {_ru_plural(warn, 'предупреждение', 'предупреждения', 'предупреждений')} — "
            "играть можно, но часть функций может быть недоступна"
        )
    return f"Всё готово: {ok} из {counts.get('total', 0)} проверок пройдено"


def _advice_text(checks: Sequence[dict[str, Any]]) -> str:
    """0.8.0 (W10): короткая подсказка «что чинить первым» под списком проверок."""
    if not checks:
        return "Нажми «Повторить», чтобы проверить готовность."
    first_fail = next((c for c in checks if str(c.get("level") or "") == "fail"), None)
    first_warn = next((c for c in checks if str(c.get("level") or "") == "warn"), None)
    if first_fail is not None:
        title = str(first_fail.get("title") or first_fail.get("id") or "отмеченная ошибка")
        return f"Что чинить первым: {title}. После исправления нажми «Повторить»."
    if first_warn is not None:
        title = str(first_warn.get("title") or first_warn.get("id") or "предупреждение")
        return f"Играть уже можно. Что поправить позже: {title}."
    return "Всё готово — можно запускать Warframe."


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
        self.resize(640, 470)
        self.setStyleSheet(_DIALOG_FULL_STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(14)
        icon = QLabel()
        icon.setFixedSize(40, 40)
        icon.setPixmap(make_app_icon(40).pixmap(40, 40))
        head.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
        titles = QVBoxLayout()
        titles.setSpacing(3)
        titles.addWidget(_kicker("Система"))
        title = QLabel(theme.caps("Проверка готовности"))
        title.setObjectName("dialogTitle")
        titles.addWidget(title)
        subtitle = QLabel(
            "Что уже работает и что стоит поправить до игры. Проверка идёт в фоне и не мешает HUD."
        )
        subtitle.setObjectName("subtitle")
        subtitle.setWordWrap(True)
        titles.addWidget(subtitle)
        head.addLayout(titles, 1)
        root.addLayout(head)
        root.addWidget(_rule())

        self._summary_label = QLabel("Проверяем готовность…")
        self._summary_label.setObjectName("summary")
        self._summary_label.setWordWrap(True)
        root.addWidget(self._summary_label)

        card = QFrame()
        card.setObjectName("card")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(16, 14, 16, 14)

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

        # 0.8.0 (W10): короткая подсказка «что чинить первым» — заполняет низ и помогает новичку
        self._advice_label = QLabel("Нажми «Повторить», чтобы проверить готовность.")
        self._advice_label.setObjectName("advice")
        self._advice_label.setWordWrap(True)
        root.addWidget(self._advice_label)

        root.addWidget(_rule(soft=True))

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch(1)
        self._close_button = QPushButton("ЗАКРЫТЬ")
        self._close_button.setObjectName("ghost")
        self._close_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._close_button.clicked.connect(self.close)
        buttons.addWidget(self._close_button)
        self._retry_button = QPushButton("ПОВТОРИТЬ")
        self._retry_button.setObjectName("primary")
        self._retry_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._retry_button.clicked.connect(self.start)
        buttons.addWidget(self._retry_button)
        root.addLayout(buttons)

        try:
            controller.selfcheck_done.connect(self._on_results)
        except Exception:  # noqa: BLE001 - fake controllers in tests may lack the signal
            pass

    def _fit_height(self, count: int) -> None:
        """0.8.0 (W10): диалог по числу проверок (3 → ~428 px); 7+ → скролл до 620 px."""
        self.resize(self.width(), max(340, min(620, 260 + 56 * max(0, int(count)))))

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
        self._advice_label.setText("Проверка идёт в фоне — это несколько секунд.")
        self._content_label.setText(
            f"<span style='color:{theme.TEXT_DIM}; font-size:12px'>"
            "Проверяю каталог, журнал игры, распознавание экрана, AlecaFrame, "
            "Warframe.Market и экран…</span>"
        )
        self._fit_height(0)
        try:
            self._controller.run_selfcheck()
        except Exception as exc:  # noqa: BLE001
            self._running = False
            self._retry_button.setEnabled(True)
            self._content_label.setText(
                f"<span style='color:{theme.RED}; font-size:12px'>✗ Не удалось запустить проверку "
                f"({html.escape(type(exc).__name__)})</span>"
            )
            self._summary_label.setText("Проверка не выполнена")
            self._advice_label.setText("Проверка не запустилась — нажми «Повторить» ещё раз.")

    # ------------------------------------------------------------------ slots
    def _on_results(self, checks: object) -> None:
        items = [c for c in (checks or []) if isinstance(c, dict)]  # type: ignore[union-attr]
        self._running = False
        self._checks = items
        self._retry_button.setEnabled(True)
        try:
            self._summary_label.setText(format_summary(items))
            self._content_label.setText(format_checks_html(items))
            self._advice_label.setText(_advice_text(items))
            self._scroll.verticalScrollBar().setValue(0)
            self._fit_height(len(items))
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
        # M1: + строка ссылки GitHub Releases — высота с запасом, чтобы контент не обрезался.
        self.resize(600, 560)
        self.setStyleSheet(_DIALOG_FULL_STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(14)
        icon = QLabel()
        icon.setFixedSize(44, 44)
        icon.setPixmap(make_app_icon(44).pixmap(44, 44))
        head.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
        titles = QVBoxLayout()
        titles.setSpacing(3)
        titles.addWidget(_kicker("О программе"))
        title = QLabel(theme.caps("HavvFrame"))
        title.setObjectName("dialogTitle")
        titles.addWidget(title)
        self._version_label = QLabel(
            f"версия {__version__} · цены реликвий Warframe поверх игры · безопасный режим"
        )
        self._version_label.setObjectName("subtitle")
        self._version_label.setWordWrap(True)
        titles.addWidget(self._version_label)
        head.addLayout(titles, 1)
        root.addLayout(head)
        root.addWidget(_rule())

        card = QFrame()
        card.setObjectName("card")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(16, 14, 16, 14)
        card_layout.setSpacing(6)
        self._changelog_label = QLabel()
        self._changelog_label.setObjectName("changelog")
        self._changelog_label.setTextFormat(Qt.TextFormat.RichText)
        self._changelog_label.setWordWrap(True)
        # 0.8.0 (B7/S12): один канон с About-страницей; версия — из __version__
        # (нижняя «v» перед номером сохраняется намеренно: тест ищет «v0.8.0»).
        bullets = (
            f'<div style="margin-bottom:8px"><span style="{_CAPS_FONT_CSS}; '
            f'color:{theme.GOLD}; font-size:11px; font-weight:600">'
            f"ЧТО НОВОГО В v{__version__}</span></div>"
        ) + "".join(
            f"<div style='margin-bottom:6px; color:{theme.TEXT}; font-size:12px'>"
            f"<span style='color:{theme.GOLD}'>▪</span>&nbsp; {html.escape(item)}</div>"
            for item in ABOUT_CHANGELOG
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
        credits.setObjectName("hint")
        credits.setWordWrap(True)
        root.addWidget(credits)

        # M1: кликабельная ссылка на релизы (стиль #linkBtn приходит из DIALOG_QSS).
        self._btn_releases = QPushButton("GitHub Releases")
        self._btn_releases.setObjectName("linkBtn")
        self._btn_releases.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_releases.setToolTip(RELEASES_URL)
        _caps_display(self._btn_releases)
        self._btn_releases.clicked.connect(
            lambda _=False: QDesktopServices.openUrl(QUrl(RELEASES_URL))
        )
        root.addWidget(self._btn_releases, 0, Qt.AlignmentFlag.AlignLeft)

        root.addStretch(1)
        root.addWidget(_rule(soft=True))
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch(1)
        self._close_button = QPushButton("ЗАКРЫТЬ")
        self._close_button.setObjectName("primary")
        self._close_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._close_button.setDefault(True)
        self._close_button.clicked.connect(self.accept)
        buttons.addWidget(self._close_button)
        root.addLayout(buttons)

    @property
    def version_text(self) -> str:
        return self._version_label.text()

    @property
    def changelog_text(self) -> str:
        return self._changelog_label.text()
