"""0.7.0: первое знакомство — три шага: готовность → Демо HUD → запуск Warframe.

Показывается один раз (config.welcome_seen=False); закрывается по «Начать» или после
любого шага. Открыть заново: «Настройки → Система → Проверить готовность / Демо HUD».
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

__all__ = ["WelcomeDialog"]

_STEPS = (
    ("I", "Проверь готовность",
     "HUD, OCR, EE.log и AlecaFrame — убедись, что всё на месте, до запуска игры.",
     "Проверить готовность", "selfcheck"),
    ("II", "Посмотри Демо HUD",
     "Короткая демонстрация плашек наград на эталонном кадре — без игры и риска.",
     "Демо HUD", "demo"),
    ("III", "Запусти Warframe",
     "HUD сам подхватит экран наград: цены, дукаты и «не хватает для сета».",
     "Запустить Warframe", "launch"),
)


class WelcomeDialog(QDialog):
    """Приветствие / быстрый старт (0.7.0)."""

    def __init__(
        self, controller: Any, window: Any = None, parent: Optional[QWidget] = None
    ) -> None:
        super().__init__(parent if parent is not None else window)
        self._controller = controller
        self._window = window
        self.setWindowTitle("HavvFrame")
        self.setModal(True)
        self.resize(620, 470)
        self.setStyleSheet(theme.DIALOG_QSS)
        self._build()

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(26, 22, 26, 20)
        root.setSpacing(10)

        title = QLabel("HavvFrame")
        title.setStyleSheet(
            f"font-family: '{theme.FONT_WORDMARK}'; color: {theme.GOLD_BRIGHT}; font-size: 38px; "
            "font-weight: 700; letter-spacing: 1.5px; background: transparent;"
        )
        root.addWidget(title)
        sub = QLabel(
            "Компаньон по торговле, реликвиям и учёту платины. Три шага — и всё работает."
        )
        sub.setObjectName("subtitle")
        sub.setWordWrap(True)
        root.addWidget(sub)
        root.addSpacing(4)

        for numeral, head, body, btn_text, action in _STEPS:
            card = QFrame()
            card.setObjectName("card")
            row = QHBoxLayout(card)
            row.setContentsMargins(16, 12, 14, 12)
            row.setSpacing(12)
            num = QLabel(numeral)
            num.setFixedWidth(34)
            num.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
            num.setStyleSheet(
                f"font-family: '{theme.FONT_BODY}'; color: {theme.GOLD}; font-size: 22px; "
                "font-weight: 700; background: transparent;"
            )
            row.addWidget(num)
            col = QVBoxLayout()
            col.setSpacing(2)
            h = QLabel(head)
            h.setStyleSheet(
                f"color: {theme.TEXT}; font-size: 13.5px; font-weight: 600; background: transparent;"
            )
            col.addWidget(h)
            b = QLabel(body)
            b.setObjectName("hint")
            b.setWordWrap(True)
            col.addWidget(b)
            row.addLayout(col, 1)
            btn = QPushButton(btn_text)
            btn.setObjectName("primary" if action == "launch" else "ghost")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, a=action: self._run_step(a))
            row.addWidget(btn, 0, Qt.AlignmentFlag.AlignVCenter)
            root.addWidget(card)

        root.addStretch(1)

        foot = QHBoxLayout()
        tail = QLabel("Шаги доступны и позже: Настройки → Система.")
        tail.setObjectName("hint")
        foot.addWidget(tail)
        foot.addStretch(1)
        self._btn_start = QPushButton("Начать")
        self._btn_start.setObjectName("primary")
        self._btn_start.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_start.clicked.connect(self.accept)
        foot.addWidget(self._btn_start)
        root.addLayout(foot)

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
