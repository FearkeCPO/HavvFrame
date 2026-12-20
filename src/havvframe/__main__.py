"""Entry point: ``python -m havvframe`` / ``HavvFrame.exe``."""
from __future__ import annotations

import argparse
import logging
import sys
from typing import Optional

from . import __version__
from .single_instance import SingleInstance


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="HavvFrame",
        description="HavvFrame — цены наград реликвий Warframe поверх игры (безопасный режим).",
    )
    parser.add_argument("--demo", action="store_true", help="показать демо HUD по эталонному скриншоту")
    parser.add_argument("--no-window", action="store_true", help="запуститься скрыто в трее")
    parser.add_argument("--debug", action="store_true", help="подробный лог")
    parser.add_argument("--version", action="version", version=f"HavvFrame {__version__}")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    from .logging_setup import install_crash_hooks, setup_logging

    setup_logging(args.debug)
    install_crash_hooks()
    log = logging.getLogger("havvframe.main")
    guard: Optional[SingleInstance] = None
    controller = None
    try:
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication

        from .overlay.hud import ensure_dpi_awareness

        ensure_dpi_awareness()
        from .app import HavvFrameApp
        from .core.config import load_config
        from .ui.main_window import MainWindow
        from .ui.tray import TrayIcon

        qt_app = QApplication.instance() or QApplication(sys.argv[:1])
        qt_app.setApplicationName("HavvFrame")
        qt_app.setOrganizationName("HavvFrame")
        qt_app.setQuitOnLastWindowClosed(False)

        # Single-instance guard (v0.1.1): the second launch only asks the first
        # instance to show its window and exits *before* creating the controller,
        # tray icon or DBWIN listener.  A primary started with --no-window has
        # its window shown by guard.bind_window() below when asked.
        guard = SingleInstance()
        if not guard.acquire():
            log.info("Another HavvFrame instance is already running; exiting")
            return 0
        qt_app.aboutToQuit.connect(guard.close)

        config = load_config()
        controller = HavvFrameApp(config)
        window = MainWindow(controller)
        guard.bind_window(window)  # 2nd launch / tray "show" -> window.show_and_raise()
        tray = None
        try:
            from PySide6.QtWidgets import QSystemTrayIcon

            if QSystemTrayIcon.isSystemTrayAvailable():
                tray = TrayIcon(controller, window)
                window.set_tray(tray)
        except Exception:  # noqa: BLE001
            log.warning("tray icon unavailable", exc_info=True)
            tray = None
        qt_app.aboutToQuit.connect(controller.shutdown)

        controller.start()
        if not args.no_window:
            window.show()
        if args.demo:
            QTimer.singleShot(1000, controller.run_demo)
        rc = qt_app.exec()
        return int(rc)
    except Exception:  # noqa: BLE001
        log.exception("Fatal error")
        return 1
    finally:
        if guard is not None:
            try:
                guard.close()
            except Exception:  # noqa: BLE001
                pass
        if controller is not None:
            try:
                controller.shutdown()
            except Exception:  # noqa: BLE001
                pass


if __name__ == "__main__":
    raise SystemExit(main())
