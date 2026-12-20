"""System tray icon and its context menu."""
from __future__ import annotations

from typing import Any, Optional

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from .icons import make_app_icon


class TrayIcon(QSystemTrayIcon):
    def __init__(self, controller: Any, window: Any, parent: Optional[Any] = None) -> None:
        super().__init__(parent)
        self._controller = controller
        self._window = window
        self.setIcon(make_app_icon(64))
        self.setToolTip("HavvFrame — цены реликвий и инвентарь Warframe")
        menu = QMenu()
        act_open = QAction("Открыть HavvFrame", menu)
        act_open.triggered.connect(self._show_window)
        menu.addAction(act_open)
        menu.addSeparator()
        act_launch = QAction("Запустить Warframe", menu)
        act_launch.triggered.connect(controller.launch_game)
        menu.addAction(act_launch)
        act_demo = QAction("Демо HUD (по скриншоту)", menu)
        act_demo.triggered.connect(lambda: controller.run_demo())
        menu.addAction(act_demo)
        menu.addSeparator()
        act_check = QAction("Проверить готовность", menu)
        act_check.triggered.connect(self._open_selfcheck)
        menu.addAction(act_check)
        act_logs = QAction("Открыть папку логов", menu)
        act_logs.triggered.connect(self._open_logs)
        menu.addAction(act_logs)
        act_about = QAction("О программе", menu)
        act_about.triggered.connect(self._open_about)
        menu.addAction(act_about)
        menu.addSeparator()
        act_quit = QAction("Выход", menu)
        act_quit.triggered.connect(self._quit)
        menu.addAction(act_quit)
        self.setContextMenu(menu)
        self.activated.connect(self._on_activated)
        self._menu = menu
        self.show()

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self._show_window()

    def _show_window(self) -> None:
        try:
            self._window.show_and_raise()
        except Exception:  # noqa: BLE001
            pass

    def _open_selfcheck(self) -> None:
        try:
            self._window.open_selfcheck_dialog()
        except Exception:  # noqa: BLE001
            pass

    def _open_logs(self) -> None:
        try:
            self._controller.open_logs_dir()
        except Exception:  # noqa: BLE001
            pass

    def _open_about(self) -> None:
        try:
            self._window.open_about_dialog()
        except Exception:  # noqa: BLE001
            pass

    def _quit(self) -> None:
        try:
            self._controller.shutdown()
        finally:
            QApplication.quit()
