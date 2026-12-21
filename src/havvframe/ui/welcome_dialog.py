"""0.7.0: первое знакомство — три шага: готовность → Демо HUD → запуск Warframe.

Показывается один раз (config.welcome_seen=False); закрывается по «Начать» или после
любого шага. Открыть заново: «Настройки → Система → Проверить готовность / Демо HUD».

0.8.0 «Warframe UI»: тёмная панель, маленький геометрический знак + Forum-CAPS
«HAVVFRAME» (GOLD_BRIGHT 30 px), над ним GOLD-CAPS kicker «ДОБРО ПОЖАЛОВАТЬ», под ним
1 px BORDER_GOLD hairline и Fira-lead; три шага — плоские панели ``#card`` (BG_CARD +
BORDER), номера «01 / 02 / 03» — Exo 2 13 gold (никакой антиквы/римских цифр), заголовки
шагов Fira 13.5/600 off-white, описания ``#hint``.

0.8.0 (B5/W10): тексты шагов — по-человечески (без EE.log/OCR/AlecaFrame в первом
экране), один primary на диалог — «НАЧАТЬ» в футере; кнопки шагов: ``#ghost``
«ПРОВЕРИТЬ ГОТОВНОСТЬ»/«Демо HUD», ``#secondary`` «ЗАПУСТИТЬ WARFRAME».
Логика/API (``_btn_start``, ``_run_step``, ``accept()``) не менялись.
"""
from __future__ import annotations

from typing import Any, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .dialogs import _DIALOG_FULL_STYLE, _caps_display, _kicker, _rule
from .icons import make_app_icon

__all__ = ["WelcomeDialog"]

#: (номер, заголовок шага, описание, текст кнопки, действие, objectName кнопки)
#: Заголовки шагов остаются в обычном регистре (Fira 13.5/600 off-white) — их тексты
#: проверяет тест; «Демо HUD» тоже pinned тестом и визуально CAPS через _caps_display.
_STEPS = (
    ("01", "Проверь, что всё работает",
     "HUD, распознавание экрана и журнал игры — убедись, что всё на месте, до запуска игры.",
     "ПРОВЕРИТЬ ГОТОВНОСТЬ", "selfcheck", "ghost"),
    ("02", "Посмотри, как выглядит HUD",
     "Короткая демонстрация плашек наград на эталонном кадре — без игры и риска.",
     "Демо HUD", "demo", "ghost"),
    ("03", "Запусти Warframe",
     "HUD сам подхватит экран наград: цены, дукаты и подсказки „не хватает для сета“.",
     "ЗАПУСТИТЬ WARFRAME", "launch", "secondary"),
)

#: локальная роль только для приветствия: Forum 30 (hero-вордмарк диалога; в theme — 22).
_WELCOME_LOCAL_QSS = (
    "QLabel#welcomeTitle {"
    f" font-family: {theme.STACK_DISPLAY}; color: {theme.GOLD_BRIGHT};"
    " font-size: 30px; font-weight: 400; letter-spacing: 2.4px;"
    " }"
)


class WelcomeDialog(QDialog):
    """Приветствие / быстрый старт (0.7.0; 0.8.0 — Warframe UI)."""

    def __init__(
        self, controller: Any, window: Any = None, parent: Optional[QWidget] = None
    ) -> None:
        super().__init__(parent if parent is not None else window)
        self._controller = controller
        self._window = window
        self.setWindowTitle("HavvFrame")
        self.setModal(True)
        self.resize(640, 500)
        self.setStyleSheet(_DIALOG_FULL_STYLE + _WELCOME_LOCAL_QSS)
        self._build()

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 24, 28, 22)
        root.setSpacing(0)

        # --- header: small geometric sign + GOLD-CAPS kicker + Forum wordmark
        head = QHBoxLayout()
        head.setSpacing(16)
        sign = QLabel()
        sign.setFixedSize(46, 46)
        sign.setPixmap(make_app_icon(46).pixmap(46, 46))
        head.addWidget(sign, 0, Qt.AlignmentFlag.AlignVCenter)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(_kicker("Добро пожаловать"))
        title = QLabel(theme.caps("HavvFrame"))
        title.setObjectName("welcomeTitle")
        titles.addWidget(title)
        head.addLayout(titles, 1)
        root.addLayout(head)
        root.addSpacing(14)

        lead = QLabel(
            "Компаньон по торговле, реликвиям и учёту платины. Три шага — и всё работает."
        )
        lead.setObjectName("dialogLead")
        lead.setWordWrap(True)
        root.addWidget(lead)
        root.addSpacing(14)
        root.addWidget(_rule())
        root.addSpacing(12)

        # --- three flat step panels: number (Exo 2 gold) | title + hint | action
        steps = QVBoxLayout()
        steps.setSpacing(8)
        for num_text, head_text, body_text, btn_text, action, role in _STEPS:
            card = QFrame()
            card.setObjectName("card")
            row = QHBoxLayout(card)
            row.setContentsMargins(16, 12, 14, 12)
            row.setSpacing(14)

            num = QLabel(num_text)
            num.setObjectName("stepNum")
            num.setFixedWidth(24)
            num.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
            row.addWidget(num)

            col = QVBoxLayout()
            col.setSpacing(3)
            h = QLabel(head_text)
            h.setObjectName("stepTitle")
            h.setWordWrap(True)
            col.addWidget(h)
            b = QLabel(body_text)
            b.setObjectName("hint")
            b.setWordWrap(True)
            col.addWidget(b)
            row.addLayout(col, 1)

            btn = QPushButton(btn_text)
            btn.setObjectName(role)
            if action == "demo":
                # текст «Демо HUD» зафиксирован тестом — CAPS только визуально
                _caps_display(btn)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, a=action: self._run_step(a))
            row.addWidget(btn, 0, Qt.AlignmentFlag.AlignVCenter)
            steps.addWidget(card)
        root.addLayout(steps)

        root.addStretch(1)
        root.addSpacing(14)
        root.addWidget(_rule(soft=True))
        root.addSpacing(10)

        # --- footer: hint + primary «НАЧАТЬ»
        foot = QHBoxLayout()
        foot.setSpacing(12)
        tail = QLabel("Шаги доступны и позже: Настройки, раздел «Система».")
        tail.setObjectName("hint")
        tail.setWordWrap(True)
        foot.addWidget(tail, 1)
        self._btn_start = QPushButton("НАЧАТЬ")
        self._btn_start.setObjectName("primary")
        self._btn_start.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_start.setDefault(True)
        self._btn_start.setMinimumWidth(124)
        self._btn_start.clicked.connect(self.accept)
        foot.addWidget(self._btn_start, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(foot)

        self._btn_start.setFocus()

    # ------------------------------------------------------------------ actions
    def _run_step(self, action: str) -> None:
        self.accept()
        try:
            if action == "selfcheck":
                fn = getattr(self._window, "open_selfcheck_dialog", None)
                if callable(fn):
                    fn()
            elif action == "demo":
                self._controller.run_demo()
            elif action == "launch":
                self._controller.launch_game()
        except Exception:  # noqa: BLE001
            pass
