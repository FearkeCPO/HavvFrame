"""0.8.1: первое знакомство — три шага: готовность → AlecaFrame → запуск Warframe.

Показывается один раз (config.welcome_seen=False).  Окно frameless (без системной
шапки/крестика; 1 px золотую рамку даёт ``DIALOG_QSS``), перетаскивается мышью за фон.
Закрывает его ТОЛЬКО «НАЧАТЬ» (``accept()``; main_window помечает welcome_seen по
``accepted``) либо Esc / Alt+F4 (``reject()`` — тогда приветствие покажется снова).

0.8.1 (фидбек владельца): шаги больше НЕ закрывают окно — можно спокойно пройти все:
  * 01 «Проверь, что всё работает» — открывает SelfCheck поверх: welcome (ApplicationModal)
    на время проверки прячется (``hide()``), иначе немодальный SelfCheck (parent=MainWindow)
    остаётся позади; после ``finished`` SelfCheck welcome снова показывается и
    активируется.  Бейдж «ГОТОВО» шагу 01 — ТОЛЬКО если проверка all-ok
    (``overall_level(checks) == "ok"``); при warn/fail бейджа нет (MF2);
  * 02 «Проверь AlecaFrame» — ``controller.inventory_health()``; при ``ok`` — зелёный
    статус «AlecaFrame на связи…»; при ``mode == "ledgerx"`` — «Включён встроенный
    учёт (LedgerX).»; иначе — «AlecaFrame не отвечает (…)» + кнопки
    «ЗАПУСТИТЬ ALECAFRAME» (``controller.launch_alecaframe()``) и «ИСПОЛЬЗОВАТЬ LEDGERX»
    (``controller.set_inventory_mode("ledgerx")``);
  * 03 «Запусти Warframe» — ``controller.launch_game()`` (окно остаётся); запуск
    асинхронный, поэтому «ГОТОВО» НЕ ставится (MF2) — только нейтральная подсказка
    «Команда запуска отправлена…».
  «Демо HUD» из приветствия убран (остаётся в Настройках → Система).  Бейдж «ГОТОВО»
  (``#badge`` tone=success) получают только подтверждённые шаги: 02 — при ok/LedgerX,
  01 — после закрытия SelfCheck с all-ok проверкой.  Если ``open_selfcheck_dialog()``
  вернул None/не QDialog (моки), welcome сразу возвращается, шаг НЕ помечается.

0.8.0 «Warframe UI»: тёмная панель, маленький геометрический знак + Forum-CAPS
«HAVVFRAME» (GOLD_BRIGHT 30 px), над ним GOLD-CAPS kicker «ДОБРО ПОЖАЛОВАТЬ», под ним
1 px BORDER_GOLD hairline и Fira-lead; три шага — плоские панели ``#card`` (BG_CARD +
BORDER), номера «01 / 02 / 03» — Exo 2 13 gold (никакой антиквы/римских цифр), заголовки
шагов Fira 13.5/600 off-white, описания ``#hint``; кнопки шагов — ``#ghost``/``#secondary``,
единственный primary — «НАЧАТЬ».
"""
from __future__ import annotations

from typing import Any, Optional

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QMouseEvent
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
from .dialogs import _DIALOG_FULL_STYLE, _kicker, _rule
from .icons import make_app_icon
from ..core.selfcheck import overall_level

__all__ = ["WelcomeDialog"]

#: (номер, заголовок шага, описание, текст кнопки, действие, objectName кнопки)
_STEPS = (
    ("01", "Проверь, что всё работает",
     "HUD, распознавание экрана и журнал игры — убедись, что всё на месте, до запуска игры.",
     "ПРОВЕРИТЬ ГОТОВНОСТЬ", "selfcheck", "ghost"),
    ("02", "Проверь AlecaFrame",
     "HavvFrame берёт инвентарь из AlecaFrame. Проверь, работает ли она, — или включи "
     "встроенный учёт (LedgerX).",
     "ПРОВЕРИТЬ ALECAFRAME", "alecaframe", "ghost"),
    ("03", "Запусти Warframe",
     "HUD сам подхватит экран наград: цены, дукаты и подсказки „не хватает для сета“.",
     "ЗАПУСТИТЬ WARFRAME", "launch", "secondary"),
)

#: локальные роли приветствия: Forum 30 (hero-вордмарк; в theme — 22) и строка статуса шага 02.
_WELCOME_LOCAL_QSS = (
    "QLabel#welcomeTitle {"
    f" font-family: {theme.STACK_DISPLAY}; color: {theme.GOLD_BRIGHT};"
    " font-size: 30px; font-weight: 400; letter-spacing: 2.4px;"
    " }"
    "QLabel#stepStatus { font-size: 12px; font-weight: 500; }"
)


class WelcomeDialog(QDialog):
    """Приветствие / быстрый старт (0.7.0; 0.8.0 — Warframe UI; 0.8.1 — frameless + AlecaFrame)."""

    def __init__(
        self, controller: Any, window: Any = None, parent: Optional[QWidget] = None
    ) -> None:
        super().__init__(parent if parent is not None else window)
        self._controller = controller
        self._window = window
        self._drag_offset: Optional[QPoint] = None
        self._step_done: dict[str, QLabel] = {}
        self._selfcheck_dialog: Optional[QDialog] = None
        self.setWindowTitle("HavvFrame")
        # 0.8.1: без системной шапки/крестика; рамку 1 px GOLD даёт DIALOG_QSS
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setModal(True)
        self.resize(640, 520)
        self.setStyleSheet(_DIALOG_FULL_STYLE + _WELCOME_LOCAL_QSS)
        self._build()

    # ------------------------------------------------------------------ build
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
            outer = QVBoxLayout(card)
            outer.setContentsMargins(16, 12, 14, 12)
            outer.setSpacing(6)

            row = QHBoxLayout()
            row.setSpacing(14)

            num = QLabel(num_text)
            num.setObjectName("stepNum")
            num.setFixedWidth(24)
            num.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
            row.addWidget(num)

            col = QVBoxLayout()
            col.setSpacing(3)
            head_row = QHBoxLayout()
            head_row.setSpacing(8)
            h = QLabel(head_text)
            h.setObjectName("stepTitle")
            # заголовки короткие и должны оставаться в одну строку рядом с бейджем «ГОТОВО»
            h.setWordWrap(False)
            head_row.addWidget(h)
            done = QLabel("ГОТОВО")
            done.setObjectName("badge")
            done.setProperty("tone", "success")
            done.setVisible(False)
            head_row.addWidget(done, 0, Qt.AlignmentFlag.AlignVCenter)
            head_row.addStretch(1)
            col.addLayout(head_row)
            b = QLabel(body_text)
            b.setObjectName("hint")
            b.setWordWrap(True)
            col.addWidget(b)
            row.addLayout(col, 1)

            btn = QPushButton(btn_text)
            btn.setObjectName(role)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, a=action: self._run_step(a))
            row.addWidget(btn, 0, Qt.AlignmentFlag.AlignTop)
            outer.addLayout(row)

            if action == "alecaframe":
                self._build_aleca_extra(outer)
            elif action == "launch":
                self._build_launch_extra(outer)
            self._step_done[action] = done
            steps.addWidget(card)
        root.addLayout(steps)

        root.addStretch(1)
        root.addSpacing(14)
        root.addWidget(_rule(soft=True))
        root.addSpacing(10)

        # --- footer: hint + primary «НАЧАТЬ» (единственный способ закрыть с accepted)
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

    def _build_aleca_extra(self, outer: QVBoxLayout) -> None:
        """Шаг 02 (0.8.1): статус проверки AlecaFrame + действия «запустить» / «LedgerX»."""
        extra = QWidget()
        ex = QVBoxLayout(extra)
        ex.setContentsMargins(24 + 14, 0, 0, 0)  # выровнено с текстом шага (номер 24 + gap 14)
        ex.setSpacing(6)

        self._aleca_status = QLabel("")
        self._aleca_status.setObjectName("stepStatus")
        self._aleca_status.setWordWrap(True)
        ex.addWidget(self._aleca_status)

        self._aleca_actions = QWidget()
        act = QHBoxLayout(self._aleca_actions)
        act.setContentsMargins(0, 0, 0, 0)
        act.setSpacing(8)
        self._btn_launch_aleca = QPushButton("ЗАПУСТИТЬ ALECAFRAME")
        self._btn_launch_aleca.setObjectName("secondary")
        self._btn_launch_aleca.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_launch_aleca.clicked.connect(self._launch_alecaframe)
        act.addWidget(self._btn_launch_aleca)
        self._btn_use_ledgerx = QPushButton("ИСПОЛЬЗОВАТЬ LEDGERX")
        self._btn_use_ledgerx.setObjectName("ghost")
        self._btn_use_ledgerx.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_use_ledgerx.clicked.connect(self._use_ledgerx)
        act.addWidget(self._btn_use_ledgerx)
        act.addStretch(1)
        ex.addWidget(self._aleca_actions)

        extra.setVisible(False)
        self._aleca_extra = extra
        outer.addWidget(extra)

    def _build_launch_extra(self, outer: QVBoxLayout) -> None:
        """Шаг 03 (0.8.1, MF2): нейтральная строка после клика — БЕЗ бейджа «ГОТОВО»."""
        extra = QWidget()
        ex = QVBoxLayout(extra)
        ex.setContentsMargins(24 + 14, 0, 0, 0)  # выровнено с текстом шага
        ex.setSpacing(4)
        self._launch_status = QLabel("")
        self._launch_status.setObjectName("stepStatus")
        self._launch_status.setWordWrap(True)
        self._launch_status.setStyleSheet(f"color: {theme.TEXT_DIM};")
        ex.addWidget(self._launch_status)
        extra.setVisible(False)
        self._launch_extra = extra
        outer.addWidget(extra)

    # ------------------------------------------------------------------ drag (frameless)
    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_offset is not None and bool(event.buttons() & Qt.MouseButton.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = None
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: Any) -> None:
        # Esc закрывает без accepted → welcome_seen не ставится (покажется при следующем запуске)
        if event.key() == Qt.Key.Key_Escape:
            self.reject()
            return
        super().keyPressEvent(event)

    # ------------------------------------------------------------------ step helpers
    def _mark_step(self, action: str, done: bool = True) -> None:
        try:
            badge = self._step_done.get(action)
            if badge is not None:
                badge.setVisible(bool(done))
        except RuntimeError:  # диалог уже удалён
            pass

    def _set_aleca_status(self, text: str, color: str) -> None:
        try:
            self._aleca_status.setText(text)
            self._aleca_status.setStyleSheet(f"color: {color};")
            self._aleca_extra.setVisible(True)
            self._fit_height()
        except RuntimeError:
            pass

    def _show_aleca_actions(self, visible: bool) -> None:
        try:
            self._aleca_actions.setVisible(bool(visible))
            self._fit_height()
        except RuntimeError:
            pass

    def _fit_height(self) -> None:
        """0.8.1: высота по контенту — свёрнутый вид ~520 px; статусы/действия шагов 02–03 добавляют место."""
        try:
            extra = 0
            for block in (self._aleca_extra, self._launch_extra):
                if block.isVisible():
                    extra += max(0, int(block.sizeHint().height()))
            target = 520 + extra
            if self.height() != target:
                self.resize(self.width(), target)
        except RuntimeError:
            pass

    def _set_launch_status(self, text: str) -> None:
        try:
            self._launch_status.setText(text)
            self._launch_extra.setVisible(True)
            self._fit_height()
        except RuntimeError:
            pass

    def _aleca_mode(self, health: dict[str, Any]) -> str:
        mode = str(health.get("mode") or "").strip().lower()
        if mode in ("alecaframe", "ledgerx"):
            return mode
        fn = getattr(self._controller, "inventory_mode", None)
        if callable(fn):
            try:
                fallback = str(fn() or "").strip().lower()
                if fallback in ("alecaframe", "ledgerx"):
                    return fallback
            except Exception:  # noqa: BLE001
                pass
        return "alecaframe"

    def _read_health(self) -> dict[str, Any]:
        fn = getattr(self._controller, "inventory_health", None)
        if not callable(fn):
            return {}
        try:
            data = fn()
        except Exception:  # noqa: BLE001
            return {}
        return dict(data) if isinstance(data, dict) else {}

    # ------------------------------------------------------------------ AlecaFrame step
    def _check_alecaframe(self) -> None:
        """Шаг 02: спросить ``inventory_health()`` и показать статус/действия."""
        self._show_aleca_actions(False)
        health = self._read_health()
        mode = self._aleca_mode(health)
        aleca = health.get("alecaframe")
        if not isinstance(aleca, dict):
            aleca = {}
        if mode == "ledgerx":
            self._set_aleca_status("Включён встроенный учёт (LedgerX).", theme.GREEN)
            self._mark_step("alecaframe", True)
            return
        state = str(aleca.get("state") or "")
        if state == "ok":
            self._set_aleca_status("AlecaFrame на связи — данные свежие.", theme.GREEN)
            self._mark_step("alecaframe", True)
            return
        message = str(aleca.get("message") or "").strip()
        text = f"AlecaFrame не отвечает ({message})." if message else "AlecaFrame не отвечает."
        self._set_aleca_status(text, theme.AMBER)
        self._mark_step("alecaframe", False)
        self._show_aleca_actions(True)

    def _launch_alecaframe(self) -> None:
        """«ЗАПУСТИТЬ ALECAFRAME» — ``controller.launch_alecaframe() -> bool``."""
        fn = getattr(self._controller, "launch_alecaframe", None)
        if not callable(fn):
            self._set_aleca_status(
                "Запуск AlecaFrame недоступен в этой сборке — открой её вручную через Overwolf.",
                theme.AMBER,
            )
            self._show_aleca_actions(True)
            return
        started = False
        try:
            started = bool(fn())
        except Exception:  # noqa: BLE001
            started = False
        if started:
            self._set_aleca_status(
                "Запускаю AlecaFrame… Это может занять несколько секунд.", theme.GOLD_BRIGHT
            )
        else:
            self._set_aleca_status(
                "Не нашёл AlecaFrame — открой её вручную через Overwolf.", theme.AMBER
            )
        self._show_aleca_actions(True)

    def _use_ledgerx(self) -> None:
        """«ИСПОЛЬЗОВАТЬ LEDGERX» — ``controller.set_inventory_mode("ledgerx")``."""
        fn = getattr(self._controller, "set_inventory_mode", None)
        ok = False
        if callable(fn):
            try:
                fn("ledgerx")
                ok = True
            except Exception:  # noqa: BLE001
                ok = False
        if ok:
            self._set_aleca_status(
                "Включён встроенный учёт (LedgerX) — можно продолжать.", theme.GREEN
            )
            self._show_aleca_actions(False)
            self._mark_step("alecaframe", True)
        else:
            self._set_aleca_status(
                "Не удалось переключить источник — включи LedgerX в Настройках.", theme.AMBER
            )
            self._show_aleca_actions(True)

    # ------------------------------------------------------------------ actions
    def _restore_after_selfcheck(self) -> None:
        """MF1: вернуть welcome после закрытия SelfCheck (он был поверх, пока welcome скрыт)."""
        try:
            self.show()
            self.raise_()
            self.activateWindow()
            self._btn_start.setFocus()
        except RuntimeError:  # диалог уже удалён
            pass

    def _on_selfcheck_finished(self, dialog: QDialog) -> None:
        """MF2: «ГОТОВО» шагу 01 — только если проверка all-ok; warn/fail — без бейджа.

        ``SelfCheckDialog`` держит последние результаты в ``_checks`` (список dict'ов);
        ``overall_level`` возвращает fail > warn > ok.  После закрытия SelfCheck
        возвращаем welcome поверх и активным.
        """
        checks: list[Any] = []
        try:
            checks = list(getattr(dialog, "_checks", None) or [])
        except Exception:  # noqa: BLE001
            checks = []
        ok = False
        if checks:
            try:
                ok = overall_level(checks) == "ok"
            except Exception:  # noqa: BLE001
                ok = False
        self._mark_step("selfcheck", ok)
        self._restore_after_selfcheck()

    def _open_selfcheck(self) -> None:
        """MF1: welcome — ApplicationModal, а SelfCheck немодальный (parent=MainWindow).

        Поэтому на время проверки прячем welcome: иначе SelfCheck откроется ПОЗАДИ
        модального welcome (activeWindow остаётся welcome).  Если ``fn()`` вернул
        QDialog — ждём его ``finished``, затем показываем welcome снова (и помечаем
        шаг только при all-ok, см. ``_on_selfcheck_finished``).  Если вернулось
        None/не QDialog (моки в тестах) — сразу возвращаем welcome и НЕ помечаем шаг.
        """
        fn = getattr(self._window, "open_selfcheck_dialog", None)
        if not callable(fn):
            return
        self.hide()
        try:
            res: Any = fn()
        except Exception:  # noqa: BLE001
            self._restore_after_selfcheck()
            return
        if not isinstance(res, QDialog):
            self._restore_after_selfcheck()
            return
        if res is not self._selfcheck_dialog:
            self._selfcheck_dialog = res
            try:
                res.finished.connect(lambda _r=0, d=res: self._on_selfcheck_finished(d))
            except Exception:  # noqa: BLE001
                self._restore_after_selfcheck()
                return
        # SelfCheck уже показан/активирован в open_selfcheck_dialog(); поднимаем на всякий случай
        try:
            res.raise_()
            res.activateWindow()
        except Exception:  # noqa: BLE001
            pass

    def _launch_warframe(self) -> None:
        """Шаг 03: ``launch_game()`` асинхронен (ошибки уходят в error/сайдбар).

        MF2: «ГОТОВО» НЕ ставим — только нейтральная подсказка, что команда отправлена.
        """
        fn = getattr(self._controller, "launch_game", None)
        if not callable(fn):
            return
        fn()
        self._mark_step("launch", False)
        self._set_launch_status(
            "Команда запуска отправлена. Если игра не открылась — Настройки → Система."
        )

    def _run_step(self, action: str) -> None:
        """0.8.1: шаги НЕ закрывают окно; закрывает только «НАЧАТЬ» (accept) / Esc."""
        try:
            if action == "selfcheck":
                self._open_selfcheck()
            elif action == "alecaframe":
                self._check_alecaframe()
            elif action == "launch":
                self._launch_warframe()
        except Exception:  # noqa: BLE001
            pass
